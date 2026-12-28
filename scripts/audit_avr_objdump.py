#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Audit binaire automatise ATmega328P via avr-size, avr-nm et avr-objdump.
Remplace l'inspection manuelle Ghidra pour les 28 fichiers .o de build_avr/.

Ameliorations V2 :
  - Filtrage des etiquettes internes AVR (.L*, L0^A, L0\x01) dans parse_nm()
    et parse_objdump_dr() pour ne plus vider les fonctions.
  - Garde-fou anti faux-PASS : si ecu_step est vide, FSM passe en CHECK.
  - Support des immediats hexadecimaux ET decimaux + detection cpi 0x20
    (optimisation GCC equivalente a (raw_hi & 0xE0) != 0).
  - Double verification SWIFI OFF (symboles filtres ET symboles bruts).

Sorties generees dans results/objdump_audit/ :
  - audit_summary.csv                 : tailles, comptages d'instructions et verdicts
  - swifi_check.csv                   : preuve empreinte SWIFI ON vs OFF
  - audit_report.txt                  : synthese comparative + extraits assembleur O2
  - disasm/audit_<cfg>_<opt>.txt      : code C entrelace avec l'assembleur (-d -S -r)
  - plots/avr_flash_and_functions.png : comparaison Flash (.text) et taille par fonction
  - plots/avr_instruction_mix.png     : repartition des familles d'instructions (-Os / -O2)
"""

import csv
import re
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path

try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    HAS_MPL = True
except ImportError:
    HAS_MPL = False

ROOT = Path(__file__).resolve().parent.parent
BUILD_DIR = ROOT / "build_avr"
OUT_DIR = ROOT / "results" / "objdump_audit"
DISASM_DIR = OUT_DIR / "disasm"
PLOT_DIR = OUT_DIR / "plots"

# (nom affiche, prefixe fichier, mode D0..D3, FSM Hamming D+)
CFGS = [
    ("D0",  "D0",      0, False),
    ("D0+", "D0_plus", 0, True),
    ("D1",  "D1",      1, False),
    ("D1+", "D1_plus", 1, True),
    ("D2",  "D2",      2, False),
    ("D2+", "D2_plus", 2, True),
    ("D3",  "D3",      3, False),
    ("D3+", "D3_plus", 3, True),
]
OPTS = ["O0", "Os", "O2"]

# Masques de parite 8 bits attendus pour Hamming(13,8) SECDED
HAMMING_MASKS = {0x55, 0x05, 0x66, 0x06, 0x78, 0x08, 0x80, 0x0F, 0x1F}
# Etats FSM proteges (distance de Hamming >= 4)
FSM_DPLUS_CODES = {0x0F, 0x33, 0x55, 0xAA}

LOAD_OPS = {"ld", "ldd", "lds", "lpm", "elpm"}
STORE_OPS = {"st", "std", "sts"}
BIT_OPS = {
    "eor", "and", "andi", "or", "ori", "com", "neg",
    "lsl", "lsr", "asr", "rol", "ror", "swap", "bst", "bld", "sbr", "cbr",
}
CMP_BR_OPS = {
    "cp", "cpc", "cpi", "cpse", "breq", "brne", "brcc", "brcs",
    "brsh", "brlo", "brmi", "brpl", "brge", "brlt",
    "sbrc", "sbrs", "sbic", "sbis", "rjmp", "jmp", "ijmp",
}
CALL_OPS = {"call", "rcall", "icall"}

RE_SECTION = re.compile(r"^Disassembly of section\s+(\S+):")
RE_FUNC = re.compile(r"^\s*[0-9a-fA-F]+\s+<([^>]+)>:\s*$")
RE_RELOC = re.compile(r"^\s*([0-9a-fA-F]+):\s+(R_AVR_[A-Z0-9_]+)\s+(\S+)")
RE_INSN = re.compile(
    r"^\s*([0-9a-fA-F]+):\s+(?:[0-9a-fA-F]{2}\s+)+([a-zA-Z][a-zA-Z0-9]*)"
    r"(?:\s+([^;]*?))?(?:\s*;\s*(.*))?$"
)
RE_NM_S = re.compile(r"^[0-9a-fA-F]+\s+([0-9a-fA-F]+)\s+([A-Za-z])\s+(\S+)\s*$")
RE_NM = re.compile(r"^[0-9a-fA-F]+\s+([A-Za-z])\s+(\S+)\s*$")
RE_IMM = re.compile(r"(?<![A-Za-z0-9_])0x([0-9a-fA-F]+)|,\s*(-?\d+)\b")
# Garde les vraies fonctions C et clones GCC (*.constprop.0, *.part.0, etc.)
# tout en rejetant les etiquettes internes AVR (.L2, .LBB*, L0^A, L0\x01).
RE_VALID_SYM = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*$")


def run_cmd(cmd):
    res = subprocess.run(
        cmd, capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    if res.returncode != 0:
        raise RuntimeError(f"Erreur sur {' '.join(cmd)}:\n{res.stderr.strip()}")
    return res.stdout


def check_tools():
    missing = [t for t in ("avr-size", "avr-nm", "avr-objdump") if shutil.which(t) is None]
    if missing:
        print(f"[ERREUR] Outils AVR introuvables dans le PATH : {', '.join(missing)}")
        sys.exit(1)
    if not BUILD_DIR.is_dir():
        print(f"[ERREUR] Dossier introuvable : {BUILD_DIR}")
        sys.exit(1)


def parse_size(obj_path):
    out = run_cmd(["avr-size", str(obj_path)])
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    if len(lines) < 2:
        raise RuntimeError(f"Sortie avr-size inattendue pour {obj_path.name}")
    parts = lines[1].split()
    return int(parts[0]), int(parts[1]), int(parts[2])


def parse_nm(obj_path):
    sym_sizes = {}
    out_s = run_cmd(["avr-nm", "-S", "-n", str(obj_path)])
    for ln in out_s.splitlines():
        m = RE_NM_S.match(ln)
        if m:
            size_hex, sym_type, sym_name = m.groups()
            if (
                sym_type in {"T", "t", "D", "d", "B", "b", "R", "r"}
                and RE_VALID_SYM.match(sym_name)
            ):
                sym_sizes[sym_name] = int(size_hex, 16)

    defined_syms = []
    raw_sym_count = 0
    out_plain = run_cmd(["avr-nm", "-n", str(obj_path)])
    for ln in out_plain.splitlines():
        m = RE_NM.match(ln)
        if m:
            sym_type, sym_name = m.groups()
            if sym_type in {"T", "t", "D", "d", "B", "b", "R", "r"}:
                raw_sym_count += 1
                if RE_VALID_SYM.match(sym_name):
                    defined_syms.append((sym_type, sym_name))
    return sym_sizes, defined_syms, raw_sym_count


def parse_objdump_dr(obj_path, func_names=None):
    out = run_cmd(["avr-objdump", "-d", "-r", str(obj_path)])
    funcs = {}
    in_text = False
    cur_func = None
    insns_by_addr = {}

    for ln in out.splitlines():
        ms = RE_SECTION.match(ln)
        if ms:
            sec = ms.group(1)
            in_text = sec.startswith(".text")
            cur_func = None
            insns_by_addr = {}
            continue
        if not in_text:
            continue

        mf = RE_FUNC.match(ln)
        if mf:
            name = mf.group(1)
            if func_names is None or name in func_names:
                cur_func = name
                funcs.setdefault(cur_func, [])
            continue

        mr = RE_RELOC.match(ln)
        if mr:
            r_addr = int(mr.group(1), 16)
            r_type = mr.group(2)
            r_sym = mr.group(3).split("+")[0]
            if r_addr in insns_by_addr:
                insns_by_addr[r_addr]["relocs"].append(f"{r_type}:{r_sym}")
            continue

        mi = RE_INSN.match(ln)
        if mi and cur_func is not None:
            addr = int(mi.group(1), 16)
            mnem = mi.group(2).lower()
            ops = (mi.group(3) or "").strip()
            comment = (mi.group(4) or "").strip()
            entry = {
                "addr": addr,
                "mnem": mnem,
                "ops": ops,
                "comment": comment,
                "relocs": [],
            }
            funcs[cur_func].append(entry)
            insns_by_addr[addr] = entry

    return funcs


def imm_int_values(ops):
    vals = []
    for hex_part, dec_part in RE_IMM.findall(ops):
        if hex_part:
            vals.append(int(hex_part, 16))
        elif dec_part:
            vals.append(int(dec_part, 10))
    return vals


def is_stack_alloc_rcall(insn):
    return insn["mnem"] == "rcall" and insn["ops"] == ".+0" and not insn["relocs"]


def classify_insn(insn):
    mnem = insn["mnem"]
    if is_stack_alloc_rcall(insn):
        return "other"
    if mnem in LOAD_OPS:
        return "load"
    if mnem in STORE_OPS:
        return "store"
    if mnem in BIT_OPS:
        return "bitwise"
    if mnem in CMP_BR_OPS:
        return "cmp_branch"
    if mnem in CALL_OPS:
        return "call"
    return "other"


def format_insn(insn):
    ops_part = f" {insn['ops']}" if insn["ops"] else ""
    rel_part = f"   [{', '.join(insn['relocs'])}]" if insn["relocs"] else ""
    return f"  {insn['addr']:04x}: {insn['mnem']}{ops_part}{rel_part}"


def fmt_hex_list(vals):
    return ",".join(f"0x{v:02X}" for v in vals) if vals else "-"


def audit_ecu_object(label, prefix, mode, is_dplus, opt):
    obj_path = BUILD_DIR / f"ecu_{prefix}_{opt}.o"
    if not obj_path.is_file():
        raise FileNotFoundError(f"Fichier manquant : {obj_path}")

    text_b, data_b, bss_b = parse_size(obj_path)
    sym_sizes, defined_syms, _ = parse_nm(obj_path)
    func_names = {
        name for st, name in defined_syms
        if st in {"T", "t"} and sym_sizes.get(name, 0) > 0
    }
    funcs = parse_objdump_dr(obj_path, func_names if func_names else None)

    all_insns = [ins for flist in funcs.values() for ins in flist]
    cat_counts = Counter(classify_insn(ins) for ins in all_insns)

    pwm_insns = funcs.get("ecu_get_pwm_output", [])
    step_insns = funcs.get("ecu_step", [])
    helper_names = sorted(
        k for k in funcs if k.startswith(("safe_u8_get", "hamming13_"))
    )
    helper_insns = [ins for name in helper_names for ins in funcs[name]]

    if helper_names and mode != 0:
        scope_insns = pwm_insns + helper_insns
        scope_label = "ecu_get_pwm_output + " + "+".join(helper_names)
    else:
        scope_insns = pwm_insns
        scope_label = "ecu_get_pwm_output (inline)"

    n_ld = sum(1 for x in scope_insns if x["mnem"] in {"ld", "ldd", "lds"})
    n_st = sum(1 for x in scope_insns if x["mnem"] in {"st", "std", "sts"})
    n_eor = sum(1 for x in scope_insns if x["mnem"] == "eor")
    n_and = sum(1 for x in scope_insns if x["mnem"] in {"and", "andi"})
    n_or = sum(1 for x in scope_insns if x["mnem"] in {"or", "ori"})
    n_com = sum(1 for x in scope_insns if x["mnem"] == "com")
    n_cp = sum(1 for x in scope_insns if x["mnem"] in {"cp", "cpc", "cpi", "cpse"})
    n_inc = sum(1 for x in scope_insns if x["mnem"] == "inc")

    reloc_targets = {
        r.split(":", 1)[1] for x in scope_insns for r in x["relocs"] if ":" in r
    }
    has_fault_action = ("latch_mem_fault" in reloc_targets) or any(
        x["mnem"] in {"ldi", "ori"}
        and (0x10 in imm_int_values(x["ops"]) or 0x02 in imm_int_values(x["ops"]))
        for x in scope_insns
    )

    imm_andi_ldi = {
        v for x in scope_insns if x["mnem"] in {"andi", "ldi"} for v in imm_int_values(x["ops"])
    }
    has_andi_e0 = any(
        x["mnem"] == "andi" and 0xE0 in imm_int_values(x["ops"]) for x in scope_insns
    )
    # Optimisation GCC equivalente a ((raw_hi & 0xE0) != 0) : raw_hi >= 0x20
    has_cpi_20 = any(
        x["mnem"] == "cpi" and 0x20 in imm_int_values(x["ops"]) for x in scope_insns
    )
    has_upper3_check = has_andi_e0 or has_cpi_20
    found_hamming_masks = sorted(imm_andi_ldi & HAMMING_MASKS)

    # Verification de la protection principale
    prot_details = []
    if mode == 0:
        prot_verdict = "BASELINE"
        prot_details.append("Aucune redondance attendue (reference D0)")
    elif mode == 1:
        has_2_ld = n_ld >= 2
        has_xor_ff = n_eor >= 1 and any(
            x["mnem"] in {"cpi", "subi"} and 0xFF in imm_int_values(x["ops"])
            for x in scope_insns
        )
        has_alt_inv = (n_eor >= 1 and (n_com >= 1 or n_inc >= 1)) or (n_com >= 1 and n_cp >= 1)
        ok = has_2_ld and (has_xor_ff or has_alt_inv) and has_fault_action
        prot_verdict = "PASS" if ok else "CHECK"
        prot_details.append(
            f"scope_insns={len(scope_insns)} ld={n_ld} eor={n_eor} com={n_com} "
            f"xor_ff={has_xor_ff} alt_inv={has_alt_inv} fault_path={has_fault_action}"
        )
    elif mode == 2:
        has_3_ld = n_ld >= 3
        has_vote = (n_and >= 2 and n_or >= 1) or (n_cp >= 2)
        has_scrub_st = n_st >= 3
        ok = has_3_ld and has_vote and has_scrub_st
        prot_verdict = "PASS" if ok else "CHECK"
        prot_details.append(
            f"scope_insns={len(scope_insns)} ld={n_ld} st={n_st} and={n_and} or={n_or} "
            f"cp={n_cp} vote={has_vote} scrub_writes={has_scrub_st}"
        )
    else:  # mode == 3
        has_masks = len(found_hamming_masks) >= 4
        has_fix = (n_eor >= 1) and (n_st >= 2)
        ok = has_upper3_check and has_masks and has_fix and has_fault_action
        prot_verdict = "PASS" if ok else "CHECK"
        prot_details.append(
            f"scope_insns={len(scope_insns)} andi_0xE0={has_andi_e0} cpi_0x20={has_cpi_20} "
            f"masks({len(found_hamming_masks)})={fmt_hex_list(found_hamming_masks)} "
            f"eor={n_eor} st={n_st} fault_path={has_fault_action}"
        )

    # Verification FSM D+ dans ecu_step (comparaisons cpi strictes + garde-fou vide)
    step_cpi = {
        v for x in step_insns if x["mnem"] == "cpi" for v in imm_int_values(x["ops"])
    }
    step_ldi_fsm = sorted({
        v for x in step_insns if x["mnem"] == "ldi" for v in imm_int_values(x["ops"])
    } & FSM_DPLUS_CODES)
    found_fsm = sorted(step_cpi & FSM_DPLUS_CODES)

    if not step_insns:
        fsm_verdict = "CHECK"
    elif is_dplus:
        fsm_verdict = "PASS" if len(found_fsm) >= 3 else "CHECK"
    else:
        leak = bool({0x33, 0xAA} & step_cpi)
        fsm_verdict = "PASS" if not leak else "CHECK"

    # Extraits representatifs pour le rapport (mode O2)
    evidence_lines = []
    if opt == "O2":
        if mode == 1:
            evidence_lines = [
                format_insn(x) for x in scope_insns
                if x["mnem"] in {"ld", "ldd", "eor", "com", "cpi", "subi"}
                or any("latch_mem_fault" in r for r in x["relocs"])
            ][:14]
        elif mode == 2:
            evidence_lines = [
                format_insn(x) for x in scope_insns
                if x["mnem"] in {"ld", "ldd", "and", "or", "cp", "st", "std"}
            ][:16]
        elif mode == 3:
            evidence_lines = [
                format_insn(x) for x in scope_insns
                if (x["mnem"] == "andi" and any(v in (HAMMING_MASKS | {0xE0}) for v in imm_int_values(x["ops"])))
                or (x["mnem"] == "cpi" and 0x20 in imm_int_values(x["ops"]))
                or x["mnem"] in {"eor", "st", "std"}
                or any("latch_mem_fault" in r for r in x["relocs"])
            ][:18]
        if is_dplus:
            fsm_hits = [
                format_insn(x) for x in step_insns
                if x["mnem"] == "cpi" and any(v in FSM_DPLUS_CODES for v in imm_int_values(x["ops"]))
            ][:12]
            if fsm_hits:
                evidence_lines.append("  --- ecu_step (etats Hamming D+) ---")
                evidence_lines.extend(fsm_hits)

    # Genere le fichier assembleur + code C entrelace pour Os et O2
    if opt in {"Os", "O2"}:
        disasm_txt = run_cmd(["avr-objdump", "-d", "-S", "-r", str(obj_path)])
        (DISASM_DIR / f"audit_{prefix}_{opt}.txt").write_text(disasm_txt, encoding="utf-8")

    # Tailles par fonction
    sz_init = sym_sizes.get("ecu_init", 0)
    sz_step = sym_sizes.get("ecu_step", 0)
    sz_pwm = sym_sizes.get("ecu_get_pwm_output", 0)
    sz_other = max(0, text_b - (sz_init + sz_step + sz_pwm))

    return {
        "cfg": label,
        "prefix": prefix,
        "mode": mode,
        "dplus": int(is_dplus),
        "opt": opt,
        "text_bytes": text_b,
        "data_bytes": data_b,
        "bss_bytes": bss_b,
        "fn_ecu_init": sz_init,
        "fn_ecu_step": sz_step,
        "fn_ecu_get_pwm": sz_pwm,
        "fn_other_text": sz_other,
        "n_funcs": len(funcs),
        "total_insns": len(all_insns),
        "scope_insns": len(scope_insns),
        "step_insns": len(step_insns),
        "cnt_load": cat_counts["load"],
        "cnt_store": cat_counts["store"],
        "cnt_bitwise": cat_counts["bitwise"],
        "cnt_cmp_branch": cat_counts["cmp_branch"],
        "cnt_call": cat_counts["call"],
        "cnt_other": cat_counts["other"],
        "scope_ld": n_ld,
        "scope_st": n_st,
        "scope_eor": n_eor,
        "scope_and": n_and,
        "scope_or": n_or,
        "scope_cp": n_cp,
        "scope": scope_label,
        "inlined_safe": int(len(helper_names) == 0),
        "hamming_masks": fmt_hex_list(found_hamming_masks),
        "fsm_cpi_codes": fmt_hex_list(found_fsm),
        "fsm_ldi_codes": fmt_hex_list(step_ldi_fsm),
        "prot_verdict": prot_verdict,
        "fsm_verdict": fsm_verdict,
        "details": "; ".join(prot_details),
        "_evidence": evidence_lines,
        "_sym_sizes": sym_sizes,
    }


def audit_swifi_objects():
    rows = []
    for state in ("ON", "OFF"):
        for opt in ("Os", "O2"):
            obj_path = BUILD_DIR / f"swifi_D3_plus_{state}_{opt}.o"
            if not obj_path.is_file():
                continue
            text_b, data_b, bss_b = parse_size(obj_path)
            _, defined_syms, raw_sym_count = parse_nm(obj_path)
            # func_names=None ici afin de scanner 100 % des instructions brutes
            funcs = parse_objdump_dr(obj_path, func_names=None)
            n_insns = sum(len(v) for v in funcs.values())
            swifi_fns = sorted(name for _, name in defined_syms if "swifi" in name.lower())

            if state == "OFF":
                ok = (
                    text_b == 0 and data_b == 0 and bss_b == 0
                    and n_insns == 0 and len(defined_syms) == 0 and raw_sym_count == 0
                )
                verdict = "PASS" if ok else "FAIL"
            else:
                verdict = "INFO"

            rows.append({
                "file": obj_path.name,
                "state": state,
                "opt": opt,
                "text_bytes": text_b,
                "data_bytes": data_b,
                "bss_bytes": bss_b,
                "defined_syms": len(defined_syms),
                "raw_syms": raw_sym_count,
                "total_insns": n_insns,
                "swifi_functions": ", ".join(swifi_fns) if swifi_fns else "-",
                "verdict": verdict,
            })
    return rows


def write_csv(path, rows, exclude_private=True):
    if not rows:
        return
    keys = [k for k in rows[0].keys() if not (exclude_private and k.startswith("_"))]
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        for r in rows:
            w.writerow({k: r[k] for k in keys})


def make_plots(ecu_rows):
    if not HAS_MPL:
        print("[INFO] matplotlib absent : graphiques ignores.")
        return

    labels = [c[0] for c in CFGS]
    by_key = {(r["cfg"], r["opt"]): r for r in ecu_rows}

    # --- Figure 1 : Taille Flash (.text) et decomposition par fonction (-Os / -O2) ---
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(14.2, 5.8), dpi=150)
    x = list(range(len(labels)))
    w = 0.26

    colors_opt = {"O0": "#94A3B8", "Os": "#2563EB", "O2": "#0F766E"}
    max_text = max(r["text_bytes"] for r in ecu_rows)
    for idx, opt in enumerate(OPTS):
        vals = [by_key[(lb, opt)]["text_bytes"] for lb in labels]
        bars = ax1.bar([i + (idx - 1) * w for i in x], vals, width=w,
                       color=colors_opt[opt], label=f"-{opt}")
        for b, v in zip(bars, vals):
            ax1.text(
                b.get_x() + b.get_width() / 2.0, v + 30, str(v),
                ha="center", va="bottom", fontsize=6.5, rotation=90
            )

    ax1.set_xticks(x)
    ax1.set_xticklabels(labels, fontweight="bold")
    ax1.set_ylabel("Taille Flash .text (octets)")
    ax1.set_title("Empreinte Flash totale (.text) : -O0 vs -Os vs -O2", fontweight="bold")
    ax1.set_ylim(0, max_text * 1.24)
    ax1.grid(axis="y", linestyle="--", alpha=0.4)
    ax1.legend(loc="upper left", frameon=True)

    # Panneau droit : decomposition par fonction (-Os vs -O2 cote a cote)
    w2 = 0.36
    fn_specs = [
        ("fn_ecu_init",    "ecu_init",           "#CBD5E1"),
        ("fn_ecu_step",    "ecu_step",           "#3B82F6"),
        ("fn_ecu_get_pwm", "ecu_get_pwm_output", "#10B981"),
        ("fn_other_text",  "autres (helpers)",   "#F59E0B"),
    ]
    max_fn_tot = max(by_key[(lb, o)]["text_bytes"] for lb in labels for o in ("Os", "O2"))
    for o_idx, opt in enumerate(("Os", "O2")):
        xpos = [i + (o_idx - 0.5) * w2 for i in x]
        bottoms = [0] * len(labels)
        hatch = "//" if opt == "O2" else None
        for key, fn_label, col in fn_specs:
            vals = [by_key[(lb, opt)][key] for lb in labels]
            ax2.bar(
                xpos, vals, width=w2 * 0.92, bottom=bottoms,
                color=col, edgecolor="white", linewidth=0.5,
                hatch=hatch,
                label=fn_label if o_idx == 0 else None,
            )
            bottoms = [b + v for b, v in zip(bottoms, vals)]
        for xp, tot in zip(xpos, bottoms):
            ax2.text(
                xp, tot + 25, f"{opt}", ha="center", va="bottom",
                fontsize=6.5, fontweight="bold", color="#334155"
            )

    ax2.set_xticks(x)
    ax2.set_xticklabels(labels, fontweight="bold")
    ax2.set_ylabel("Taille Flash .text (octets)")
    ax2.set_title("Decomposition par fonction (plein = -Os, hachure = -O2)", fontweight="bold")
    ax2.set_ylim(0, max_fn_tot * 1.15)
    ax2.grid(axis="y", linestyle="--", alpha=0.4)
    ax2.legend(loc="upper left", frameon=True, fontsize=8.5)

    fig.suptitle(
        "Audit AVR-OBJDUMP / AVR-NM (ATmega328P) — Cout memoire Flash par strategie",
        fontsize=12.5, fontweight="bold"
    )
    fig.subplots_adjust(left=0.06, right=0.98, top=0.86, bottom=0.12, wspace=0.18)
    fig.savefig(PLOT_DIR / "avr_flash_and_functions.png")
    plt.close(fig)

    # --- Figure 2 : Mix d'instructions AVR (-Os vs -O2) ---
    fig, axes = plt.subplots(1, 2, figsize=(14.2, 5.6), dpi=150, sharey=True)
    cat_specs = [
        ("cnt_load",       "Lectures (ld/ldd/lds)",   "#0EA5E9"),
        ("cnt_store",      "Ecritures (st/std/sts)",  "#8B5CF6"),
        ("cnt_bitwise",    "Bitwise (eor/and/or...)", "#10B981"),
        ("cnt_cmp_branch", "Tests & sauts",           "#F59E0B"),
        ("cnt_call",       "Appels (call/rcall)",     "#EF4444"),
        ("cnt_other",      "Autres (mov/ldi/arith)",  "#CBD5E1"),
    ]
    max_insns = max(by_key[(lb, o)]["total_insns"] for lb in labels for o in ("Os", "O2"))
    for ax, opt in zip(axes, ("Os", "O2")):
        bottoms = [0] * len(labels)
        for key, cat_label, col in cat_specs:
            vals = [by_key[(lb, opt)][key] for lb in labels]
            ax.bar(
                x, vals, width=0.62, bottom=bottoms,
                color=col, edgecolor="white", linewidth=0.5, label=cat_label
            )
            bottoms = [b + v for b, v in zip(bottoms, vals)]
        for xp, tot in zip(x, bottoms):
            ax.text(xp, tot + 15, str(tot), ha="center", va="bottom", fontsize=8, fontweight="bold")
        ax.set_xticks(x)
        ax.set_xticklabels(labels, fontweight="bold")
        ax.set_title(f"Repartition des instructions AVR (-{opt})", fontweight="bold")
        ax.set_ylim(0, max_insns * 1.14)
        ax.grid(axis="y", linestyle="--", alpha=0.4)

    axes[0].set_ylabel("Nombre total d'instructions dans .text")
    handles, leg_labels = axes[0].get_legend_handles_labels()
    fig.legend(
        handles, leg_labels, loc="lower center", ncol=3,
        frameon=True, bbox_to_anchor=(0.5, 0.02), fontsize=9
    )
    fig.suptitle(
        "Profil statique des instructions machine ATmega328P (D0..D3+)",
        fontsize=12.5, fontweight="bold"
    )
    fig.subplots_adjust(left=0.06, right=0.98, top=0.85, bottom=0.20, wspace=0.08)
    fig.savefig(PLOT_DIR / "avr_instruction_mix.png")
    plt.close(fig)


def write_text_report(ecu_rows, swifi_rows):
    lines = []
    lines.append("================================================================================")
    lines.append("RAPPORT D'AUDIT BINAIRE AUTOMATISE V2 (AVR-SIZE / AVR-NM / AVR-OBJDUMP)")
    lines.append("Cible : ATmega328P (ecu_pedal.c et swifi.c)")
    lines.append("================================================================================")
    lines.append("")
    lines.append("1) VERDICT PROTECTIONS & INLINING (24 objets ecu_*.o)")
    lines.append("-" * 88)
    header = (
        f"{'Cfg':<4} {'Opt':<3} | {'text':>5} {'insns':>5} {'fn':>2} | "
        f"{'init':>4} {'step':>4} {'pwm':>4} {'oth':>4} | "
        f"{'Prot':<8} {'FSM':<5} | Scope"
    )
    lines.append(header)
    lines.append("-" * 88)
    for r in ecu_rows:
        lines.append(
            f"{r['cfg']:<4} {r['opt']:<3} | {r['text_bytes']:>5} {r['total_insns']:>5} {r['n_funcs']:>2} | "
            f"{r['fn_ecu_init']:>4} {r['fn_ecu_step']:>4} {r['fn_ecu_get_pwm']:>4} {r['fn_other_text']:>4} | "
            f"{r['prot_verdict']:<8} {r['fsm_verdict']:<5} | {r['scope']}"
        )

    lines.append("")
    lines.append("2) VERIFICATION EMPREINTE SWIFI (ON vs OFF)")
    lines.append("-" * 88)
    for s in swifi_rows:
        lines.append(
            f"{s['file']:<26} text={s['text_bytes']:>3} o  data={s['data_bytes']} o  "
            f"bss={s['bss_bytes']} o  syms={s['defined_syms']} (brut={s['raw_syms']})  "
            f"insns={s['total_insns']}  -> {s['verdict']}"
        )
        if s["swifi_functions"] != "-":
            lines.append(f"    Fonctions : {s['swifi_functions']}")

    lines.append("")
    lines.append("3) ANALYSE DETAILLEE EN -O2 (preuves assembleur)")
    lines.append("-" * 88)
    for r in ecu_rows:
        if r["opt"] != "O2":
            continue
        lines.append(
            f"\n[{r['cfg']} -O2] text={r['text_bytes']} o | insns={r['total_insns']} "
            f"(step={r['step_insns']}, scope={r['scope_insns']}) | {r['prot_verdict']} | FSM={r['fsm_verdict']}"
        )
        lines.append(f"  Details : {r['details']}")
        lines.append(f"  FSM cpi : {r['fsm_cpi_codes']}   (FSM ldi : {r['fsm_ldi_codes']})")
        if r["_evidence"]:
            lines.append("  Extrait instructions cles :")
            lines.extend(r["_evidence"])

    lines.append("")
    lines.append("4) POURQUOI D2 (-O2) EST PLUS COMPACT QUE D1 (-O2) ?")
    lines.append("-" * 88)
    by_key = {(r["cfg"], r["opt"]): r for r in ecu_rows}
    for pair in (("D1", "D2"), ("D1+", "D2+")):
        if (pair[0], "O2") not in by_key or (pair[1], "O2") not in by_key:
            continue
        a = by_key[(pair[0], "O2")]
        b = by_key[(pair[1], "O2")]
        lines.append(
            f"  {pair[0]:<3}: total={a['text_bytes']:>4} o (init={a['fn_ecu_init']}, step={a['fn_ecu_step']}, "
            f"pwm={a['fn_ecu_get_pwm']}, oth={a['fn_other_text']})"
        )
        lines.append(
            f"  {pair[1]:<3}: total={b['text_bytes']:>4} o (init={b['fn_ecu_init']}, step={b['fn_ecu_step']}, "
            f"pwm={b['fn_ecu_get_pwm']}, oth={b['fn_other_text']})  delta={b['text_bytes'] - a['text_bytes']:+d} o"
        )

    (OUT_DIR / "audit_report.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    check_tools()
    DISASM_DIR.mkdir(parents=True, exist_ok=True)
    PLOT_DIR.mkdir(parents=True, exist_ok=True)

    ecu_rows = []
    for label, prefix, mode, is_dplus in CFGS:
        for opt in OPTS:
            ecu_rows.append(audit_ecu_object(label, prefix, mode, is_dplus, opt))

    swifi_rows = audit_swifi_objects()

    write_csv(OUT_DIR / "audit_summary.csv", ecu_rows)
    write_csv(OUT_DIR / "swifi_check.csv", swifi_rows, exclude_private=False)
    write_text_report(ecu_rows, swifi_rows)
    make_plots(ecu_rows)

    print("=== AUDIT AUTOMATISE AVR-OBJDUMP V2 (Os + O2) ===")
    print(f"{'Cfg':<4} {'Opt':<3} | {'text':>5} {'insns':>5} {'sc_i':>4} | {'step':>4} {'pwm':>4} {'oth':>4} | {'Prot':<8} {'FSM':<5} | {'ld/st/bit/call'}")
    print("-" * 88)
    for r in ecu_rows:
        if r["opt"] not in {"Os", "O2"}:
            continue
        mix = f"{r['cnt_load']}/{r['cnt_store']}/{r['cnt_bitwise']}/{r['cnt_call']}"
        print(
            f"{r['cfg']:<4} {r['opt']:<3} | {r['text_bytes']:>5} {r['total_insns']:>5} {r['scope_insns']:>4} | "
            f"{r['fn_ecu_step']:>4} {r['fn_ecu_get_pwm']:>4} {r['fn_other_text']:>4} | "
            f"{r['prot_verdict']:<8} {r['fsm_verdict']:<5} | {mix}"
        )

    print("\n=== VERIFICATION SWIFI ===")
    for s in swifi_rows:
        print(
            f"  {s['file']:<26} text={s['text_bytes']:>3} o  insns={s['total_insns']:>3}  "
            f"syms={s['defined_syms']} (brut={s['raw_syms']})  -> {s['verdict']}"
        )

    print("\n[TERMINE] Rapport texte  :", OUT_DIR / "audit_report.txt")
    print("[TERMINE] CSV synthetique:", OUT_DIR / "audit_summary.csv")
    print("[TERMINE] CSV SWIFI      :", OUT_DIR / "swifi_check.csv")
    print("[TERMINE] Desassemblages :", DISASM_DIR)
    if HAS_MPL:
        print("[TERMINE] Graphiques     :", PLOT_DIR)


if __name__ == "__main__":
    main()