#!/usr/bin/env python3
"""Extract the Alucan PVP tariff (Excel workbook) into consolidated CSV data.

Build-time tool for the ``keyda_perfileria`` module (NRA-6923). It reads the
original Alucan workbook ``lista-pvp-alucan-2026-12-14.xlsx`` (52 sheets) with
the Python standard library only -- ``zipfile`` + ``xml.etree.ElementTree``
over the OOXML parts, no openpyxl, no pdftotext -- and writes two datasets
into ``data/``:

  * ``alucan_pvp_2026_12_14.csv``
        One row per reference across the 48 price sheets (44 "P.V.P. EUR/m",
        1 "Precios netos EUR/m" -- Soportes solares -- and 3 "P.V.P. EUR/ud"
        laminated sheets CH1/CH3/CH2). Every PVP is rounded HALF-UP to
        0.01 EUR because the workbook stores 15-decimal floats
        (16.654449999999997 -> "16,65"). Prices use the Spanish decimal
        comma, as in the source tariff. Consolidation rule: for a given
        reference, a row with at least one numeric price always prevails over
        rows without price or carrying textual notes ("Consultar PVP en ...");
        note-only references (29311, 29331, ...) are kept with empty cells,
        never with 0.

  * ``alucan_acristalamiento_2026_12_14.csv``
        The "Acristalamiento" sheet: free openings in millimetres (without
        gaskets) per junquillo/system, free openings in sliding-sash mouths
        (compatibility SÍ/-) and the compatibility notes, each row carrying
        its source cell reference for audit.

Usage::

    python3 extract_alucan_pvp.py [--xlsx PATH] [--outdir DIR]

The CSVs are committed outputs; the Odoo module never needs the workbook at
runtime. Default ``--xlsx`` is the canonical NAS copy.
"""
from __future__ import annotations

import argparse
import csv
import re
import sys
import unicodedata
import zipfile
import xml.etree.ElementTree as ET
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
NS_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"

MODULE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_XLSX = Path(
    "/home/nramos/nas-development/clients/keyda/catalogo/"
    "lista-pvp-alucan-2026-12-14.xlsx"
)

# --------------------------------------------------------------------------
# Domain constants (spec NRA-6923)
# --------------------------------------------------------------------------

# The 16 CE (Certificación Energética) series active by default in quoting.
CE16_SERIES = {
    "AL29", "AL16", "AL16E", "AL52", "AL29RPT", "AL67RPT",
    "AL27", "AL28", "AL15", "ALB14", "AL14", "AL14E", "AL14RPT",
    "AL19RPT", "AL126", "AL126RPT",
}

SERIES_FAMILIA = {
    # abisagrados (CE)
    "AL29": "abisagrados_ce", "AL16": "abisagrados_ce",
    "AL16E": "abisagrados_ce", "AL52": "abisagrados_ce",
    "AL29RPT": "abisagrados_ce", "AL16RPT": "abisagrados_ce",
    "AL67RPT": "abisagrados_ce",
    # correderos (CE)
    "AL27": "correderos_ce", "AL28": "correderos_ce", "AL15": "correderos_ce",
    "ALB14": "correderos_ce", "AL14": "correderos_ce", "AL14E": "correderos_ce",
    "AL126": "correderos_ce", "AL14RPT": "correderos_ce",
    "AL19RPT": "correderos_ce", "AL126RPT": "correderos_ce",
    # other architectural series
    "AL30": "otros_arquitectonicos", "ALB5": "otros_arquitectonicos",
    "AL20": "otros_arquitectonicos", "AL13": "otros_arquitectonicos",
    "AL17": "otros_arquitectonicos", "AL90": "otros_arquitectonicos",
    # conventional series
    "AL7": "convencionales", "AL9": "convencionales",
    "AL2": "convencionales", "ALB2": "convencionales", "AL4": "convencionales",
    "Serie 1,5": "convencionales", "AL11": "convencionales",
    "AL5": "convencionales", "AL25": "convencionales",
    # industrial series (sheet token, not the generic "Industrial" section)
    "AL23": "industriales", "AL24": "industriales",
    # section sheets whose A4 token is not a series
    "Industrial": "industriales",
}

# Sheets without an AL series token in A4 (or with a section token).
SECTION_FAMILY = {
    "Industrial": "industriales",
    "Complementos": "complementos",
    "Precercos": "precercos",
    "Normalizados": "normalizados",
}
SHEET_FAMILY_FALLBACK = {
    "P.Composite": "complementos",
    "CH1 Chapa lisa": "laminados",
    "CH3 Chapa perforada": "laminados",
    "CH2 Cuarterones": "laminados",
}

# Row 1 column D markers -> (unidad, naturaleza).
SHEET_MARKERS = {
    "P.V.P. €/m": ("€/m", "pvp"),
    "Precios netos €/m": ("€/m", "neto"),
    "P.V.P. €/ud": ("€/ud", "pvp"),
}
EXPECTED_PRICE_SHEETS = 48  # 44 €/m + 1 neto + 3 €/ud

# References whose price is a raw (unpainted) price only.
SOLO_BRUTO_REFS = {"1431", "1432", "P2846", "N0428"}

PVP_HEADER = [
    "referencia", "descripcion", "series", "familia", "unidad", "naturaleza",
    "solo_bruto", "chapa_lisa", "longitud_barra_m",
    "pvp_01_a_plata", "pvp_02_l_blanc", "pvp_03_verde_bron_oro_inox_tit",
    "pvp_04_negro_vino_azul_esp_bp", "pvp_05_l_mad",
    "pvp_06_trat1_a_plata", "pvp_07_trat2_a_bron_oro_inox_tit",
    "pvp_08_trat2_a_neg_azul", "pvp_09_trat3_a_plata",
    "pvp_10_trat3_a_bron_oro_inox_tit", "pvp_11_trat3_a_neg_azul",
    "bruto_crudo", "active_default",
]
STD_SLOTS = PVP_HEADER[9:14]                       # pvp_01 .. pvp_05
SPECIAL_SLOTS = PVP_HEADER[14:20]                  # pvp_06 .. pvp_11
PRICE_COLS = STD_SLOTS + SPECIAL_SLOTS + ["bruto_crudo"]

ACR_HEADER = [
    "seccion", "junquillo", "sistema", "junquillo_col", "boca_mm",
    "mm_libres", "compatibilidad", "nota", "origen",
]

# Price-column label variants, normalized (see _norm_label).
STD_LABEL_MAP = {
    "a.plata": "pvp_01_a_plata",
    "l.blan": "pvp_02_l_blanc",
    "l.verd": "pvp_03_verde_bron_oro_inox_tit",
    "a.vino": "pvp_04_negro_vino_azul_esp_bp",
    "roble": "pvp_05_l_mad",
    "embe": "pvp_05_l_mad",
    "l.mad": "pvp_05_l_mad",
}
BRUTO_LABELS = {"bruto", "crudo", "s/a"}
SPECIAL_LABEL_RE = re.compile(r"^a\.(plata|bron|neg)$")

# "Acristalamiento" note cells, audit-fixed against the workbook layout
# probed on 2026-12-30 (cell -> dataset section).
ACR_NOTE_CELLS = [
    ("B2", "nota"),
    ("B23", "titulo"),
    ("G22", "compatibilidad"), ("G23", "compatibilidad"),
    ("G24", "compatibilidad"), ("G25", "compatibilidad"),
    ("G26", "compatibilidad"), ("G27", "titulo"),
    ("Q25", "compatibilidad"), ("Q26", "compatibilidad"),
    ("G39", "compatibilidad"), ("G40", "compatibilidad"),
    ("G41", "compatibilidad"), ("G42", "compatibilidad"),
    ("G43", "compatibilidad"), ("G44", "compatibilidad"),
    ("R39", "compatibilidad"),
]

NUM_RE = re.compile(r"^-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?$")
REF_RE = re.compile(r"^[A-Z0-9][A-Z0-9.\-]{0,14}$")
SERIE_TOKEN_RE = re.compile(r"^(?:AL[A-Z0-9]+|Serie 1,5)$")
SERIE_TAG_RE = re.compile(r"^AL[A-Z0-9]+$")
VARIANT_RE = re.compile(r"^(\d+)\s*CARAS?$", re.IGNORECASE)
CH3_CODE_RE = re.compile(r"\b[A-Z]{1,5}\d{1,6}\b")


# --------------------------------------------------------------------------
# Pure helpers
# --------------------------------------------------------------------------

def _deaccent(text):
    return "".join(
        c for c in unicodedata.normalize("NFD", text)
        if unicodedata.category(c) != "Mn"
    )


def round_money(raw):
    """Format a workbook float as EUR with ROUND_HALF_UP to 0.01, comma."""
    value = Decimal(str(raw).strip()).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    return f"{value:.2f}".replace(".", ",")


def fmt_mm(raw):
    """Format a millimetres value: up to 2 decimals, trailing zeros stripped."""
    value = Decimal(str(raw).strip()).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    return f"{value:.2f}".rstrip("0").rstrip(".").replace(".", ",")


def bar_length_m(familia, series, descripcion, referencia):
    """Informational official bar length (nota D of the tariff): 6/6,35/6,45 m.

    Returns "" when the tariff gives no single bar length for the row.
    """
    ref = (referencia or "").strip().upper()
    desc = _deaccent(descripcion or "").lower()
    series = series or []
    if ref == "90179":
        return "6,5"
    if familia == "precercos":
        return "6,45" if ref == "C0123" else "6"
    if "junquillo" in desc:
        return "6"
    if familia == "normalizados":
        return "6,35" if "lama ch" in desc else "6"
    if familia == "complementos":
        if ref in ("70", "98"):
            return "6,35"
        if "tapajuntas" in desc:
            return "6"
        return ""
    if familia == "industriales":
        return "6"
    if familia == "abisagrados_ce":
        if any(s.endswith("RPT") for s in series):
            return "6,35"
        if "zocalo" in desc or "hoja ventana" in desc:
            return "6"
        return "6,35"
    if familia == "correderos_ce":
        if any(s in ("AL126", "AL126RPT") for s in series):
            return "6,35"
        if any(s.endswith("RPT") for s in series):
            return "6,45" if "perimetral" in desc else "6,35"
        if "marco lateral" in desc:
            return "6,45"
        if any(k in desc for k in ("marco superior", "marco inferior", "ruleta")):
            return "6"
        if "hoja lateral" in desc or "hoja central" in desc:
            return "6,35"
        return ""
    return ""


# --------------------------------------------------------------------------
# OOXML reading (stdlib only)
# --------------------------------------------------------------------------

def col_letter(n):
    """1-based column index -> Excel column letters (1 -> "A")."""
    out = ""
    while n:
        n, rem = divmod(n - 1, 26)
        out = chr(65 + rem) + out
    return out


def load_workbook(path):
    """Return [(sheet_name, {row_number: {col_letter: str}})] in workbook order."""
    archive = zipfile.ZipFile(path)
    shared_root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
    shared = [
        "".join(t.text or "" for t in si.iter(NS + "t"))
        for si in shared_root.findall(NS + "si")
    ]
    rels = {
        rel.get("Id"): rel.get("Target")
        for rel in ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
    }
    wb_root = ET.fromstring(archive.read("xl/workbook.xml"))
    sheets = []
    for sh in wb_root.find(NS + "sheets"):
        target = rels[sh.get(f"{NS_R}id")]
        if not target.startswith("xl/"):
            target = "xl/" + target.lstrip("/")
        rows = {}
        for row in ET.fromstring(archive.read(target)).iter(NS + "row"):
            cells = {}
            for cell in row:
                vnode = cell.find(NS + "v")
                if vnode is None or vnode.text is None:
                    continue
                col = re.match(r"([A-Z]+)", cell.get("r")).group(1)
                ctype = cell.get("t")
                if ctype == "s":
                    value = shared[int(vnode.text)]
                elif ctype == "inlineStr":
                    is_node = cell.find(NS + "is")
                    value = (
                        "".join(t.text or "" for t in is_node.iter(NS + "t"))
                        if is_node is not None else ""
                    )
                else:
                    value = vnode.text
                cells[col] = value
            rows[int(row.get("r"))] = cells
        sheets.append((sh.get("name"), rows))
    return sheets


def _norm_label(text):
    text = _deaccent(text).lower()
    text = text.replace("*", "").strip()
    return text.rstrip(".").strip()


def map_price_columns(header_cells):
    """Map D..N header labels to canonical slot names.

    ``header_cells`` is a list of (col_letter, label) for the header row.
    Trailing "A.plata/A.bron/A.neg" runs are the special-treatment columns
    (pvp_06..pvp_11); known labels map by name; unknown labels (e.g. the
    Pantalan "6082") fall back positionally to the first unused standard
    slot; "Bruto"/"Crudo"/"s/a" map to bruto_crudo.
    """
    labels = [(col, text) for col, text in header_cells if text.strip()]
    specials = []
    while len(specials) < 6 and labels and SPECIAL_LABEL_RE.match(
        _norm_label(labels[-1][1])
    ):
        specials.insert(0, labels.pop())
    mapping = {}
    used = set()
    overflow = []
    for col, text in labels:
        norm = _norm_label(text)
        if norm in BRUTO_LABELS:
            mapping[col] = "bruto_crudo"
        elif norm in STD_LABEL_MAP and STD_LABEL_MAP[norm] not in used:
            mapping[col] = STD_LABEL_MAP[norm]
            used.add(STD_LABEL_MAP[norm])
        else:
            for slot in STD_SLOTS:
                if slot not in used:
                    mapping[col] = slot
                    used.add(slot)
                    break
            else:
                overflow.append((col, text))
    if len(specials) + len(overflow) > len(SPECIAL_SLOTS):
        raise ValueError("too many special price columns")
    for idx, (col, _text) in enumerate(specials + overflow):
        mapping[col] = SPECIAL_SLOTS[idx]
    return mapping


# --------------------------------------------------------------------------
# PVP extraction
# --------------------------------------------------------------------------

def _join_series(series_list):
    out = []
    for s in series_list:
        if s and s not in out:
            out.append(s)
    return ";".join(out)


def extract_price_sheet(sheet_name, rows, warnings):
    """Yield (record, priced) for one price sheet, or nothing if not priced."""
    marker = (rows.get(1, {}).get("D") or "").strip()
    if marker not in SHEET_MARKERS:
        return None
    unidad, naturaleza = SHEET_MARKERS[marker]

    # Header row: the one whose column B is "Ref.".
    hdr = None
    for rn in sorted(rows):
        if (rows[rn].get("B") or "").strip() == "Ref.":
            hdr = rn
            break
    if hdr is None:
        warnings.append(f"{sheet_name}: no 'Ref.' header row found")
        return None

    header_cells = [
        (col, (rows[hdr].get(col) or "").strip())
        for col in [col_letter(i) for i in range(4, 15)]  # D..N
    ]
    colmap = map_price_columns(header_cells)
    if not colmap:
        warnings.append(f"{sheet_name}: no price columns mapped")
        return None

    # Series / family from the A4 token.
    token = (rows.get(4, {}).get("A") or "").strip()
    serie = token if SERIE_TOKEN_RE.match(token) else None
    if token in SERIES_FAMILIA:
        familia = SERIES_FAMILIA[token]
    elif token in SECTION_FAMILY:
        familia = SECTION_FAMILY[token]
    else:
        familia = SHEET_FAMILY_FALLBACK.get(sheet_name, "")
        if not familia and token:
            familia = ""  # unresolved; reported at the end
    if not familia:
        warnings.append(f"{sheet_name}: family unresolved (token={token!r})")
        familia = SHEET_FAMILY_FALLBACK.get(sheet_name, "otros_arquitectonicos")

    # CH3 Chapa perforada keeps its ALUCANSA code ("Cod. ALUCANSA") in column
    # A as the reference; column B holds the shape-internal code.
    ch3_mode = any(
        "ALUCANSA" in (rows.get(r, {}).get("A") or "") for r in (2, 3, 4)
    )

    records = []
    current_variant = ""
    for rn in sorted(rows):
        if rn <= hdr:
            continue
        cells = rows[rn]
        # Column A carries row tags: extra series links (NIT 1419 -> ALB14),
        # lamination variants ("1 Cara"/"2 Caras", forward-filled), footnotes
        # and numeric junk (ignored).
        tag = (cells.get("A") or "").strip()
        if tag:
            vm = VARIANT_RE.match(tag)
            if vm:
                n = int(vm.group(1))
                current_variant = f"{n} cara" if n == 1 else f"{n} caras"
            elif SERIE_TAG_RE.match(tag):
                pass  # handled per record below
        if ch3_mode:
            cm = CH3_CODE_RE.search(tag)
            if not cm:
                continue
            ref = cm.group(0)
            rest = (tag[: cm.start()] + tag[cm.end():]).strip()
            desc = " ".join(
                x for x in (rest, (cells.get("C") or "").strip()) if x
            )
            b_code = (cells.get("B") or "").strip()
            if b_code:
                desc = f"{desc} (Ref. {b_code})"
        else:
            ref = (cells.get("B") or "").strip().lstrip("*").strip()
            if not REF_RE.match(ref):
                if ref and re.search(r"\d", ref):
                    warnings.append(
                        f"{sheet_name} r{rn}: B value not taken as reference: "
                        f"{ref!r}"
                    )
                continue
            desc = (cells.get("C") or "").strip()
            if current_variant and not re.search(r"cara|dame", desc, re.I):
                desc = f"{desc} ({current_variant})"

        series_list = ([serie] if serie else [])
        if tag and SERIE_TAG_RE.match(tag) and tag != serie:
            series_list.append(tag)
        series_str = _join_series(series_list)

        prices = {slot: "" for slot in PRICE_COLS}
        priced = 0
        for col, slot in colmap.items():
            raw = (cells.get(col) or "").strip()
            if NUM_RE.match(raw):
                prices[slot] = round_money(raw)
                priced += 1
            # textual notes ("Consultar ...", "(*)") stay empty

        record = {
            "referencia": ref,
            "descripcion": desc,
            "series": series_str,
            "familia": familia,
            "unidad": unidad,
            "naturaleza": naturaleza,
            "solo_bruto": "1" if ref in SOLO_BRUTO_REFS else "0",
            "chapa_lisa": "1" if sheet_name == "CH1 Chapa lisa" else "0",
            "longitud_barra_m": bar_length_m(familia, series_list, desc, ref),
            "active_default": (
                "1" if any(s in CE16_SERIES for s in series_list) else "0"
            ),
        }
        record.update(prices)
        records.append((record, priced > 0))
    return records


def extract_pvp(sheets):
    """Consolidate all price sheets into the final row list."""
    warnings = []
    by_ref = {}
    order = []
    priced_sheets = 0
    priced_rows = 0
    for sheet_name, rows in sheets:
        result = extract_price_sheet(sheet_name, rows, warnings)
        if result is None:
            continue
        priced_sheets += 1
        for record, priced in result:
            priced_rows += int(priced)
            ref = record["referencia"]
            if ref not in by_ref:
                by_ref[ref] = []
                order.append(ref)
            by_ref[ref].append((record, priced))
    if priced_sheets != EXPECTED_PRICE_SHEETS:
        raise SystemExit(
            f"expected {EXPECTED_PRICE_SHEETS} price sheets, found "
            f"{priced_sheets}"
        )

    final = []
    for ref in order:
        entries = by_ref[ref]
        priced = [rec for rec, is_priced in entries if is_priced]
        if not priced:
            # Note-only / empty rows are kept once, with empty price cells.
            final.append(entries[0][0])
            continue
        # Same reference priced in several sheets: rows sharing description
        # AND every price cell are the same product -> merge into one row with
        # the union of their series links. Rows with different prices (e.g.
        # 1642E in AL16E vs AL52) are kept separately: no price is lost.
        groups = {}
        for rec in priced:
            key = (rec["descripcion"],
                   tuple(rec[c] for c in PRICE_COLS))
            groups.setdefault(key, []).append(rec)
        for occ in groups.values():
            base = dict(occ[0])
            if len(occ) > 1:
                merged = []
                for rec in occ:
                    for s in rec["series"].split(";"):
                        if s and s not in merged:
                            merged.append(s)
                base["series"] = ";".join(merged)
                base["active_default"] = (
                    "1" if any(s in CE16_SERIES for s in merged) else "0"
                )
                base["longitud_barra_m"] = bar_length_m(
                    base["familia"], merged, base["descripcion"],
                    base["referencia"],
                )
            final.append(base)
    return final, {"priced_sheets": priced_sheets, "priced_rows": priced_rows,
                   "warnings": warnings}


# --------------------------------------------------------------------------
# Acristalamiento extraction
# --------------------------------------------------------------------------

def extract_acristalamiento(sheets):
    acr = dict(sheets).get("Acristalamiento")
    if acr is None:
        raise SystemExit("sheet 'Acristalamiento' not found in workbook")
    out = []

    def cell(rn, col):
        return (acr.get(rn, {}).get(col) or "").strip()

    # --- main matrix: rows 3 (systems) / 4 (junquillo sub-columns) / 5-21
    systems = {}
    current = ""
    for i in range(2, 22):  # B..U
        col = col_letter(i)
        value = cell(3, col)
        if value:
            current = value
        systems[col] = current
    subcols = {col_letter(i): cell(4, col_letter(i)) for i in range(2, 22)}
    for rn in range(5, 22):
        junquillo = cell(rn, "A")
        if not junquillo:
            continue
        for i in range(2, 22):
            col = col_letter(i)
            raw = cell(rn, col)
            if NUM_RE.match(raw):
                out.append({
                    "seccion": "mm_libres_junquillos",
                    "junquillo": junquillo,
                    "sistema": systems[col],
                    "junquillo_col": subcols.get(col, ""),
                    "boca_mm": "",
                    "mm_libres": fmt_mm(raw),
                    "compatibilidad": "",
                    "nota": "",
                    "origen": f"Acristalamiento!{col}{rn}",
                })

    # --- second matrix, left block: row 24 systems B..E, data rows 25-44
    left_systems = {col_letter(i): cell(24, col_letter(i)) for i in range(2, 6)}
    for rn in range(25, 45):
        junquillo = cell(rn, "A")
        if not junquillo:
            continue
        for i in range(2, 6):
            col = col_letter(i)
            raw = cell(rn, col)
            if NUM_RE.match(raw):
                out.append({
                    "seccion": "mm_libres_junquillos",
                    "junquillo": junquillo,
                    "sistema": left_systems[col],
                    "junquillo_col": "",
                    "boca_mm": "",
                    "mm_libres": fmt_mm(raw),
                    "compatibilidad": "",
                    "nota": "",
                    "origen": f"Acristalamiento!{col}{rn}",
                })

    # --- second matrix, right block: row 28 systems H..O, mouths in G,
    #     data rows 29-38 (SÍ compatible / "-" not compatible)
    right_systems = {
        col_letter(i): cell(28, col_letter(i)) for i in range(8, 16)  # H..O
    }
    for rn in range(29, 39):
        boca = cell(rn, "G")
        if not NUM_RE.match(boca):
            continue
        for i in range(8, 16):
            col = col_letter(i)
            value = cell(rn, col)
            if value.upper() in ("SÍ", "SI"):
                out.append({
                    "seccion": "mm_libres_bocas_corredoras",
                    "junquillo": "",
                    "sistema": right_systems[col],
                    "junquillo_col": "",
                    "boca_mm": fmt_mm(boca),
                    "mm_libres": "",
                    "compatibilidad": "SÍ",
                    "nota": "",
                    "origen": f"Acristalamiento!{col}{rn}",
                })

    # --- notes (audit-fixed cell list), emitted after the data rows
    for ref_cell, seccion in ACR_NOTE_CELLS:
        m = re.match(r"([A-Z]+)(\d+)", ref_cell)
        value = cell(int(m.group(2)), m.group(1))
        if not value:
            continue
        out.append({
            "seccion": seccion,
            "junquillo": "",
            "sistema": "",
            "junquillo_col": "",
            "boca_mm": "",
            "mm_libres": "",
            "compatibilidad": "",
            "nota": value,
            "origen": f"Acristalamiento!{ref_cell}",
        })
    return out


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------

def write_csv(path, header, rows):
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=header, extrasaction="ignore",
                                lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--xlsx", default=str(DEFAULT_XLSX),
                        help="path to lista-pvp-alucan-2026-12-14.xlsx")
    parser.add_argument("--outdir", default=str(MODULE_DIR / "data"),
                        help="output directory for the CSV datasets")
    args = parser.parse_args(argv)

    xlsx = Path(args.xlsx)
    if not xlsx.is_file():
        raise SystemExit(f"workbook not found: {xlsx}")
    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)

    sheets = load_workbook(xlsx)
    pvp_rows, stats = extract_pvp(sheets)
    acr_rows = extract_acristalamiento(sheets)

    pvp_path = outdir / "alucan_pvp_2026_12_14.csv"
    acr_path = outdir / "alucan_acristalamiento_2026_12_14.csv"
    write_csv(pvp_path, PVP_HEADER, pvp_rows)
    write_csv(acr_path, ACR_HEADER, acr_rows)

    for warning in stats["warnings"]:
        print(f"WARNING: {warning}", file=sys.stderr)
    print(f"workbook           : {xlsx}")
    print(f"price sheets       : {stats['priced_sheets']}")
    print(f"priced sheet-rows  : {stats['priced_rows']}")
    print(f"PVP CSV rows       : {len(pvp_rows)} -> {pvp_path}")
    print(f"acristalamiento CSV: {len(acr_rows)} rows -> {acr_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())