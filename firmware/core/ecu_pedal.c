/* ============================================================================
 * Fichier : firmware/core/ecu_pedal.c
 * Role    : Logique metier pedale Drive-by-Wire et machine a etats de surete
 *
 * A ne pas oublier :
 *   - ZERO dependance materielle (<avr/io.h> interdit ici).
 *   - Toujours caster en (uint32_t) avant de multiplier par 100 ou 255 :
 *     sur ATmega328P, un uint16_t deborde a 65535 (853 * 100 = 85300 !).
 *   - Precondition bare-metal : 'ctx' et 'pwm_out' doivent etre non NULL.
 * ============================================================================ */

#include "ecu_pedal.h"

/* ----------------------------------------------------------------------------
 * adc_to_pct : convertit une lecture ADC 10 bits (0..1023) en 0..100 %
 *   - Zone morte basse (<= ADC_NOMINAL_MIN) : force 0 % (absorbe le bruit)
 *   - Zone morte haute (>= ADC_NOMINAL_MAX) : sature a 100 %
 * ---------------------------------------------------------------------------- */
static uint8_t adc_to_pct(uint16_t adc) {
    if (adc <= ADC_NOMINAL_MIN) {
        return 0U;
    }
    if (adc >= ADC_NOMINAL_MAX) {
        return 100U;
    }
    /* Cast uint32_t obligatoire pour eviter un depassement uint16_t */
    return (uint8_t)(((uint32_t)(adc - ADC_NOMINAL_MIN) * 100U) / ADC_NOMINAL_SPAN);
}

/* ----------------------------------------------------------------------------
 * is_valid_state : verifie l'appartenance a la liste fermee des etats FSM
 *   - Si USE_HAMMING_FSM=0 (0,1,2,3) : 1 bit-flip donne souvent un autre etat
 *     valide -> detection presque nulle.
 *   - Si USE_HAMMING_FSM=1 (codes a distance de Hamming >= 4) : tout SEU/MBU
 *     de 1 a 3 bits tombe hors de cette liste -> detection immediate.
 * ---------------------------------------------------------------------------- */
static uint8_t is_valid_state(uint8_t st) {
    return (st == STATE_INIT) || (st == STATE_NORMAL) ||
           (st == STATE_FAULT) || (st == STATE_RECOVERY);
}

/* ----------------------------------------------------------------------------
 * latch_mem_fault : mise en etat sur (Fail-Safe) verrouillee jusqu'au reset
 *   - Appelee des qu'un SEU/MBU non corrigeable ou un etat FSM invalide est vu.
 *   - Pose le drapeau DTC_MEM_SEU, force STATE_FAULT et coupe le PWM (0).
 * ---------------------------------------------------------------------------- */
static void latch_mem_fault(ecu_ctx_t *ctx) {
    uint8_t dtc = DTC_NONE;
    safe_status_t st_dtc = safe_u8_get(&ctx->dtc_flags, &dtc);

    /* Correction vs premiere version : on n'efface l'historique DTC que si
     * dtc_flags est reellement irreparable (SAFE_FAULT). En D2/D3 apres
     * correction, les anciens defauts capteurs restent conserves. */
    if (st_dtc == SAFE_FAULT) {
        dtc = DTC_NONE;
    } else if (st_dtc == SAFE_CORRECTED) {
        ctx->seu_corrected_cnt++;
    }

    dtc |= DTC_MEM_SEU;
    safe_u8_set(&ctx->dtc_flags, dtc);
    safe_u8_set(&ctx->safety_state, STATE_FAULT);
    safe_u8_set(&ctx->cmd_pwm, SAFE_PWM_VALUE);
    ctx->recovery_ok_cnt = 0U;
    ctx->seu_detected_cnt++;
}

/* ----------------------------------------------------------------------------
 * ecu_init : place l'ECU dans un etat connu et sur au demarrage
 *   (appele une fois au reset ou avant chaque nouveau test SIL sur PC)
 * ---------------------------------------------------------------------------- */
void ecu_init(ecu_ctx_t *ctx) {
    safe_u8_set(&ctx->safety_state, STATE_INIT);
    safe_u8_set(&ctx->pedal_pct_ch1, 0U);
    safe_u8_set(&ctx->pedal_pct_ch2_corr, 0U);
    safe_u8_set(&ctx->cmd_pwm, SAFE_PWM_VALUE);
    safe_u8_set(&ctx->fault_debounce_cnt, 0U);
    safe_u8_set(&ctx->dtc_flags, DTC_NONE);

    ctx->recovery_ok_cnt   = 0U;
    ctx->seu_corrected_cnt = 0U;
    ctx->seu_detected_cnt  = 0U;
}

/* ----------------------------------------------------------------------------
 * ecu_step : execute 1 cycle periodique (10 ms) en 4 phases :
 *   1) Audit memoire des variables d'entree (state, debounce, dtc)
 *   2) Diagnostic electrique et coherence croisee des 2 voies pedale
 *   3) Execution de la machine a etats (FSM)
 *   4) Reecriture securisee (rafraichit redondances / bits de parite)
 * ---------------------------------------------------------------------------- */
void ecu_step(ecu_ctx_t *ctx, uint16_t adc_ch1, uint16_t adc_ch2_inv) {
    /* --- PHASE 1 : Lecture et controle memoire d'entree --- */
    uint8_t state = 0U, debounce = 0U, dtc = 0U;
    safe_status_t st_s = safe_u8_get(&ctx->safety_state, &state);
    safe_status_t st_d = safe_u8_get(&ctx->fault_debounce_cnt, &debounce);
    safe_status_t st_f = safe_u8_get(&ctx->dtc_flags, &dtc);

    /* Toute erreur fatale SRAM ou tout etat hors liste -> arret sur immediat */
    if ((st_s == SAFE_FAULT) || (st_d == SAFE_FAULT) || (st_f == SAFE_FAULT) ||
        !is_valid_state(state)) {
        latch_mem_fault(ctx);
        return;
    }

    /* En D2 (TMR) et D3 (Hamming), compte qu'une faute a ete reparee */
    if ((st_s == SAFE_CORRECTED) || (st_d == SAFE_CORRECTED) || (st_f == SAFE_CORRECTED)) {
        ctx->seu_corrected_cnt++;
    }

    /* --- PHASE 2 : Diagnostic physique des 2 capteurs redondants --- */
    uint8_t input_fault = 0U;

    /* Hors plage electrique (court-circuit GND ou 5V / fil coupe) */
    if ((adc_ch1 < ADC_FAULT_LOW) || (adc_ch1 > ADC_FAULT_HIGH)) {
        dtc |= DTC_PEDAL_CH1;
        input_fault = 1U;
    }
    if ((adc_ch2_inv < ADC_FAULT_LOW) || (adc_ch2_inv > ADC_FAULT_HIGH)) {
        dtc |= DTC_PEDAL_CH2;
        input_fault = 1U;
    }

    /* Conversion en % (CH2 etant cable en inverse, on fait 100 - pct) */
    uint8_t p1 = adc_to_pct(adc_ch1);
    uint8_t p2_corr = (uint8_t)(100U - adc_to_pct(adc_ch2_inv));
    safe_u8_set(&ctx->pedal_pct_ch1, p1);
    safe_u8_set(&ctx->pedal_pct_ch2_corr, p2_corr);

    /* Controle de plausibilite croisee |p1 - p2_corr| <= PEDAL_MISMATCH_MAX */
    int16_t diff = (int16_t)p1 - (int16_t)p2_corr;
    if (diff < 0) {
        diff = -diff;
    }
    if ((uint16_t)diff > PEDAL_MISMATCH_MAX) {
        dtc |= DTC_PEDAL_MISMATCH;
        input_fault = 1U;
    }

    /* --- PHASE 3 : Machine a etats de surete (PWM=0 par defaut !) --- */
    uint8_t pwm = SAFE_PWM_VALUE;
    switch (state) {
        case STATE_INIT:
            if (input_fault) {
                debounce++;
                if (debounce >= FAULT_DEBOUNCE_CYCLES) {
                    state = STATE_FAULT;
                }
            } else {
                state = STATE_NORMAL;
                debounce = 0U;
            }
            break;

        case STATE_NORMAL:
            if (input_fault) {
                /* Anti-rebond : filtre un parasite isole sans depasser le FTTI */
                debounce++;
                if (debounce >= FAULT_DEBOUNCE_CYCLES) {
                    state = STATE_FAULT;
                    ctx->recovery_ok_cnt = 0U;
                }
            } else {
                debounce = 0U;
                /* Moyenne des 2 voies puis mise a l'echelle 0..100 % -> 0..255 */
                uint8_t pct = (uint8_t)(((uint16_t)p1 + (uint16_t)p2_corr) / 2U);
                pwm = (uint8_t)(((uint32_t)pct * 255U) / 100U);
            }
            break;

        case STATE_FAULT:
            pwm = SAFE_PWM_VALUE;
            /* Un defaut memoire (DTC_MEM_SEU) reste verrouille jusqu'au reset.
             * Un defaut capteur peut tenter une reprise si pedale relachee. */
            if (!input_fault && ((dtc & DTC_MEM_SEU) == 0U) &&
                (p1 <= RECOVERY_MAX_PCT) && (p2_corr <= RECOVERY_MAX_PCT)) {
                state = STATE_RECOVERY;
                ctx->recovery_ok_cnt = 1U;
            }
            break;

        case STATE_RECOVERY:
            pwm = SAFE_PWM_VALUE; /* Aucune acceleration pendant la reprise */
            if (input_fault || (p1 > RECOVERY_MAX_PCT) || (p2_corr > RECOVERY_MAX_PCT)) {
                /* Rechute immediate si defaut ou conducteur appuie sur la pedale */
                state = STATE_FAULT;
                ctx->recovery_ok_cnt = 0U;
            } else {
                ctx->recovery_ok_cnt++;
                if (ctx->recovery_ok_cnt >= RECOVERY_OK_CYCLES) {
                    /* Efface uniquement les DTC capteurs (jamais DTC_MEM_SEU) */
                    dtc &= (uint8_t)(~(DTC_PEDAL_CH1 | DTC_PEDAL_CH2 | DTC_PEDAL_MISMATCH));
                    state = STATE_NORMAL;
                    debounce = 0U;
                }
            }
            break;

        default:
            /* Defense en profondeur : si un saut memoire contourne PHASE 1 */
            latch_mem_fault(ctx);
            return;
    }

    /* --- PHASE 4 : Sauvegarde protegee des variables modifiees --- */
    safe_u8_set(&ctx->safety_state, state);
    safe_u8_set(&ctx->fault_debounce_cnt, debounce);
    safe_u8_set(&ctx->dtc_flags, dtc);
    safe_u8_set(&ctx->cmd_pwm, pwm);
}

/* ----------------------------------------------------------------------------
 * ecu_get_pwm_output : relit cmd_pwm juste avant d'attaquer l'actionneur
 *   Couvre la fenetre entre la fin de ecu_step() et l'ecriture du timer PWM.
 * ---------------------------------------------------------------------------- */
safe_status_t ecu_get_pwm_output(ecu_ctx_t *ctx, uint8_t *pwm_out) {
    uint8_t pwm = 0U;
    safe_status_t st = safe_u8_get(&ctx->cmd_pwm, &pwm);

    if (st == SAFE_FAULT) {
        latch_mem_fault(ctx);
        *pwm_out = SAFE_PWM_VALUE;
        return SAFE_FAULT;
    }
    if (st == SAFE_CORRECTED) {
        ctx->seu_corrected_cnt++;
    }

    *pwm_out = pwm;
    return st;
}