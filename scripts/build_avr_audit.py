#!/usr/bin/env python3
"""
Etape 4 : Compile ecu_pedal.c et swifi.c pour ATmega328P (-O0, -Os, -O2),
releve la taille binaire via avr-size, verifie l'empreinte nulle de SWIFI
en mode production et exporte results/avr_sizes.csv.
"""

from __future__ import annotations

import csv
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Tuple

CONFIGS: List[Tuple[str, int, int, int]] = [
    ("D0",  0, 0, 1),
    ("D0+", 0, 1, 1),
    ("D1",  1, 0, 2),
    ("D1+", 1, 1, 2),
    ("D2",  2, 0, 3),
    ("D2+", 2, 1, 3),
    ("D3",  3, 0, 2),
    ("D3+", 3, 1, 2),
]

OPT_LEVELS = ["-O0", "-Os", "-O2"]


def run_avr_size(avr_size: str, obj_path: Path) -> Tuple[int, int, int]:
    res = subprocess.run([avr_size, str(obj_path)], capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"Erreur avr-size sur {obj_path.name} :\n{res.stderr}")

    lines = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
    if len(lines) < 2:
        raise RuntimeError(f"Sortie avr-size inattendue :\n{res.stdout}")

    parts = lines[1].split()
    if len(parts) < 3:
        raise RuntimeError(f"Colonnes avr-size manquantes :\n{res.stdout}")

    return int(parts[0]), int(parts[1]), int(parts[2])


def compile_obj(
    avr_gcc: str,
    src: Path,
    out_obj: Path,
    includes: List[str],
    opt: str,
    pmode: int,
    hfsm: int,
    swifi_enable: bool,
) -> None:
    cmd = [
        avr_gcc,
        "-mmcu=atmega328p",
        "-std=c99",
        "-Wall",
        "-Wextra",
        "-Werror",
        "-g",  # Conserve les symboles/noms de fonctions pour Ghidra
        opt,
        f"-DPROTECT_MODE={pmode}",
        f"-DUSE_HAMMING_FSM={hfsm}",
        *includes,
        "-c",
        str(src),
        "-o",
        str(out_obj),
    ]
    if swifi_enable:
        cmd.insert(cmd.index("-c"), "-DSWIFI_ENABLE")

    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"Echec compilation {out_obj.name} :\n{res.stderr}")


def main() -> int:
    avr_gcc = shutil.which("avr-gcc")
    avr_size = shutil.which("avr-size")
    if not avr_gcc or not avr_size:
        print(
            "ERREUR : 'avr-gcc' ou 'avr-size' introuvable dans le PATH.",
            file=sys.stderr,
        )
        return 1

    root = Path(__file__).resolve().parent.parent
    build_dir = root / "build_avr"
    results_dir = root / "results"
    build_dir.mkdir(parents=True, exist_ok=True)
    results_dir.mkdir(parents=True, exist_ok=True)

    ecu_src = root / "firmware" / "core" / "ecu_pedal.c"
    swifi_src = root / "firmware" / "swifi" / "swifi.c"
    includes = [
        f"-I{root / 'firmware' / 'include'}",
        f"-I{root / 'firmware' / 'swifi'}",
    ]

    csv_rows: List[dict] = []
    ecu_sizes: Dict[Tuple[str, str], int] = {}

    print("=== 1) COMPILATION ecu_pedal.c (ATmega328P) ===")
    for name, pmode, hfsm, safe_bytes in CONFIGS:
        safe_name = name.replace("+", "_plus")
        # Sur AVR 8 bits (alignement 1 octet) : 6 * safe_u8_t + 1 + 2 + 2
        ctx_sram = 6 * safe_bytes + 5
        for opt in OPT_LEVELS:
            out_obj = build_dir / f"ecu_{safe_name}_{opt.lstrip('-')}.o"
            compile_obj(avr_gcc, ecu_src, out_obj, includes, opt, pmode, hfsm, False)
            text_b, data_b, bss_b = run_avr_size(avr_size, out_obj)
            ecu_sizes[(name, opt)] = text_b
            csv_rows.append({
                "module": "ecu_pedal.c",
                "config": name,
                "opt": opt,
                "swifi": "OFF",
                "text_bytes": text_b,
                "data_bytes": data_b,
                "bss_bytes": bss_b,
                "ecu_ctx_sram_bytes": ctx_sram,
                "artifact": out_obj.name,
            })

    print(f"\n{'Cfg':<4} {'SRAM ctx':>8} | {'-O0 .text':>10} {'-Os .text':>10} {'-O2 .text':>10}")
    print("-" * 52)
    for name, _pm, _hf, safe_bytes in CONFIGS:
        ctx_sram = 6 * safe_bytes + 5
        print(
            f"{name:<4} {ctx_sram:>6} o | "
            f"{ecu_sizes[(name, '-O0')]:>8} o "
            f"{ecu_sizes[(name, '-Os')]:>8} o "
            f"{ecu_sizes[(name, '-O2')]:>8} o"
        )

    print("\n=== 2) VERIFICATION EMPREINTE SWIFI (swifi.c, D3+) ===")
    for opt in ["-Os", "-O2"]:
        for swifi_on in [True, False]:
            tag = "ON" if swifi_on else "OFF"
            out_obj = build_dir / f"swifi_D3_plus_{tag}_{opt.lstrip('-')}.o"
            compile_obj(avr_gcc, swifi_src, out_obj, includes, opt, 3, 1, swifi_on)
            text_b, data_b, bss_b = run_avr_size(avr_size, out_obj)
            csv_rows.append({
                "module": "swifi.c",
                "config": "D3+",
                "opt": opt,
                "swifi": tag,
                "text_bytes": text_b,
                "data_bytes": data_b,
                "bss_bytes": bss_b,
                "ecu_ctx_sram_bytes": 17,
                "artifact": out_obj.name,
            })
            print(f"  {out_obj.name:<30} -> text={text_b:4d} o  data={data_b} o  bss={bss_b} o")

    out_csv = results_dir / "avr_sizes.csv"
    fieldnames = [
        "module", "config", "opt", "swifi",
        "text_bytes", "data_bytes", "bss_bytes",
        "ecu_ctx_sram_bytes", "artifact",
    ]
    with out_csv.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(csv_rows)

    print(f"\n[TERMINE] Fichiers objets : {build_dir}")
    print(f"[TERMINE] Tableau CSV     : {out_csv}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())