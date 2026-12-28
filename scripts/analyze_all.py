#!/usr/bin/env python3
"""
Consolidation finale du projet automotive-ecu-seu-study.
Fusionne :
  - size_elf_real.csv        (Flash, .data, .bss, stack .su)
  - wcet_results.csv         (WCET réel, gigue, STAT/STK/FREE sur SWIFI=OFF)
  - swifi_hw_results_O2.csv  (924 tirs matériels -O2)
  - swifi_hw_results_Os.csv  (924 tirs matériels -Os)

Produit :
  - master_comparison.csv         (tableau maître 16 configs D0..D3+ x Os/O2)
  - swifi_corrected_summary.csv   (ventilation par fault_type avec MISCORRECTED_LATENT)
  - figures/fig1_pareto_wcet_safety.png
  - figures/fig2_swifi_outcomes.png
  - figures/fig3_memory_footprint.png
"""

from __future__ import annotations

import csv
import sys
from collections import Counter, defaultdict
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent if SCRIPT_DIR.name == "scripts" else SCRIPT_DIR

SIZE_CSV = PROJECT_ROOT / "size_elf_real.csv"
WCET_CSV = PROJECT_ROOT / "wcet_results.csv"
SWIFI_O2_CSV = PROJECT_ROOT / "swifi_hw_results_O2.csv"
SWIFI_OS_CSV = PROJECT_ROOT / "swifi_hw_results_Os.csv"

OUT_MASTER_CSV = PROJECT_ROOT / "master_comparison.csv"
OUT_SWIFI_CSV = PROJECT_ROOT / "swifi_corrected_summary.csv"
FIG_DIR = PROJECT_ROOT / "figures"

CFG_ORDER = ["D0", "D0+", "D1", "D1+", "D2", "D2+", "D3", "D3+"]
OPT_ORDER = ["Os", "O2"]


def read_csv_rows(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        sys.exit(f"Erreur : fichier introuvable -> {path}")
    with path.open("r", newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def reclassify_row(r: dict[str, str]) -> str:
    """Isole les fautes TMR DBL_INTER qui inversent silencieusement var 4/5."""
    outcome = r["outcome"]
    if (
        int(r["mode"]) == 2
        and r["fault_type"] == "DBL_INTER"
        and r["bit1"] != ""
        and r["bit1"] == r["bit2"]
        and outcome == "CORRECTED_FAIL_OP"
    ):
        return "MISCORRECTED_LATENT"
    return outcome


def check_os_vs_o2(rows_o2: list[dict[str, str]], rows_os: list[dict[str, str]]) -> None:
    def make_map(rows: list[dict[str, str]]) -> dict[tuple[str, ...], str]:
        return {
            (r["cfg"], r["fault_type"], r["var_id"], r["off1"], r["bit1"], r["off2"], r["bit2"]): r["outcome"]
            for r in rows
        }

    m_o2 = make_map(rows_o2)
    m_os = make_map(rows_os)
    common = sorted(set(m_o2) & set(m_os))
    diffs = [k for k in common if m_o2[k] != m_os[k]]
    print(f"Vérification -O2 vs -Os : {len(common)} tirs comparés | divergences outcome = {len(diffs)}")
    for k in diffs[:10]:
        print(f"  DIFF {k} : O2={m_o2[k]} | Os={m_os[k]}")


def generate_figures(master_rows: list[dict[str, object]]) -> None:
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        import numpy as np
    except ImportError:
        print("Note : matplotlib non installé (pip install matplotlib). CSV générés sans PNG.")
        return

    FIG_DIR.mkdir(parents=True, exist_ok=True)
    by_key = {(str(r["cfg"]), str(r["opt"])): r for r in master_rows}

    # --- Figure 1 : Pareto WCET vs Sûreté réelle ---
    fig, ax = plt.subplots(figsize=(8.6, 5.2), dpi=300)
    offsets = {
        "D0": (6, -12), "D0+": (6, 5),
        "D1": (-28, -14), "D1+": (6, 4),
        "D2": (-28, -14), "D2+": (6, 4),
        "D3": (-28, -14), "D3+": (6, -4),
    }
    for opt, marker, color in [("Os", "s", "#2563eb"), ("O2", "o", "#dc2626")]:
        xs, ys, sizes, labels = [], [], [], []
        for cfg in CFG_ORDER:
            r = by_key[(cfg, opt)]
            xs.append(float(r["wcet_hw_us"]))
            ys.append(float(r["true_safe_or_corr_pct"]))
            sizes.append(max(45.0, float(r["flash_bytes"]) / 18.0))
            labels.append(cfg)
        ax.scatter(xs, ys, s=sizes, marker=marker, c=color, alpha=0.82, edgecolors="#111827", linewidths=0.7, label=f"-{opt}")
        if opt == "O2":
            for cfg, x, y in zip(labels, xs, ys):
                dx, dy = offsets.get(cfg, (5, 5))
                ax.annotate(f"{cfg} (-O2)", (x, y), xytext=(dx, dy), textcoords="offset points", fontsize=8)
        else:
            for cfg, x, y in zip(labels, xs, ys):
                if cfg in ("D2", "D3", "D3+"):
                    ax.annotate(f"{cfg} (-Os)", (x, y), xytext=(-32, 6), textcoords="offset points", fontsize=7.5, color="#1e40af")

    ax.set_xlabel("WCET matériel mesuré (µs) — budget cycle : 10 000 µs")
    ax.set_ylabel("Taux réel sans corruption (%) [corr. vraie + Fail-Safe]")
    ax.set_title("Frontière de Pareto : WCET vs sûreté réelle (ATmega328P, taille = Flash)")
    ax.set_ylim(10, 108)
    ax.grid(True, linestyle="--", alpha=0.35)
    ax.legend(loc="lower right", frameon=True)
    fig.tight_layout()
    fig.savefig(FIG_DIR / "fig1_pareto_wcet_safety.png")
    plt.close(fig)

    # --- Figure 2 : Répartition empilée SWIFI (-O2, tirs actifs, TMR latent isolé) ---
    fig, ax = plt.subplots(figsize=(9.2, 5.2), dpi=300)
    cats = [
        ("corr_valid", "Corrigé réel (Fail-Op)", "#16a34a"),
        ("safe", "Détecté (Fail-Safe)", "#2563eb"),
        ("misc_latent", "Mauvaise corr. latente (TMR var 4/5)", "#f59e0b"),
        ("misc_obs", "Mauvaise corr. observée (PWM/FSM)", "#ea580c"),
        ("glitch", "Glitch PWM silencieux", "#dc2626"),
        ("sil", "Silencieux sans impact PWM", "#64748b"),
    ]
    x = np.arange(len(CFG_ORDER))
    bottom = np.zeros(len(CFG_ORDER))
    for col, label, color in cats:
        vals = []
        for cfg in CFG_ORDER:
            r = by_key[(cfg, "O2")]
            n_act = float(r["n_active"])
            vals.append(float(r[col]) / n_act * 100.0 if n_act else 0.0)
        vals_arr = np.array(vals)
        ax.bar(x, vals_arr, bottom=bottom, width=0.68, color=color, label=label, edgecolor="white", linewidth=0.5)
        bottom += vals_arr

    ax.set_xticks(x)
    ax.set_xticklabels([f"{c}\n(n={by_key[(c, 'O2')]['n_active']})" for c in CFG_ORDER], fontsize=8.5)
    ax.set_ylabel("Part des tirs actifs (%) [hors WBR]")
    ax.set_ylim(0, 102)
    ax.set_title("Répartition des issues SWIFI sur ATmega328P (-O2, faute TMR latente corrigée)")
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.16), ncol=3, fontsize=8, frameon=False)
    ax.grid(axis="y", linestyle="--", alpha=0.3)
    fig.tight_layout()
    fig.savefig(FIG_DIR / "fig2_swifi_outcomes.png", bbox_inches="tight")
    plt.close(fig)

    # --- Figure 3 : Empreinte Flash & SRAM (STAT + STK) sur SWIFI=OFF ---
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(10.2, 4.4), dpi=300)
    w = 0.36
    flash_os = [int(by_key[(c, "Os")]["flash_bytes"]) for c in CFG_ORDER]
    flash_o2 = [int(by_key[(c, "O2")]["flash_bytes"]) for c in CFG_ORDER]
    ax1.bar(x - w / 2, flash_os, width=w, color="#3b82f6", label="-Os")
    ax1.bar(x + w / 2, flash_o2, width=w, color="#ef4444", label="-O2")
    ax1.set_xticks(x)
    ax1.set_xticklabels(CFG_ORDER, fontsize=8.5)
    ax1.set_ylabel("Flash utilisée (octets / 32 768)")
    ax1.set_title("Empreinte Flash (SWIFI=OFF)")
    ax1.grid(axis="y", linestyle="--", alpha=0.3)
    ax1.legend(frameon=True)

    stat_os = np.array([int(by_key[(c, "Os")]["hw_stat_bytes"]) for c in CFG_ORDER])
    stk_os = np.array([int(by_key[(c, "Os")]["hw_stk_bytes"]) for c in CFG_ORDER])
    stat_o2 = np.array([int(by_key[(c, "O2")]["hw_stat_bytes"]) for c in CFG_ORDER])
    stk_o2 = np.array([int(by_key[(c, "O2")]["hw_stk_bytes"]) for c in CFG_ORDER])
    ax2.bar(x - w / 2, stat_os, width=w, color="#1d4ed8", label="STAT (-Os)")
    ax2.bar(x - w / 2, stk_os, bottom=stat_os, width=w, color="#93c5fd", label="STK (-Os)")
    ax2.bar(x + w / 2, stat_o2, width=w, color="#b91c1c", label="STAT (-O2)")
    ax2.bar(x + w / 2, stk_o2, bottom=stat_o2, width=w, color="#fca5a5", label="STK (-O2)")
    ax2.set_xticks(x)
    ax2.set_xticklabels(CFG_ORDER, fontsize=8.5)
    ax2.set_ylabel("SRAM totale STAT+STK (octets / 2 048)")
    ax2.set_title("SRAM statique + pic de pile .init3 (SWIFI=OFF)")
    ax2.grid(axis="y", linestyle="--", alpha=0.3)
    ax2.legend(fontsize=7.5, ncol=2, frameon=True)

    fig.tight_layout()
    fig.savefig(FIG_DIR / "fig3_memory_footprint.png")
    plt.close(fig)
    print(f"Figures générées dans {FIG_DIR}")


def main() -> None:
    size_rows = [r for r in read_csv_rows(SIZE_CSV) if r.get("swifi_state") == "OFF"]
    wcet_rows = read_csv_rows(WCET_CSV)

    swifi_o2 = read_csv_rows(SWIFI_O2_CSV) if SWIFI_O2_CSV.is_file() else []
    swifi_os = read_csv_rows(SWIFI_OS_CSV) if SWIFI_OS_CSV.is_file() else []
    if not swifi_o2 or not swifi_os:
        missing = []
        if not swifi_o2:
            missing.append(SWIFI_O2_CSV.name)
        if not swifi_os:
            missing.append(SWIFI_OS_CSV.name)
        sys.exit(f"Erreur : fichier(s) SWIFI manquant(s) : {', '.join(missing)}")

    check_os_vs_o2(swifi_o2, swifi_os)

    size_map = {(r["cfg"], r["opt"]): r for r in size_rows}
    wcet_map = {(r["cfg"], r["opt"]): r for r in wcet_rows}

    all_swifi = swifi_o2 + swifi_os
    grp_cfg_opt: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
    grp_detail: dict[tuple[str, str, str], Counter[str]] = defaultdict(Counter)
    t1_max_map: dict[tuple[str, str], int] = defaultdict(int)
    stk_max_map: dict[tuple[str, str], int] = defaultdict(int)

    for r in all_swifi:
        oc = reclassify_row(r)
        key = (r["cfg"], r["opt"])
        grp_detail[(r["cfg"], r["opt"], r["fault_type"])][oc] += 1
        if r["fault_type"] == "SEU_WBR":
            grp_cfg_opt[key]["wbr"] += 1
        else:
            grp_cfg_opt[key][oc] += 1
        if r.get("t1_us"):
            t1_max_map[key] = max(t1_max_map[key], int(r["t1_us"]))
        if r.get("stk_bytes"):
            stk_max_map[key] = max(stk_max_map[key], int(r["stk_bytes"]))

    master_rows: list[dict[str, object]] = []
    print("\n" + "=" * 102)
    print(f"{'CFG':<4} {'OPT':<3} | {'FLASH':>6} {'STAT':>4} {'STK':>3} {'WCET':>6} {'CPU%':>5} | {'ACT':>3} {'CORR':>4} {'SAFE':>4} {'MLAT':>4} {'MOBS':>4} {'GLIT':>4} {'SIL':>3} | {'OBS%':>6} {'REAL%':>6}")
    print("-" * 102)

    for cfg in CFG_ORDER:
        for opt in OPT_ORDER:
            s = size_map[(cfg, opt)]
            w = wcet_map[(cfg, opt)]
            c = grp_cfg_opt[(cfg, opt)]

            corr_valid = c["CORRECTED_FAIL_OP"]
            safe = c["DETECTED_FAIL_SAFE"]
            misc_lat = c["MISCORRECTED_LATENT"]
            misc_obs = c["MISCORRECTED_SDC"]
            glitch = c["SILENT_PWM_GLITCH"]
            sil = c["SILENT_NO_PWM_IMPACT"]
            wbr = c["wbr"]
            n_act = corr_valid + safe + misc_lat + misc_obs + glitch + sil

            obs_pct = round((corr_valid + misc_lat + safe) / n_act * 100.0, 2) if n_act else 0.0
            real_pct = round((corr_valid + safe) / n_act * 100.0, 2) if n_act else 0.0

            row: dict[str, object] = {
                "cfg": cfg,
                "opt": opt,
                "flash_bytes": int(s["flash_used_bytes"]),
                "data_off_bytes": int(s["data_bytes"]),
                "bss_bytes": int(s["bss_bytes"]),
                "hw_stat_bytes": int(w["hw_stat_bytes"]),
                "hw_stk_bytes": int(w["hw_stk_peak_bytes"]),
                "hw_free_bytes": int(w["hw_free_min_bytes"]),
                "wcet_hw_us": int(w["wcet_hw_us"]),
                "cpu_load_pct": float(w["cpu_load_pct"]),
                "swifi_t1_max_us": t1_max_map[(cfg, opt)],
                "swifi_stk_max_bytes": stk_max_map[(cfg, opt)],
                "n_active": n_act,
                "n_wbr": wbr,
                "corr_valid": corr_valid,
                "safe": safe,
                "misc_latent": misc_lat,
                "misc_obs": misc_obs,
                "glitch": glitch,
                "sil": sil,
                "obs_safe_or_corr_pct": obs_pct,
                "true_safe_or_corr_pct": real_pct,
            }
            master_rows.append(row)
            print(
                f"{cfg:<4} -{opt:<2} | {row['flash_bytes']:>5}o {row['hw_stat_bytes']:>3}o {row['hw_stk_bytes']:>2}o "
                f"{row['wcet_hw_us']:>4}us {row['cpu_load_pct']:>4.2f}% | {n_act:>3} {corr_valid:>4} {safe:>4} "
                f"{misc_lat:>4} {misc_obs:>4} {glitch:>4} {sil:>3} | {obs_pct:>5.2f}% {real_pct:>5.2f}%"
            )
    print("=" * 102)

    with OUT_MASTER_CSV.open("w", newline="", encoding="utf-8") as f:
        wr = csv.DictWriter(f, fieldnames=list(master_rows[0].keys()))
        wr.writeheader()
        wr.writerows(master_rows)

    detail_out: list[dict[str, object]] = []
    outcomes = [
        "CORRECTED_FAIL_OP", "DETECTED_FAIL_SAFE", "MISCORRECTED_LATENT",
        "MISCORRECTED_SDC", "SILENT_PWM_GLITCH", "SILENT_NO_PWM_IMPACT", "MASKED_WBR",
    ]
    for cfg in CFG_ORDER:
        for opt in OPT_ORDER:
            for ftype in ("SEU", "SEU_WBR", "DBL_INTRA", "DBL_INTER"):
                cnt = grp_detail.get((cfg, opt, ftype))
                if not cnt:
                    continue
                drow: dict[str, object] = {"cfg": cfg, "opt": opt, "fault_type": ftype, "n_total": sum(cnt.values())}
                for oc in outcomes:
                    drow[oc] = cnt[oc]
                detail_out.append(drow)

    with OUT_SWIFI_CSV.open("w", newline="", encoding="utf-8") as f:
        wr = csv.DictWriter(f, fieldnames=list(detail_out[0].keys()))
        wr.writeheader()
        wr.writerows(detail_out)

    print(f"Exports CSV : {OUT_MASTER_CSV.name} + {OUT_SWIFI_CSV.name}")
    generate_figures(master_rows)


if __name__ == "__main__":
    main()