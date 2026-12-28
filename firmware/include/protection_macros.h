/* ============================================================================
 * Fichier : firmware/include/protection_macros.h
 * Role    : Abstraction de protection memoire SRAM (strategies D0 a D3)
 *
 * Principe :
 *   Le reste du firmware (ecu_pedal.c) utilise uniquement :
 *     - le type      : safe_u8_t
 *     - l'ecriture   : safe_u8_set(&var, valeur)
 *     - la lecture   : safe_u8_get(&var, &out) -> renvoie safe_status_t
 *   La macro PROTECT_MODE (passee via -DPROTECT_MODE=0..3 a la compilation)
 *   choisit quelle implementation est compilee sans toucher au code metier.
 *
 * A ne pas oublier (compilation / Ghidra) :
 *   - Toujours garder 'volatile' sur les champs de safe_u8_t ! Sans lui,
 *     avr-gcc en -Os / -O2 peut supposer que la SRAM ne change pas et
 *     SUPPRIMER les verifications de redondance.
 *   - 'static inline' evite le cout d'un appel de fonction (call/ret) sur
 *     ATmega328P et autorise la definition directe dans un fichier .h.
 * ============================================================================ */

#ifndef PROTECTION_MACROS_H
#define PROTECTION_MACROS_H

#include <stdint.h>
#include "ecu_config.h"

/* Resultat renvoye par chaque lecture securisee safe_u8_get() */
typedef enum {
    SAFE_OK        = 0, /* Donnee saine : aucune erreur detectee              */
    SAFE_CORRECTED = 1, /* 1 erreur detectee ET reparee en SRAM (scrubbing)   */
    SAFE_FAULT     = 2  /* Erreur irreparable -> passage etat sur (PWM = 0)   */
} safe_status_t;


/* ============================================================================
 * MODE D0 : NAIF (Reference sans protection)
 *   - Cout SRAM : 1 octet par variable
 *   - Capacite  : 0 detection, 0 correction (tout bit-flip passe en silence)
 * ============================================================================ */
#if (PROTECT_MODE == PROTECT_D0_NAIVE)

typedef struct {
    volatile uint8_t val; /* Valeur brute stockee en un seul exemplaire       */
} safe_u8_t;

static inline void safe_u8_set(safe_u8_t *s, uint8_t v) {
    s->val = v;
}

static inline safe_status_t safe_u8_get(safe_u8_t *s, uint8_t *out) {
    *out = s->val;
    return SAFE_OK; /* Toujours OK : on n'a aucun moyen de verifier la donnee */
}


/* ============================================================================
 * MODE D1 : DUPLICATION INVERSEE (Fail-Safe)
 *   - Cout SRAM : 2 octets par variable (val + ~val)
 *   - Capacite  : Detecte 1 bit-flip (100 %) mais NE SAIT PAS corriger
 *   - Limite    : 2 bit-flips identiques sur val et inv passent inapercus
 * ============================================================================ */
#elif (PROTECT_MODE == PROTECT_D1_INV_DUP)

typedef struct {
    volatile uint8_t val; /* Copie normale        (ex: 0b00001010 = 10)       */
    volatile uint8_t inv; /* Copie complementee   (ex: 0b11110101 = 245)      */
} safe_u8_t;

static inline void safe_u8_set(safe_u8_t *s, uint8_t v) {
    s->val = v;
    /* Cast (uint8_t) obligatoire : en C, ~v est promu en 'int' signe */
    s->inv = (uint8_t)(~v);
}

static inline safe_status_t safe_u8_get(safe_u8_t *s, uint8_t *out) {
    /* Une seule lecture SRAM par champ (indispensable avec volatile) */
    uint8_t v  = s->val;
    uint8_t iv = s->inv;

    /* Si tout est sain, chaque bit vaut (0 ^ 1) ou (1 ^ 0) -> XOR == 0xFF.
     * Un seul bit modifie dans val OU inv met ce bit a 0 -> XOR != 0xFF. */
    if ((uint8_t)(v ^ iv) != 0xFFU) {
        *out = 0U;         /* Securite : on ne renvoie jamais une valeur douteuse */
        return SAFE_FAULT; /* Impossible de savoir quelle copie est la bonne      */
    }

    *out = v;
    return SAFE_OK;
}


/* ============================================================================
 * MODE D2 : TMR - TRIPLE REDONDANCE MODULAIRE (Fail-Operational)
 *   - Cout SRAM : 3 octets par variable (a, b, c)
 *   - Capacite  : Corrige 1 octet corrompu par vote majoritaire bit a bit
 *   - Limite    : Si 2 copies basculent au meme bit, le vote choisit le faux
 *                 et le scrubbing propage l'erreur dans la 3e copie !
 * ============================================================================ */
#elif (PROTECT_MODE == PROTECT_D2_TMR)

typedef struct {
    volatile uint8_t a; /* Copie 1 (offset +0) */
    volatile uint8_t b; /* Copie 2 (offset +1) */
    volatile uint8_t c; /* Copie 3 (offset +2) */
} safe_u8_t;

static inline void safe_u8_set(safe_u8_t *s, uint8_t v) {
    s->a = v;
    s->b = v;
    s->c = v;
}

static inline safe_status_t safe_u8_get(safe_u8_t *s, uint8_t *out) {
    /* Copie locale : garantit une seule lecture SRAM par champ volatile */
    uint8_t a = s->a;
    uint8_t b = s->b;
    uint8_t c = s->c;

    /* Vote majoritaire bit a bit (fonction majorite booleenne) :
     *   - Si >= 2 copies ont le bit a 1 -> resultat = 1
     *   - Si >= 2 copies ont le bit a 0 -> resultat = 0 */
    uint8_t v = (uint8_t)((a & b) | (b & c) | (a & c));
    *out = v;

    /* Verification de discordance entre copies */
    if ((a != b) || (b != c)) {
        /* SCRUBBING (nettoyage SRAM) :
         * On reecrit la valeur votee dans les 3 copies pour eliminer la faute
         * latente avant qu'un 2e SEU n'inverse la majorite. */
        s->a = v;
        s->b = v;
        s->c = v;
        return SAFE_CORRECTED;
    }

    return SAFE_OK;
}


/* ============================================================================
 * MODE D3 : HAMMING(13,8) SECDED (Single Error Correct, Double Error Detect)
 *   - Cout SRAM : 2 octets par variable (uint16_t cw, little-endian :
 *                 offset +0 = bits 0..7, offset +1 = bits 8..15)
 *   - Capacite  : Corrige 1 bit-flip, detecte 2 bit-flips simultanes
 *
 * Disposition des 16 bits dans 'cw' (parite PAIRE sur chaque groupe) :
 *
 *   Index C (1<<i) :  0    1    2    3    4    5    6    7    8    9   10   11    12    13..15
 *   Pos. Hamming   :  1    2    3    4    5    6    7    8    9   10   11   12    13      --
 *   Contenu        : p1   p2   d0   p4   d1   d2   d3   p8   d4   d5   d6   d7   p_all  0 (inut.)
 *
 * Masques de verification (bit k = 1 dans l'ecriture binaire de Pos. Hamming) :
 *   - p1    (poids 1) : pos 1,3,5,7,9,11  -> idx 0,2,4,6,8,10  -> 0x0555
 *   - p2    (poids 2) : pos 2,3,6,7,10,11 -> idx 1,2,5,6,9,10  -> 0x0666
 *   - p4    (poids 4) : pos 4,5,6,7,12    -> idx 3,4,5,6,11    -> 0x0878
 *   - p8    (poids 8) : pos 8,9,10,11,12  -> idx 7,8,9,10,11   -> 0x0F80
 *   - p_all (enc.)    : idx 0..11                              -> 0x0FFF
 *   - overall (dec.)  : idx 0..12 (inclut p_all)               -> 0x1FFF
 *   - bits inutilises : idx 13..15 (doivent toujours valoir 0) -> 0xE000
 * ============================================================================ */
#elif (PROTECT_MODE == PROTECT_D3_HAMMING)

typedef struct {
    volatile uint16_t cw; /* Mot de code Hamming(13,8) : bits 0..12 utiles */
} safe_u8_t;

/* Calcule la parite d'un mot 16 bits par repliement XOR (sans boucle for) :
 * Renvoie 0 si nombre PAIR de bits a 1, renvoie 1 si nombre IMPAIR de bits a 1. */
static inline uint8_t parity_u16(uint16_t x) {
    x ^= (uint16_t)(x >> 8);
    x ^= (uint16_t)(x >> 4);
    x ^= (uint16_t)(x >> 2);
    x ^= (uint16_t)(x >> 1);
    return (uint8_t)(x & 1U);
}

/* Encode 8 bits de donnee (d) dans un mot Hamming(13,8) sur 16 bits */
static inline uint16_t hamming13_encode(uint8_t d) {
    uint16_t cw = 0U;

    /* 1) Placement des 8 bits de donnee d0..d7 aux emplacements non puissance de 2 */
    cw |= (uint16_t)(((uint16_t)(d >> 0) & 1U) << 2);  /* d0 -> idx 2  (pos 3)  */
    cw |= (uint16_t)(((uint16_t)(d >> 1) & 1U) << 4);  /* d1 -> idx 4  (pos 5)  */
    cw |= (uint16_t)(((uint16_t)(d >> 2) & 1U) << 5);  /* d2 -> idx 5  (pos 6)  */
    cw |= (uint16_t)(((uint16_t)(d >> 3) & 1U) << 6);  /* d3 -> idx 6  (pos 7)  */
    cw |= (uint16_t)(((uint16_t)(d >> 4) & 1U) << 8);  /* d4 -> idx 8  (pos 9)  */
    cw |= (uint16_t)(((uint16_t)(d >> 5) & 1U) << 9);  /* d5 -> idx 9  (pos 10) */
    cw |= (uint16_t)(((uint16_t)(d >> 6) & 1U) << 10); /* d6 -> idx 10 (pos 11) */
    cw |= (uint16_t)(((uint16_t)(d >> 7) & 1U) << 11); /* d7 -> idx 11 (pos 12) */

    /* 2) Calcul des 4 bits de parite Hamming (parite paire) :
     *    Les bits p1..p8 etant encore a 0, parity_u16() donne exactement
     *    la valeur a ecrire pour rendre chaque groupe pair. */
    cw |= (uint16_t)((uint16_t)parity_u16(cw & 0x0555U) << 0); /* p1 -> idx 0 */
    cw |= (uint16_t)((uint16_t)parity_u16(cw & 0x0666U) << 1); /* p2 -> idx 1 */
    cw |= (uint16_t)((uint16_t)parity_u16(cw & 0x0878U) << 3); /* p4 -> idx 3 */
    cw |= (uint16_t)((uint16_t)parity_u16(cw & 0x0F80U) << 7); /* p8 -> idx 7 */

    /* 3) Parite globale p_all sur les 12 bits (idx 0..11) pour mode SECDED */
    cw |= (uint16_t)((uint16_t)parity_u16(cw & 0x0FFFU) << 12);
    return cw;
}

/* Reconstruit l'octet d0..d7 a partir d'un mot de code valide ou deja corrige */
static inline uint8_t hamming13_extract(uint16_t cw) {
    uint8_t d = 0U;
    d |= (uint8_t)(((cw >> 2)  & 1U) << 0); /* idx 2  -> d0 */
    d |= (uint8_t)(((cw >> 4)  & 1U) << 1); /* idx 4  -> d1 */
    d |= (uint8_t)(((cw >> 5)  & 1U) << 2); /* idx 5  -> d2 */
    d |= (uint8_t)(((cw >> 6)  & 1U) << 3); /* idx 6  -> d3 */
    d |= (uint8_t)(((cw >> 8)  & 1U) << 4); /* idx 8  -> d4 */
    d |= (uint8_t)(((cw >> 9)  & 1U) << 5); /* idx 9  -> d5 */
    d |= (uint8_t)(((cw >> 10) & 1U) << 6); /* idx 10 -> d6 */
    d |= (uint8_t)(((cw >> 11) & 1U) << 7); /* idx 11 -> d7 */
    return d;
}

static inline void safe_u8_set(safe_u8_t *s, uint8_t v) {
    s->cw = hamming13_encode(v);
}

static inline safe_status_t safe_u8_get(safe_u8_t *s, uint8_t *out) {
    uint16_t cw = s->cw; /* Une seule lecture SRAM */

    /* Verification des 3 bits hauts inutilises (idx 13, 14, 15 = 0xE000) :
     * S'ils ne sont pas a 0, un SEU/MBU les a touches -> faute immediate. */
    if ((cw & 0xE000U) != 0U) {
        *out = 0U;
        return SAFE_FAULT;
    }

    /* Calcul du syndrome sur 4 bits (chaque masque inclut son bit p_k).
     * Si 1 seul bit (idx 0..11) a bascule, syn donne directement sa
     * position Hamming (1..12) ! */
    uint8_t s1  = parity_u16(cw & 0x0555U);
    uint8_t s2  = parity_u16(cw & 0x0666U);
    uint8_t s4  = parity_u16(cw & 0x0878U);
    uint8_t s8  = parity_u16(cw & 0x0F80U);
    uint8_t syn = (uint8_t)(s1 | (s2 << 1) | (s4 << 2) | (s8 << 3));

    /* Parite globale sur idx 0..12 :
     *   - 0 -> nombre PAIR d'erreurs (0 ou 2 erreurs...)
     *   - 1 -> nombre IMPAIR d'erreurs (1 erreur...) */
    uint8_t overall = parity_u16(cw & 0x1FFFU);

    /* Cas 1 : aucune erreur */
    if ((syn == 0U) && (overall == 0U)) {
        *out = hamming13_extract(cw);
        return SAFE_OK;
    }

    /* Cas 2 : erreur unique sur le bit de parite globale p_all (idx 12) */
    if ((syn == 0U) && (overall == 1U)) {
        cw ^= (uint16_t)(1U << 12);
        s->cw = cw; /* Scrubbing SRAM */
        *out = hamming13_extract(cw);
        return SAFE_CORRECTED;
    }

    /* Cas 3 : erreur unique dans idx 0..11 (pos Hamming 1..12) */
    if ((overall == 1U) && (syn >= 1U) && (syn <= 12U)) {
        /* (syn - 1) convertit la position Hamming (1..12) en index C (0..11) */
        cw ^= (uint16_t)(1U << (syn - 1U));
        s->cw = cw; /* Scrubbing SRAM */
        *out = hamming13_extract(cw);
        return SAFE_CORRECTED;
    }

    /* Cas 4 : erreur double (overall==0 et syn!=0) ou syndrome hors [1..12]
     * Impossible de corriger de maniere fiable -> mise en etat sur. */
    *out = 0U;
    return SAFE_FAULT;
}


/* Securite compilation : bloque si PROTECT_MODE vaut autre chose que 0..3 */
#else
#error "PROTECT_MODE invalide (valeurs autorisees : 0=D0, 1=D1, 2=D2, 3=D3)"
#endif

#endif /* PROTECTION_MACROS_H */