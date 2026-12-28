#!/usr/bin/env python3
"""
Campagne matérielle SWIFI systématique sur ATmega328P (Arduino Uno)
Exporte :
  - swifi_hw_results.csv  (détail de chaque tir)
  - swifi_hw_summary.csv  (taux agrégés par config / opt / type de faute)
"""

from __future__ import annotations

import argparse
import csv
import re
import shutil
import subprocess
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

try:
    import serial
except ImportError:
    serial = None

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent if SCRIPT_DIR.name == "scripts" else SCRIPT_DIR

SIZE_CSV = PROJECT_ROOT / "size_elf_real.csv"
HEX_DIR = PROJECT_ROOT / "build_hex_swifi"
OUT_DETAIL_CSV = PROJECT_ROOT / "swifi_hw_results.csv"
OUT_SUMMARY_CSV = PROJECT_ROOT / "swifi_hw_summary.csv"

MCU = "atmega328p"
PROGRAMMER = "arduino"
UPLOAD_BAUD = 115200

VAR_NAMES = {
    0: "safety_state",
    1: "pedal_pct_ch1",
    2: "pedal_pct_ch2_corr",
    3: "cmd_pwm",
    4: "fault_debounce_cnt",
    5: "dtc_flags",
}
CORE_VARS = [0, 3, 4, 5]
WBR_VARS = [1, 2]
SAFE_SIZE_BY_MODE = {0: 1, 1: 2, 2: 3, 3: 2}

BOOT_RE = re.compile(
    r"BOOT\s+MODE=(\d+)\s+DPLUS=(\d+)\s+MCUSR=(0x[0-9A-Fa-f]+)\s+SWIFI=(ON|OFF)"
)
RES_RE = re.compile(
    r"^R\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+"
    r"(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)$"
)
TELEM_RE = re.compile(r"A=(\d+)\s+P=(\d+)\s+ST=(\d+)")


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


def load_swifi_builds(opts: list[str], only_filters: list[str]) -> list[dict[str, str]]:
    if not SIZE_CSV.is_file():
        sys.exit(f"Erreur : {SIZE_CSV} introuvable. Lance d'abord scripts/python_audit_elf.py.")
    opt_set = {o.lstrip("-").lower() for o in opts}
    rows: list[dict[str, str]] = []
    with SIZE_CSV.open("r", newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r.get("build_ok") != "1" or r.get("swifi_state") != "ON":
                continue
            if r.get("opt", "").lower() not in opt_set:
                continue
            if only_filters:
                hay = f"{r['cfg']} {r['prefix']} {r['opt']}".lower()
                if not any(flt.lower() == r["cfg"].lower() or flt.lower() in hay for flt in only_filters):
                    continue
            rows.append(r)
    if not rows:
        sys.exit("Erreur : aucun build SWIFI=ON correspondant dans size_elf_real.csv.")
    return rows


def elf_to_hex(elf_path: Path, hex_path: Path) -> tuple[bool, str]:
    hex_path.parent.mkdir(parents=True, exist_ok=True)
    res = run_cmd(["avr-objcopy", "-O", "ihex", "-R", ".eeprom", str(elf_path), str(hex_path)])
    if res.returncode != 0:
        return False, res.stderr.strip() or "avr-objcopy failed"
    return True, ""


def flash_hex(hex_path: Path, port: str) -> tuple[bool, str]:
    cmd = [
        "avrdude", "-p", MCU, "-c", PROGRAMMER, "-P", port,
        "-b", str(UPLOAD_BAUD), "-D", "-U", f"flash:w:{hex_path}:i",
    ]
    res = run_cmd(cmd)
    if res.returncode != 0:
        return False, (res.stderr or res.stdout).strip().replace("\n", " | ")[:400]
    return True, ""


def build_test_plan(mode: int) -> list[dict[str, object]]:
    sz = SAFE_SIZE_BY_MODE[mode]
    plan: list[dict[str, object]] = []

    for vid in CORE_VARS:
        for off in range(sz):
            for bit in range(8):
                plan.append({
                    "fault_type": "SEU",
                    "var_id": vid,
                    "var_name": VAR_NAMES[vid],
                    "var_class": "ACTUATOR_WINDOW" if vid == 3 else "PERSISTENT",
                    "off1": off, "bit1": bit, "off2": "", "bit2": "",
                    "cmd": f"S{vid}{off}{bit}",
                })

    for vid in WBR_VARS:
        for off in sorted({0, sz - 1}):
            plan.append({
                "fault_type": "SEU_WBR",
                "var_id": vid,
                "var_name": VAR_NAMES[vid],
                "var_class": "WRITE_BEFORE_READ",
                "off1": off, "bit1": 0, "off2": "", "bit2": "",
                "cmd": f"S{vid}{off}0",
            })

    for vid in CORE_VARS:
        for b1, b2 in ((0, 1), (2, 3), (4, 5), (6, 7)):
            plan.append({
                "fault_type": "DBL_INTRA",
                "var_id": vid,
                "var_name": VAR_NAMES[vid],
                "var_class": "ACTUATOR_WINDOW" if vid == 3 else "PERSISTENT",
                "off1": 0, "bit1": b1, "off2": 0, "bit2": b2,
                "cmd": f"B{vid}0{b1}0{b2}",
            })

    if sz == 2:
        for vid in CORE_VARS:
            for bit in range(8):
                plan.append({
                    "fault_type": "DBL_INTER",
                    "var_id": vid,
                    "var_name": VAR_NAMES[vid],
                    "var_class": "ACTUATOR_WINDOW" if vid == 3 else "PERSISTENT",
                    "off1": 0, "bit1": bit, "off2": 1, "bit2": bit,
                    "cmd": f"B{vid}0{bit}1{bit}",
                })
    elif sz == 3:
        for vid in CORE_VARS:
            for o1, o2 in ((0, 1), (0, 2)):
                for bit in range(8):
                    plan.append({
                        "fault_type": "DBL_INTER",
                        "var_id": vid,
                        "var_name": VAR_NAMES[vid],
                        "var_class": "ACTUATOR_WINDOW" if vid == 3 else "PERSISTENT",
                        "off1": o1, "bit1": bit, "off2": o2, "bit2": bit,
                        "cmd": f"B{vid}{o1}{bit}{o2}{bit}",
                    })

    return plan


def parse_res_line(line: str) -> dict[str, int] | None:
    m = RES_RE.match(line.strip())
    if not m:
        return None
    keys = ["rc", "p0", "p1", "st1", "c1", "d1", "t1", "p2", "st2", "c2", "d2", "stk"]
    return {k: int(m.group(i + 1)) for i, k in enumerate(keys)}


def classify_outcome(var_id: int, r: dict[str, int]) -> str:
    if r["rc"] != 0:
        return "BAD_RC"
    p0, p1, p2 = r["p0"], r["p1"], r["p2"]
    corr = max(r["c1"], r["c2"])
    det = max(r["d1"], r["d2"])
    pwm_changed = (p1 != p0) or (p2 != p0)

    if det > 0 or r["st1"] == 2 or r["st2"] == 2:
        return "DETECTED_FAIL_SAFE" if (p1 == 0 and p2 == 0) else "DETECTED_NO_SAFE"
    if corr > 0 or r["st1"] == 1 or r["st2"] == 1:
        return "MISCORRECTED_SDC" if pwm_changed else "CORRECTED_FAIL_OP"
    if pwm_changed:
        return "SILENT_PWM_GLITCH"
    if var_id in WBR_VARS:
        return "MASKED_WBR"
    return "SILENT_NO_PWM_IMPACT"


def send_paced(ser: "serial.Serial", payload: str, char_delay: float) -> None:
    for ch in payload:
        ser.write(ch.encode("ascii"))
        ser.flush()
        if char_delay > 0:
            time.sleep(char_delay)


def wait_for_boot(ser: "serial.Serial", expect_mode: int, expect_dplus: int, timeout_s: float = 5.0) -> tuple[bool, str]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        raw = ser.readline()
        if not raw:
            continue
        line = raw.decode("ascii", errors="ignore").strip()
        m = BOOT_RE.search(line)
        if m:
            bm, bd, mcusr, sw = int(m.group(1)), int(m.group(2)), m.group(3), m.group(4)
            if bm == expect_mode and bd == expect_dplus and sw == "ON":
                return True, mcusr
            return False, f"BOOT mismatch: MODE={bm} DPLUS={bd} SWIFI={sw}"
    return False, "Timeout BOOT"


def reset_ecu(ser: "serial.Serial", timeout_s: float = 1.5) -> bool:
    ser.reset_input_buffer()
    ser.write(b"r")
    ser.flush()
    deadline = time.monotonic() + timeout_s
    got_rst = False
    while time.monotonic() < deadline:
        raw = ser.readline()
        if not raw:
            continue
        if raw.decode("ascii", errors="ignore").strip() == "RST":
            got_rst = True
            break
    if not got_rst:
        return False
    time.sleep(0.055)  # >= 5 ticks -> INIT -> NORMAL et cmd_pwm nominal établi
    ser.reset_input_buffer()
    return True


def execute_shot(
    ser: "serial.Serial",
    cmd: str,
    char_delay: float,
    timeout_s: float = 1.5,
) -> tuple[dict[str, int] | None, str]:
    send_paced(ser, cmd, char_delay)
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        raw = ser.readline()
        if not raw:
            continue
        line = raw.decode("ascii", errors="ignore").strip()
        if not line:
            continue
        if BOOT_RE.search(line):
            return None, "MCU_RESET"
        parsed = parse_res_line(line)
        if parsed is not None:
            return parsed, ""
    return None, "TIMEOUT_RES"


def check_baseline_pwm(ser: "serial.Serial", timeout_s: float = 2.0) -> int | None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        raw = ser.readline()
        if not raw:
            continue
        m = TELEM_RE.search(raw.decode("ascii", errors="ignore").strip())
        if m:
            return int(m.group(2))
    return None


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Campagne matérielle SWIFI (SEU + DBL) sur ATmega328P -> swifi_hw_results.csv"
    )
    parser.add_argument("--port", default="COM3", help="Port série Arduino Uno (défaut : COM3)")
    parser.add_argument("--baud", type=int, default=38400, help="Baudrate UART (défaut : 38400)")
    parser.add_argument("--opt", nargs="+", default=["O2"], choices=["Os", "O2"], help="Optimisation(s) à tester")
    parser.add_argument("--only", nargs="*", default=[], help="Filtrer sur des configs (ex: --only D0 D0+)")
    parser.add_argument("--char-delay", type=float, default=0.014, help="Pause entre caractères UART en s")
    parser.add_argument("--dry-run", action="store_true", help="Vérifie le plan sans flasher")
    args = parser.parse_args()

    check_tools(args.dry_run)
    builds = load_swifi_builds(args.opt, args.only)

    total_shots = sum(len(build_test_plan(int(b["mode"]))) for b in builds)
    print(f"Builds sélectionnés : {len(builds)} (opt={args.opt}, port={args.port}, total_tirs={total_shots})")
    print(f"Sorties CSV         : {OUT_DETAIL_CSV.name} + {OUT_SUMMARY_CSV.name}")
    if args.dry_run:
        for b in builds:
            n = len(build_test_plan(int(b["mode"])))
            print(f"  - {b['cfg']:<3} -{b['opt']} ON : {n} tirs ({b['elf_path']})")
        return

    print("-" * 92)
    detail_rows: list[dict[str, object]] = []
    summary_rows: list[dict[str, object]] = []

    assert serial is not None
    for idx, b in enumerate(builds, start=1):
        tag = f"{b['prefix']}_{b['opt']}_{b['swifi_state']}"
        mode = int(b["mode"])
        dplus = int(b["dplus"])
        elf_path = PROJECT_ROOT / b["elf_path"]
        hex_path = HEX_DIR / f"fw_{tag}.hex"
        plan = build_test_plan(mode)

        print(f"[{idx:02d}/{len(builds)}] {b['cfg']:<3} -{b['opt']} ON ({len(plan)} tirs) ... ", end="", flush=True)

        ok_hex, err_hex = elf_to_hex(elf_path, hex_path)
        if not ok_hex:
            print(f"FAIL (objcopy: {err_hex})")
            continue

        ok_fl, err_fl = flash_hex(hex_path, args.port)
        if not ok_fl:
            time.sleep(1.5)
            ok_fl, err_fl = flash_hex(hex_path, args.port)
        if not ok_fl:
            print(f"FAIL (avrdude: {err_fl})")
            continue

        time.sleep(0.4)
        cfg_counts: Counter[str] = Counter()
        t_start = time.monotonic()

        try:
            with serial.Serial(args.port, args.baud, timeout=0.3) as ser:
                ok_boot, boot_msg = wait_for_boot(ser, mode, dplus)
                if not ok_boot:
                    print(f"FAIL ({boot_msg})")
                    continue

                p_base = check_baseline_pwm(ser, timeout_s=2.0)
                if p_base is None or p_base == 0:
                    print(f"CHECK (PWM baseline={p_base} ; tourne le potentiomètre > 5%)")
                    if p_base is None:
                        continue

                for shot in plan:
                    if not reset_ecu(ser):
                        outcome = "RESET_FAIL"
                        detail_rows.append({
                            "cfg": b["cfg"], "opt": b["opt"], "mode": mode, "dplus": dplus,
                            "fault_type": shot["fault_type"], "var_id": shot["var_id"],
                            "var_name": shot["var_name"], "var_class": shot["var_class"],
                            "off1": shot["off1"], "bit1": shot["bit1"],
                            "off2": shot["off2"], "bit2": shot["bit2"],
                            "cmd": shot["cmd"],
                            "rc": "", "p0": "", "p1": "", "st1": "", "c1": "", "d1": "", "t1_us": "",
                            "p2": "", "st2": "", "c2": "", "d2": "", "stk_bytes": "",
                            "outcome": outcome, "error": "Pas de reponse RST",
                        })
                        cfg_counts[outcome] += 1
                        continue

                    res, err = execute_shot(ser, str(shot["cmd"]), args.char_delay)
                    if res is None:
                        detail_rows.append({
                            "cfg": b["cfg"], "opt": b["opt"], "mode": mode, "dplus": dplus,
                            "fault_type": shot["fault_type"], "var_id": shot["var_id"],
                            "var_name": shot["var_name"], "var_class": shot["var_class"],
                            "off1": shot["off1"], "bit1": shot["bit1"],
                            "off2": shot["off2"], "bit2": shot["bit2"],
                            "cmd": shot["cmd"],
                            "rc": "", "p0": "", "p1": "", "st1": "", "c1": "", "d1": "", "t1_us": "",
                            "p2": "", "st2": "", "c2": "", "d2": "", "stk_bytes": "",
                            "outcome": err, "error": err,
                        })
                        cfg_counts[err] += 1
                        continue

                    outcome = classify_outcome(int(shot["var_id"]), res)
                    detail_rows.append({
                        "cfg": b["cfg"], "opt": b["opt"], "mode": mode, "dplus": dplus,
                        "fault_type": shot["fault_type"], "var_id": shot["var_id"],
                        "var_name": shot["var_name"], "var_class": shot["var_class"],
                        "off1": shot["off1"], "bit1": shot["bit1"],
                        "off2": shot["off2"], "bit2": shot["bit2"],
                        "cmd": shot["cmd"],
                        "rc": res["rc"], "p0": res["p0"], "p1": res["p1"],
                        "st1": res["st1"], "c1": res["c1"], "d1": res["d1"], "t1_us": res["t1"],
                        "p2": res["p2"], "st2": res["st2"], "c2": res["c2"], "d2": res["d2"],
                        "stk_bytes": res["stk"],
                        "outcome": outcome, "error": "P0==0" if res["p0"] == 0 else "",
                    })
                    cfg_counts[outcome] += 1
        except Exception as exc:
            print(f"FAIL (serial: {exc})")
            continue

        dt = time.monotonic() - t_start
        n_err = cfg_counts["TIMEOUT_RES"] + cfg_counts["RESET_FAIL"] + cfg_counts["MCU_RESET"]
        print(
            f"OK ({dt:>4.1f}s) | CORR={cfg_counts['CORRECTED_FAIL_OP']} "
            f"SAFE={cfg_counts['DETECTED_FAIL_SAFE']} "
            f"MISC={cfg_counts['MISCORRECTED_SDC']} "
            f"GLITCH={cfg_counts['SILENT_PWM_GLITCH']} "
            f"SIL={cfg_counts['SILENT_NO_PWM_IMPACT']} "
            f"WBR={cfg_counts['MASKED_WBR']}"
            + (f" ERR={n_err}" if n_err else "")
        )

    if not detail_rows:
        sys.exit("Aucun résultat collecté.")

    with OUT_DETAIL_CSV.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(detail_rows[0].keys()))
        w.writeheader()
        w.writerows(detail_rows)

    groups: dict[tuple[str, str, str], Counter[str]] = defaultdict(Counter)
    for r in detail_rows:
        groups[(str(r["cfg"]), str(r["opt"]), str(r["fault_type"]))][str(r["outcome"])] += 1

    all_outcomes = [
        "CORRECTED_FAIL_OP", "DETECTED_FAIL_SAFE", "MISCORRECTED_SDC",
        "SILENT_PWM_GLITCH", "SILENT_NO_PWM_IMPACT", "MASKED_WBR",
        "DETECTED_NO_SAFE", "BAD_RC", "MCU_RESET", "TIMEOUT_RES", "RESET_FAIL",
    ]
    for (cfg, opt, ftype), cnt in groups.items():
        tot = sum(cnt.values())
        srow: dict[str, object] = {"cfg": cfg, "opt": opt, "fault_type": ftype, "n_total": tot}
        for oc in all_outcomes:
            srow[oc] = cnt[oc]
        srow["safe_or_corr_pct"] = round((cnt["CORRECTED_FAIL_OP"] + cnt["DETECTED_FAIL_SAFE"]) / tot * 100.0, 2) if tot else 0.0
        srow["danger_sdc_pct"] = round((cnt["MISCORRECTED_SDC"] + cnt["SILENT_PWM_GLITCH"] + cnt["DETECTED_NO_SAFE"]) / tot * 100.0, 2) if tot else 0.0
        summary_rows.append(srow)

    with OUT_SUMMARY_CSV.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(summary_rows[0].keys()))
        w.writeheader()
        w.writerows(summary_rows)

    print("-" * 92)
    print(f"Terminé : {len(detail_rows)} tirs -> {OUT_DETAIL_CSV.name} + {OUT_SUMMARY_CSV.name}")


if __name__ == "__main__":
    main()