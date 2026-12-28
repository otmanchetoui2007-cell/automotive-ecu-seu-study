/* ============================================================================
 * Fichier : firmware/include/ecu_pedal.h
 * Role    : Structure de contexte et interface publique de l'ECU pedale
 *
 * Principe :
 *   - Regroupe toutes les variables d'etat dans une seule structure ecu_ctx_t
 *     au lieu d'utiliser des variables globales : cela permet d'enchainer des
 *     milliers de tests independants sur PC (un ecu_ctx_t neuf par tir SWIFI).
 *   - Ne contient AUCUN #include <avr/io.h> : compile a l'identique sur PC
 *     (gcc) et sur ATmega328P (avr-gcc).
 * ============================================================================ */

#ifndef ECU_PEDAL_H
#define ECU_PEDAL_H

#include <stdint.h>
#include "ecu_config.h"
#include "protection_macros.h"

/* Etat interne complet d'une instance ECU (pedale Drive-by-Wire) */
typedef struct {
    /* --- 6 variables critiques protegees par D0..D3 (cibles SWIFI 0..5) --- */
    /* Leur taille reelle en SRAM depend de PROTECT_MODE :
     *   D0 = 1 o., D1 = 2 o., D2 = 3 o., D3 = 2 o.                          */
    safe_u8_t safety_state;        /* ID 0 : etat FSM (INIT/NORMAL/FAULT/REC) */
    safe_u8_t pedal_pct_ch1;       /* ID 1 : consigne voie 1 (0..100 %)       */
    safe_u8_t pedal_pct_ch2_corr;  /* ID 2 : consigne voie 2 reinversee       */
    safe_u8_t cmd_pwm;             /* ID 3 : commande moteur PWM (0..255)     */
    safe_u8_t fault_debounce_cnt;  /* ID 4 : compteur anti-rebond defaut      */
    safe_u8_t dtc_flags;           /* ID 5 : masque de bits des defauts (DTC) */

    /* --- Compteurs internes non proteges (economie de SRAM ATmega328P) --- */
    uint8_t   recovery_ok_cnt;     /* Nb cycles sains consecutifs en RECOVERY */
    uint16_t  seu_corrected_cnt;   /* Telemetrie : fautes corrigees (D2/D3)   */
    uint16_t  seu_detected_cnt;    /* Telemetrie : fautes fatales detectees   */
} ecu_ctx_t;

/* Initialise toutes les variables de l'ECU dans un etat sur (STATE_INIT, PWM=0) */
void ecu_init(ecu_ctx_t *ctx);

/* Execute 1 cycle temps reel (10 ms) a partir des mesures brutes ADC 10 bits */
void ecu_step(ecu_ctx_t *ctx, uint16_t adc_ch1, uint16_t adc_ch2_inv);

/* Derniere barriere de securite avant ecriture dans le registre materiel PWM */
safe_status_t ecu_get_pwm_output(ecu_ctx_t *ctx, uint8_t *pwm_out);

#endif /* ECU_PEDAL_H */