/* ============================================================================
 * Fichier : firmware/swifi/swifi.c
 * Role    : Implementation securisee de l'injecteur SWIFI (resolution d'adresse
 *           par switch explicite + verification stricte des bornes memoire)
 *
 * A ne pas oublier :
 *   - On utilise un switch (var_id) plutot qu'un offset d'adresse calcule :
 *     cela elimine tout risque de decalage lie au padding ou a la taille
 *     variable de safe_u8_t selon PROTECT_MODE (1, 2 ou 3 octets).
 *   - Si compile sans -DSWIFI_ENABLE, seul un typedef factice est present afin
 *     de garder une unite de traduction valide en ISO C99 (-Wpedantic).
 * ============================================================================ */

#include "swifi.h"

#ifdef SWIFI_ENABLE

/* ----------------------------------------------------------------------------
 * swifi_get_target_ptr : renvoie l'adresse de debut et la taille de la cible
 *   - size_out est rempli avec sizeof(safe_u8_t), donc s'adapte tout seul a :
 *       D0 = 1 octet, D1 = 2 octets, D2 = 3 octets, D3 = 2 octets.
 *   - Renvoie NULL (et *size_out = 0) si ctx est NULL ou var_id inconnu.
 * ---------------------------------------------------------------------------- */
volatile uint8_t *swifi_get_target_ptr(ecu_ctx_t *ctx,
                                       swifi_var_id_t var_id,
                                       uint8_t *size_out) {
    if (ctx == NULL) {
        if (size_out != NULL) {
            *size_out = 0U;
        }
        return NULL;
    }

    if (size_out != NULL) {
        *size_out = (uint8_t)sizeof(safe_u8_t);
    }

    /* Cast explicite vers (volatile uint8_t *) : autorise l'acces octet par
     * octet sur la structure safe_u8_t quelle que soit sa representation. */
    switch (var_id) {
        case SWIFI_VAR_SAFETY_STATE:
            return (volatile uint8_t *)&ctx->safety_state;
        case SWIFI_VAR_PEDAL_CH1:
            return (volatile uint8_t *)&ctx->pedal_pct_ch1;
        case SWIFI_VAR_PEDAL_CH2_CORR:
            return (volatile uint8_t *)&ctx->pedal_pct_ch2_corr;
        case SWIFI_VAR_CMD_PWM:
            return (volatile uint8_t *)&ctx->cmd_pwm;
        case SWIFI_VAR_FAULT_DEBOUNCE:
            return (volatile uint8_t *)&ctx->fault_debounce_cnt;
        case SWIFI_VAR_DTC_FLAGS:
            return (volatile uint8_t *)&ctx->dtc_flags;
        default:
            if (size_out != NULL) {
                *size_out = 0U;
            }
            return NULL;
    }
}
/* ----------------------------------------------------------------------------
 * swifi_inject_seu : inverse exactement 1 bit (Single Event Upset)
 * ---------------------------------------------------------------------------- */
swifi_status_t swifi_inject_seu(ecu_ctx_t *ctx,
                                swifi_var_id_t var_id,
                                uint8_t byte_off,
                                uint8_t bit) {
    if (ctx == NULL) {
        return SWIFI_ERR_NULL_PTR;
    }

    uint8_t size = 0U;
    volatile uint8_t *base = swifi_get_target_ptr(ctx, var_id, &size);
    if (base == NULL) {
        return SWIFI_ERR_BAD_VAR;
    }
    /* Evite de corrompre la variable voisine dans ecu_ctx_t */
    if (byte_off >= size) {
        return SWIFI_ERR_OOB_BYTE;
    }
    /* Verifie strictement [0..7] (contrairement a swifi_flip_bit qui masque) */
    if (bit >= 8U) {
        return SWIFI_ERR_BAD_BIT;
    }

    swifi_flip_bit(base, byte_off, bit);
    return SWIFI_OK;
}

/* ----------------------------------------------------------------------------
 * swifi_inject_mask : applique un masque XOR sur un octet cible
 *   Exemples : bit_mask = 0x01 (SEU bit 0), 0x03 (MBU bits 0 et 1 adjacents),
 *              0xFF (inversion complete de l'octet).
 * ---------------------------------------------------------------------------- */
swifi_status_t swifi_inject_mask(ecu_ctx_t *ctx,
                                 swifi_var_id_t var_id,
                                 uint8_t byte_off,
                                 uint8_t bit_mask) {
    if (ctx == NULL) {
        return SWIFI_ERR_NULL_PTR;
    }

    uint8_t size = 0U;
    volatile uint8_t *base = swifi_get_target_ptr(ctx, var_id, &size);
    if (base == NULL) {
        return SWIFI_ERR_BAD_VAR;
    }
    if (byte_off >= size) {
        return SWIFI_ERR_OOB_BYTE;
    }

    swifi_xor_byte(base, byte_off, bit_mask);
    return SWIFI_OK;
}

/* ----------------------------------------------------------------------------
 * swifi_inject_double_bit : inverse exactement 2 bits distincts (MBU)
 *   Utile pour demontrer les limites de D1 (val^inv reste 0xFF si meme bit
 *   frappe sur o0 et o1) et de D2 (vote majoritaire trompe sur 2 copies),
 *   face a la detection SECDED de D3 (Hamming 13,8).
 * ---------------------------------------------------------------------------- */
swifi_status_t swifi_inject_double_bit(ecu_ctx_t *ctx,
                                       swifi_var_id_t var_id,
                                       uint8_t byte_off1, uint8_t bit1,
                                       uint8_t byte_off2, uint8_t bit2) {
    if (ctx == NULL) {
        return SWIFI_ERR_NULL_PTR;
    }

    uint8_t size = 0U;
    volatile uint8_t *base = swifi_get_target_ptr(ctx, var_id, &size);
    if (base == NULL) {
        return SWIFI_ERR_BAD_VAR;
    }
    if ((byte_off1 >= size) || (byte_off2 >= size)) {
        return SWIFI_ERR_OOB_BYTE;
    }
    if ((bit1 >= 8U) || (bit2 >= 8U)) {
        return SWIFI_ERR_BAD_BIT;
    }
    /* Refuse deux inversions sur le meme bit : elles s'annuleraient en silence */
    if ((byte_off1 == byte_off2) && (bit1 == bit2)) {
        return SWIFI_ERR_BAD_BIT;
    }

    base[byte_off1] ^= (uint8_t)(1U << bit1);
    base[byte_off2] ^= (uint8_t)(1U << bit2);
    return SWIFI_OK;
}

#else
/* Evite l'avertissement "empty translation unit" si compile sans -DSWIFI_ENABLE */
typedef uint8_t swifi_disabled_tu_t;
#endif /* SWIFI_ENABLE */