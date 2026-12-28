#!/usr/bin/env python3
"""
Campagne matérielle WCET & SRAM réelle sur ATmega328P (Arduino Uno)
Convertit chaque build .elf (D0..D3+ x -Os/-O2) en .hex, le flashe via avrdude,
capture la télémétrie UART (38400 8N1) et génère wcet_results.csv.

Par défaut : les 16 builds de production (SWIFI=OFF) référencés dans size_elf_real.csv.
Options :
  --port COM3          Port série de l'Arduino Uno (défaut : COM3)
  --baud 38400         Vitesse UART (défaut : 38400)
  --samples 10         Nombre de trames de télémétrie valides par build (défaut : 10)
  --timeout 15         Timeout global de capture par build en secondes (défaut : 15)
  --include-on         Mesure les 32 builds (OFF + ON) au lieu des 16 OFF
  --only D3+ O2        Filtre sur un ou plusieurs tags/configs (ex: --only D3+ O2)
  --dry-run            Vérifie les .elf et simule les commandes sans flasher
"""

from __future__ import annotations

import argparse
import csv
import re
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

try:
    import serial
except ImportError:
    serial = None  # Vérifié au lancement hors --dry-run

# ==============================================================================
# CONFIGURATION
# ==============================================================================
SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent if SCRIPT_DIR.name == "scripts" else SCRIPT_DIR

SIZE_CSV = PROJECT_ROOT / "size_elf_real.csv"
HEX_DIR = PROJECT_ROOT / "build_hex_wcet"
OUT_CSV = PROJECT_ROOT / "wcet_results.csv"

MCU = "atmega328p"
PROGRAMMER = "arduino"
UPLOAD_BAUD = 115200
SRAM_TOTAL_BYTES = 2048
CYCLE_BUDGET_US = 10_000  # 10 ms

BOOT_RE = re.compile(
    r"BOOT\s+MODE=(\d+)\s+DPLUS=(\d+)\s+MCUSR=(0x[0-9A-Fa-f]+)\s+SWIFI=(ON|OFF)"
)
TELEM_RE = re.compile(
    r"A=(\d+)\s+P=(\d+)\s+ST=(\d+)\s+T=(\d+)\s+W=(\d+)\s+"
    r"C=(\d+)\s+D=(\d+)\s+STAT=(\d+)\s+STK=(\d+)\s+FREE=(\d+)"
)


# ==============================================================================
# UTILITAIRES
# ==============================================================================
def check_tools(dry_run: bool) -> None:
    required = ["avr-objcopy"]
    if not dry_run:
        required.append("avrdude")
    missing = [t for t in required if shutil.which(t) is None]
    if missing:
        sys.exit(f"Erreur : outil(s) manquant(s) dans le PATH : {', '.join(missing)}")
    if not dry_run and serial is None:
        sys.exit("Erreur : module 'pyserial' manquant. Installe-le avec : pip install pyserial")


def run_cmd(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


def load_builds(include_on: bool, only_filters: list[str]) -> list[dict[str, str]]:
    if not SIZE_CSV.is_file():
        sys.exit(f"Erreur : {SIZE_CSV} introuvable. Lance d'abord scripts/python_audit_elf.py.")

    rows: list[dict[str, str]] = []
    with SIZE_CSV.open("r", newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r.get("build_ok") != "1":
                continue
            if not include_on and r.get("swifi_state") != "OFF":
                continue
            if only_filters:
                tag = f"{r['prefix']}_{r['opt']}_{r['swifi_state']}"
                hay = f"{r['cfg']} {r['prefix']} {r['opt']} {r['swifi_state']} {tag}".lower()
                if not all(flt.lower() in hay for flt in only_filters):
                    continue
            rows.append(r)

    if not rows:
        sys.exit("Erreur : aucun build correspondant dans size_elf_real.csv.")
    return rows


def elf_to_hex(elf_path: Path, hex_path: Path) -> tuple[bool, str]:
    hex_path.parent.mkdir(parents=True, exist_ok=True)
    res = run_cmd(["avr-objcopy", "-O", "ihex", "-R", ".eeprom", str(elf_path), str(hex_path)])
    if res.returncode != 0:
        return False, res.stderr.strip() or "avr-objcopy failed"
    return True, ""


def flash_hex(hex_path: Path, port: str) -> tuple[bool, str]:
    cmd = [
        "avrdude",
        "-p", MCU,
        "-c", PROGRAMMER,
        "-P", port,
        "-b", str(UPLOAD_BAUD),
        "-D",
        "-U", f"flash:w:{hex_path}:i",
    ]
    res = run_cmd(cmd)
    if res.returncode != 0:
        err = (res.stderr or res.stdout).strip().replace("\n", " | ")
        return False, err[:400]
    return True, ""


def parse_boot_line(line: str) -> dict[str, object] | None:
    m = BOOT_RE.search(line)
    if not m:
        return None
    return {
        "boot_mode": int(m.group(1)),
        "boot_dplus": int(m.group(2)),
        "mcusr": m.group(3),
        "boot_swifi": m.group(4),
    }


def parse_telem_line(line: str) -> dict[str, int] | None:
    m = TELEM_RE.search(line)
    if not m:
        return None
    return {
        "A": int(m.group(1)),
        "P": int(m.group(2)),
        "ST": int(m.group(3)),
        "T": int(m.group(4)),
        "W": int(m.group(5)),
        "C": int(m.group(6)),
        "D": int(m.group(7)),
        "STAT": int(m.group(8)),
        "STK": int(m.group(9)),
        "FREE": int(m.group(10)),
    }


def capture_telemetry(
    port: str,
    baud: int,
    target_samples: int,
    timeout_s: float,
    expect_mode: int,
    expect_dplus: int,
    expect_swifi: str,
) -> tuple[dict[str, object] | None, int, list[dict[str, int]], str]:
    """Ouvre COMx (provoque le reset Uno), attend BOOT cohérent puis collecte N trames."""
    boot_info: dict[str, object] | None = None
    boot_count = 0
    samples: list[dict[str, int]] = []
    err_msg = ""

    assert serial is not None
    try:
        with serial.Serial(port, baud, timeout=0.5) as ser:
            ser.reset_input_buffer()
            deadline = time.monotonic() + timeout_s
            while time.monotonic() < deadline and len(samples) < target_samples:
                raw = ser.readline()
                if not raw:
                    continue
                line = raw.decode("ascii", errors="ignore").strip()
                if not line:
                    continue

                b = parse_boot_line(line)
                if b is not None:
                    boot_count += 1
                    boot_info = b
                    continue

                if boot_info is None:
                    continue
                if (
                    boot_info["boot_mode"] != expect_mode
                    or boot_info["boot_dplus"] != expect_dplus
                    or boot_info["boot_swifi"] != expect_swifi
                ):
                    err_msg = (
                        f"BOOT inattendu: MODE={boot_info['boot_mode']} "
                        f"DPLUS={boot_info['boot_dplus']} SWIFI={boot_info['boot_swifi']}"
                    )
                    break

                t = parse_telem_line(line)
                if t is not None:
                    samples.append(t)
    except Exception as exc:
        err_msg = str(exc)

    return boot_info, boot_count, samples, err_msg


def summarize_build(
    build_row: dict[str, str],
    boot_info: dict[str, object] | None,
    boot_count: int,
    samples: list[dict[str, int]],
    capture_err: str,
) -> dict[str, object]:
    """Construit la ligne finale pour wcet_results.csv avec vérifications de cohérence."""
    elf_flash = int(build_row["flash_used_bytes"])
    elf_data = int(build_row["data_bytes"])
    elf_bss = int(build_row["bss_bytes"])
    elf_sram = int(build_row["sram_static_bytes"])
    elf_max_fn = int(build_row["stack_max_fn_bytes"])

    out: dict[str, object] = {
        "cfg": build_row["cfg"],
        "prefix": build_row["prefix"],
        "mode": int(build_row["mode"]),
        "dplus": int(build_row["dplus"]),
        "opt": build_row["opt"],
        "swifi_state": build_row["swifi_state"],
        "elf_flash_bytes": elf_flash,
        "elf_data_bytes": elf_data,
        "elf_bss_bytes": elf_bss,
        "elf_sram_static_bytes": elf_sram,
        "elf_stack_max_fn_bytes": elf_max_fn,
        "mcusr": boot_info["mcusr"] if boot_info else "",
        "boot_count": boot_count,
        "n_samples": len(samples),
        "adc_min": "",
        "adc_max": "",
        "pwm_min": "",
        "pwm_max": "",
        "st_nonzero_cnt": "",
        "seu_corr_max": "",
        "seu_det_max": "",
        "t_min_us": "",
        "t_avg_us": "",
        "t_max_us": "",
        "wcet_hw_us": "",
        "jitter_us": "",
        "cpu_load_pct": "",
        "margin_us": "",
        "hw_stat_bytes": "",
        "hw_stk_peak_bytes": "",
        "hw_free_min_bytes": "",
        "hw_sram_total_bytes": "",
        "sram_sum_ok": 0,
        "sram_match_elf": 0,
        "stack_delta_vs_su": "",
        "status": "FAIL",
        "error": capture_err,
    }

    if not samples:
        if not out["error"]:
            out["error"] = "Aucune trame valide reçue"
        return out

    t_vals = [s["T"] for s in samples]
    w_vals = [s["W"] for s in samples]
    a_vals = [s["A"] for s in samples]
    p_vals = [s["P"] for s in samples]
    stat_vals = [s["STAT"] for s in samples]
    stk_vals = [s["STK"] for s in samples]
    free_vals = [s["FREE"] for s in samples]

    t_min = min(t_vals)
    t_max = max(t_vals)
    t_avg = round(statistics.fmean(t_vals), 2)
    wcet_hw = max(max(w_vals), t_max)
    jitter = t_max - t_min

    hw_stat = max(stat_vals)
    hw_stk = max(stk_vals)
    hw_free_min = min(free_vals)
    sram_sum_ok = int(all(s["STAT"] + s["STK"] + s["FREE"] == SRAM_TOTAL_BYTES for s in samples))
    sram_match_elf = int(all(s["STAT"] == elf_sram for s in samples))
    wdt_reset_flag = boot_count > 1

    out.update(
        {
            "adc_min": min(a_vals),
            "adc_max": max(a_vals),
            "pwm_min": min(p_vals),
            "pwm_max": max(p_vals),
            "st_nonzero_cnt": sum(1 for s in samples if s["ST"] != 0),
            "seu_corr_max": max(s["C"] for s in samples),
            "seu_det_max": max(s["D"] for s in samples),
            "t_min_us": t_min,
            "t_avg_us": t_avg,
            "t_max_us": t_max,
            "wcet_hw_us": wcet_hw,
            "jitter_us": jitter,
            "cpu_load_pct": round(wcet_hw / CYCLE_BUDGET_US * 100.0, 2),
            "margin_us": CYCLE_BUDGET_US - wcet_hw,
            "hw_stat_bytes": hw_stat,
            "hw_stk_peak_bytes": hw_stk,
            "hw_free_min_bytes": hw_free_min,
            "hw_sram_total_bytes": hw_stat + hw_stk,
            "sram_sum_ok": sram_sum_ok,
            "sram_match_elf": sram_match_elf,
            "stack_delta_vs_su": hw_stk - elf_max_fn,
        }
    )

    if wdt_reset_flag or not sram_sum_ok or not sram_match_elf:
        reasons = []
        if wdt_reset_flag:
            reasons.append(f"RESET_LOOP(boots={boot_count})")
        if not sram_sum_ok:
            reasons.append("STAT+STK+FREE!=2048")
        if not sram_match_elf:
            reasons.append(f"STAT={hw_stat}!=ELF({elf_sram})")
        out["status"] = "CHECK"
        out["error"] = "; ".join(reasons)
    elif capture_err:
        out["status"] = "CHECK"
        out["error"] = capture_err
    else:
        out["status"] = "OK"

    return out


# ==============================================================================
# PROGRAMME PRINCIPAL
# ==============================================================================
def main() -> None:
    parser = argparse.ArgumentParser(
        description="Flash auto des builds ELF ATmega328P et mesure WCET/SRAM -> wcet_results.csv"
    )
    parser.add_argument("--port", default="COM3", help="Port série Arduino Uno (défaut : COM3)")
    parser.add_argument("--baud", type=int, default=38400, help="Baudrate UART (défaut : 38400)")
    parser.add_argument("--samples", type=int, default=10, help="Trames par build (défaut : 10)")
    parser.add_argument("--timeout", type=float, default=15.0, help="Timeout capture/build en s (défaut : 15)")
    parser.add_argument("--include-on", action="store_true", help="Inclure aussi les 16 builds SWIFI=ON")
    parser.add_argument("--only", nargs="*", default=[], help="Filtres (ex: --only D3+ O2)")
    parser.add_argument("--dry-run", action="store_true", help="Vérifie les fichiers sans flasher")
    args = parser.parse_args()

    check_tools(args.dry_run)
    builds = load_builds(args.include_on, args.only)

    print(f"Builds sélectionnés : {len(builds)} (port={args.port}, baud={args.baud}, samples={args.samples})")
    print(f"Sortie CSV          : {OUT_CSV}")
    if args.dry_run:
        print("Mode DRY-RUN : aucun flash ne sera effectué.")
    print("-" * 92)

    results: list[dict[str, object]] = []
    for idx, b in enumerate(builds, start=1):
        tag = f"{b['prefix']}_{b['opt']}_{b['swifi_state']}"
        elf_path = PROJECT_ROOT / b["elf_path"]
        hex_path = HEX_DIR / f"fw_{tag}.hex"
        print(f"[{idx:02d}/{len(builds)}] {b['cfg']:<3} -{b['opt']} {b['swifi_state']:<3} ... ", end="", flush=True)

        if not elf_path.is_file():
            err = f"ELF manquant : {b['elf_path']}"
            print(f"FAIL ({err})")
            results.append(summarize_build(b, None, 0, [], err))
            continue

        if args.dry_run:
            print(f"READY ({elf_path.name} -> {hex_path.name})")
            continue

        ok_hex, err_hex = elf_to_hex(elf_path, hex_path)
        if not ok_hex:
            print(f"FAIL (objcopy: {err_hex})")
            results.append(summarize_build(b, None, 0, [], f"objcopy: {err_hex}"))
            continue

        ok_fl, err_fl = flash_hex(hex_path, args.port)
        if not ok_fl:
            time.sleep(1.5)
            ok_fl, err_fl = flash_hex(hex_path, args.port)
        if not ok_fl:
            print("FAIL (avrdude)")
            print(f"    -> {err_fl}")
            results.append(summarize_build(b, None, 0, [], f"avrdude: {err_fl}"))
            continue

        time.sleep(0.4)

        boot_info, boot_count, samples, cap_err = capture_telemetry(
            port=args.port,
            baud=args.baud,
            target_samples=args.samples,
            timeout_s=args.timeout,
            expect_mode=int(b["mode"]),
            expect_dplus=int(b["dplus"]),
            expect_swifi=b["swifi_state"],
        )

        row = summarize_build(b, boot_info, boot_count, samples, cap_err)
        results.append(row)

        if row["status"] == "FAIL":
            print(f"FAIL ({row['error']})")
        else:
            note = f" [{row['error']}]" if row["error"] else ""
            print(
                f"{row['status']:<5} | T={row['t_min_us']:>3}-{row['t_max_us']:>3}us "
                f"W={row['wcet_hw_us']:>3}us ({row['cpu_load_pct']:>4.2f}%) | "
                f"STAT={row['hw_stat_bytes']:>3}o STK={row['hw_stk_peak_bytes']:>2}o "
                f"FREE={row['hw_free_min_bytes']:>4}o | P={row['pwm_min']}-{row['pwm_max']}{note}"
            )

    if args.dry_run:
        return

    fieldnames = list(results[0].keys())
    with OUT_CSV.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(results)

    n_ok = sum(1 for r in results if r["status"] == "OK")
    n_chk = sum(1 for r in results if r["status"] == "CHECK")
    n_fail = sum(1 for r in results if r["status"] == "FAIL")
    print("-" * 92)
    print(f"Terminé : {len(results)} builds -> {OUT_CSV.name}")
    print(f"Bilan   : OK={n_ok} | CHECK={n_chk} | FAIL={n_fail}")


if __name__ == "__main__":
    main()