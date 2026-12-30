# -*- coding: utf-8 -*-
"""Integrity tests for the consolidated Alucan PVP datasets (NRA-6923).

Stage 1 of the Keyda perfilería project ships two build-time datasets plus the
offline extractor that generated them from the original Alucan workbook
(``lista-pvp-alucan-2026-12-14.xlsx``). There is no Odoo runtime code yet, so
these tests are plain ``unittest`` (stdlib only) and run with::

    cd keyda_perfileria && python3 -m unittest tests.test_alucan_dataset -v

They verify:
  * the committed CSVs (schema, acceptance values from the spec, dedup rules);
  * the pure helpers of ``scripts/extract_alucan_pvp.py`` (ROUND_HALF_UP money
    formatting, nota-D bar lengths).
"""
import csv
import importlib.util
import unittest
from pathlib import Path

MODULE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = MODULE_DIR / "data"
PVP_CSV = DATA_DIR / "alucan_pvp_2026_12_14.csv"
ACR_CSV = DATA_DIR / "alucan_acristalamiento_2026_12_14.csv"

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
PRICE_COLS = [c for c in PVP_HEADER if c.startswith("pvp_")] + ["bruto_crudo"]
ACR_HEADER = [
    "seccion", "junquillo", "sistema", "junquillo_col", "boca_mm",
    "mm_libres", "compatibilidad", "nota", "origen",
]
# The 16 CE series active by default for Keyda quoting (spec NRA-6923).
CE16 = {
    "AL29", "AL16", "AL16E", "AL52", "AL29RPT", "AL67RPT",
    "AL27", "AL28", "AL15", "ALB14", "AL14", "AL14E", "AL14RPT",
    "AL19RPT", "AL126", "AL126RPT",
}
# Pinned row count of the committed dataset (verified against the workbook on
# 2026-12-30: 966 priced sheet-rows, 8 same-product cross-sheet rows merged,
# 3 differently-priced rows kept apart, + 6 note-only references kept empty).
EXPECTED_PVP_ROWS = 964


def _load_script():
    path = MODULE_DIR / "scripts" / "extract_alucan_pvp.py"
    spec = importlib.util.spec_from_file_location("extract_alucan_pvp", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _read_csv(path):
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


class TestHelpers(unittest.TestCase):
    """Pure functions of the extractor: rounding and nota-D bar lengths."""

    @classmethod
    def setUpClass(cls):
        cls.mod = _load_script()

    def test_round_money_half_up(self):
        # Workbook stores 15-decimal floats; the spec mandates ROUND_HALF_UP
        # to 0.01 EUR with the Spanish decimal comma.
        rm = self.mod.round_money
        self.assertEqual(rm("16.654449999999997"), "16,65")  # 1411 L.blan.
        self.assertEqual(rm("17.043494000000003"), "17,04")  # 1412
        self.assertEqual(rm("12.218064"), "12,22")           # 1413
        self.assertEqual(rm("11.298539999999999"), "11,30")  # 1426
        self.assertEqual(rm("11.007916"), "11,01")           # 1427
        self.assertEqual(rm("10.378902"), "10,38")           # 1428
        self.assertEqual(rm("0.87808500000000012"), "0,88")  # N0428
        self.assertEqual(rm("16.655"), "16,66")              # exact half up
        self.assertEqual(rm("0.874"), "0,87")

    def test_fmt_mm(self):
        fmt = self.mod.fmt_mm
        self.assertEqual(fmt("9.6999999999999993"), "9,7")
        self.assertEqual(fmt("10"), "10")
        self.assertEqual(fmt("16.5"), "16,5")
        self.assertEqual(fmt("18.899999999999999"), "18,9")
        self.assertEqual(fmt("20.900000000000002"), "20,9")

    def test_bar_length_nota_d(self):
        bl = self.mod.bar_length_m
        self.assertEqual(bl("precercos", [], "", "C0123"), "6,45")
        self.assertEqual(bl("precercos", [], "", "X999"), "6")
        self.assertEqual(bl("industriales", [], "", "90179"), "6,5")
        self.assertEqual(
            bl("correderos_ce", ["AL14"], "Marco lateral 3 raíles", "1419"),
            "6,45",
        )
        self.assertEqual(bl("convencionales", ["AL7"], "Perfil", "0734"), "")


class TestPvpDataset(unittest.TestCase):
    """Acceptance criteria over the committed PVP CSV."""

    @classmethod
    def setUpClass(cls):
        cls.rows = _read_csv(PVP_CSV)
        cls.by_ref = {}
        for row in cls.rows:
            cls.by_ref.setdefault(row["referencia"], []).append(row)

    def _one(self, ref, serie=None):
        rows = self.by_ref[ref]
        if serie:
            rows = [r for r in rows if serie in r["series"].split(";")]
        self.assertEqual(len(rows), 1, f"ref {ref}: expected 1 row, got {len(rows)}")
        return rows[0]

    def test_file_exists(self):
        self.assertTrue(PVP_CSV.is_file(), f"missing dataset {PVP_CSV}")

    def test_header_exact(self):
        with open(PVP_CSV, newline="", encoding="utf-8") as fh:
            header = next(csv.reader(fh))
        self.assertEqual(header, PVP_HEADER)

    def test_row_count_pinned(self):
        self.assertEqual(len(self.rows), EXPECTED_PVP_ROWS)

    def test_al14_l_blan_acceptance(self):
        expected = {
            "1411": "16,65", "1412": "17,04", "1413": "12,22",
            "1426": "11,30", "1427": "11,01", "1428": "10,38",
        }
        for ref, pvp in expected.items():
            row = self._one(ref, serie="AL14")
            self.assertEqual(row["pvp_02_l_blanc"], pvp, f"{ref} L.blan.")
            self.assertEqual(row["familia"], "correderos_ce")

    def test_n0428_dedup_single_priced_row(self):
        # Six sheets say "Consultar PVP en complementos"; the priced row in
        # Complementos (0.878085) must prevail, exactly once, solo_bruto.
        row = self._one("N0428")
        self.assertEqual(row["solo_bruto"], "1")
        self.assertEqual(row["naturaleza"], "pvp")
        self.assertEqual(row["unidad"], "€/m")
        priced = [row[c] for c in PRICE_COLS if row[c]]
        self.assertEqual(priced, ["0,88"])

    def test_solo_bruto_refs(self):
        for ref in ("1431", "1432", "P2846", "N0428"):
            self.assertEqual(self._one(ref)["solo_bruto"], "1", ref)
        flagged = {r["referencia"] for r in self.rows if r["solo_bruto"] == "1"}
        self.assertEqual(flagged, {"1431", "1432", "P2846", "N0428"})

    def test_1419_linked_to_al14_and_alb14(self):
        # NIT: AL14 sheet row 16 col A = "ALB14" -> link to both series.
        row = self._one("1419")
        self.assertEqual(set(row["series"].split(";")), {"AL14", "ALB14"})

    def test_29311_29331_empty_never_zero(self):
        for ref in ("29311", "29331"):
            row = self._one(ref)
            for col in PRICE_COLS:
                self.assertEqual(row[col], "", f"{ref}.{col} must be empty")

    def test_soportes_solares_neto(self):
        neto = [r for r in self.rows if r["naturaleza"] == "neto"]
        self.assertTrue(neto, "Soportes solares net rows missing")
        for row in neto:
            self.assertEqual(row["unidad"], "€/m")
            self.assertEqual(row["familia"], "industriales")
            self.assertTrue(any(row[c] for c in PRICE_COLS), row["referencia"])

    def test_ch1_chapa_lisa_per_ud(self):
        ch1 = [r for r in self.rows if r["chapa_lisa"] == "1"]
        self.assertGreaterEqual(len(ch1), 16)
        for row in ch1:
            self.assertEqual(row["unidad"], "€/ud")
            self.assertEqual(row["familia"], "laminados")

    def test_ch1_variants_kept(self):
        # CH111 exists as 1-cara and 2-caras laminated variants: both rows
        # must survive consolidation with distinct descriptions.
        rows = self.by_ref.get("CH111", [])
        self.assertEqual(len(rows), 2, "CH111 variants collapsed")
        self.assertNotEqual(rows[0]["descripcion"], rows[1]["descripcion"])
        joined = " ".join(r["descripcion"].lower() for r in rows)
        self.assertIn("cara", joined)

    def test_ch3_cod_alucansa_as_reference(self):
        # CH3 Chapa perforada keeps the ALUCANSA code (column A, "Cod.
        # ALUCANSA") as referencia and moves the sheet-internal code into the
        # description as "(Ref. xxx)". 16 rows on that sheet. (CH2 cuarterones
        # also use CH0xx refs but carry no "(Ref." marker.)
        rows = [r for r in self.rows
                if r["familia"] == "laminados" and "(Ref." in r["descripcion"]]
        self.assertEqual(len(rows), 16)
        for row in rows:
            self.assertRegex(row["referencia"], r"^CH\d{2,3}$")
            self.assertEqual(row["unidad"], "€/ud")

    def test_active_default_only_ce16(self):
        active_series = set()
        for row in self.rows:
            series = set(row["series"].split(";")) - {""}
            should = bool(series & CE16)
            self.assertEqual(
                row["active_default"] == "1", should,
                f"{row['referencia']} series={row['series']}",
            )
            if should:
                active_series |= series & CE16
        self.assertEqual(active_series, CE16, "not all 16 CE series active")

    def test_schema_fields(self):
        for row in self.rows:
            ref = row["referencia"]
            self.assertTrue(ref, "empty referencia")
            self.assertTrue(row["descripcion"], f"{ref}: empty descripcion")
            self.assertIn(row["familia"], {
                "abisagrados_ce", "correderos_ce", "otros_arquitectonicos",
                "convencionales", "industriales", "complementos", "precercos",
                "normalizados", "laminados",
            }, f"{ref}: bad familia {row['familia']!r}")
            self.assertIn(row["unidad"], {"€/m", "€/ud"})
            self.assertIn(row["naturaleza"], {"pvp", "neto"})
            self.assertIn(row["active_default"], {"0", "1"})
            self.assertIn(row["solo_bruto"], {"0", "1"})
            self.assertIn(row["chapa_lisa"], {"0", "1"})
            self.assertRegex(row["longitud_barra_m"], r"^$|^\d+(,\d+)?$")

    def test_price_cells_formatted_or_empty(self):
        for row in self.rows:
            for col in PRICE_COLS:
                val = row[col]
                if val:
                    self.assertRegex(
                        val, r"^\d+,\d{2}$",
                        f"{row['referencia']}.{col}={val!r}",
                    )
                    self.assertNotEqual(val, "0,00")

    def test_no_exact_duplicate_rows(self):
        seen = set()
        for row in self.rows:
            key = tuple(row[c] for c in PVP_HEADER)
            self.assertNotIn(key, seen, f"duplicate row {row['referencia']}")
            seen.add(key)


class TestAcristalamientoDataset(unittest.TestCase):
    """Acceptance criteria over the committed glazing CSV."""

    @classmethod
    def setUpClass(cls):
        cls.rows = _read_csv(ACR_CSV)

    def test_file_exists(self):
        self.assertTrue(ACR_CSV.is_file(), f"missing dataset {ACR_CSV}")

    def test_header_exact(self):
        with open(ACR_CSV, newline="", encoding="utf-8") as fh:
            header = next(csv.reader(fh))
        self.assertEqual(header, ACR_HEADER)

    def test_junquillos_main_matrix(self):
        rows = [r for r in self.rows if r["seccion"] == "mm_libres_junquillos"]
        self.assertTrue(rows)
        # 1674 y 1671 / AL16 / junquillo 1611 -> 12.2 mm (cell C10).
        hit = [r for r in rows
               if r["junquillo"] == "1674 y 1671" and r["sistema"] == "AL16"
               and r["junquillo_col"] == "1611"]
        self.assertEqual(len(hit), 1)
        self.assertEqual(hit[0]["mm_libres"], "12,2")
        # Forward-filled system AL14R (header row 3, col S) with 1661 -> 20,9.
        hit = [r for r in rows if r["sistema"] == "AL14R"
               and r["junquillo"] == "1661"]
        self.assertEqual(len(hit), 1)
        self.assertEqual(hit[0]["mm_libres"], "20,9")
        for row in rows:
            self.assertRegex(row["mm_libres"], r"^\d+(,\d+)?$")

    def test_junquillos_second_matrix(self):
        # Left block of the second matrix: systems ALB2/AL7/AL9/AL20 (row 24).
        rows = [r for r in self.rows
                if r["seccion"] == "mm_libres_junquillos"
                and r["sistema"] in {"ALB2", "AL7", "AL9", "AL20"}]
        # 1671 / ALB2 -> 11,9 (cell B25); 965 / AL9 -> 28 (cell D37).
        vals = {(r["junquillo"], r["sistema"]): r["mm_libres"] for r in rows}
        self.assertEqual(vals.get(("1671", "ALB2")), "11,9")
        self.assertEqual(vals.get(("965", "AL9")), "28")

    def test_bocas_corredoras(self):
        rows = [r for r in self.rows
                if r["seccion"] == "mm_libres_bocas_corredoras"]
        self.assertTrue(rows)
        bocas = {r["boca_mm"] for r in rows}
        self.assertEqual(bocas, {"10", "11", "19", "21", "22", "25",
                                 "26", "29", "31", "34"})
        for row in rows:
            self.assertEqual(row["compatibilidad"], "SÍ")
        # boca 10 is compatible with AL27 but NOT with AL14 (cell L29 = '-').
        pair = {(r["boca_mm"], r["sistema"]) for r in rows}
        self.assertIn(("10", "AL27"), pair)
        self.assertNotIn(("10", "AL14"), pair)
        self.assertIn(("34", "AL19R"), pair)

    def test_notes_and_compatibilities(self):
        notes = " || ".join(r["nota"] for r in self.rows if r["nota"])
        for needle in (
            "Junquillos de AL29 compatibles con",
            "Junquillos de AL16 compatibles con",
            "Compatibilidades sistemas correderos",
            "No disponible",
            "MM LIBRES EN BOCAS DE HOJAS CORREDERAS",
        ):
            self.assertIn(needle, notes)

    def test_origen_cell_references(self):
        for row in self.rows:
            self.assertRegex(
                row["origen"], r"^Acristalamiento![A-Z]+\d+$",
                f"bad origen {row['origen']!r}",
            )


if __name__ == "__main__":
    unittest.main()