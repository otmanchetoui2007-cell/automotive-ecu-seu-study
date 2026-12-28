#!/usr/bin/env python3
"""
Automatisation de la campagne SIL (SEU / MBU) pour l'ECU pedale Drive-by-Wire.
Compile les 8 variantes (D0..D3 x FSM simple/Hamming D+), execute sil_harness,
calcule les metriques DC (ISO 26262-like) et genere 4 graphiques/heatmaps PNG.

Dependances : pip install numpy matplotlib
"""

from __future__ import annotations

import argparse
import csv
import os
import shutil
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Dict, List, Tuple

import matplotlib

matplotlib.use("Agg")  # Rendu sans fenetre GUI (fiable sous Windows/PowerShell)
import matplotlib.pyplot as plt
from matplotlib.colors import BoundaryNorm, ListedColormap
from matplotlib.patches import Patch
import numpy as np

# 8 configurations compilees : (nom affiche, PROTECT_MODE, USE_HAMMING_FSM, nb_bits/var)
CONFIGS: List[Tuple[str, int, int, int]] = [
    ("D0",  0, 0,  8),
    ("D0+", 0, 1,  8),
    ("D1",  1, 0, 16),
    ("D1+", 1, 1, 16),
    ("D2",  2, 0, 24),
    ("D2+", 2, 1, 24),
    ("D3",  3, 0, 16),
    ("D3+", 3, 1, 16),
]

SCENARIOS = ["IDLE", "CRUISE50", "FAULT_BYPASS", "DEBOUNCE_WINDOW"]

VAR_NAMES = [
    "safety_state",
    "pedal_pct_ch1",
    "pedal_pct_ch2_corr",
    "cmd_pwm",
    "fault_debounce_cnt",
    "dtc_flags",
]

# Ordre de gravite pour les heatmaps bit-a-bit (pire cas entre les 4 scenarios)
OUTCOME_SEVERITY = {
    "MASKED":        0,
    "CORRECTED":     1,
    "DETECTED_SAFE": 2,
    "SILENT_BENIGN": 3,
    "SILENT_HAZARD": 4,
    "MISCORRECTED":  5,
}

OUTCOME_LABELS = [
    ("N/A (hors taille)", "#F8FAFC"),
    ("MASKED",            "#CBD5E1"),
    ("CORRECTED (D2/D3)", "#16A34A"),
    ("DETECTED_SAFE",     "#2563EB"),
    ("SILENT_BENIGN",     "#F59E0B"),
    ("SILENT_HAZARD",     "#DC2626"),
    ("MISCORRECTED",      "#7E22CE"),
]


def config_label(protect_mode: int, hamming_fsm: int) -> str:
    base = f"D{protect_mode}"
    return f"{base}+" if hamming_fsm == 1 else base


def compile_and_run(
    root: Path,
    build_dir: Path,
    raw_dir: Path,
    fault_mode: str,
    skip_compile: bool,
) -> Path:
    gcc = shutil.which("gcc")
    if gcc is None:
        raise RuntimeError("Compilateur 'gcc' introuvable dans le PATH.")

    build_dir.mkdir(parents=True, exist_ok=True)
    raw_dir.mkdir(parents=True, exist_ok=True)

    exe_ext = ".exe" if os.name == "nt" else ""
    srcs = [
        str(root / "firmware" / "core" / "ecu_pedal.c"),
        str(root / "firmware" / "swifi" / "swifi.c"),
        str(root / "host_sil" / "sil_harness.c"),
    ]
    includes = [
        f"-I{root / 'firmware' / 'include'}",
        f"-I{root / 'firmware' / 'swifi'}",
    ]

    merged_csv = raw_dir / "campaign_all.csv"
    header_written = False
    fieldnames: List[str] = []

    with merged_csv.open("w", newline="", encoding="utf-8") as fout:
        writer = None
        for name, pmode, hfsm, _nbits in CONFIGS:
            safe_name = name.replace("+", "_plus")
            exe_path = build_dir / f"sil_{safe_name}{exe_ext}"

            if not skip_compile:
                cmd = [
                    gcc,
                    "-std=c99",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-O2",
                    "-DSWIFI_ENABLE",
                    f"-DPROTECT_MODE={pmode}",
                    f"-DUSE_HAMMING_FSM={hfsm}",
                    *includes,
                    *srcs,
                    "-o",
                    str(exe_path),
                ]
                res = subprocess.run(cmd, capture_output=True, text=True)
                if res.returncode != 0:
                    print(res.stderr, file=sys.stderr)
                    raise RuntimeError(f"Echec compilation pour {name}")
                print(f"[BUILD OK] {name:<3s} -> {exe_path.name}")

            if not exe_path.exists():
                raise FileNotFoundError(f"Binaire absent : {exe_path}")

            cfg_csv = raw_dir / f"sil_{safe_name}.csv"
            run_cmd = [
                str(exe_path),
                "--scenario", "all",
                "--fault", fault_mode,
                "--out", str(cfg_csv),
            ]
            run_res = subprocess.run(run_cmd, capture_output=True, text=True)
            if run_res.returncode != 0:
                print(run_res.stderr, file=sys.stderr)
                raise RuntimeError(f"Echec execution pour {name}")

            with cfg_csv.open("r", newline="", encoding="utf-8") as fin:
                reader = csv.DictReader(fin)
                if not header_written:
                    fieldnames = list(reader.fieldnames or [])
                    writer = csv.DictWriter(fout, fieldnames=fieldnames)
                    writer.writeheader()
                    header_written = True
                count = 0
                assert writer is not None
                for row in reader:
                    writer.writerow(row)
                    count += 1
            print(f"[RUN OK]   {name:<3s} -> {count} tirs enregistres")

    return merged_csv


def compute_metrics(rows: List[dict], out_csv: Path) -> Dict[Tuple[str, str], dict]:
    grouped: Dict[Tuple[str, str], Counter] = defaultdict(Counter)
    for r in rows:
        cfg = config_label(int(r["protect_mode"]), int(r["hamming_fsm"]))
        key = (cfg, r["fault_type"])
        grouped[key][r["outcome_name"]] += 1

    stats: Dict[Tuple[str, str], dict] = {}
    summary_fields = [
        "config", "fault_type", "total",
        "MASKED", "CORRECTED", "DETECTED_SAFE",
        "SILENT_BENIGN", "SILENT_HAZARD", "MISCORRECTED",
        "DC_total_pct", "DC_eff_pct", "DC_safety_pct", "Hazard_pct",
    ]

    with out_csv.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=summary_fields)
        writer.writeheader()

        for ftype in ["SEU", "MBU"]:
            print(f"\n=== SYNTHESE METRIQUES ({ftype}) ===")
            print(
                f"{'Cfg':<4} {'Total':>6} {'Mask':>5} {'Corr':>5} {'DetS':>5} "
                f"{'Benig':>5} {'Haz':>5} {'MisC':>5} | {'DC_tot':>6} {'DC_eff':>6} "
                f"{'DC_saf':>6} {'Haz%':>6}"
            )
            print("-" * 82)

            for name, _pm, _hf, _nb in CONFIGS:
                cnt = grouped.get((name, ftype))
                if not cnt:
                    continue
                total = sum(cnt.values())
                masked = cnt["MASKED"]
                corr = cnt["CORRECTED"]
                dets = cnt["DETECTED_SAFE"]
                ben = cnt["SILENT_BENIGN"]
                haz = cnt["SILENT_HAZARD"]
                misc = cnt["MISCORRECTED"]

                prot = corr + dets
                eff = total - masked
                safety_denom = prot + haz + misc

                dc_tot = (100.0 * prot / total) if total > 0 else 0.0
                dc_eff = (100.0 * prot / eff) if eff > 0 else 100.0
                dc_saf = (100.0 * prot / safety_denom) if safety_denom > 0 else 100.0
                haz_pct = (100.0 * (haz + misc) / total) if total > 0 else 0.0

                row_out = {
                    "config": name,
                    "fault_type": ftype,
                    "total": total,
                    "MASKED": masked,
                    "CORRECTED": corr,
                    "DETECTED_SAFE": dets,
                    "SILENT_BENIGN": ben,
                    "SILENT_HAZARD": haz,
                    "MISCORRECTED": misc,
                    "DC_total_pct": f"{dc_tot:.2f}",
                    "DC_eff_pct": f"{dc_eff:.2f}",
                    "DC_safety_pct": f"{dc_saf:.2f}",
                    "Hazard_pct": f"{haz_pct:.2f}",
                }
                stats[(name, ftype)] = {
                    "total": total, "MASKED": masked, "CORRECTED": corr,
                    "DETECTED_SAFE": dets, "SILENT_BENIGN": ben,
                    "SILENT_HAZARD": haz, "MISCORRECTED": misc,
                    "DC_total": dc_tot, "DC_eff": dc_eff,
                    "DC_safety": dc_saf, "Hazard": haz_pct,
                }
                writer.writerow(row_out)

                print(
                    f"{name:<4} {total:>6} {masked:>5} {corr:>5} {dets:>5} "
                    f"{ben:>5} {haz:>5} {misc:>5} | {dc_tot:>5.1f}% {dc_eff:>5.1f}% "
                    f"{dc_saf:>5.1f}% {haz_pct:>5.1f}%"
                )

    return stats


def plot_seu_bit_heatmap(rows: List[dict], out_path: Path) -> None:
    """Heatmap pire cas (6 variables x 24 bits) pour les 8 configs en mode SEU."""
    cmap = ListedColormap([c for _lbl, c in OUTCOME_LABELS])
    norm = BoundaryNorm(np.arange(-1.5, 6.0, 1.0), cmap.N)

    # Grille initiale (-1 = hors taille pour cette strategie)
    grids: Dict[str, np.ndarray] = {}
    for name, _pm, _hf, nbits in CONFIGS:
        g = np.full((len(VAR_NAMES), 24), -1, dtype=int)
        g[:, :nbits] = 0  # Par defaut MASKED dans la taille valide
        grids[name] = g

    for r in rows:
        if r["fault_type"] != "SEU":
            continue
        cfg = config_label(int(r["protect_mode"]), int(r["hamming_fsm"]))
        v = int(r["var_id"])
        bit_idx = int(r["byte1"]) * 8 + int(r["bit1"])
        sev = OUTCOME_SEVERITY[r["outcome_name"]]
        if sev > grids[cfg][v, bit_idx]:
            grids[cfg][v, bit_idx] = sev

    fig, axes = plt.subplots(4, 2, figsize=(15, 11), sharex=True, sharey=True)
    for ax, (name, _pm, _hf, nbits) in zip(axes.flat, CONFIGS):
        ax.imshow(grids[name], cmap=cmap, norm=norm, aspect="auto", interpolation="nearest")
        ax.set_title(f"{name} ({nbits} bits / variable)", fontsize=11, fontweight="bold")
        ax.set_yticks(range(len(VAR_NAMES)))
        ax.set_yticklabels(VAR_NAMES, fontsize=8)
        ax.set_xticks([0, 7, 8, 15, 16, 23])
        ax.set_xticklabels(["o0.b0", "o0.b7", "o1.b0", "o1.b7", "o2.b0", "o2.b7"], fontsize=7.5)
        ax.axvline(7.5, color="#334155", linewidth=1.0, linestyle="--")
        ax.axvline(15.5, color="#334155", linewidth=1.0, linestyle="--")
        # Quadrillage leger par cellule
        ax.set_xticks(np.arange(-0.5, 24, 1), minor=True)
        ax.set_yticks(np.arange(-0.5, len(VAR_NAMES), 1), minor=True)
        ax.grid(which="minor", color="#FFFFFF", linewidth=0.6)
        ax.tick_params(which="minor", bottom=False, left=False)

    legend_handles = [Patch(facecolor=col, edgecolor="#64748B", label=lbl) for lbl, col in OUTCOME_LABELS]
    fig.legend(
        handles=legend_handles,
        loc="lower center",
        ncol=len(OUTCOME_LABELS),
        frameon=True,
        fontsize=8.5,
        bbox_to_anchor=(0.5, 0.01),
    )
    fig.suptitle(
        "Sensibilite SRAM bit-a-bit — SEU 1 bit (pire cas sur les 4 scenarios)",
        fontsize=14, fontweight="bold", y=0.97,
    )
    fig.tight_layout(rect=[0.0, 0.05, 1.0, 0.94])
    fig.savefig(out_path, dpi=180)
    plt.close(fig)


def plot_mbu_hazard_heatmap(rows: List[dict], out_path: Path) -> None:
    """Taux d'echecs dangereux (SILENT_HAZARD + MISCORRECTED) en MBU 2 bits par variable."""
    cfg_names = [c[0] for c in CONFIGS]
    mat = np.zeros((len(cfg_names), len(VAR_NAMES)), dtype=float)
    totals = np.zeros((len(cfg_names), len(VAR_NAMES)), dtype=int)
    hazards = np.zeros((len(cfg_names), len(VAR_NAMES)), dtype=int)

    cfg_idx = {name: i for i, name in enumerate(cfg_names)}
    for r in rows:
        if r["fault_type"] != "MBU":
            continue
        i = cfg_idx[config_label(int(r["protect_mode"]), int(r["hamming_fsm"]))]
        j = int(r["var_id"])
        totals[i, j] += 1
        if r["outcome_name"] in ("SILENT_HAZARD", "MISCORRECTED"):
            hazards[i, j] += 1

    with np.errstate(divide="ignore", invalid="ignore"):
        mat = np.where(totals > 0, 100.0 * hazards / totals, np.nan)

    fig, ax = plt.subplots(figsize=(10.5, 6.2))
    im = ax.imshow(mat, cmap="YlOrRd", vmin=0.0, vmax=max(25.0, float(np.nanmax(mat))), aspect="auto")
    ax.set_xticks(range(len(VAR_NAMES)))
    ax.set_xticklabels(VAR_NAMES, rotation=20, ha="right", fontsize=9)
    ax.set_yticks(range(len(cfg_names)))
    ax.set_yticklabels(cfg_names, fontsize=9.5, fontweight="bold")

    for i in range(len(cfg_names)):
        for j in range(len(VAR_NAMES)):
            if totals[i, j] > 0:
                val = mat[i, j]
                txt_color = "#FFFFFF" if val >= 15.0 else "#0F172A"
                ax.text(j, i, f"{val:.1f}%\n({hazards[i, j]}/{totals[i, j]})",
                        ha="center", va="center", fontsize=7.5, color=txt_color)

    cbar = fig.colorbar(im, ax=ax, shrink=0.88)
    cbar.set_label("Taux d'echecs dangereux (%)", fontsize=9.5)
    ax.set_title(
        "Vulnerabilite MBU (toutes paires 2 bits) : SILENT_HAZARD + MISCORRECTED",
        fontsize=12.5, fontweight="bold", pad=12,
    )
    fig.tight_layout()
    fig.savefig(out_path, dpi=180)
    plt.close(fig)


def plot_dc_scenario_heatmap(rows: List[dict], out_path: Path) -> None:
    """DC_safety (%) par (Configuration x Scenario) pour SEU et MBU cote a cote."""
    cfg_names = [c[0] for c in CONFIGS]
    cfg_idx = {name: i for i, name in enumerate(cfg_names)}
    sc_idx = {s: j for j, s in enumerate(SCENARIOS)}

    fig, axes = plt.subplots(1, 2, figsize=(13.5, 5.8), sharey=True)

    for ax, ftype in zip(axes, ["SEU", "MBU"]):
        prot = np.zeros((len(cfg_names), len(SCENARIOS)), dtype=int)
        denom = np.zeros((len(cfg_names), len(SCENARIOS)), dtype=int)

        for r in rows:
            if r["fault_type"] != ftype:
                continue
            i = cfg_idx[config_label(int(r["protect_mode"]), int(r["hamming_fsm"]))]
            j = sc_idx[r["scenario_name"]]
            out_n = r["outcome_name"]
            if out_n in ("CORRECTED", "DETECTED_SAFE"):
                prot[i, j] += 1
                denom[i, j] += 1
            elif out_n in ("SILENT_HAZARD", "MISCORRECTED"):
                denom[i, j] += 1

        mat = np.where(denom > 0, 100.0 * prot / np.maximum(denom, 1), 100.0)
        im = ax.imshow(mat, cmap="RdYlGn", vmin=0.0, vmax=100.0, aspect="auto")
        ax.set_title(f"DC_safety (%) — {ftype}", fontsize=12, fontweight="bold")
        ax.set_xticks(range(len(SCENARIOS)))
        ax.set_xticklabels(SCENARIOS, rotation=18, ha="right", fontsize=8.5)
        ax.set_yticks(range(len(cfg_names)))
        ax.set_yticklabels(cfg_names, fontsize=9.5, fontweight="bold")

        for i in range(len(cfg_names)):
            for j in range(len(SCENARIOS)):
                val = mat[i, j]
                txt_col = "#0F172A" if (25.0 <= val <= 85.0) else "#FFFFFF"
                lbl = f"{val:.1f}%" if denom[i, j] > 0 else "N/D"
                ax.text(j, i, lbl, ha="center", va="center", fontsize=8.5,
                        fontweight="bold", color=txt_col)

    cbar = fig.colorbar(im, ax=axes.ravel().tolist(), shrink=0.85, pad=0.02)
    cbar.set_label("DC_safety = (Corr + DetSafe) / (Corr + DetSafe + Hazard + MisCorr) (%)", fontsize=9)
    fig.suptitle(
        "Couverture Diagnostique de Surete (DC_safety) par Strategie et Scenario",
        fontsize=13.5, fontweight="bold", y=0.98,
    )
    fig.subplots_adjust(left=0.07, right=0.88, bottom=0.17, top=0.86, wspace=0.12)
    fig.savefig(out_path, dpi=180)
    plt.close(fig)


def plot_outcome_breakdown(stats: Dict[Tuple[str, str], dict], out_path: Path) -> None:
    """Diagramme en barres empilees des 6 classes de resultat (SEU vs MBU)."""
    cfg_names = [c[0] for c in CONFIGS]
    order = [
        ("CORRECTED",     "#16A34A"),
        ("DETECTED_SAFE", "#2563EB"),
        ("MASKED",        "#CBD5E1"),
        ("SILENT_BENIGN", "#F59E0B"),
        ("SILENT_HAZARD", "#DC2626"),
        ("MISCORRECTED",  "#7E22CE"),
    ]

    fig, axes = plt.subplots(1, 2, figsize=(13.5, 5.4), sharey=True)
    x = np.arange(len(cfg_names))

    for ax, ftype in zip(axes, ["SEU", "MBU"]):
        bottoms = np.zeros(len(cfg_names), dtype=float)
        has_data = any((n, ftype) in stats for n in cfg_names)
        if not has_data:
            ax.set_title(f"{ftype} (aucune donnee)")
            continue

        for key, color in order:
            vals = []
            for n in cfg_names:
                s = stats.get((n, ftype))
                if not s or s["total"] == 0:
                    vals.append(0.0)
                else:
                    vals.append(100.0 * s[key] / s["total"])
            arr = np.array(vals)
            ax.bar(x, arr, bottom=bottoms, color=color, edgecolor="#FFFFFF",
                   linewidth=0.5, label=key)
            bottoms += arr

        ax.set_title(f"Repartition des tirs — {ftype} (%)", fontsize=12, fontweight="bold")
        ax.set_xticks(x)
        ax.set_xticklabels(cfg_names, fontsize=9.5, fontweight="bold")
        ax.set_ylim(0, 100)
        ax.grid(axis="y", linestyle="--", alpha=0.35)

    axes[0].set_ylabel("Proportion des tirs (%)", fontsize=10)
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="lower center", ncol=6, fontsize=8.5,
               frameon=True, bbox_to_anchor=(0.5, 0.01))
    fig.suptitle(
        "Comparaison D0..D3+ : repartition complete des issues SEU et MBU",
        fontsize=13.5, fontweight="bold", y=0.97,
    )
    fig.tight_layout(rect=[0.0, 0.07, 1.0, 0.93])
    fig.savefig(out_path, dpi=180)
    plt.close(fig)


def main() -> int:
    parser = argparse.ArgumentParser(description="Campagne SIL SEU/MBU + heatmaps")
    parser.add_argument("--fault", choices=["seu", "mbu", "all"], default="all")
    parser.add_argument("--skip-compile", action="store_true")
    args = parser.parse_args()

    root = Path(__file__).resolve().parent.parent
    build_dir = root / "build_sil"
    results_dir = root / "results"
    raw_dir = results_dir / "raw"
    plots_dir = results_dir / "plots"
    plots_dir.mkdir(parents=True, exist_ok=True)

    merged_csv = compile_and_run(root, build_dir, raw_dir, args.fault, args.skip_compile)

    with merged_csv.open("r", newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    if not rows:
        print("Aucun tir enregistre.", file=sys.stderr)
        return 1

    stats = compute_metrics(rows, results_dir / "summary_metrics.csv")

    if args.fault in ("seu", "all"):
        plot_seu_bit_heatmap(rows, plots_dir / "heatmap_seu_worstcase.png")
    if args.fault in ("mbu", "all"):
        plot_mbu_hazard_heatmap(rows, plots_dir / "heatmap_mbu_var_matrix.png")
    if args.fault == "all":
        plot_dc_scenario_heatmap(rows, plots_dir / "heatmap_dc_matrix.png")
    plot_outcome_breakdown(stats, plots_dir / "bar_outcome_breakdown.png")

    print(f"\n[TERMINE] CSV brut      : {merged_csv}")
    print(f"[TERMINE] Metriques     : {results_dir / 'summary_metrics.csv'}")
    print(f"[TERMINE] Graphiques    : {plots_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())