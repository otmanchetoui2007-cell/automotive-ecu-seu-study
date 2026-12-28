/* ============================================================================
- Fichier : firmware/app/main.c
- Role    : Point d'entree bare-metal ATmega328P (REAL_MAIN)
-           - Utilise integralement hal_atmega328p.h (tick 10 ms, ADC, PWM,
-             Timer2 4 us, WDT 250 ms, UART 38400 8N1, LED D13)
-           - Mode 1 potentiometre sur A0 (CH2 complementaire en logiciel)
-           - Stack painting .init3 (0xA5) + telemetrie WCET / SRAM
-           - Commandes UART d'injection activees uniquement si SWIFI_ENABLE
- ============================================================================ */

#include <avr/io.h>
#include <stdint.h>
#include <avr/interrupt.h>
#include "ecu_config.h"
#include "ecu_pedal.h"
#include "hal_atmega328p.h"
#include "swifi.h"

#define SINGLE_POT_MODE       1U
#define TELEMETRY_EVERY_TICKS 50U
#define STACK_CANARY          0xA5U

extern uint8_t _end;
static ecu_ctx_t g_ecu;

/* ---------------- Stack painting (.init3, execute avant main) --------------- */
__attribute__((naked, used, section(".init3")))
void stack_paint_init(void)
{
    __asm__ __volatile__ (
        "ldi r30, lo8(_end)   \n\t"
        "ldi r31, hi8(_end)   \n\t"
        "ldi r24, %0          \n\t"
        "ldi r25, hi8(%1)     \n\t"
        "rjmp 2f              \n\t"
        "1: st Z+, r24        \n\t"
        "2: cpi r30, lo8(%1)  \n\t"
        "cpc r31, r25         \n\t"
        "brlo 1b              \n\t"
        :: "M" (STACK_CANARY), "i" (RAMEND + 1)
        : "r24", "r25", "r30", "r31"
    );
}

static uintptr_t stack_first_used_addr(void)
{
    const volatile uint8_t *p = &_end;
    while ((uintptr_t)p < (uintptr_t)(RAMEND + 1U) && *p == STACK_CANARY) {
        p++;
    }
    return (uintptr_t)p;
}

#ifdef SWIFI_ENABLE
static void print_swifi_rc(const char *tag, swifi_status_t rc)
{
    hal_uart_puts(tag);
    hal_uart_puts(" RC=");
    hal_uart_print_u16((uint16_t)rc);
    hal_uart_puts("\r\n");
}
#endif

int main(void)
{
    uint8_t mcusr = hal_early_reset_init();
    hal_init();
    ecu_init(&g_ecu);

    hal_uart_puts("\r\nBOOT MODE=");
    hal_uart_print_u16((uint16_t)PROTECT_MODE);
    hal_uart_puts(" DPLUS=");
    hal_uart_print_u16((uint16_t)USE_HAMMING_FSM);
    hal_uart_puts(" MCUSR=");
    hal_uart_print_hex8(mcusr);
#ifdef SWIFI_ENABLE
    hal_uart_puts(" SWIFI=ON [0-5 o d m i r S B]");
#else
    hal_uart_puts(" SWIFI=OFF");
#endif
    hal_uart_puts("\r\n");
    sei();
    hal_wdt_enable();

    uint16_t tick     = 0U;
    uint16_t wcet_us  = 0U;
    uint16_t last_us  = 0U;
    uint8_t  pwm_out  = 0U;
    uint8_t  st_code  = 0U;

#ifdef SWIFI_ENABLE
    uint8_t  next_bit     = 0U;
    uint8_t  byte_off     = 0U;
    char     rx_cmd       = '\0';
    uint8_t  cmd_state    = 0U; /* 0=idle, 1..3=S<v><o><b>, 11..15=B<v><o1><b1><o2><b2> */
    uint8_t  p_var        = 0U;
    uint8_t  p_o1         = 0U;
    uint8_t  p_b1         = 0U;
    uint8_t  p_o2         = 0U;
    uint8_t  p_b2         = 0U;
    uint8_t  pend_type    = 0U; /* 0=none, 1=SEU(cmd_pwm), 2=DBL(cmd_pwm), 3=MSK(cmd_pwm) */
    uint8_t  rep_stage    = 0U; /* 0=idle, 1=cycle k, 2=cycle k+1 + print "R ..." */
    uint8_t  r_rc         = 0U;
    uint8_t  r_p0         = 0U;
    uint8_t  r_p1         = 0U;
    uint8_t  r_st1        = 0U;
    uint16_t r_c1         = 0U;
    uint16_t r_d1         = 0U;
    uint16_t r_t1         = 0U;
    uint8_t  last_pwm_nom = 0U;
#endif

    for (;;) {
        if (!hal_tick_10ms_consume()) {
            continue;
        }

        hal_wdt_reset();

        uint16_t adc_ch1 = hal_adc_read(0U);
#if (SINGLE_POT_MODE == 1U)
        uint16_t adc_ch2_inv = (uint16_t)(1023U - adc_ch1);
#else
        uint16_t adc_ch2_inv = hal_adc_read(1U);
#endif

#ifdef SWIFI_ENABLE
        if (hal_uart_try_getc(&rx_cmd)) {
            if (rx_cmd == 'r') {
                ecu_init(&g_ecu);
                wcet_us      = 0U;
                tick         = 0U;
                next_bit     = 0U;
                byte_off     = 0U;
                cmd_state    = 0U;
                pend_type    = 0U;
                rep_stage    = 0U;
                last_pwm_nom = 0U;
                hal_uart_puts("RST\r\n");
            } else if (cmd_state == 0U) {
                if (rx_cmd == 'S') {
                    cmd_state = 1U;
                } else if (rx_cmd == 'B') {
                    cmd_state = 11U;
                } else if (rx_cmd >= '0' && rx_cmd <= '5') {
                    swifi_var_id_t vid = (swifi_var_id_t)(rx_cmd - '0');
                    if (vid == SWIFI_VAR_CMD_PWM) {
                        p_o1 = byte_off;
                        p_b1 = next_bit;
                        pend_type = 1U;
                        r_rc = 0U;
                        r_p0 = last_pwm_nom;
                        rep_stage = 1U;
                        next_bit = (uint8_t)((next_bit + 1U) & 7U);
                        print_swifi_rc("SEU", SWIFI_OK);
                    } else {
                        swifi_status_t rc = swifi_inject_seu(&g_ecu, vid, byte_off, next_bit);
                        next_bit = (uint8_t)((next_bit + 1U) & 7U);
                        print_swifi_rc("SEU", rc);
                    }
                } else if (rx_cmd == 'o') {
                    byte_off = (uint8_t)((byte_off + 1U) % 3U);
                    hal_uart_puts("BYTE_OFF=");
                    hal_uart_print_u16((uint16_t)byte_off);
                    hal_uart_puts("\r\n");
                } else if (rx_cmd == 'd') {
                    swifi_status_t rc = swifi_inject_double_bit(
                        &g_ecu, SWIFI_VAR_SAFETY_STATE, 0U, 0U, 0U, 1U);
                    print_swifi_rc("DBL", rc);
                } else if (rx_cmd == 'm') {
                    pend_type = 3U; /* Injecte entre ecu_step et ecu_get_pwm_output */
                    print_swifi_rc("MSK", SWIFI_OK);
                } else if (rx_cmd == 'i') {
                    uint8_t sz = 0U;
                    volatile uint8_t *ptr = swifi_get_target_ptr(
                        &g_ecu, SWIFI_VAR_SAFETY_STATE, &sz);
                    hal_uart_puts("VAR0_SZ=");
                    hal_uart_print_u16((uint16_t)((ptr != NULL) ? sz : 0U));
                    hal_uart_puts(" CTX_SZ=");
                    hal_uart_print_u16((uint16_t)sizeof(g_ecu));
                    hal_uart_puts("\r\n");
                }
            } else if (cmd_state == 1U) {
                if (rx_cmd >= '0' && rx_cmd <= '5') { p_var = (uint8_t)(rx_cmd - '0'); cmd_state = 2U; }
                else { cmd_state = 0U; }
            } else if (cmd_state == 2U) {
                if (rx_cmd >= '0' && rx_cmd <= '2') { p_o1 = (uint8_t)(rx_cmd - '0'); cmd_state = 3U; }
                else { cmd_state = 0U; }
            } else if (cmd_state == 3U) {
                if (rx_cmd >= '0' && rx_cmd <= '7') {
                    p_b1 = (uint8_t)(rx_cmd - '0');
                    r_p0 = last_pwm_nom;
                    rep_stage = 1U;
                    if (p_var == (uint8_t)SWIFI_VAR_CMD_PWM) {
                        pend_type = 1U;
                        r_rc = 0U;
                    } else {
                        r_rc = (uint8_t)swifi_inject_seu(
                            &g_ecu, (swifi_var_id_t)p_var, p_o1, p_b1);
                    }
                }
                cmd_state = 0U;
            } else if (cmd_state == 11U) {
                if (rx_cmd >= '0' && rx_cmd <= '5') { p_var = (uint8_t)(rx_cmd - '0'); cmd_state = 12U; }
                else { cmd_state = 0U; }
            } else if (cmd_state == 12U) {
                if (rx_cmd >= '0' && rx_cmd <= '2') { p_o1 = (uint8_t)(rx_cmd - '0'); cmd_state = 13U; }
                else { cmd_state = 0U; }
            } else if (cmd_state == 13U) {
                if (rx_cmd >= '0' && rx_cmd <= '7') { p_b1 = (uint8_t)(rx_cmd - '0'); cmd_state = 14U; }
                else { cmd_state = 0U; }
            } else if (cmd_state == 14U) {
                if (rx_cmd >= '0' && rx_cmd <= '2') { p_o2 = (uint8_t)(rx_cmd - '0'); cmd_state = 15U; }
                else { cmd_state = 0U; }
            } else if (cmd_state == 15U) {
                if (rx_cmd >= '0' && rx_cmd <= '7') {
                    p_b2 = (uint8_t)(rx_cmd - '0');
                    r_p0 = last_pwm_nom;
                    rep_stage = 1U;
                    if (p_var == (uint8_t)SWIFI_VAR_CMD_PWM) {
                        pend_type = 2U;
                        r_rc = 0U;
                    } else {
                        r_rc = (uint8_t)swifi_inject_double_bit(
                            &g_ecu, (swifi_var_id_t)p_var, p_o1, p_b1, p_o2, p_b2);
                    }
                }
                cmd_state = 0U;
            } else {
                cmd_state = 0U;
            }
        }
#endif

        /* Mesure du temps d'execution (Timer2, resolution 4 us) */
        safe_status_t st = SAFE_OK;
        uint8_t t0 = hal_prof_start();
        ecu_step(&g_ecu, adc_ch1, adc_ch2_inv);
#ifdef SWIFI_ENABLE
        if (pend_type != 0U) {
            uint16_t t_step = hal_prof_elapsed_us(t0);
            if (pend_type == 1U) {
                r_rc = (uint8_t)swifi_inject_seu(&g_ecu, SWIFI_VAR_CMD_PWM, p_o1, p_b1);
            } else if (pend_type == 2U) {
                r_rc = (uint8_t)swifi_inject_double_bit(
                    &g_ecu, SWIFI_VAR_CMD_PWM, p_o1, p_b1, p_o2, p_b2);
            } else {
                r_rc = (uint8_t)swifi_inject_mask(&g_ecu, SWIFI_VAR_CMD_PWM, 0U, 0x0FU);
            }
            pend_type = 0U;
            t0 = hal_prof_start();
            st = ecu_get_pwm_output(&g_ecu, &pwm_out);
            last_us = (uint16_t)(t_step + hal_prof_elapsed_us(t0));
        } else {
            st = ecu_get_pwm_output(&g_ecu, &pwm_out);
            last_us = hal_prof_elapsed_us(t0);
        }
#else
        st = ecu_get_pwm_output(&g_ecu, &pwm_out);
        last_us = hal_prof_elapsed_us(t0);
#endif

        if (last_us > wcet_us) {
            wcet_us = last_us;
        }

        st_code = (uint8_t)st;
        hal_pwm_set(pwm_out);
        hal_led_fault_set((uint8_t)((st_code != 0U) || (g_ecu.seu_detected_cnt > 0U)));

#ifdef SWIFI_ENABLE
        if (rep_stage == 1U) {
            r_p1  = pwm_out;
            r_st1 = st_code;
            r_c1  = g_ecu.seu_corrected_cnt;
            r_d1  = g_ecu.seu_detected_cnt;
            r_t1  = last_us;
            rep_stage = 2U;
        } else if (rep_stage == 2U) {
            uint16_t sp = (uint16_t)((uintptr_t)(RAMEND + 1U) - stack_first_used_addr());
            hal_uart_puts("R ");
            hal_uart_print_u16((uint16_t)r_rc);                 hal_uart_puts(" ");
            hal_uart_print_u16((uint16_t)r_p0);                 hal_uart_puts(" ");
            hal_uart_print_u16((uint16_t)r_p1);                 hal_uart_puts(" ");
            hal_uart_print_u16((uint16_t)r_st1);                hal_uart_puts(" ");
            hal_uart_print_u16(r_c1);                           hal_uart_puts(" ");
            hal_uart_print_u16(r_d1);                           hal_uart_puts(" ");
            hal_uart_print_u16(r_t1);                           hal_uart_puts(" ");
            hal_uart_print_u16((uint16_t)pwm_out);              hal_uart_puts(" ");
            hal_uart_print_u16((uint16_t)st_code);              hal_uart_puts(" ");
            hal_uart_print_u16(g_ecu.seu_corrected_cnt);        hal_uart_puts(" ");
            hal_uart_print_u16(g_ecu.seu_detected_cnt);         hal_uart_puts(" ");
            hal_uart_print_u16(sp);
            hal_uart_puts("\r\n");
            rep_stage = 0U;
            last_pwm_nom = pwm_out;
            hal_wdt_reset();
        } else {
            last_pwm_nom = pwm_out;
        }
#endif

        tick++;
        if (tick >= TELEMETRY_EVERY_TICKS) {
            tick = 0U;

            uint16_t sram_static = (uint16_t)((uintptr_t)&_end - (uintptr_t)RAMSTART);
            uintptr_t first_used = stack_first_used_addr();
            uint16_t stack_peak  = (uint16_t)((uintptr_t)(RAMEND + 1U) - first_used);
            uint16_t free_margin = (uint16_t)(first_used - (uintptr_t)&_end);

            hal_uart_puts("A=");    hal_uart_print_u16(adc_ch1);
            hal_uart_puts(" P=");   hal_uart_print_u16((uint16_t)pwm_out);
            hal_uart_puts(" ST=");  hal_uart_print_u16((uint16_t)st_code);
            hal_uart_puts(" T=");   hal_uart_print_u16(last_us);
            hal_uart_puts(" W=");   hal_uart_print_u16(wcet_us);
            hal_uart_puts(" C=");   hal_uart_print_u16(g_ecu.seu_corrected_cnt);
            hal_uart_puts(" D=");   hal_uart_print_u16(g_ecu.seu_detected_cnt);
            hal_uart_puts(" STAT="); hal_uart_print_u16(sram_static);
            hal_uart_puts(" STK="); hal_uart_print_u16(stack_peak);
            hal_uart_puts(" FREE="); hal_uart_print_u16(free_margin);
            hal_uart_puts("\r\n");

            hal_wdt_reset();
        }
    }
}