/* ============================================================================
 * Fichier : firmware/include/ecu_config.h
 * Role    : Configuration globale de l'ECU pedale Drive-by-Wire et constantes
 *           de surete (modes D0..D3, encodage FSM, seuils ADC, DTC, timing)
 *
 * A ne pas oublier :
 *   - Toutes les macros de selection (PROTECT_MODE, USE_HAMMING_FSM) sont
 *     entourees de #ifndef afin d'etre surchargeables a la compilation via
 *     -DPROTECT_MODE=0..3 et -DUSE_HAMMING_FSM=0..1 sans editer ce fichier.
 *   - Aucun #include <avr/io.h> ici : partage a l'identique entre PC (gcc)
 *     et ATmega328P (avr-gcc).
 * ============================================================================ */

#ifndef ECU_CONFIG_H
#define ECU_CONFIG_H

/* ----------------------------------------------------------------------------
 * 1) Strategies de protection memoire SRAM (utilisees par protection_macros.h)
 * ---------------------------------------------------------------------------- */
#define PROTECT_D0_NAIVE      0  /* 1 o. : reference sans protection          */
#define PROTECT_D1_INV_DUP    1  /* 2 o. : duplication inversee (Fail-Safe)   */
#define PROTECT_D2_TMR        2  /* 3 o. : triple redondance (vote + scrub)   */
#define PROTECT_D3_HAMMING    3  /* 2 o. : Hamming(13,8) SECDED               */

#ifndef PROTECT_MODE
#define PROTECT_MODE          PROTECT_D0_NAIVE
#endif


/* ----------------------------------------------------------------------------
 * 2) Encodage de la machine a etats (FSM) : simple vs Distance de Hamming (D+)
 * ---------------------------------------------------------------------------- */
#ifndef USE_HAMMING_FSM
#define USE_HAMMING_FSM       0  /* 0 = binaire simple, 1 = distance >= 4     */
#endif

#if (USE_HAMMING_FSM == 0)
/* Codage sequentiel classique :
 *   Un seul bit-flip (bit 0 ou 1) transforme facilement un etat en un autre
 *   etat VALIDE (ex: FAULT 0x02 -> RECOVERY 0x03 en silence !). */
#define STATE_INIT            0x00U
#define STATE_NORMAL          0x01U
#define STATE_FAULT           0x02U
#define STATE_RECOVERY        0x03U

#elif (USE_HAMMING_FSM == 1)
/* Codage a distance de Hamming minimale d_min = 4 :
 *   - 0x0F = 0000 1111    - 0x55 = 0101 0101
 *   - 0x33 = 0011 0011    - 0xAA = 1010 1010
 *   Ecart entre paires : 4 bits (et 8 bits entre FAULT et RECOVERY).
 *   -> Tout bit-flip de 1, 2 ou 3 bits donne un code hors liste, detecte
 *      immediatement par is_valid_state() dans ecu_pedal.c. */
#define STATE_INIT            0x0FU
#define STATE_NORMAL          0x33U
#define STATE_FAULT           0x55U
#define STATE_RECOVERY        0xAAU

#else
#error "USE_HAMMING_FSM invalide (valeurs autorisees : 0 ou 1)"
#endif


/* ----------------------------------------------------------------------------
 * 3) Plages ADC 10 bits (0..1023 pour 0..5 V sur ATmega328P)
 *    Capteurs doubles pistes croisees (CH1 montant, CH2 descendant)
 * ---------------------------------------------------------------------------- */
/* Seuils electriques hors plage -> court-circuit GND / 5V ou fil coupe */
#define ADC_FAULT_LOW         40U    /* ~0,20 V : defaut bas (CC masse)       */
#define ADC_FAULT_HIGH        983U   /* ~4,80 V : defaut haut (CC 5V)         */

/* Plage utile nominale (zones mortes aux extremites pour absorber le bruit) */
#define ADC_NOMINAL_MIN       85U    /* ~0,42 V -> 0 % pedale                 */
#define ADC_NOMINAL_MAX       938U   /* ~4,58 V -> 100 % pedale               */
#define ADC_NOMINAL_SPAN      (ADC_NOMINAL_MAX - ADC_NOMINAL_MIN) /* 853U     */

/* Tolerance maximale d'ecart entre les 2 pistes (|p1 - p2_corr|) */
#define PEDAL_MISMATCH_MAX    10U    /* 10 % d'ecart max avant defaut         */


/* ----------------------------------------------------------------------------
 * 4) Temporisations temps reel et parametres de surete (Fail-Safe)
 * ---------------------------------------------------------------------------- */
#define ECU_CYCLE_MS          10U    /* Periode nominale de ecu_step() : 10 ms */
#define FTTI_MS               100U   /* Fault Tolerant Time Interval : 100 ms  */

#define SAFE_PWM_VALUE        0U     /* Commande sure : moteur coupe (0/255)  */
#define FAULT_DEBOUNCE_CYCLES 5U     /* 5 * 10 ms = 50 ms (< FTTI 100 ms)     */

/* Conditions de sortie de FAULT vers NORMAL (defauts capteurs uniquement) */
#define RECOVERY_MAX_PCT      5U     /* Pedale relachee exigee (<= 5 %)       */
#define RECOVERY_OK_CYCLES    20U    /* 20 * 10 ms = 200 ms sains consecutifs */


/* ----------------------------------------------------------------------------
 * 5) Drapeaux DTC (Diagnostic Trouble Codes) stockes dans dtc_flags (bitmask)
 * ---------------------------------------------------------------------------- */
#define DTC_NONE              0x00U  /* Aucun defaut actif                    */
#define DTC_PEDAL_CH1         0x01U  /* Bit 0 : CH1 hors plage electrique     */
#define DTC_PEDAL_CH2         0x02U  /* Bit 1 : CH2 hors plage electrique     */
#define DTC_PEDAL_MISMATCH    0x04U  /* Bit 2 : incoherence |CH1 - CH2_corr|  */
/* Bit 3 (0x08U) : reserve pour evolution future (ex: depassement temps cycle) */
#define DTC_MEM_SEU           0x10U  /* Bit 4 : SEU/MBU ou etat FSM invalide  */
                                     /* (verrouille jusqu'au reset materiel)  */

#endif /* ECU_CONFIG_H */