/* ============================================================================
 * Fichier : firmware/swifi/swifi.h
 * Role    : Interface du moteur d'injection de fautes logicielles (SWIFI)
 *           deterministe pour l'etude SEU (1 bit) et MBU (multi-bits) en SRAM
 *
 * Principe :
 *   - Permet d'inverser exactement un bit (SEU), un masque (MBU sur 1 octet)
 *     ou deux bits precis (MBU inter-octets) dans l'une des 6 variables
 *     critiques (safe_u8_t) de ecu_ctx_t.
 *   - L'interrupteur -DSWIFI_ENABLE active le code d'injection :
 *       * AVEC -DSWIFI_ENABLE : fonctions completes pour SIL PC et banc test.
 *       * SANS -DSWIFI_ENABLE : stubs inlines vides (0 octet ajoute en Flash
 *         ou en SRAM sur le firmware production ATmega328P).
 *
 * A ne pas oublier (architecture / compilateur) :
 *   - Passer par 'volatile uint8_t *' permet d'attaquer n'importe quelle
 *     representation (uint8_t en D0/D1/D2 ou uint16_t en D3) octet par octet,
 *     en respectant le strict aliasing C99 et en bloquant les optimisations
 *     de gcc / avr-gcc (-Os, -O2).
 *   - En little-endian (PC x86 et ATmega328P), pour D3 (Hamming 13,8 sur
 *     uint16_t) : byte_off=0 tape les bits 0..7 (p1,p2,d0,p4,d1,d2,d3,p8) et
 *     byte_off=1 tape les bits 8..15 (d4,d5,d6,d7,p_all + 3 bits inutilises).
 * ============================================================================ */

#ifndef SWIFI_H
#define SWIFI_H

#include <stddef.h>
#include <stdint.h>
#include "ecu_pedal.h"

/* ----------------------------------------------------------------------------
 * 1) Identifiants des 6 variables critiques cibles dans ecu_ctx_t
 *    (ordre identique aux commentaires ID 0..5 de ecu_pedal.h)
 * ---------------------------------------------------------------------------- */
typedef enum {
    SWIFI_VAR_SAFETY_STATE   = 0U, /* safety_state       (ID 0) */
    SWIFI_VAR_PEDAL_CH1      = 1U, /* pedal_pct_ch1      (ID 1) */
    SWIFI_VAR_PEDAL_CH2_CORR = 2U, /* pedal_pct_ch2_corr (ID 2) */
    SWIFI_VAR_CMD_PWM        = 3U, /* cmd_pwm            (ID 3) */
    SWIFI_VAR_FAULT_DEBOUNCE = 4U, /* fault_debounce_cnt (ID 4) */
    SWIFI_VAR_DTC_FLAGS      = 5U, /* dtc_flags          (ID 5) */
    SWIFI_VAR_COUNT          = 6U  /* Nombre total de cibles    */
} swifi_var_id_t;

/* ----------------------------------------------------------------------------
 * 2) Codes de retour explicites de l'injecteur (controle strict des arguments)
 * ---------------------------------------------------------------------------- */
typedef enum {
    SWIFI_OK           = 0U, /* Faute injectee correctement                    */
    SWIFI_ERR_DISABLED = 1U, /* Compile sans -DSWIFI_ENABLE (mode production)  */
    SWIFI_ERR_NULL_PTR = 2U, /* Pointeur ctx NULL                              */
    SWIFI_ERR_BAD_VAR  = 3U, /* var_id hors de [0..5]                          */
    SWIFI_ERR_OOB_BYTE = 4U, /* byte_off >= sizeof(safe_u8_t) (ex: o1 en D0)   */
    SWIFI_ERR_BAD_BIT  = 5U  /* bit >= 8 ou double bit sur la meme position    */
} swifi_status_t;

/* ----------------------------------------------------------------------------
 * 3) Descripteur d'un tir d'injection (pratique pour campagne SIL / UART)
 * ---------------------------------------------------------------------------- */
typedef struct {
    uint16_t       trigger_cycle; /* Cycle (0..N-1) ou declencher la faute     */
    swifi_var_id_t var_id;        /* Variable cible (SWIFI_VAR_...)            */
    uint8_t        byte_off;      /* Octet cible (0..sizeof(safe_u8_t)-1)      */
    uint8_t        bit_mask;      /* Masque XOR (1U << b pour SEU, etc.)       */
} swifi_fault_cfg_t;


/* ============================================================================
 * MODE ACTIF : -DSWIFI_ENABLE passe a la compilation
 * ============================================================================ */
#ifdef SWIFI_ENABLE

/* Primitive bas niveau rapide (inverse 1 bit par XOR)
 * Preconditions : 'base' non NULL et 'byte_off' dans les bornes de la cible.
 * Le masque (bit & 7U) evite tout decalage indefini si bit >= 8. */
static inline void swifi_flip_bit(volatile uint8_t *base,
                                  uint16_t byte_off,
                                  uint8_t bit) {
    base[byte_off] ^= (uint8_t)(1U << (bit & 7U));
}

/* Primitive bas niveau par masque XOR (SEU ou MBU sur un meme octet)
 * Preconditions : 'base' non NULL et 'byte_off' dans les bornes de la cible. */
static inline void swifi_xor_byte(volatile uint8_t *base,
                                  uint16_t byte_off,
                                  uint8_t mask) {
    base[byte_off] ^= mask;
}

/* Resout l'adresse SRAM reelle de la variable var_id et sa taille en octets
 * (1 o. en D0, 2 o. en D1/D3, 3 o. en D2). Renvoie NULL si invalide. */
volatile uint8_t *swifi_get_target_ptr(ecu_ctx_t *ctx,
                                       swifi_var_id_t var_id,
                                       uint8_t *size_out);

/* Injection SEU (exactement 1 bit) avec verification complete des bornes */
swifi_status_t swifi_inject_seu(ecu_ctx_t *ctx,
                                swifi_var_id_t var_id,
                                uint8_t byte_off,
                                uint8_t bit);

/* Injection par masque (SEU ou MBU multiple sur un meme octet) */
swifi_status_t swifi_inject_mask(ecu_ctx_t *ctx,
                                 swifi_var_id_t var_id,
                                 uint8_t byte_off,
                                 uint8_t bit_mask);

/* Injection MBU double bit (sur un meme octet ou sur deux octets distincts) */
swifi_status_t swifi_inject_double_bit(ecu_ctx_t *ctx,
                                       swifi_var_id_t var_id,
                                       uint8_t byte_off1, uint8_t bit1,
                                       uint8_t byte_off2, uint8_t bit2);


/* ============================================================================
 * MODE PRODUCTION : sans -DSWIFI_ENABLE (0 octet de code injecteur compile)
 *   Les casts (void) evitent les avertissements -Wunused-parameter.
 * ============================================================================ */
#else

static inline void swifi_flip_bit(volatile uint8_t *base,
                                  uint16_t byte_off,
                                  uint8_t bit) {
    (void)base; (void)byte_off; (void)bit;
}

static inline void swifi_xor_byte(volatile uint8_t *base,
                                  uint16_t byte_off,
                                  uint8_t mask) {
    (void)base; (void)byte_off; (void)mask;
}

static inline volatile uint8_t *swifi_get_target_ptr(ecu_ctx_t *ctx,
                                                     swifi_var_id_t var_id,
                                                     uint8_t *size_out) {
    (void)ctx; (void)var_id;
    if (size_out != NULL) {
        *size_out = 0U;
    }
    return NULL;
}

static inline swifi_status_t swifi_inject_seu(ecu_ctx_t *ctx,
                                              swifi_var_id_t var_id,
                                              uint8_t byte_off,
                                              uint8_t bit) {
    (void)ctx; (void)var_id; (void)byte_off; (void)bit;
    return SWIFI_ERR_DISABLED;
}

static inline swifi_status_t swifi_inject_mask(ecu_ctx_t *ctx,
                                               swifi_var_id_t var_id,
                                               uint8_t byte_off,
                                               uint8_t bit_mask) {
    (void)ctx; (void)var_id; (void)byte_off; (void)bit_mask;
    return SWIFI_ERR_DISABLED;
}

static inline swifi_status_t swifi_inject_double_bit(ecu_ctx_t *ctx,
                                                     swifi_var_id_t var_id,
                                                     uint8_t byte_off1, uint8_t bit1,
                                                     uint8_t byte_off2, uint8_t bit2) {
    (void)ctx; (void)var_id;
    (void)byte_off1; (void)bit1;
    (void)byte_off2; (void)bit2;
    return SWIFI_ERR_DISABLED;
}

#endif /* SWIFI_ENABLE */

#endif /* SWIFI_H */