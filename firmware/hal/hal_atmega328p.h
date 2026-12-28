/* ============================================================================
 * Fichier : firmware/hal/hal_atmega328p.h
 * Role    : Couche d'abstraction materielle (HAL) bare-metal ATmega328P
 *           Brochage Arduino Uno :
 *             - ADC CH1 (piste montante)    : A0 (PC0)
 *             - ADC CH2 (piste descendante) : A1 (PC1)
 *             - Sortie PWM actionneur       : D9 (PB1 / OC1A, ~977 Hz)
 *             - LED etat de defaut          : D13 (PB5)
 *             - UART telemetrie / SWIFI     : D0 (RX) / D1 (TX), 38400 8N1
 * ============================================================================ */

#ifndef HAL_ATMEGA328P_H
#define HAL_ATMEGA328P_H

#include <stdint.h>

/* A appeler EN TOUT PREMIER dans main() : capture MCUSR et coupe le WDT */
uint8_t hal_early_reset_init(void);

/* Initialise ADC, Timer0 (10 ms), Timer1 (PWM), Timer2 (us), UART et LED */
void hal_init(void);

/* Watchdog materiel (250 ms) : securise contre un blocage logiciel */
void hal_wdt_enable(void);
void hal_wdt_reset(void);

/* Renvoie 1 une seule fois toutes les ECU_CYCLE_MS (10 ms), sinon 0 */
uint8_t hal_tick_10ms_consume(void);

/* Chronometre Timer2 (resolution 4 us, plage max ~1024 us sans debordement) */
uint8_t  hal_prof_start(void);
uint16_t hal_prof_elapsed_us(uint8_t start_ticks);

/* Lecture ADC 10 bits (0..1023) sur le canal demande (0 = A0, 1 = A1) */
uint16_t hal_adc_read(uint8_t channel);

/* Commande PWM 8 bits (0..255) sur D9 (PB1) ; 0 force un vrai 0 V continu */
void hal_pwm_set(uint8_t duty);

/* Pilote la LED interne D13 (PB5) : 1 = allumee (FAULT), 0 = eteinte */
void hal_led_fault_set(uint8_t on);

/* UART 38400 bps (TX bloquant leger, RX non bloquant, sans printf) */
void    hal_uart_putc(char c);
void    hal_uart_puts(const char *s);
void    hal_uart_print_u16(uint16_t v);
void    hal_uart_print_hex8(uint8_t v);
uint8_t hal_uart_try_getc(char *out);

#endif /* HAL_ATMEGA328P_H */