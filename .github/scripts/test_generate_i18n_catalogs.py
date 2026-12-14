#!/usr/bin/env python3
"""Tests for generate_i18n_catalogs.py (r4 fix, issue NRA-6113).

The r3 rejection (NRA-6257/6258/6259/6260) pinned three generator defects:
1. the file header comments were emitted as bare text (no ``#``), which
   msgfmt rejects with a fatal error and polib refuses to open;
2. the gettext header was a single ``msgstr`` line instead of the
   multi-line form (``msgid ""`` / ``msgstr ""`` / one field per line)
   that validate_addon.py requires;
3. the base translation memory lived in ``/tmp/base_tm.json``, so a fresh
   checkout regenerated 68/91 catalogs differently — the generator was not
   reproducible.

Run with:  python3 .github/scripts/test_generate_i18n_catalogs.py
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import generate_i18n_catalogs as gen  # noqa: E402
import po as po_lib  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent


def demo_pot_entries() -> list[po_lib.Entry]:
    """A minimal template: header placeholder plus two real msgids."""
    return [
        po_lib.Entry(msgid='', msgstr=''),
        po_lib.Entry(msgid='Hello', comments=['#. module: demo_module']),
        po_lib.Entry(msgid='Settings', comments=['#. module: demo_module']),
    ]


def generate(lang: str = 'de_DE', module: str = 'demo_module') -> str:
    return gen.generate_po(demo_pot_entries(), lang, gen.load_base_tm(), module)


class HeaderCommentTests(unittest.TestCase):
    """Defect 1: bare comment lines are fatal for msgfmt and polib."""

    def test_no_line_is_bare_text(self):
        # Every line must be a comment (starts with #), a field (msgid /
        # msgstr / msgstr[n]), a continuation ("...") or blank.
        for line in generate().splitlines():
            if not line.strip():
                continue
            self.assertTrue(
                line.startswith(('#', 'msgid', 'msgstr', '"')),
                f'bare line in generated output: {line!r}',
            )

    def test_file_header_comments_carry_the_hash_prefix(self):
        text = generate()
        self.assertIn(f'# Translation for demo_module.', text)
        self.assertIn(
            '# This file is distributed under the same license as the demo_module module.',
            text,
        )


class HeaderFormatTests(unittest.TestCase):
    """Defect 2: the gettext header must use the multi-line form."""

    def test_header_is_multi_line_gettext_form(self):
        # validate_addon.py requires the literal 'msgid ""\nmsgstr ""'.
        self.assertIn('msgid ""\nmsgstr ""\n', generate())

    def test_header_fields_are_one_per_continuation_line(self):
        text = generate()
        header = po_lib.header(po_lib.parse_string(text))
        self.assertEqual(header.get('Project-Id-Version'), 'demo_module 18.0')
        self.assertEqual(header.get('MIME-Version'), '1.0')
        self.assertEqual(header.get('Content-Type'), 'text/plain; charset=UTF-8')

    def test_language_header_is_the_res_lang_code(self):
        # pt_BR and pt_PT must not collapse to the same Language value:
        # Odoo's own pt_BR.po declares the full code, and our files are
        # named by res_lang code (odoo/addons/base/data/res.lang.csv).
        pt_br = po_lib.header(po_lib.parse_string(generate('pt_BR')))
        pt_pt = po_lib.header(po_lib.parse_string(generate('pt_PT')))
        self.assertEqual(pt_br.get('Language'), 'pt_BR')
        self.assertEqual(pt_pt.get('Language'), 'pt_PT')
        self.assertNotEqual(pt_br.get('Language'), pt_pt.get('Language'))

    def test_plural_forms_matches_the_language_rule(self):
        for lang in gen.OUTPUT_LANGS:
            header = po_lib.header(po_lib.parse_string(generate(lang)))
            self.assertEqual(
                header.get('Plural-Forms'),
                gen.PLURAL_FORMS[lang],
                lang,
            )

    def test_generated_output_parses_under_the_strict_parser(self):
        # The whole point of the r4 fix: what the generator writes must be
        # what Odoo (polib) and msgfmt can read.
        entries = po_lib.parse_string(generate())
        msgids = [e.msgid for e in entries]
        self.assertEqual(msgids[0], '', 'the header entry comes first')
        self.assertIn('Hello', msgids)
        self.assertIn('Settings', msgids)

    def test_template_comments_are_preserved(self):
        entries = po_lib.parse_string(generate())
        hello = next(e for e in entries if e.msgid == 'Hello')
        self.assertEqual(hello.comments, ['#. module: demo_module'])


class BaseTMReproducibilityTests(unittest.TestCase):
    """Defect 3: the base TM must be committed, not read from /tmp."""

    def test_the_extract_is_committed_in_the_repo(self):
        tm_path = SCRIPTS / 'i18n_base_tm.json'
        self.assertTrue(
            tm_path.exists(),
            'the base TM extract must be committed for reproducibility '
            '(r3 defect: the generator read /tmp/base_tm.json, so a fresh '
            'checkout regenerated 68/91 catalogs differently)',
        )

    def test_load_base_tm_reads_the_repo_file(self):
        repo = json.loads((SCRIPTS / 'i18n_base_tm.json').read_text(encoding='utf-8'))
        self.assertEqual(gen.load_base_tm(), repo)

    def test_load_base_tm_does_not_reference_tmp(self):
        import inspect

        self.assertNotIn('/tmp', inspect.getsource(gen.load_base_tm))

    def test_every_tm_language_is_an_output_language(self):
        tm = gen.load_base_tm()
        self.assertTrue(tm, 'the base TM must not be empty')
        for msgid, trans in tm.items():
            self.assertFalse(msgid.startswith('_'), f'unexpected key: {msgid}')
            for lang in trans:
                self.assertIn(lang, gen.OUTPUT_LANGS, f'{msgid}: {lang}')


class TranslationFallbackTests(unittest.TestCase):
    """The generator must never silently ship an untranslated string.

    A msgid with no translation falls back to the msgid and prints a
    WARNING; the gate then reports it as "untranslated" unless whitelisted.
    These tests pin the fallback contract so a silent gap cannot pass CI.
    """

    def test_unknown_msgid_falls_back_to_the_msgid_with_a_warning(self):
        entries = [po_lib.Entry(msgid='', msgstr=''), po_lib.Entry(msgid='Zz Unknown Zz')]
        import io
        import contextlib

        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            text = gen.generate_po(entries, 'de_DE', {}, 'demo_module')
        self.assertIn('msgid "Zz Unknown Zz"', text)
        self.assertIn('msgstr "Zz Unknown Zz"', text)
        self.assertIn('WARNING', err.getvalue())

    def test_product_translation_wins_over_the_fallback(self):
        # 'Accounting: bank' is covered by PRODUCT_TRANSLATIONS in every
        # output language; the generated msgstr must be the product form,
        # not the English fallback.
        entries = [
            po_lib.Entry(msgid='', msgstr=''),
            po_lib.Entry(msgid='Accounting: bank'),
        ]
        text = gen.generate_po(entries, 'fr_FR', {}, 'demo_module')
        self.assertIn('msgid "Accounting: bank"', text)
        self.assertIn('msgstr "Comptabilité : banque"', text)


if __name__ == '__main__':
    unittest.main(verbosity=2)