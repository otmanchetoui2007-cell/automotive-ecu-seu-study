/* ============================================================================
 * Fichier : host_sil/sil_harness.c
 * Role    : Harnais de simulation SIL exhaustif (SEU 1 bit et MBU 2 bits)
 *           Compile une fois par couple (PROTECT_MODE, USE_HAMMING_FSM).
 *
 * Scenarios de conduite (1 cycle = 10 ms, FTTI = 10 cycles = 100 ms) :
 *   0 IDLE            : pedale 0 % (85, 938)   -> detecte accel. intempestive
 *   1 CRUISE50        : pedale 50 % (512, 511) -> detecte pic PWM ou arret
 *   2 FAULT_BYPASS    : defaut CH1 puis 50 %   -> detecte sortie illegale FAULT
 *   3 DEBOUNCE_WINDOW : defaut CH1 en cours    -> detecte retard entree FAULT
 *
 * Compilation exemple :
 *   gcc -std=c99 -Wall -Wextra -Werror -O2 -DSWIFI_ENABLE \
 *       -DPROTECT_MODE=3 -DUSE_HAMMING_FSM=1 \
 *       -Ifirmware/include -Ifirmware/swifi \
 *       firmware/core/ecu_pedal.c firmware/swifi/swifi.c \
 *       host_sil/sil_harness.c -o build_sil/sil_D3+.exe
 * ============================================================================ */

#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <string.h>
#include "ecu_pedal.h"
#include "swifi.h"

#define MAX_SIM_CYCLES   20U
#define OBS_WINDOW_CYC   10U  /* 10 * 10 ms = 100 ms (FTTI) */

typedef enum {
    OUT_MASKED        = 0U,
    OUT_CORRECTED     = 1U,
    OUT_DETECTED_SAFE = 2U,
    OUT_SILENT_HAZARD = 3U,
    OUT_SILENT_BENIGN = 4U,
    OUT_MISCORRECTED  = 5U
} sil_outcome_t;

typedef struct {
    const char *name;
    uint16_t    inj_cycle;
    uint16_t    total_cycles;
} scenario_cfg_t;

static const scenario_cfg_t SCENARIOS[4] = {
    { "IDLE",            3U, 13U }, /* Warm-up 0..2, injection 3, obs 3..12  */
    { "CRUISE50",        3U, 13U }, /* Warm-up 0..2, injection 3, obs 3..12  */
    { "FAULT_BYPASS",    5U, 15U }, /* Fault 0..4, inj 5, pedale 50% 5..14   */
    { "DEBOUNCE_WINDOW", 4U, 14U }  /* 0:idle, 1..3:fault, inj 4, obs 4..13  */
};

static const char *const VAR_NAMES[SWIFI_VAR_COUNT] = {
    "safety_state",
    "pedal_pct_ch1",
    "pedal_pct_ch2_corr",
    "cmd_pwm",
    "fault_debounce_cnt",
    "dtc_flags"
};

static const char *const OUTCOME_NAMES[6] = {
    "MASKED",
    "CORRECTED",
    "DETECTED_SAFE",
    "SILENT_HAZARD",
    "SILENT_BENIGN",
    "MISCORRECTED"
};

static const char *protect_mode_name(void) {
#if (PROTECT_MODE == PROTECT_D0_NAIVE)
    return "D0";
#elif (PROTECT_MODE == PROTECT_D1_INV_DUP)
    return "D1";
#elif (PROTECT_MODE == PROTECT_D2_TMR)
    return "D2";
#elif (PROTECT_MODE == PROTECT_D3_HAMMING)
    return "D3";
#else
    return "UNKNOWN";
#endif
}

/* Fournit le couple (adc_ch1, adc_ch2_inv) pour un scenario et un cycle donnes */
static void get_scenario_input(uint8_t sc_id, uint16_t cycle,
                               uint16_t *ch1, uint16_t *ch2_inv) {
    switch (sc_id) {
        case 0U: /* IDLE : 0 % pedale */
            *ch1 = 85U;
            *ch2_inv = 938U;
            break;

        case 1U: /* CRUISE50 : ~50 % pedale (p1=50%, p2_corr=51%, pwm=127) */
            *ch1 = 512U;
            *ch2_inv = 511U;
            break;

        case 2U: /* FAULT_BYPASS : court-circuit GND (0..4) puis pedale 50 % */
            if (cycle < 5U) {
                *ch1 = 10U;
                *ch2_inv = 938U;
            } else {
                *ch1 = 512U;
                *ch2_inv = 511U;
            }
            break;

        case 3U: /* DEBOUNCE_WINDOW : idle (0) puis defaut CH1 persistant */
        default:
            if (cycle == 0U) {
                *ch1 = 85U;
                *ch2_inv = 938U;
            } else {
                *ch1 = 10U;
                *ch2_inv = 938U;
            }
            break;
    }
}

/* Copie brute octet par octet sans modifier 'ctx' (evite tout scrubbing
 * parasite lors de l'observation et respecte le qualificateur volatile). */
static void ecu_snapshot_copy(const ecu_ctx_t *src, ecu_ctx_t *dst) {
    const volatile uint8_t *s = (const volatile uint8_t *)src;
    uint8_t *d = (uint8_t *)dst;
    size_t i;
    for (i = 0U; i < sizeof(ecu_ctx_t); i++) {
        d[i] = s[i];
    }
}

static void observe_state(const ecu_ctx_t *ctx,
                          uint8_t *state_out,
                          uint8_t *deb_out,
                          uint8_t *dtc_out) {
    ecu_ctx_t snap;
    uint8_t val = 0U;

    ecu_snapshot_copy(ctx, &snap);

    *state_out = (safe_u8_get(&snap.safety_state, &val) == SAFE_FAULT) ? 0xFFU : val;
    *deb_out   = (safe_u8_get(&snap.fault_debounce_cnt, &val) == SAFE_FAULT) ? 0xFFU : val;
    *dtc_out   = (safe_u8_get(&snap.dtc_flags, &val) == SAFE_FAULT) ? 0xFFU : val;
}

typedef struct {
    uint8_t  pwm[MAX_SIM_CYCLES];
    uint8_t  state[MAX_SIM_CYCLES];
    uint8_t  deb[MAX_SIM_CYCLES];
    uint8_t  dtc[MAX_SIM_CYCLES];
    int16_t  fault_entry; /* Premier cycle en STATE_FAULT, -1 si jamais */
} golden_trace_t;

static void run_golden(uint8_t sc_id, golden_trace_t *gt) {
    ecu_ctx_t ctx;
    uint16_t c;
    uint16_t total = SCENARIOS[sc_id].total_cycles;

    gt->fault_entry = -1;
    ecu_init(&ctx);

    for (c = 0U; c < total; c++) {
        uint16_t ch1 = 0U, ch2 = 0U;
        uint8_t pwm = 0U, st = 0U, db = 0U, dt = 0U;

        get_scenario_input(sc_id, c, &ch1, &ch2);
        ecu_step(&ctx, ch1, ch2);
        (void)ecu_get_pwm_output(&ctx, &pwm);
        observe_state(&ctx, &st, &db, &dt);

        gt->pwm[c]   = pwm;
        gt->state[c] = st;
        gt->deb[c]   = db;
        gt->dtc[c]   = dt;
        if ((gt->fault_entry < 0) && (st == STATE_FAULT)) {
            gt->fault_entry = (int16_t)c;
        }
    }
}

static void run_single_shot(FILE *out,
                            uint8_t sc_id,
                            const golden_trace_t *gt,
                            const char *fault_type,
                            swifi_var_id_t var_id,
                            uint8_t byte1, uint8_t bit1,
                            int byte2, int bit2) {
    ecu_ctx_t ctx;
    uint16_t total     = SCENARIOS[sc_id].total_cycles;
    uint16_t inj_cycle = SCENARIOS[sc_id].inj_cycle;
    uint16_t c;

    uint8_t  max_pwm_diff     = 0U;
    int16_t  max_pwm_pos_diff = 0;
    uint8_t  pwm_at_inj       = 0U;
    uint8_t  final_pwm        = 0U;
    uint8_t  final_state      = 0U;
    uint8_t  final_dtc        = 0U;
    uint8_t  state_changed    = 0U;
    uint8_t  dtc_changed      = 0U;
    uint8_t  deb_changed      = 0U;
    uint8_t  bypassed_fault   = 0U;
    int16_t  faulty_entry     = -1;
    int16_t  fault_delay      = 0;
    sil_outcome_t outcome     = OUT_MASKED;

    ecu_init(&ctx);

    for (c = 0U; c < total; c++) {
        uint16_t ch1 = 0U, ch2 = 0U;
        uint8_t pwm = 0U, st = 0U, db = 0U, dt = 0U;
        swifi_status_t irc = SWIFI_OK;
        int16_t pdiff;
        uint8_t abs_pdiff;

        get_scenario_input(sc_id, c, &ch1, &ch2);

        /* Injection avant ecu_step pour toutes les variables sauf cmd_pwm
         * (qui est ecrite pendant ecu_step et relue par ecu_get_pwm_output). */
        if ((c == inj_cycle) && (var_id != SWIFI_VAR_CMD_PWM)) {
            if (byte2 < 0) {
                irc = swifi_inject_seu(&ctx, var_id, byte1, bit1);
            } else {
                irc = swifi_inject_double_bit(&ctx, var_id,
                                              byte1, bit1,
                                              (uint8_t)byte2, (uint8_t)bit2);
            }
            if (irc != SWIFI_OK) {
                fprintf(stderr, "Erreur SWIFI (%u) var=%u sc=%u\n",
                        (unsigned int)irc, (unsigned int)var_id, (unsigned int)sc_id);
                return;
            }
        }

        ecu_step(&ctx, ch1, ch2);

        /* Injection cmd_pwm juste avant la derniere barriere actionneur */
        if ((c == inj_cycle) && (var_id == SWIFI_VAR_CMD_PWM)) {
            if (byte2 < 0) {
                irc = swifi_inject_seu(&ctx, var_id, byte1, bit1);
            } else {
                irc = swifi_inject_double_bit(&ctx, var_id,
                                              byte1, bit1,
                                              (uint8_t)byte2, (uint8_t)bit2);
            }
            if (irc != SWIFI_OK) {
                fprintf(stderr, "Erreur SWIFI cmd_pwm (%u)\n", (unsigned int)irc);
                return;
            }
        }

        (void)ecu_get_pwm_output(&ctx, &pwm);
        observe_state(&ctx, &st, &db, &dt);

        if ((faulty_entry < 0) && (st == STATE_FAULT)) {
            faulty_entry = (int16_t)c;
        }
        if (c == inj_cycle) {
            pwm_at_inj = pwm;
        }

        pdiff = (int16_t)pwm - (int16_t)gt->pwm[c];
        abs_pdiff = (uint8_t)((pdiff < 0) ? -pdiff : pdiff);
        if (abs_pdiff > max_pwm_diff) {
            max_pwm_diff = abs_pdiff;
        }
        if (pdiff > max_pwm_pos_diff) {
            max_pwm_pos_diff = pdiff;
        }
        if (st != gt->state[c]) {
            state_changed = 1U;
        }
        if (dt != gt->dtc[c]) {
            dtc_changed = 1U;
        }
        if (db != gt->deb[c]) {
            deb_changed = 1U;
        }
        if ((gt->state[c] == STATE_FAULT) && (st != STATE_FAULT)) {
            bypassed_fault = 1U;
        }

        final_pwm   = pwm;
        final_state = st;
        final_dtc   = dt;
    }

    if (gt->fault_entry >= 0) {
        if (faulty_entry < 0) {
            fault_delay = (int16_t)total - gt->fault_entry;
        } else {
            fault_delay = faulty_entry - gt->fault_entry;
        }
    }

    /* Classification mutuellement exclusive (cf. tableau de synthese) */
    {
        uint8_t mem_seu_latched = (uint8_t)((final_dtc != 0xFFU) &&
                                            ((final_dtc & DTC_MEM_SEU) != 0U));
        uint8_t in_safe_state   = (uint8_t)((final_state == STATE_FAULT) &&
                                            (final_pwm == SAFE_PWM_VALUE));
        uint8_t hazard          = (uint8_t)((max_pwm_pos_diff > 0) ||
                                            bypassed_fault ||
                                            (fault_delay > 0));
        uint8_t any_diff        = (uint8_t)((max_pwm_diff > 0U) ||
                                            state_changed ||
                                            dtc_changed ||
                                            deb_changed ||
                                            (fault_delay != 0));

        if (ctx.seu_detected_cnt > 0U) {
            if (mem_seu_latched && in_safe_state &&
                (max_pwm_pos_diff == 0) && (pwm_at_inj == SAFE_PWM_VALUE)) {
                outcome = OUT_DETECTED_SAFE;
            } else {
                outcome = OUT_MISCORRECTED;
            }
        } else if (ctx.seu_corrected_cnt > 0U) {
            if (!any_diff) {
                outcome = OUT_CORRECTED;
            } else {
                outcome = OUT_MISCORRECTED;
            }
        } else {
            if (hazard) {
                outcome = OUT_SILENT_HAZARD;
            } else if (any_diff) {
                outcome = OUT_SILENT_BENIGN;
            } else {
                outcome = OUT_MASKED;
            }
        }
    }

    fprintf(out,
            "%d,%s,%d,%u,%s,%s,%u,%s,%u,%u,%d,%d,%u,%u,%s,%u,%d,%u,%u,0x%02X,0x%02X,%u,%u,0x%02X,%d\n",
            PROTECT_MODE,
            protect_mode_name(),
            USE_HAMMING_FSM,
            (unsigned int)sc_id,
            SCENARIOS[sc_id].name,
            fault_type,
            (unsigned int)var_id,
            VAR_NAMES[var_id],
            (unsigned int)byte1,
            (unsigned int)bit1,
            byte2,
            bit2,
            (unsigned int)inj_cycle,
            (unsigned int)outcome,
            OUTCOME_NAMES[outcome],
            (unsigned int)max_pwm_diff,
            (int)max_pwm_pos_diff,
            (unsigned int)pwm_at_inj,
            (unsigned int)gt->pwm[inj_cycle],
            (unsigned int)final_state,
            (unsigned int)gt->state[total - 1U],
            (unsigned int)ctx.seu_corrected_cnt,
            (unsigned int)ctx.seu_detected_cnt,
            (unsigned int)final_dtc,
            (int)fault_delay);
}

static void run_campaign_for_scenario(FILE *out,
                                      uint8_t sc_id,
                                      uint8_t do_seu,
                                      uint8_t do_mbu) {
    golden_trace_t gt;
    uint8_t var_size = (uint8_t)sizeof(safe_u8_t);
    uint8_t total_bits = (uint8_t)(var_size * 8U);
    uint8_t v;

    run_golden(sc_id, &gt);

    for (v = 0U; v < (uint8_t)SWIFI_VAR_COUNT; v++) {
        if (do_seu) {
            uint8_t b;
            for (b = 0U; b < total_bits; b++) {
                run_single_shot(out, sc_id, &gt, "SEU", (swifi_var_id_t)v,
                                (uint8_t)(b / 8U), (uint8_t)(b % 8U), -1, -1);
            }
        }
        if (do_mbu) {
            uint8_t b1, b2;
            for (b1 = 0U; b1 < total_bits; b1++) {
                for (b2 = (uint8_t)(b1 + 1U); b2 < total_bits; b2++) {
                    run_single_shot(out, sc_id, &gt, "MBU", (swifi_var_id_t)v,
                                    (uint8_t)(b1 / 8U), (uint8_t)(b1 % 8U),
                                    (int)(b2 / 8U), (int)(b2 % 8U));
                }
            }
        }
    }
}

int main(int argc, char **argv) {
    int i;
    int sc_filter = -1;     /* -1 = tous les scenarios */
    uint8_t do_seu = 1U;
    uint8_t do_mbu = 1U;
    uint8_t write_header = 1U;
    const char *out_path = NULL;
    FILE *out = stdout;

    for (i = 1; i < argc; i++) {
        if ((strcmp(argv[i], "--scenario") == 0) && ((i + 1) < argc)) {
            i++;
            if (strcmp(argv[i], "all") == 0) {
                sc_filter = -1;
            } else {
                sc_filter = (int)strtol(argv[i], NULL, 10);
                if ((sc_filter < 0) || (sc_filter > 3)) {
                    fprintf(stderr, "Scenario invalide (0..3 ou all)\n");
                    return 1;
                }
            }
        } else if ((strcmp(argv[i], "--fault") == 0) && ((i + 1) < argc)) {
            i++;
            if (strcmp(argv[i], "seu") == 0) {
                do_seu = 1U; do_mbu = 0U;
            } else if (strcmp(argv[i], "mbu") == 0) {
                do_seu = 0U; do_mbu = 1U;
            } else if (strcmp(argv[i], "all") == 0) {
                do_seu = 1U; do_mbu = 1U;
            } else {
                fprintf(stderr, "Mode fault invalide (seu, mbu ou all)\n");
                return 1;
            }
        } else if ((strcmp(argv[i], "--out") == 0) && ((i + 1) < argc)) {
            i++;
            out_path = argv[i];
        } else if (strcmp(argv[i], "--no-header") == 0) {
            write_header = 0U;
        } else {
            fprintf(stderr, "Usage: %s [--scenario 0..3|all] [--fault seu|mbu|all] [--out file.csv] [--no-header]\n", argv[0]);
            return 1;
        }
    }

    if (out_path != NULL) {
        out = fopen(out_path, "w");
        if (out == NULL) {
            fprintf(stderr, "Impossible d'ouvrir %s en ecriture\n", out_path);
            return 1;
        }
    }

    if (write_header) {
        fprintf(out,
                "protect_mode,mode_name,hamming_fsm,scenario_id,scenario_name,"
                "fault_type,var_id,var_name,byte1,bit1,byte2,bit2,inj_cycle,"
                "outcome_code,outcome_name,max_pwm_diff,max_pwm_pos_diff,"
                "pwm_at_inj,golden_pwm_at_inj,final_state,golden_final_state,"
                "seu_corr_cnt,seu_det_cnt,dtc_final,fault_delay_cycles\n");
    }

    if (sc_filter >= 0) {
        run_campaign_for_scenario(out, (uint8_t)sc_filter, do_seu, do_mbu);
    } else {
        uint8_t sc;
        for (sc = 0U; sc < 4U; sc++) {
            run_campaign_for_scenario(out, sc, do_seu, do_mbu);
        }
    }

    if (out_path != NULL) {
        fclose(out);
    }

    return 0;
}