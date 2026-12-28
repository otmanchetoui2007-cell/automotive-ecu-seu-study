import os
import numpy as np
import matplotlib.pyplot as plt

OUT_PATH = "figures/heatmap_mbu_var_matrix.png"
os.makedirs(os.path.dirname(OUT_PATH) or ".", exist_ok=True)

plt.rcParams["font.family"] = "DejaVu Sans"

configs = ["D0", "D0+", "D1", "D1+", "D2", "D2+", "D3", "D3+"]
variables = [
    "safety_state",
    "pedal_pct_ch1",
    "pedal_pct_ch2_corr",
    "cmd_pwm",
    "fault_debounce_cnt",
    "dtc_flags",
]
denoms = np.array([112, 112, 480, 480, 1104, 1104, 480, 480])

counts = np.array([
    [1,  0, 0, 91,  1,  0],  # D0
    [0,  0, 0, 91,  1,  0],  # D0+
    [1,  0, 0, 25,  2,  0],  # D1
    [0,  0, 0, 25,  2,  0],  # D1+
    [18, 0, 0, 96, 48, 93],  # D2
    [0,  0, 0, 96, 48, 93],  # D2+
    [0,  0, 0,  0,  0,  0],  # D3
    [0,  0, 0,  0,  0,  0],  # D3+
], dtype=int)

# Contrôle de cohérence avec les totaux de la section IV-C
expected_totals = {
    "D0": 93, "D0+": 92, "D1": 28, "D1+": 27,
    "D2": 255, "D2+": 237, "D3": 0, "D3+": 0,
}
for cfg, row in zip(configs, counts):
    assert row.sum() == expected_totals[cfg], f"Somme invalide pour {cfg}"

pct = counts / denoms[:, None] * 100.0

fig, ax = plt.subplots(figsize=(8.8, 3.85))
im = ax.imshow(pct, cmap="YlOrRd", aspect="auto", vmin=0, vmax=82)

ax.set_xticks(np.arange(len(variables)))
ax.set_xticklabels(variables, rotation=22, ha="right", fontsize=8.8)
ax.set_yticks(np.arange(len(configs)))
ax.set_yticklabels(configs, fontweight="bold", fontsize=9)

for i in range(len(configs)):
    for j in range(len(variables)):
        val = pct[i, j]
        c, d = counts[i, j], denoms[i]
        val_str = f"{val:.2f}".replace(".", ",") + " %"
        color = "white" if val > 45 else "black"
        ax.text(j, i, f"{val_str}\n({c}/{d})", ha="center", va="center", fontsize=7.6, color=color)

ax.set_xticks(np.arange(-0.5, len(variables), 1), minor=True)
ax.set_yticks(np.arange(-0.5, len(configs), 1), minor=True)
ax.grid(which="minor", color="white", linestyle="-", linewidth=1.2)
ax.tick_params(which="minor", bottom=False, left=False)

cbar = fig.colorbar(im, ax=ax, pad=0.02, fraction=0.032)
cbar.set_label("Taux d'échecs dangereux (%)", fontsize=9)
cbar.ax.tick_params(labelsize=8.5)

fig.tight_layout()
fig.savefig(OUT_PATH, dpi=300, bbox_inches="tight", pad_inches=0.06)
plt.close(fig)
print(f"OK -> {OUT_PATH}")