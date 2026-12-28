/* ============================================================================
 * Fichier : firmware/hal/hal_atmega328p.c
 * Role    : Pilotage direct des registres ATmega328P (F_CPU = 16 MHz)
 * ============================================================================ */

#ifndef F_CPU
#define F_CPU 16000000UL
#endif

#define UART_BAUD 38400UL /* Erreur 0,16 % a 16 MHz (UBRR0 = 25) */

#include <avr/io.h>
#include <avr/interrupt.h>
#include <avr/wdt.h>
#include "ecu_config.h"
#include "hal_atmega328p.h"

/* Drapeaux mis a jour par ISR Timer0 (1 ms) */
static volatile uint8_t g_ms_div    = 0U;
static volatile uint8_t g_tick_10ms = 0U;

/* Timer0 CTC : 16 MHz / 64 = 250 kHz -> OCR0A = 249 => 1,000 ms par IT */
ISR(TIMER0_COMPA_vect) {
    g_ms_div++;
    if (g_ms_div >= ECU_CYCLE_MS) {
        g_ms_div = 0U;
        g_tick_10ms = 1U;
    }
}

uint8_t hal_early_reset_init(void) {
    uint8_t flags = MCUSR;
    MCUSR = 0U;
    wdt_disable();
    return flags;
}

static void hal_adc_init(void) {
    /* Reference AVcc (5 V), prescaler 128 -> horloge ADC = 125 kHz */
    ADMUX  = (uint8_t)(1U << REFS0);
    ADCSRA = (uint8_t)((1U << ADEN) | (1U << ADPS2) | (1U << ADPS1) | (1U << ADPS0));
    /* Desactive les buffers numeriques sur A0 et A1 (moins de bruit) */
    DIDR0  = (uint8_t)((1U << ADC0D) | (1U << ADC1D));
}

static void hal_pwm_init(void) {
    DDRB  |= (uint8_t)(1U << DDB1);       /* D9 / PB1 en sortie */
    PORTB &= (uint8_t)(~(1U << PB1));     /* Etat initial sur = 0 V */
    OCR1A  = 0U;
    /* Timer1 Fast PWM 8 bits (mode 5, TOP = 0xFF), prescaler 64 (~976,6 Hz)
     * COM1A1 laisse a 0 tant que duty == 0 pour eviter le glitch 1 tick. */
    TCCR1A = (uint8_t)(1U << WGM10);
    TCCR1B = (uint8_t)((1U << WGM12) | (1U << CS11) | (1U << CS10));
}

static void hal_timer0_init(void) {
    TCCR0A = (uint8_t)(1U << WGM01);                      /* Mode CTC */
    TCCR0B = (uint8_t)((1U << CS01) | (1U << CS00));      /* Prescaler 64 */
    OCR0A  = 249U;                                        /* 250 * 4 us = 1 ms */
    TCNT0  = 0U;
    g_ms_div    = 0U;
    g_tick_10ms = 0U;
    TIMSK0 = (uint8_t)(1U << OCIE0A);
}

static void hal_timer2_init(void) {
    /* Mode normal, prescaler 64 -> 1 tick = 4 us (debordement a 1024 us) */
    TCCR2A = 0U;
    TCCR2B = (uint8_t)(1U << CS22);
    TCNT2  = 0U;
}

static void hal_uart_init(void) {
    uint16_t ubrr = (uint16_t)((F_CPU / (16UL * UART_BAUD)) - 1UL);
    UCSR0A = 0U;
    UBRR0H = (uint8_t)(ubrr >> 8);
    UBRR0L = (uint8_t)(ubrr & 0xFFU);
    UCSR0B = (uint8_t)((1U << RXEN0) | (1U << TXEN0));
    UCSR0C = (uint8_t)((1U << UCSZ01) | (1U << UCSZ00));  /* 8N1 */
}

void hal_init(void) {
    DDRB  |= (uint8_t)(1U << DDB5);       /* D13 / PB5 LED defaut en sortie */
    PORTB &= (uint8_t)(~(1U << PB5));
    hal_adc_init();
    hal_pwm_init();
    hal_timer0_init();
    hal_timer2_init();
    hal_uart_init();
}

void hal_wdt_enable(void) {
    wdt_enable(WDTO_250MS);
}

void hal_wdt_reset(void) {
    wdt_reset();
}

uint8_t hal_tick_10ms_consume(void) {
    uint8_t sreg = SREG;
    uint8_t ready;
    cli();
    ready = g_tick_10ms;
    g_tick_10ms = 0U;
    SREG = sreg;
    return ready;
}

uint8_t hal_prof_start(void) {
    return TCNT2;
}

uint16_t hal_prof_elapsed_us(uint8_t start_ticks) {
    uint8_t diff = (uint8_t)(TCNT2 - start_ticks);
    return (uint16_t)diff * 4U;
}

uint16_t hal_adc_read(uint8_t channel) {
    ADMUX   = (uint8_t)((1U << REFS0) | (channel & 0x07U));
    ADCSRA |= (uint8_t)(1U << ADSC);
    while ((ADCSRA & (uint8_t)(1U << ADSC)) != 0U) {
        /* Attente fin de conversion (~104 us a 125 kHz) */
    }
    return ADC;
}

void hal_pwm_set(uint8_t duty) {
    if (duty == 0U) {
        /* Deconnecte OC1A et force 0 V continu (pas de glitch 1 tick) */
        TCCR1A &= (uint8_t)(~(1U << COM1A1));
        PORTB  &= (uint8_t)(~(1U << PB1));
        OCR1A   = 0U;
    } else {
        OCR1A   = duty;
        TCCR1A |= (uint8_t)(1U << COM1A1);
    }
}

void hal_led_fault_set(uint8_t on) {
    if (on != 0U) {
        PORTB |= (uint8_t)(1U << PB5);
    } else {
        PORTB &= (uint8_t)(~(1U << PB5));
    }
}

void hal_uart_putc(char c) {
    while ((UCSR0A & (uint8_t)(1U << UDRE0)) == 0U) {
        /* Attente buffer TX libre */
    }
    UDR0 = (uint8_t)c;
}

void hal_uart_puts(const char *s) {
    while (*s != '\0') {
        hal_uart_putc(*s++);
    }
}

void hal_uart_print_u16(uint16_t v) {
    char buf[5];
    uint8_t i = 0U;
    if (v == 0U) {
        hal_uart_putc('0');
        return;
    }
    while (v > 0U) {
        buf[i++] = (char)('0' + (v % 10U));
        v /= 10U;
    }
    while (i > 0U) {
        hal_uart_putc(buf[--i]);
    }
}

void hal_uart_print_hex8(uint8_t v) {
    static const char HEX[] = "0123456789ABCDEF";
    hal_uart_putc('0');
    hal_uart_putc('x');
    hal_uart_putc(HEX[(v >> 4) & 0x0FU]);
    hal_uart_putc(HEX[v & 0x0FU]);
}

uint8_t hal_uart_try_getc(char *out) {
    if ((UCSR0A & (uint8_t)(1U << RXC0)) != 0U) {
        *out = (char)UDR0;
        return 1U;
    }
    return 0U;
}