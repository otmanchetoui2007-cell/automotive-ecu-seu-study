from pathlib import Path
import csv
import numpy as np
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.patches import ConnectionPatch, Rectangle
from matplotlib.ticker import FuncFormatter

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "figures_v2"
OUT_DIR.mkdir(parents=True, exist_ok=True)

# Compatibilite PDF vectoriel IEEE (polices embarquees Type 42)
plt.rcParams.update({
    "pdf.fonttype": 42,
    "ps.fonttype": 42,
    "font.family": "DejaVu Sans",
    "font.size": 9.5,
    "axes.spines.top": False,
    "axes.spines.right": False,
})

CFGS = ["D0", "D0+", "D1", "D1+", "D2", "D2+", "D3", "D3+"]

# Metriques materielles consolidees (Tableau I de l'article, SWIFI=OFF + SWIFI ACT)
METRICS = [
    ("D0",  "Os", 1910, 121, 22, 132, 18.75),
    ("D0",  "O2", 2594, 121, 25, 128, 18.75),
    ("D0+", "Os", 1942, 121, 22, 132, 25.00),
    ("D0+", "O2", 2590, 121, 25, 128, 25.00),
    ("D1",  "Os", 2124, 127, 22, 136, 76.79),
    ("D1",  "O2", 2732, 127, 25, 132, 76.79),
    ("D1+", "Os", 2152, 127, 22, 136, 78.57),
    ("D1+", "O2", 2762, 127, 25, 132, 78.57),
    ("D2",  "Os", 2290, 133, 31, 148, 70.45),
    ("D2",  "O2", 2630, 133, 25, 136, 70.45),
    ("D2+", "Os", 2346, 133, 28, 148, 72.73),
    ("D2+", "O2", 2646, 133, 25, 136, 72.73),
    ("D3",  "Os", 3052, 127, 38, 372, 100.00),
    ("D3",  "O2", 4158, 127, 35, 276, 100.00),
    ("D3+", "Os", 3086, 127, 38, 368, 100.00),
    ("D3+", "O2", 4158, 127, 35, 276, 100.00),
]

def fr_num(val: float, dec: int = 1) -> str:
    return f"{val:.{dec}f}".replace(".", ",")

def save_both(fig: plt.Figure, stem: str) -> None:
    for ext in ("pdf", "png"):
        fig.savefig(OUT_DIR / f"{stem}.{ext}", dpi=300,
                    bbox_inches="tight", pad_inches=0.06)
    plt.close(fig)

def flash_area(flash_bytes: float) -> float:
    return 35.0 + (flash_bytes - 1900.0) * 0.085

# ---------------------------------------------------------------------------
# FIG 1 : Pareto WCET vs couverture reelle REAL (%) + zoom D1-D2+
# ---------------------------------------------------------------------------
def make_fig1() -> None:
    fig, ax = plt.subplots(figsize=(6.2, 4.0))
    c_os, c_o2 = "#2B6CB0", "#C53030"

    for cfg, opt, fl, _, _, wcet, real in METRICS:
        is_os = (opt == "Os")
        ax.scatter(
            wcet, real, s=flash_area(fl),
            marker="s" if is_os else "o",
            color=c_os if is_os else c_o2,
            edgecolors="white", linewidths=0.7, alpha=0.92, zorder=4
        )

    # Etiquettes hors zone zoom
    labels_main = [
        ((128, 18.75), (132, 12.8), "D0 (-O2)", c_o2, "left", "center"),
        ((132, 18.75), (149, 18.75), "D0 (-Os)", c_os, "left", "center"),
        ((128, 25.00), (132, 31.0), "D0+ (-O2)", c_o2, "left", "center"),
        ((132, 25.00), (149, 25.00), "D0+ (-Os)", c_os, "left", "center"),
        ((276, 100.0), (276, 86.0), "D3 / D3+\n(-O2, confondus)", c_o2, "center", "center"),
        ((368, 100.0), (336, 91.5), "D3+ (-Os)", c_os, "right", "center"),
        ((372, 100.0), (368, 84.0), "D3 (-Os)", c_os, "center", "center"),
    ]
    for (x, y), (tx, ty), txt, col, ha, va in labels_main:
        ax.annotate(
            txt, xy=(x, y), xytext=(tx, ty),
            fontsize=8.2, color=col, ha=ha, va=va,
            arrowprops=dict(arrowstyle="-", color=col, lw=0.7),
            zorder=5
        )

    # Cadre zoom sur le cluster D1-D2+
    zx0, zx1, zy0, zy1 = 126.0, 154.0, 68.0, 82.0
    ax.add_patch(Rectangle(
        (zx0, zy0), zx1 - zx0, zy1 - zy0,
        fill=False, edgecolor="#4A5568", linestyle="--", linewidth=0.9, zorder=3
    ))

    axin = ax.inset_axes([0.33, 0.16, 0.42, 0.48])
    for cfg, opt, fl, _, _, wcet, real in METRICS:
        if cfg in ("D1", "D1+", "D2", "D2+"):
            is_os = (opt == "Os")
            axin.scatter(
                wcet, real, s=flash_area(fl) * 0.85,
                marker="s" if is_os else "o",
                color=c_os if is_os else c_o2,
                edgecolors="white", linewidths=0.7, alpha=0.95, zorder=4
            )

    labels_in = [
        ((132, 78.57), (132.0, 79.85), "D1+ (-O2)", c_o2, "center", "bottom"),
        ((132, 76.79), (132.0, 75.50), "D1 (-O2)",  c_o2, "center", "top"),
        ((136, 78.57), (139.2, 79.10), "D1+ (-Os)", c_os, "left",   "center"),
        ((136, 76.79), (139.2, 76.79), "D1 (-Os)",  c_os, "left",   "center"),
        ((136, 72.73), (133.2, 72.73), "D2+ (-O2)", c_o2, "right",  "center"),
        ((136, 70.45), (133.2, 70.45), "D2 (-O2)",  c_o2, "right",  "center"),
        ((148, 72.73), (148.0, 74.10), "D2+ (-Os)", c_os, "center", "bottom"),
        ((148, 70.45), (148.0, 69.20), "D2 (-Os)",  c_os, "center", "top"),
    ]
    for (x, y), (tx, ty), txt, col, ha, va in labels_in:
        axin.annotate(
            txt, xy=(x, y), xytext=(tx, ty),
            fontsize=7.3, color=col, ha=ha, va=va,
            arrowprops=dict(arrowstyle="-", color=col, lw=0.6),
            zorder=5
        )

    axin.set_xlim(125.8, 153.6)
    axin.set_ylim(67.6, 81.6)
    axin.set_xticks([132, 136, 140, 144, 148])
    axin.set_yticks([70, 72, 74, 76, 78, 80])
    axin.tick_params(labelsize=7.5)
    axin.set_title("Zoom : zone D1–D2+", fontsize=8.3, pad=3)
    axin.grid(True, linestyle=":", color="#CBD5E0", linewidth=0.6)
    for sp in ("top", "right", "left", "bottom"):
        axin.spines[sp].set_visible(True)
        axin.spines[sp].set_color("#4A5568")

    for xy_a, xy_b in (((zx1, zy1), (0.0, 1.0)), ((zx1, zy0), (0.0, 0.0))):
        con = ConnectionPatch(
            xyA=xy_a, coordsA="data", axesA=ax,
            xyB=xy_b, coordsB="axes fraction", axesB=axin,
            linestyle="--", linewidth=0.8, color="#4A5568", zorder=2
        )
        fig.add_artist(con)

    ax.set_xlim(118, 386)
    ax.set_ylim(10, 110)
    ax.set_xlabel("WCET matériel mesuré (µs) — budget cycle : 10 000 µs")
    ax.set_ylabel("Couverture réelle REAL (%)")
    ax.grid(True, linestyle=":", color="#CBD5E0", linewidth=0.7)

    handles = [
        Line2D([0], [0], marker="s", color="w", label="-Os (taille)",
               markerfacecolor=c_os, markersize=7.5),
        Line2D([0], [0], marker="o", color="w", label="-O2 (vitesse)",
               markerfacecolor=c_o2, markersize=7.5),
        Line2D([0], [0], marker="o", color="w", label="2 000 o Flash",
               markerfacecolor="#718096", markersize=np.sqrt(flash_area(2000))),
        Line2D([0], [0], marker="o", color="w", label="3 000 o Flash",
               markerfacecolor="#718096", markersize=np.sqrt(flash_area(3000))),
        Line2D([0], [0], marker="o", color="w", label="4 158 o Flash",
               markerfacecolor="#718096", markersize=np.sqrt(flash_area(4158))),
    ]
    ax.legend(
        handles=handles, title="Profil / Empreinte",
        loc="lower right", bbox_to_anchor=(0.99, 0.02),
        fontsize=7.6, title_fontsize=7.8, frameon=True, framealpha=0.95
    )
    save_both(fig, "fig1_pareto_wcet_safety")

# ---------------------------------------------------------------------------
# FIG 2 : Issues SWIFI empilees 100 % (lecture directe swifi_corrected_summary.csv)
# ---------------------------------------------------------------------------
def make_fig2() -> None:
    cols_map = [
        ("CORRECTED_FAIL_OP",    "CORR (corrigé)",     "#2F855A"),
        ("DETECTED_FAIL_SAFE",   "SAFE (repli sûr)",   "#3182CE"),
        ("MISCORRECTED_LATENT",  "MLAT (latent)",      "#DD6B20"),
        ("MISCORRECTED_SDC",     "MOBS (observé)",     "#D69E2E"),
        ("SILENT_PWM_GLITCH",    "GLIT (transitoire)", "#805AD5"),
        ("SILENT_NO_PWM_IMPACT", "SIL (silencieux)",   "#C53030"),
    ]
    agg = {opt: {c: np.zeros(len(cols_map), dtype=int) for c in CFGS} for opt in ("Os", "O2")}

    with (ROOT / "swifi_corrected_summary.csv").open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            if row["fault_type"] == "SEU_WBR":
                continue
            vals = np.array([int(row[k]) for k, _, _ in cols_map], dtype=int)
            agg[row["opt"]][row["cfg"]] += vals

    # Controle 0 divergence entre -Os et -O2
    for c in CFGS:
        if not np.array_equal(agg["Os"][c], agg["O2"][c]):
            raise ValueError(f"Divergence inattendue Os/O2 sur {c}")

    fig, ax = plt.subplots(figsize=(6.2, 3.85))
    x = np.arange(len(CFGS))
    totals = np.array([agg["O2"][c].sum() for c in CFGS], dtype=float)
    bottom = np.zeros(len(CFGS), dtype=float)

    for i, (_, label, color) in enumerate(cols_map):
        heights = np.array([agg["O2"][c][i] for c in CFGS], dtype=float) / totals * 100.0
        ax.bar(x, heights, bottom=bottom, width=0.64, color=color,
               edgecolor="white", linewidth=0.7, label=label)
        for j, h in enumerate(heights):
            if h >= 6.0:
                ax.text(x[j], bottom[j] + h / 2.0, fr_num(h, 1),
                        ha="center", va="center", color="white",
                        fontsize=7.3, fontweight="bold")
        bottom += heights

    ax.set_xticks(x)
    ax.set_xticklabels([f"{c}\n(n={int(n)})" for c, n in zip(CFGS, totals)], fontsize=8.4)
    ax.set_ylim(0, 105)
    ax.set_ylabel("Part des tirs actifs ACT (%)")
    ax.grid(axis="y", linestyle=":", color="#CBD5E0", linewidth=0.7)
    ax.set_axisbelow(True)
    ax.legend(
        loc="lower center", bbox_to_anchor=(0.5, 1.02),
        ncol=3, fontsize=7.8, frameon=False
    )
    save_both(fig, "fig2_swifi_outcomes")

# ---------------------------------------------------------------------------
# FIG 3 : Empreinte Flash (haut) et SRAM STAT+STK (bas)
# ---------------------------------------------------------------------------
def make_fig3() -> None:
    data = {(c, o): (fl, st, sk) for c, o, fl, st, sk, _, _ in METRICS}
    x = np.arange(len(CFGS))
    w = 0.37

    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(6.2, 4.9), sharex=True)

    fl_os = [data[(c, "Os")][0] for c in CFGS]
    fl_o2 = [data[(c, "O2")][0] for c in CFGS]
    b1 = ax1.bar(x - w / 2, fl_os, w, color="#2B6CB0", edgecolor="white", lw=0.6, label="-Os")
    b2 = ax1.bar(x + w / 2, fl_o2, w, color="#C53030", edgecolor="white", lw=0.6, label="-O2")
    for bars in (b1, b2):
        for bar in bars:
            h = bar.get_height()
            ax1.text(bar.get_x() + bar.get_width() / 2, h + 75, f"{int(h)}",
                     ha="center", va="bottom", rotation=90, fontsize=7.0)
    ax1.set_ylabel("Flash (octets)")
    ax1.set_ylim(0, 5200)
    ax1.grid(axis="y", linestyle=":", color="#CBD5E0", linewidth=0.7)
    ax1.set_axisbelow(True)
    ax1.legend(loc="upper left", ncol=2, fontsize=8.0, frameon=True, framealpha=0.95)

    st_os = np.array([data[(c, "Os")][1] for c in CFGS])
    sk_os = np.array([data[(c, "Os")][2] for c in CFGS])
    st_o2 = np.array([data[(c, "O2")][1] for c in CFGS])
    sk_o2 = np.array([data[(c, "O2")][2] for c in CFGS])

    ax2.bar(x - w / 2, st_os, w, color="#2B6CB0", edgecolor="white", lw=0.6, label="STAT (-Os)")
    ax2.bar(x - w / 2, sk_os, w, bottom=st_os, color="#63B3ED", edgecolor="white", lw=0.6, label="STK (-Os)")
    ax2.bar(x + w / 2, st_o2, w, color="#C53030", edgecolor="white", lw=0.6, label="STAT (-O2)")
    ax2.bar(x + w / 2, sk_o2, w, bottom=st_o2, color="#FC8181", edgecolor="white", lw=0.6, label="STK (-O2)")
    for i in range(len(CFGS)):
        t_os = st_os[i] + sk_os[i]
        t_o2 = st_o2[i] + sk_o2[i]
        ax2.text(x[i] - w / 2, t_os + 3.5, f"{int(t_os)}", ha="center", va="bottom", fontsize=7.1)
        ax2.text(x[i] + w / 2, t_o2 + 3.5, f"{int(t_o2)}", ha="center", va="bottom", fontsize=7.1)

    ax2.set_ylabel("SRAM (STAT + STK, o)")
    ax2.set_ylim(0, 225)
    ax2.set_xticks(x)
    ax2.set_xticklabels(CFGS, fontsize=8.8)
    ax2.grid(axis="y", linestyle=":", color="#CBD5E0", linewidth=0.7)
    ax2.set_axisbelow(True)
    ax2.legend(loc="upper center", bbox_to_anchor=(0.5, 0.99), ncol=4,
               fontsize=7.3, frameon=True, framealpha=0.95)

    fig.tight_layout(h_pad=0.8)
    save_both(fig, "fig3_memory_footprint")

# ---------------------------------------------------------------------------
# FIG 4 : SIL PC exhaustif (a) NORMAL k=1..3  (b) D3 vs D3+ sur 4 etats a k=3
# ---------------------------------------------------------------------------
def make_fig4() -> None:
    sil = {}
    with (ROOT / "sil_exhaustive_summary.csv").open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            sil[(row["cfg"], row["state"], int(row["k_bits"]))] = float(row["sdc_pct"])

    fig, (ax1, ax2) = plt.subplots(
        1, 2, figsize=(6.6, 3.65),
        gridspec_kw={"width_ratios": [1.85, 1.0]}
    )

    x = np.arange(len(CFGS))
    w = 0.26
    k_spec = [(1, "#2F855A", "k = 1 bit"), (2, "#2B6CB0", "k = 2 bits"), (3, "#C53030", "k = 3 bits")]
    for idx, (k, col, lab) in enumerate(k_spec):
        vals = [sil[(c, "NORMAL", k)] for c in CFGS]
        bars = ax1.bar(x + (idx - 1) * w, vals, w, color=col, edgecolor="white", lw=0.5, label=lab)
        for bar, v in zip(bars, vals):
            if v > 0:
                ax1.text(bar.get_x() + bar.get_width() / 2, v + 0.45, fr_num(v, 2),
                         ha="center", va="bottom", rotation=90, fontsize=6.8)
    for i, c in enumerate(CFGS):
        if all(sil[(c, "NORMAL", k)] == 0.0 for k in (1, 2, 3)):
            ax1.text(x[i], 0.55, "0,0", ha="center", va="bottom",
                     fontsize=6.9, color="#4A5568")

    ax1.set_xticks(x)
    ax1.set_xticklabels(CFGS, fontsize=8.4)
    ax1.set_ylim(0, 32.0)
    ax1.set_ylabel("SDC silencieux (%)")
    ax1.set_title("(a) STATE_NORMAL (k = 1, 2, 3)", fontsize=9.2, pad=6)
    ax1.grid(axis="y", linestyle=":", color="#CBD5E0", linewidth=0.7)
    ax1.set_axisbelow(True)
    ax1.legend(loc="upper right", fontsize=7.6, frameon=True, framealpha=0.95)

    states = [("INIT", "INIT"), ("NORMAL", "NORM"), ("FAULT", "FAULT"), ("RECOVERY", "RECOV")]
    xs = np.arange(len(states))
    ws = 0.35
    d3_vals = [sil[("D3", s, 3)] for s, _ in states]
    d3p_vals = [sil[("D3+", s, 3)] for s, _ in states]

    b3 = ax2.bar(xs - ws / 2, d3_vals, ws, color="#7B2C2C", edgecolor="white", lw=0.5, label="D3")
    b3p = ax2.bar(xs + ws / 2, d3p_vals, ws, color="#2F855A", edgecolor="white", lw=0.5, label="D3+")
    for bars, vals in ((b3, d3_vals), (b3p, d3p_vals)):
        for bar, v in zip(bars, vals):
            ax2.text(bar.get_x() + bar.get_width() / 2, v + 0.06, fr_num(v, 2),
                     ha="center", va="bottom", fontsize=6.9)

    ax2.set_xticks(xs)
    ax2.set_xticklabels([lab for _, lab in states], fontsize=8.1)
    ax2.set_ylim(0, 3.05)
    ax2.yaxis.set_major_formatter(FuncFormatter(lambda y, _: fr_num(y, 1)))
    ax2.set_title("(b) k = 3 bits (4 états)", fontsize=9.2, pad=6)
    ax2.grid(axis="y", linestyle=":", color="#CBD5E0", linewidth=0.7)
    ax2.set_axisbelow(True)
    ax2.legend(loc="upper right", fontsize=7.6, frameon=True, framealpha=0.95)

    fig.tight_layout(w_pad=1.2)
    save_both(fig, "fig4_sil_exhaustive_sdc")

if __name__ == "__main__":
    make_fig1()
    make_fig2()
    make_fig3()
    make_fig4()
    print(f"OK : 4 PDF + 4 PNG generes dans {OUT_DIR}")