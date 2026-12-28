#!/usr/bin/env python3
"""
Analyse SIL PC exhaustive (1, 2 et 3 bits) des mécanismes D0..D3+ sur safety_state.
Reproduit bit-pour-bit protection_macros.h et ecu_config.h afin de :
  1) Vérifier exhaustivement toutes les paires double-bit (ex: 120 en D3, 276 en D2)
  2) Séparer D3 vs D3+ sur les 560 triplets triple-bit
  3) Tester les 4 états FSM (INIT, NORMAL, FAULT, RECOVERY)
  4) Exporter sil_exhaustive_summary.csv (+ figures/fig4_sil_exhaustive_sdc.png)
"""

from __future__ import annotations

import csv
import itertools
from collections import Counter
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent if SCRIPT_DIR.name == "scripts" else SCRIPT_DIR
OUT_CSV = PROJECT_ROOT / "sil_exhaustive_summary.csv"
FIG_DIR = PROJECT_ROOT / "figures"

CFGS = [
    ("D0", 0, 0), ("D0+", 0, 1),
    ("D1", 1, 0), ("D1+", 1, 1),
    ("D2", 2, 0), ("D2+", 2, 1),
    ("D3", 3, 0), ("D3+", 3, 1),
]


def parity_u16(x: int) -> int:
    x ^= (x >> 8)
    x ^= (x >> 4)
    x ^= (x >> 2)
    x ^= (x >> 1)
    return x & 1


def hamming13_encode(d: int) -> int:
    cw = 0
    for i, idx in enumerate((2, 4, 5, 6, 8, 9, 10, 11)):
        cw |= ((d >> i) & 1) << idx
    for mask, idx in (
        (0x0555, 0),
        (0x0666, 1),
        (0x0878, 3),
        (0x0F80, 7),
        (0x0FFF, 12),
    ):
        cw |= parity_u16(cw & mask) << idx
    return cw


def hamming13_extract(cw: int) -> int:
    d = 0
    for i, idx in enumerate((2, 4, 5, 6, 8, 9, 10, 11)):
        d |= ((cw >> idx) & 1) << i
    return d


def hamming13_decode(cw: int) -> tuple[int, int]:
    """Renvoie (safe_status_t, octet) : 0=SAFE_OK, 1=SAFE_CORRECTED, 2=SAFE_FAULT."""
    if (cw & 0xE000) != 0:
        return 2, 0
    s1 = parity_u16(cw & 0x0555)
    s2 = parity_u16(cw & 0x0666)
    s4 = parity_u16(cw & 0x0878)
    s8 = parity_u16(cw & 0x0F80)
    syn = s1 | (s2 << 1) | (s4 << 2) | (s8 << 3)
    overall = parity_u16(cw & 0x1FFF)

    if syn == 0 and overall == 0:
        return 0, hamming13_extract(cw)
    if syn == 0 and overall == 1:
        return 1, hamming13_extract(cw ^ (1 << 12))
    if overall == 1 and 1 <= syn <= 12:
        return 1, hamming13_extract(cw ^ (1 << (syn - 1)))
    return 2, 0


def encode_mode(mode: int, val: int) -> tuple[int, int]:
    v = val & 0xFF
    if mode == 0:
        return v, 8
    if mode == 1:
        return v | (((~v) & 0xFF) << 8), 16
    if mode == 2:
        return v | (v << 8) | (v << 16), 24
    return hamming13_encode(v), 16


def decode_mode(mode: int, raw: int) -> tuple[int, int]:
    if mode == 0:
        return 0, raw & 0xFF
    if mode == 1:
        v = raw & 0xFF
        iv = (raw >> 8) & 0xFF
        return (2, 0) if (v ^ iv) != 0xFF else (0, v)
    if mode == 2:
        a = raw & 0xFF
        b = (raw >> 8) & 0xFF
        c = (raw >> 16) & 0xFF
        v = (a & b) | (b & c) | (a & c)
        return (1 if (a != b or b != c) else 0), v
    return hamming13_decode(raw & 0xFFFF)


def fsm_states(dplus: int) -> list[tuple[str, int]]:
    if dplus:
        return [("INIT", 0x0F), ("NORMAL", 0x33), ("FAULT", 0x55), ("RECOVERY", 0xAA)]
    return [("INIT", 0x00), ("NORMAL", 0x01), ("FAULT", 0x02), ("RECOVERY", 0x03)]


def run_exhaustive() -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for cfg, mode, dplus in CFGS:
        states = fsm_states(dplus)
        valid_set = {v for _, v in states}
        for sname, sval in states:
            raw, n_bits = encode_mode(mode, sval)
            for k in (1, 2, 3):
                cnt: Counter[str] = Counter()
                for idxs in itertools.combinations(range(n_bits), k):
                    mask = 0
                    for i in idxs:
                        mask |= (1 << i)
                    st, out = decode_mode(mode, raw ^ mask)
                    if st == 2:
                        cnt["mem_fault"] += 1
                    elif st == 1 and out == sval:
                        cnt["true_corr"] += 1
                    elif out not in valid_set:
                        cnt["fsm_caught"] += 1
                    elif st == 1:
                        cnt["sdc_miscorr"] += 1
                    else:
                        cnt["sdc_silent"] += 1

                tot = sum(cnt.values())
                safe_tot = cnt["mem_fault"] + cnt["true_corr"] + cnt["fsm_caught"]
                sdc_tot = cnt["sdc_miscorr"] + cnt["sdc_silent"]
                rows.append({
                    "cfg": cfg, "mode": mode, "dplus": dplus,
                    "state": sname, "state_hex": f"0x{sval:02X}", "k_bits": k,
                    "n_patterns": tot,
                    "mem_fault": cnt["mem_fault"],
                    "true_corr": cnt["true_corr"],
                    "fsm_caught": cnt["fsm_caught"],
                    "sdc_silent": cnt["sdc_silent"],
                    "sdc_miscorr": cnt["sdc_miscorr"],
                    "safe_pct": round(safe_tot / tot * 100.0, 2),
                    "sdc_pct": round(sdc_tot / tot * 100.0, 2),
                })
    return rows


def main() -> None:
    rows = run_exhaustive()
    with OUT_CSV.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    print("=" * 94)
    print(f"{'CFG':<4} {'STATE':<8} {'K':>1} | {'TOT':>4} {'MEM_F':>5} {'CORR':>5} {'FSM_C':>5} {'SDC_S':>5} {'SDC_M':>5} | {'SAFE%':>7} {'SDC%':>6}")
    print("-" * 94)
    for r in rows:
        if r["state"] == "NORMAL" or (r["cfg"] in ("D3", "D3+") and r["k_bits"] == 3):
            print(
                f"{r['cfg']:<4} {r['state']:<8} {r['k_bits']:>1} | {r['n_patterns']:>4} "
                f"{r['mem_fault']:>5} {r['true_corr']:>5} {r['fsm_caught']:>5} "
                f"{r['sdc_silent']:>5} {r['sdc_miscorr']:>5} | {r['safe_pct']:>6.2f}% {r['sdc_pct']:>5.2f}%"
            )
    print("=" * 94)
    print(f"CSV écrit : {OUT_CSV.name} ({len(rows)} lignes = 8 configs x 4 états x k=1..3)")

    cw_norm = hamming13_encode(0x01)
    valid_d3 = {0x00, 0x01, 0x02, 0x03}
    ex_d3 = []
    for idxs in itertools.combinations(range(16), 3):
        m = (1 << idxs[0]) | (1 << idxs[1]) | (1 << idxs[2])
        st, out = hamming13_decode(cw_norm ^ m)
        if st in (0, 1) and out != 0x01 and out in valid_d3:
            ex_d3.append((idxs, f"0x{out:02X}"))
    print(f"\nTriplets 3 bits SDC en D3 NORMAL (0x01) : {len(ex_d3)} cas -> ex: {ex_d3[:4]}")

    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        import numpy as np
    except ImportError:
        return

    FIG_DIR.mkdir(parents=True, exist_ok=True)
    names = [c[0] for c in CFGS]
    x = np.arange(len(names))
    w = 0.25
    fig, ax = plt.subplots(figsize=(9.0, 4.6), dpi=300)
    for idx, (k, color) in enumerate(((1, "#16a34a"), (2, "#2563eb"), (3, "#dc2626"))):
        vals = [
            next(float(r["sdc_pct"]) for r in rows if r["cfg"] == nm and r["state"] == "NORMAL" and r["k_bits"] == k)
            for nm in names
        ]
        bars = ax.bar(x + (idx - 1) * w, vals, width=w, color=color, label=f"{k} bit(s) inversé(s)")
        for b, v in zip(bars, vals):
            if v > 0:
                ax.text(b.get_x() + b.get_width() / 2, v + 0.4, f"{v:.1f}%", ha="center", va="bottom", fontsize=6.5)

    ax.set_xticks(x)
    ax.set_xticklabels(names)
    ax.set_ylabel("Taux de SDC silencieux sur safety_state = NORMAL (%)")
    ax.set_title("SIL PC exhaustif : SDC sur STATE_NORMAL (k = 1, 2 et 3 bits inversés)")
    ax.set_ylim(0, 30)
    ax.grid(axis="y", linestyle="--", alpha=0.35)
    ax.legend(frameon=True)
    fig.tight_layout()
    fig_path = FIG_DIR / "fig4_sil_exhaustive_sdc.png"
    fig.savefig(fig_path)
    plt.close(fig)
    print(f"Figure PNG écrite : {fig_path}")


if __name__ == "__main__":
    main()