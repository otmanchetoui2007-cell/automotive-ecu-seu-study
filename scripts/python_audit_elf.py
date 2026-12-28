#!/usr/bin/env python3
"""
Audit binaire complet des exécutables ELF (ATmega328P) — Version 5 (REAL_MAIN + avr-size -A)
Adapté à automotive-ecu-seu-study avec les macros confirmées :
  - PROTECT_MODE     : 0 (D0), 1 (D1), 2 (D2), 3 (D3)
  - USE_HAMMING_FSM  : 0 (standard), 1 (D+)
  - SWIFI_ENABLE     : #ifdef (omis en OFF, -DSWIFI_ENABLE en ON)

Correctif V5 :
  Utilise `avr-size -A` (format System V) au lieu de `avr-size -B` (Berkeley),
  qui fusionnait .data (chaînes UART/HAL en SRAM) dans text et sous-estimait
  sram_static_bytes.
"""

from __future__ import annotations

import csv
import re
import shutil
import subprocess
import sys
from pathlib import Path

# ==============================================================================
# CONFIGURATION DU PROJET (chemins résolus depuis la racine du dépôt)
# ==============================================================================
SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent if SCRIPT_DIR.name == "scripts" else SCRIPT_DIR

MCU = "atmega328p"
FLASH_LIMIT_BYTES = 32 * 1024   # 32 768 o (ATmega328P)
SRAM_LIMIT_BYTES = 2 * 1024     # 2 048 o (ATmega328P)
SRAM_WARN_RATIO = 0.80          # Alerte si >= 80 % (1 638 o)

# Sources firmware ATmega328P (host_sil/sil_harness.c exclu : PC/SIL uniquement)
SRC_FILES = [
    "firmware/core/ecu_pedal.c",
    "firmware/hal/hal_atmega328p.c",
    "firmware/swifi/swifi.c",
    "firmware/app/main.c",
]

INCLUDE_DIRS = [
    "firmware/include",
    "firmware/hal",
    "firmware/swifi",
]

# Macros confirmées sur le dépôt
MODE_MACRO = "PROTECT_MODE"
DPLUS_MACRO = "USE_HAMMING_FSM"
SWIFI_MACRO = "SWIFI_ENABLE"      # testée avec #ifdef SWIFI_ENABLE
EXTRA_MACRO_FLAGS: list[str] = []

EXTRA_CFLAGS: list[str] = ["-Wall", "-Wextra"]
EXTRA_LDFLAGS: list[str] = []

# Fonctions critiques à vérifier dans le .elf final
CRITICAL_FUNCS_BASE = ["ecu_init", "ecu_step", "ecu_get_pwm_output"]
CRITICAL_FUNC_FAULT = "latch_mem_fault"   # Exigée sur D1..D3+ (mode >= 1)

# Refuser tout repli silencieux vers un stub en mode REAL_MAIN
# (remettre à True uniquement si tu retires firmware/app/main.c de SRC_FILES)
USE_STUB_MAIN_IF_MISSING = False

# Sorties à la racine du projet (préserve size_elf.csv / stack_usage_detail.csv)
BUILD_ROOT = PROJECT_ROOT / "build_elf_audit"
OUT_SUMMARY_CSV = PROJECT_ROOT / "size_elf_real.csv"
OUT_STACK_CSV = PROJECT_ROOT / "stack_usage_detail_real.csv"

# Matrice : (cfg, prefix, mode, dplus)
CONFIGS = [
    ("D0",  "D0",      0, 0),
    ("D0+", "D0_plus", 0, 1),
    ("D1",  "D1",      1, 0),
    ("D1+", "D1_plus", 1, 1),
    ("D2",  "D2",      2, 0),
    ("D2+", "D2_plus", 2, 1),
    ("D3",  "D3",      3, 0),
    ("D3+", "D3_plus", 3, 1),
]
OPTS = ["Os", "O2"]
SWIFI_STATES = ["OFF", "ON"]


# ==============================================================================
# UTILITAIRES
# ==============================================================================
def strip_c_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    text = re.sub(r"//.*", "", text)
    return text


def build_macro_flags(mode: int, dplus: int, swifi_state: str) -> list[str]:
    flags = [
        f"-D{MODE_MACRO}={mode}",
        f"-D{DPLUS_MACRO}={dplus}",
    ]
    if swifi_state == "ON":
        flags.append(f"-D{SWIFI_MACRO}")
    flags.extend(EXTRA_MACRO_FLAGS)
    return flags


def check_tools() -> None:
    missing = [t for t in ("avr-gcc", "avr-size", "avr-nm") if shutil.which(t) is None]
    if missing:
        sys.exit(f"Erreur : outil(s) manquant(s) dans le PATH : {', '.join(missing)}")


def check_sources() -> list[Path]:
    resolved: list[Path] = []
    missing: list[str] = []
    for rel in SRC_FILES:
        p = PROJECT_ROOT / rel
        if p.is_file():
            resolved.append(p)
        else:
            missing.append(str(p))
    if missing:
        sys.exit("Erreur : fichier(s) source introuvable(s) :\n  - " + "\n  - ".join(missing))
    return resolved


def find_main_holders(src_paths: list[Path]) -> list[str]:
    holders: list[str] = []
    for p in src_paths:
        clean = strip_c_comments(p.read_text(encoding="utf-8", errors="replace"))
        if re.search(r"\bmain\s*\(", clean):
            holders.append(str(p.relative_to(PROJECT_ROOT)))
    return holders


def run_cmd(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


def parse_avr_size(stdout: str) -> tuple[int, int, int, int]:
    """Parse la sortie System V (avr-size -A) : text, data, bss, dec."""
    text_b = 0
    data_b = 0
    bss_b = 0
    found_any = False
    for line in stdout.splitlines():
        parts = line.split()
        if len(parts) < 3 or not parts[0].startswith("."):
            continue
        sec = parts[0]
        try:
            sz = int(parts[1], 0)
            addr = int(parts[2], 0)
        except ValueError:
            continue
        if sec in (".text", ".bootloader") or sec.startswith(".progmem"):
            text_b += sz
            found_any = True
        elif sec == ".data":
            data_b += sz
            found_any = True
        elif sec.startswith(".rodata"):
            if addr >= 0x800000:
                data_b += sz
            else:
                text_b += sz
            found_any = True
        elif sec in (".bss", ".noinit"):
            bss_b += sz
            found_any = True
    if not found_any:
        raise ValueError(f"Sortie avr-size -A inattendue :\n{stdout}")
    return text_b, data_b, bss_b, text_b + data_b + bss_b


def parse_nm_output(stdout: str) -> tuple[list[tuple[str, str]], list[str]]:
    """Retourne (tous_les_symboles[(type, nom)], symboles_definis[nom])."""
    all_syms: list[tuple[str, str]] = []
    defined_syms: list[str] = []
    for line in stdout.splitlines():
        m = re.match(r"^\s*(?:[0-9a-fA-F]+)?\s*([A-Za-z\?])\s+(\S+)\s*$", line)
        if not m:
            continue
        sym_type, sym_name = m.group(1), m.group(2)
        all_syms.append((sym_type, sym_name))
        if sym_type not in ("U", "w"):
            defined_syms.append(sym_name)
    return all_syms, defined_syms


def get_global_text_syms(obj_path: Path) -> list[str]:
    """Liste les fonctions globales définies (type 'T') dans un fichier .o."""
    res = run_cmd(["avr-nm", "--defined-only", "-g", str(obj_path)])
    if res.returncode != 0:
        return []
    all_syms, _ = parse_nm_output(res.stdout)
    return sorted({name for sym_type, name in all_syms if sym_type == "T"})


def parse_su_files(build_dir: Path) -> list[dict[str, object]]:
    """Lit tous les fichiers .su générés dans build_dir (compatible Windows/Linux)."""
    entries: list[dict[str, object]] = []
    for su_path in sorted(build_dir.glob("*.su")):
        for raw_line in su_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            parts = line.split("\t")
            if len(parts) < 3:
                continue
            func_name = parts[0].rsplit(":", 1)[-1]
            try:
                stack_bytes = int(parts[1])
            except ValueError:
                continue
            entries.append(
                {
                    "su_file": su_path.name,
                    "function": func_name,
                    "stack_bytes": stack_bytes,
                    "qualifier": parts[2].strip(),
                }
            )
    return entries


def symbol_present(target: str, defined_syms: list[str]) -> bool:
    """Vérifie la présence d'un symbole exact ou cloné par GCC (.constprop.0, .isra.0...)."""
    return any(s == target or s.startswith(target + ".") for s in defined_syms)


def write_stub_main_c(dest: Path) -> None:
    dest.write_text(
        "/* Stub minimal auto-genere pour audit ELF statique (ne pas utiliser en prod). */\n"
        "int main(void)\n"
        "{\n"
        "    for (;;) {\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )


# ==============================================================================
# BOUCLE PRINCIPALE
# ==============================================================================
def main() -> None:
    check_tools()
    src_paths = check_sources()

    main_holders = find_main_holders(src_paths)
    if main_holders:
        main_mode = "REAL_MAIN"
    elif USE_STUB_MAIN_IF_MISSING:
        main_mode = "STUB_MAIN"
    else:
        sys.exit(
            "Erreur : aucun main() AVR trouvé dans SRC_FILES "
            "(vérifie firmware/app/main.c)."
        )

    print(f"Racine projet  : {PROJECT_ROOT}")
    print(f"Sources AVR    : {', '.join(SRC_FILES)}")
    print(f"Macros         : {MODE_MACRO}=0..3 | {DPLUS_MACRO}=0/1 | {SWIFI_MACRO} (#ifdef)")
    if main_mode == "REAL_MAIN":
        print(f"Mode liaison   : REAL_MAIN ({', '.join(main_holders)})")
    else:
        print(
            "Mode liaison   : STUB_MAIN (main() minimal auto-généré dans build_elf_audit/ +\n"
            "                 -Wl,-u,<sym> sur ecu_pedal.o, et sur swifi.o en SWIFI=ON uniquement)"
        )
    print(f"Sorties CSV    : {OUT_SUMMARY_CSV.name} + {OUT_STACK_CSV.name}")
    print("-" * 80)

    BUILD_ROOT.mkdir(parents=True, exist_ok=True)
    summary_rows: list[dict[str, object]] = []
    stack_rows: list[dict[str, object]] = []

    inc_flags = [f"-I{PROJECT_ROOT / d}" for d in INCLUDE_DIRS]
    total = len(CONFIGS) * len(OPTS) * len(SWIFI_STATES)
    idx = 0
    first_error_printed = False

    for cfg, prefix, mode, dplus in CONFIGS:
        for opt in OPTS:
            for swifi_state in SWIFI_STATES:
                idx += 1
                tag = f"{prefix}_{opt}_{swifi_state}"
                build_dir = BUILD_ROOT / tag
                if build_dir.exists():
                    shutil.rmtree(build_dir)
                build_dir.mkdir(parents=True, exist_ok=True)

                elf_path = build_dir / f"fw_{tag}.elf"
                map_path = build_dir / f"fw_{tag}.map"
                macro_flags = build_macro_flags(mode, dplus, swifi_state)

                print(f"[{idx:02d}/{total}] {cfg:<3} -{opt} SWIFI={swifi_state:<3} ... ", end="", flush=True)

                row: dict[str, object] = {
                    "cfg": cfg,
                    "prefix": prefix,
                    "mode": mode,
                    "dplus": dplus,
                    "opt": opt,
                    "swifi_state": swifi_state,
                    "main_mode": main_mode,
                    "macro_flags": " ".join(macro_flags),
                    "kept_syms": "",
                    "build_ok": 0,
                    "text_bytes": "",
                    "data_bytes": "",
                    "bss_bytes": "",
                    "dec_bytes": "",
                    "flash_used_bytes": "",
                    "flash_pct": "",
                    "sram_static_bytes": "",
                    "sram_static_pct": "",
                    "stack_max_fn_bytes": "",
                    "stack_max_fn_name": "",
                    "stack_sum_all_bytes": "",
                    "stack_has_dynamic": "",
                    "sram_est_with_max_fn": "",
                    "sram_est_with_max_pct": "",
                    "swifi_obj_syms": "",
                    "swifi_sym_count": "",
                    "swifi_syms": "",
                    "swifi_verdict": "",
                    "present_critical": "",
                    "missing_critical": "",
                    "crit_verdict": "",
                    "has_redef_warning": 0,
                    "go_verdict": "FAIL",
                    "elf_path": str(elf_path.relative_to(PROJECT_ROOT)),
                    "map_path": str(map_path.relative_to(PROJECT_ROOT)),
                    "error": "",
                }

                # 1a) Compilation séparée par fichier (.o + .su isolés)
                obj_paths: list[Path] = []
                obj_by_stem: dict[str, Path] = {}
                compile_error = ""
                redef_warn = False

                compile_list = list(src_paths)
                if main_mode == "STUB_MAIN":
                    stub_c = build_dir / "main_audit_stub.c"
                    write_stub_main_c(stub_c)
                    compile_list.append(stub_c)

                for src_p in compile_list:
                    obj_p = build_dir / f"{src_p.stem}.o"
                    obj_paths.append(obj_p)
                    obj_by_stem[src_p.stem] = obj_p
                    cmd_c = [
                        "avr-gcc",
                        f"-mmcu={MCU}",
                        f"-{opt}",
                        "-ffunction-sections",
                        "-fdata-sections",
                        "-fstack-usage",
                        *EXTRA_CFLAGS,
                        *inc_flags,
                        *macro_flags,
                        "-c",
                        str(src_p),
                        "-o",
                        str(obj_p),
                    ]
                    res_c = run_cmd(cmd_c)
                    if "redefined" in res_c.stderr.lower():
                        redef_warn = True
                    if res_c.returncode != 0:
                        compile_error = f"Erreur compile {src_p.name}: {res_c.stderr.strip()}"
                        break

                row["has_redef_warning"] = int(redef_warn)

                if compile_error:
                    row["error"] = compile_error.replace("\n", " | ")[:400]
                    summary_rows.append(row)
                    print("FAIL (compilation)")
                    if not first_error_printed:
                        for err_line in compile_error.splitlines()[:6]:
                            print(f"    -> {err_line}")
                        first_error_printed = True
                    continue

                # Mesure directe des symboles globaux dans swifi.o
                swifi_obj = obj_by_stem.get("swifi")
                swifi_obj_syms = get_global_text_syms(swifi_obj) if swifi_obj else []
                row["swifi_obj_syms"] = len(swifi_obj_syms)

                # Retenir les symboles uniquement en STUB_MAIN (jamais swifi.o en OFF)
                keep_flags: list[str] = []
                kept_syms: list[str] = []
                if main_mode == "STUB_MAIN":
                    ecu_obj = obj_by_stem.get("ecu_pedal")
                    if ecu_obj:
                        kept_syms.extend(get_global_text_syms(ecu_obj))
                    if swifi_state == "ON" and swifi_obj:
                        kept_syms.extend(swifi_obj_syms)
                    kept_syms = sorted(set(kept_syms))
                    keep_flags = [f"-Wl,-u,{sym}" for sym in kept_syms]
                row["kept_syms"] = ";".join(kept_syms)

                # 1b) Liaison complète + fichier .map
                cmd_l = [
                    "avr-gcc",
                    f"-mmcu={MCU}",
                    f"-{opt}",
                    f"-Wl,--gc-sections,-Map={map_path}",
                    *keep_flags,
                    *EXTRA_LDFLAGS,
                    *[str(p) for p in obj_paths],
                    "-o",
                    str(elf_path),
                ]
                res_l = run_cmd(cmd_l)
                if res_l.returncode != 0:
                    link_error = f"Erreur link: {res_l.stderr.strip()}"
                    row["error"] = link_error.replace("\n", " | ")[:400]
                    summary_rows.append(row)
                    print("FAIL (link)")
                    if not first_error_printed:
                        for err_line in link_error.splitlines()[:6]:
                            print(f"    -> {err_line}")
                        first_error_printed = True
                    continue

                row["build_ok"] = 1

                # 2) Taille Flash + SRAM statique réelle (avr-size -A, format System V)
                res_sz = run_cmd(["avr-size", "-A", str(elf_path)])
                if res_sz.returncode != 0:
                    row["error"] = f"Erreur avr-size: {res_sz.stderr.strip()}"
                    summary_rows.append(row)
                    print("FAIL (avr-size)")
                    continue

                text_b, data_b, bss_b, dec_b = parse_avr_size(res_sz.stdout)
                flash_used = text_b + data_b
                sram_static = data_b + bss_b
                row["text_bytes"] = text_b
                row["data_bytes"] = data_b
                row["bss_bytes"] = bss_b
                row["dec_bytes"] = dec_b
                row["flash_used_bytes"] = flash_used
                row["flash_pct"] = round(flash_used / FLASH_LIMIT_BYTES * 100.0, 2)
                row["sram_static_bytes"] = sram_static
                row["sram_static_pct"] = round(sram_static / SRAM_LIMIT_BYTES * 100.0, 2)

                # 3 & 4) Symboles (avr-nm) : SWIFI + fonctions critiques
                res_nm = run_cmd(["avr-nm", str(elf_path)])
                if res_nm.returncode != 0:
                    row["error"] = f"Erreur avr-nm: {res_nm.stderr.strip()}"
                    summary_rows.append(row)
                    print("FAIL (avr-nm)")
                    continue

                all_syms, defined_syms = parse_nm_output(res_nm.stdout)

                # 3) Vérification isolation SWIFI (dans le .elf ET dans swifi.o en OFF)
                swifi_hits = sorted({name for _, name in all_syms if "swifi" in name.lower()})
                row["swifi_sym_count"] = len(swifi_hits)
                row["swifi_syms"] = ";".join(swifi_hits)
                if swifi_state == "OFF":
                    swifi_verdict = "PASS" if (len(swifi_hits) == 0 and len(swifi_obj_syms) == 0) else "FAIL"
                else:
                    swifi_verdict = "INFO" if len(swifi_hits) > 0 else "WARN_STRIPPED"
                row["swifi_verdict"] = swifi_verdict

                # 4) Vérification des fonctions critiques
                expected_crit = list(CRITICAL_FUNCS_BASE)
                if mode >= 1:
                    expected_crit.append(CRITICAL_FUNC_FAULT)

                present = [fn for fn in expected_crit if symbol_present(fn, defined_syms)]
                missing = [fn for fn in expected_crit if fn not in present]
                crit_verdict = "PASS" if not missing else "CHECK"
                row["present_critical"] = ";".join(present)
                row["missing_critical"] = ";".join(missing)
                row["crit_verdict"] = crit_verdict

                # 5) Lecture des fichiers de pile (.su)
                su_entries = parse_su_files(build_dir)
                for e in su_entries:
                    stack_rows.append(
                        {
                            "cfg": cfg,
                            "opt": opt,
                            "swifi_state": swifi_state,
                            **e,
                        }
                    )

                if su_entries:
                    max_entry = max(su_entries, key=lambda x: int(x["stack_bytes"]))
                    stack_max = int(max_entry["stack_bytes"])
                    stack_max_name = str(max_entry["function"])
                    stack_sum = sum(int(x["stack_bytes"]) for x in su_entries)
                    has_dyn = any("dynamic" in str(x["qualifier"]).lower() for x in su_entries)
                else:
                    stack_max = 0
                    stack_max_name = ""
                    stack_sum = 0
                    has_dyn = False

                sram_est = sram_static + stack_max
                row["stack_max_fn_bytes"] = stack_max
                row["stack_max_fn_name"] = stack_max_name
                row["stack_sum_all_bytes"] = stack_sum
                row["stack_has_dynamic"] = int(has_dyn)
                row["sram_est_with_max_fn"] = sram_est
                row["sram_est_with_max_pct"] = round(sram_est / SRAM_LIMIT_BYTES * 100.0, 2)

                # Verdict global GO / CHECK / FAIL
                if (
                    swifi_verdict == "FAIL"
                    or flash_used > FLASH_LIMIT_BYTES
                    or sram_static > SRAM_LIMIT_BYTES
                ):
                    go_verdict = "FAIL"
                elif (
                    crit_verdict != "PASS"
                    or swifi_verdict == "WARN_STRIPPED"
                    or has_dyn
                    or redef_warn
                    or sram_est >= int(SRAM_LIMIT_BYTES * SRAM_WARN_RATIO)
                ):
                    go_verdict = "CHECK"
                else:
                    go_verdict = "GO"

                row["go_verdict"] = go_verdict
                summary_rows.append(row)
                warn_tag = " [REDEF!]" if redef_warn else ""
                print(
                    f"{go_verdict:<5} | flash={flash_used:>4}o ({row['flash_pct']:>5.2f}%) | "
                    f"sram={sram_static:>3}o (data={data_b:>3} bss={bss_b:>2}) + max_fn={stack_max:>2}o | "
                    f"swifi={swifi_verdict}{warn_tag}"
                )

    # Écriture de size_elf_real.csv
    fieldnames = list(summary_rows[0].keys()) if summary_rows else []
    with OUT_SUMMARY_CSV.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(summary_rows)

    # Écriture de stack_usage_detail_real.csv
    if stack_rows:
        with OUT_STACK_CSV.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(
                f,
                fieldnames=["cfg", "opt", "swifi_state", "su_file", "function", "stack_bytes", "qualifier"],
            )
            writer.writeheader()
            writer.writerows(stack_rows)

    n_go = sum(1 for r in summary_rows if r["go_verdict"] == "GO")
    n_check = sum(1 for r in summary_rows if r["go_verdict"] == "CHECK")
    n_fail = sum(1 for r in summary_rows if r["go_verdict"] == "FAIL")
    print(
        f"\nTerminé : {len(summary_rows)} builds -> {OUT_SUMMARY_CSV.name}"
        + (f" + {OUT_STACK_CSV.name}" if stack_rows else "")
    )
    print(f"Bilan   : GO={n_go} | CHECK={n_check} | FAIL={n_fail}")


if __name__ == "__main__":
    main()