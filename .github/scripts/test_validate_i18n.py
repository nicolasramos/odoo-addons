#!/usr/bin/env python3
"""Tests for the i18n gate (validate_i18n.py).

Run with:  python3 .github/scripts/test_validate_i18n.py
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import validate_i18n  # noqa: E402
from validate_i18n import (  # noqa: E402
    KNOWN_LANGUAGES,
    PLURAL_FORMS,
    REQUIRED_FILES,
    SOURCE_LANGUAGE_MARKERS,
    check_catalog,
    check_glossary,
    check_no_spanish_source,
    check_plural_forms,
    check_pot_markers,
    check_translation_coverage,
)

POT_HEADER = """\
# Translation of Odoo Server.
# This file contains the translation of the following modules:
# \t* demo_module
#
msgid ""
msgstr ""
"Project-Id-Version: demo_module 18.0\\n"
"Plural-Forms: \\n"
"""

PO_HEADER = """\
# Translation of Odoo Server.
#
msgid ""
msgstr ""
"Project-Id-Version: demo_module 18.0\\n"
"Language: {lang}\\n"
"Plural-Forms: {plural}\\n"
"""

FRENCH_PLURAL = 'nplurals=2; plural=(n > 1);'
SPANISH_PLURAL = 'nplurals=2; plural=(n != 1);'


def po(lang: str, entries: str, plural: str = SPANISH_PLURAL) -> str:
    return PO_HEADER.format(lang=lang, plural=plural) + entries


def entry(msgid: str, msgstr: str) -> str:
    return f'\nmsgid "{msgid}"\nmsgstr "{msgstr}"\n'


def entry_plural(msgid: str, plural: str, forms: dict[int, str]) -> str:
    body = f'\nmsgid "{msgid}"\nmsgid_plural "{plural}"\n'
    for index in sorted(forms):
        body += f'msgstr[{index}] "{forms[index]}"\n'
    return body + '\n'


def template(*msgids: str) -> str:
    """A .pot declaring the given msgids, each with an empty msgstr."""
    return POT_HEADER + ''.join(entry(msgid, '') for msgid in msgids)


def all_languages_po(entries: str) -> dict[str, str]:
    """One catalog per required file, each with the right plural rule.

    Mirrors what the product ships: es.po for Spanish (Odoo's base fallback for
    es_ES) plus the seven new languages under their full res_lang code.
    """
    catalogs = {'es.po': po('es_ES', entries.format(lang='es_ES'))}
    for lang in REQUIRED_FILES:
        if lang == 'es.po':
            continue
        code = lang[:-3]
        catalogs[lang] = po(code, entries.format(lang=code), plural=PLURAL_FORMS[code])
    return catalogs


class CheckTranslationCoverageTests(unittest.TestCase):
    def test_reports_every_missing_file(self):
        pot = template('Hello')
        problems = check_translation_coverage(
            'demo_module', pot, {'es.po': po('es_ES', entry('Hello', 'Hola'))}
        )
        joined = '\n'.join(problems)
        for lang in ('pt_PT', 'fr_FR', 'de_DE', 'ca_ES', 'gl_ES', 'it_IT', 'pt_BR'):
            self.assertIn(f'{lang}.po', joined, lang)
        # es.po is present, so it must not be reported.
        self.assertNotIn('missing required catalog es.po', joined)

    def test_passes_when_every_required_file_is_present(self):
        pot = template('Hello')
        catalogs = all_languages_po(entry('Hello', 'Hola-{lang}'))
        problems = check_translation_coverage('demo_module', pot, catalogs)
        self.assertEqual(problems, [])

    def test_ignores_stray_files_that_are_not_a_known_language(self):
        # odoo_agent ships ca.po next to ca_ES.po. A stray file name must not
        # be mistaken for a required catalog.
        pot = template('Hello')
        catalogs = all_languages_po(entry('Hello', 'x-{lang}'))
        catalogs['eu.po'] = po('eu', entry('Hello', 'kaixo'))
        problems = check_translation_coverage('demo_module', pot, catalogs)
        self.assertEqual(problems, [])

    def test_flags_a_catalog_with_no_entries_while_the_template_has_some(self):
        pot = template('Hello')
        header_only = PO_HEADER.format(lang='fr_FR', plural=FRENCH_PLURAL)
        problems = check_translation_coverage('demo_module', pot, {'fr_FR.po': header_only})
        self.assertTrue(any('fr_FR' in problem for problem in problems), problems)


class CheckCatalogTests(unittest.TestCase):
    def test_flags_a_fuzzy_entry(self):
        pot = template('Hello')
        text = po('fr_FR', '\n#, fuzzy' + entry('Hello', 'Bonjour'), plural=FRENCH_PLURAL)
        problems = check_catalog('fr_FR', 'demo_module', text, pot)
        self.assertTrue(any('fuzzy' in problem for problem in problems), problems)

    def test_flags_an_empty_msgstr(self):
        pot = template('Hello')
        text = po('fr_FR', entry('Hello', ''), plural=FRENCH_PLURAL)
        problems = check_catalog('fr_FR', 'demo_module', text, pot)
        self.assertTrue(any('empty' in problem.lower() for problem in problems), problems)

    def test_flags_a_msgstr_equal_to_the_msgid(self):
        pot = template('Hello')
        text = po('fr_FR', entry('Hello', 'Hello'), plural=FRENCH_PLURAL)
        problems = check_catalog('fr_FR', 'demo_module', text, pot)
        self.assertTrue(any('untranslated' in problem for problem in problems), problems)

    def test_allows_a_whitelisted_msgstr_equal_to_the_msgid(self):
        pot = template('OdooClaw')
        text = po('fr_FR', entry('OdooClaw', 'OdooClaw'), plural=FRENCH_PLURAL)
        problems = check_catalog('fr_FR', 'demo_module', text, pot)
        self.assertEqual(problems, [])

    def test_flags_a_msgid_missing_from_the_catalog(self):
        pot = template('Hello', 'World')
        text = po('fr_FR', entry('Hello', 'Bonjour'), plural=FRENCH_PLURAL)
        problems = check_catalog('fr_FR', 'demo_module', text, pot)
        self.assertTrue(any('World' in problem for problem in problems), problems)

    def test_flags_a_catalog_entry_with_no_template_entry(self):
        pot = template('Hello')
        text = po('fr_FR', entry('Hello', 'Bonjour') + entry('Ghost', 'Fantôme'), plural=FRENCH_PLURAL)
        problems = check_catalog('fr_FR', 'demo_module', text, pot)
        self.assertTrue(any('Ghost' in problem for problem in problems), problems)

    def test_flags_an_obsolete_entry(self):
        pot = template('Hello')
        text = po(
            'fr_FR',
            entry('Hello', 'Bonjour') + '\n#~ msgid "Gone"\n#~ msgstr "Parti"\n',
            plural=FRENCH_PLURAL,
        )
        problems = check_catalog('fr_FR', 'demo_module', text, pot)
        self.assertTrue(any('obsolete' in problem.lower() for problem in problems), problems)

    def test_flags_a_plural_entry_with_a_missing_form(self):
        pot = template('%d artifact')
        text = po(
            'fr_FR',
            entry_plural('%d artifact', '%d artifacts', {0: '', 1: 'archiver'}),
            plural=FRENCH_PLURAL,
        )
        problems = check_catalog('fr_FR', 'demo_module', text, pot)
        self.assertTrue(any('plural' in problem.lower() for problem in problems), problems)

    def test_passes_a_clean_catalog(self):
        pot = template('Hello')
        text = po('fr_FR', entry('Hello', 'Bonjour'), plural=FRENCH_PLURAL)
        problems = check_catalog('fr_FR', 'demo_module', text, pot)
        self.assertEqual(problems, [])


class CheckPluralFormsTests(unittest.TestCase):
    def test_flags_an_empty_plural_forms_header(self):
        text = 'msgid ""\nmsgstr ""\n"Plural-Forms: \\n"\n'
        problems = check_plural_forms('mail_bot_odooclaw', 'fr_FR', text)
        self.assertTrue(any('Plural-Forms' in problem for problem in problems), problems)

    def test_flags_a_wrong_plural_rule_for_french(self):
        text = po('fr_FR', entry('Hello', 'Bonjour'), plural=SPANISH_PLURAL)
        problems = check_plural_forms('mail_bot_odooclaw', 'fr_FR', text)
        self.assertTrue(any('fr_FR' in problem for problem in problems), problems)

    def test_accepts_the_french_rule(self):
        text = po('fr_FR', entry('Hello', 'Bonjour'), plural=FRENCH_PLURAL)
        problems = check_plural_forms('mail_bot_odooclaw', 'fr_FR', text)
        self.assertEqual(problems, [])

    def test_accepts_the_spanish_rule_for_spanish(self):
        text = po('es_ES', entry('Hello', 'Hola'))
        problems = check_plural_forms('mail_bot_odooclaw', 'es_ES', text)
        self.assertEqual(problems, [])


class CheckNoSpanishSourceTests(unittest.TestCase):
    def test_flags_a_spanish_msgid(self):
        pot = template('¿Qué quieres cambiar?')
        problems = check_no_spanish_source('odooclaw_evolution', pot)
        self.assertTrue(problems, problems)

    def test_flags_an_accented_msgid(self):
        pot = template('Sugerencias activadas. Te avisaré.')
        problems = check_no_spanish_source('mail_bot_odooclaw', pot)
        self.assertTrue(problems, problems)

    def test_allows_an_english_msgid_that_mentions_odoo(self):
        pot = template('Open the OdooClaw chat')
        problems = check_no_spanish_source('odooclaw_evolution', pot)
        self.assertEqual(problems, [])

    def test_flags_every_marker_in_the_control_list(self):
        for marker in SOURCE_LANGUAGE_MARKERS:
            pot = template(f'prefix {marker} suffix')
            problems = check_no_spanish_source('m', pot)
            self.assertTrue(problems, f'marker {marker} was not flagged')


class CheckPotMarkersTests(unittest.TestCase):
    """Odoo 18 resolves `_()` only for entries whose comments carry the source
    marker (translate.py PYTHON_TRANSLATION_COMMENT / JS_TRANSLATION_COMMENT);
    without it the page renders in English even with a translated catalog
    (NRA-6602 review, lenses UX/UI)."""

    @staticmethod
    def pot(*comment_lines: str, msgid: str = 'No sessions') -> str:
        comments = ''.join(f'{line}\n' for line in comment_lines)
        return POT_HEADER + f'\n{comments}msgid "{msgid}"\nmsgstr ""\n'

    def test_flags_a_python_code_entry_without_the_marker(self):
        pot = self.pot('#. module: m', '#: code:addons/m/controllers/x.py:0')
        problems = check_pot_markers('m', pot)
        self.assertTrue(problems, problems)

    def test_accepts_a_python_code_entry_with_the_marker(self):
        pot = self.pot(
            '#. module: m',
            '#. odoo-python',
            '#: code:addons/m/controllers/x.py:0',
        )
        self.assertEqual(check_pot_markers('m', pot), [])

    def test_flags_a_static_code_entry_carrying_the_wrong_marker(self):
        pot = self.pot(
            '#. module: m',
            '#. odoo-python',
            '#: code:addons/m/static/src/xml/tray.xml:0',
        )
        problems = check_pot_markers('m', pot)
        self.assertTrue(problems, problems)
        self.assertIn('odoo-javascript', problems[0])

    def test_accepts_a_static_code_entry_with_the_js_marker(self):
        pot = self.pot(
            '#. module: m',
            '#. odoo-javascript',
            '#: code:addons/m/static/src/xml/tray.xml:0',
        )
        self.assertEqual(check_pot_markers('m', pot), [])

    def test_ignores_entries_without_code_occurrences(self):
        pot = self.pot('#. module: m', '#: model:ir.ui.menu,name:m.menu_x')
        self.assertEqual(check_pot_markers('m', pot), [])


class CheckGlossaryTests(unittest.TestCase):
    def test_flags_a_glossary_term_with_a_non_canonical_form(self):
        catalogs = {'de_DE.po': po('de_DE', entry('Artifact', 'Artifact'))}
        problems = check_glossary(catalogs)
        self.assertTrue(problems, problems)

    def test_accepts_the_canonical_form(self):
        catalogs = {'es_ES.po': po('es_ES', entry('Artifact', 'Artefacto'))}
        problems = check_glossary(catalogs)
        self.assertEqual(problems, [])

    def test_flags_state_and_status_collapsing_to_one_form(self):
        catalogs = {
            'es_ES.po': po('es_ES', entry('State', 'Estado') + entry('Status', 'Estado')),
        }
        problems = check_glossary(catalogs)
        self.assertTrue(problems, problems)

    def test_passes_a_consistent_glossary(self):
        catalogs = {
            'es_ES.po': po(
                'es_ES',
                entry('Artifact', 'Artefacto') + entry('State', 'Estado') + entry('Status', 'Situación'),
            ),
        }
        problems = check_glossary(catalogs)
        self.assertEqual(problems, [])

    def test_ignores_terms_that_do_not_appear(self):
        # Session / Gate / Proposal have zero occurrences today: the gate must
        # not fail on their absence.
        catalogs = {'es_ES.po': po('es_ES', entry('Artifact', 'Artefacto'))}
        problems = check_glossary(catalogs)
        self.assertEqual(problems, [])

    def test_run_is_exempt_as_a_context_dependent_term(self):
        # "Run" is a noun in one module and a button in another; Odoo 18 ignores
        # msgctxt, so the module is the only disambiguator. The two forms are
        # correct and must not be reported as a glossary drift.
        catalogs = {
            'mail_bot_odooclaw/es.po': po('es_ES', entry('Run', 'Ejecución')),
            'odooclaw_evolution/es.po': po('es_ES', entry('Run', 'Ejecutar')),
        }
        problems = check_glossary(catalogs)
        self.assertFalse(any('"Run"' in p for p in problems), problems)

    def test_a_non_exempt_term_with_two_forms_is_still_flagged(self):
        # The exemption must not swallow real drift: a standard term translated
        # two different ways across modules is a glossary violation.
        catalogs = {
            'mod_a/es.po': po('es_ES', entry('Last Updated by', 'Actualizado por')),
            'mod_b/es.po': po('es_ES', entry('Last Updated by', 'Última actualización por')),
        }
        problems = check_glossary(catalogs)
        self.assertTrue(any('Last Updated by' in p for p in problems), problems)


class MainArgParsingTests(unittest.TestCase):
    """The --warn flag must never be consumed as a module path (r2 defect).

    Security lens NRA-6229: ``validate_i18n.py --warn mail_bot_odooclaw``
    printed "skip .../--warn: not a directory" then "i18n validation passed"
    with exit 0 — the flag swallowed the module argument and the gate validated
    nothing. Fail-open is worse than fail-closed for a quality gate.
    """

    def _run(self, argv):
        import io
        import contextlib

        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = validate_i18n.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_warn_flag_is_not_treated_as_a_module(self):
        # --warn before the module: the module must still be validated.
        code, out, err = self._run(['validate_i18n.py', '--warn', 'odooclaw_evolution'])
        self.assertIn('odooclaw_evolution:', out, err)
        self.assertNotIn('--warn', err, 'the flag leaked into a module path')

    def test_warn_after_module_is_not_a_module_either(self):
        code, out, err = self._run(['validate_i18n.py', 'odooclaw_evolution', '--warn'])
        self.assertIn('odooclaw_evolution:', out, err)

    def _write_broken_module(self, tmp: str, name: str = 'warn_module') -> None:
        """A synthetic module whose only defect is an empty msgstr.

        r4 repair: these two tests used to run against odooclaw_mcp's real
        tree, so they tested the state of the repo, not the exit-code
        contract — when the tree went clean they failed with no warning and
        exit 0 (the r3 "broken gate tests"). A synthetic fixture with a
        known defect pins the contract permanently.
        """
        mod = Path(tmp) / name
        i18n = mod / 'i18n'
        i18n.mkdir(parents=True)
        (mod / '__manifest__.py').write_text(
            "{'name': 'warn', 'version': '18.0.1.0.0'}"
        )
        (i18n / f'{name}.pot').write_text(template('Hello'))
        (i18n / 'es.po').write_text(po('es_ES', entry('Hello', '')))

    def test_warn_mode_reports_problems_but_exits_zero(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            self._write_broken_module(tmp)
            original_root = validate_i18n.ROOT
            validate_i18n.ROOT = Path(tmp)
            try:
                code, out, err = self._run(['validate_i18n.py', '--warn', 'warn_module'])
            finally:
                validate_i18n.ROOT = original_root
        self.assertEqual(code, 0)
        self.assertIn('warning', err)
        self.assertIn('empty msgstr', err)

    def test_strict_mode_exits_nonzero_on_the_same_module(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            self._write_broken_module(tmp)
            original_root = validate_i18n.ROOT
            validate_i18n.ROOT = Path(tmp)
            try:
                code, out, err = self._run(['validate_i18n.py', 'warn_module'])
            finally:
                validate_i18n.ROOT = original_root
        self.assertNotEqual(code, 0)
        self.assertIn('failed', err)

    def test_unknown_module_is_reported_not_skipped_silently(self):
        code, out, err = self._run(['validate_i18n.py', 'no_such_module'])
        self.assertNotEqual(code, 0, 'an unknown module must fail, not pass')
        self.assertIn('no_such_module', err + out)

    def test_strict_quality_fails_on_a_synthetic_quality_defect(self):
        # Build a module whose es.po has an empty msgstr (a quality defect) and
        # nothing else wrong. --strict-quality must fail; the default mode must
        # also fail; and a module with ONLY missing catalogs must pass
        # --strict-quality (checked separately against the real tree).
        import tempfile
        import os

        with tempfile.TemporaryDirectory() as tmp:
            mod = os.path.join(tmp, 'bad_module')
            os.makedirs(os.path.join(mod, 'i18n'))
            with open(os.path.join(mod, '__manifest__.py'), 'w') as fh:
                fh.write("{'name': 'bad', 'version': '18.0.1.0.0'}")
            with open(os.path.join(mod, 'i18n', 'bad_module.pot'), 'w') as fh:
                fh.write(template('Hello'))
            with open(os.path.join(mod, 'i18n', 'es.po'), 'w') as fh:
                fh.write(po('es_ES', entry('Hello', '')))
            # point the gate's ROOT at the temp tree
            original_root = validate_i18n.ROOT
            validate_i18n.ROOT = Path(tmp)
            try:
                code_q, _, err_q = self._run(['validate_i18n.py', '--strict-quality', 'bad_module'])
                code_d, _, err_d = self._run(['validate_i18n.py', 'bad_module'])
            finally:
                validate_i18n.ROOT = original_root
        self.assertNotEqual(code_q, 0, 'an empty msgstr must fail strict-quality')
        self.assertNotEqual(code_d, 0, 'an empty msgstr must fail the default mode')

    def test_quality_problem_classifier(self):
        from validate_i18n import _is_quality_problem

        self.assertFalse(_is_quality_problem('mail_bot_odooclaw: missing required catalog fr_FR.po'))
        self.assertTrue(_is_quality_problem('mail_bot_odooclaw/es_ES.po: empty msgstr for "X"'))
        self.assertTrue(_is_quality_problem('mail_bot_odooclaw: source string is Spanish'))
        self.assertTrue(_is_quality_problem('mail_bot_odooclaw/es_ES.po: msgid missing from the catalog "X"'))
        self.assertTrue(_is_quality_problem('mail_bot_odooclaw/es_ES.po: Plural-Forms header is empty'))
        self.assertTrue(_is_quality_problem('glossary: State and Status collapse'))


class GlossaryKeyingTests(unittest.TestCase):
    """The glossary check must see every module's catalog, not one per file name.

    UX lens NRA-6230 defect 2: ``main()`` keyed ``glossary_catalogs`` by
    ``path.name``, so the thirteen ``es.po`` collapsed into a single key and the
    State/Status collapse in odooclaw_evolution was invisible to the gate. The
    fix keys by module-qualified path; these tests pin that contract.
    """

    def test_module_qualified_keys_are_distinct(self):
        from validate_i18n import collect_glossary_catalogs
        import tempfile
        import os

        # Both modules collapse State/Status to «Estado» — the exact r2 defect.
        # The old gate keyed by path.name, so only the last es.po read survived
        # and the collapse was invisible. With module-qualified keys both
        # catalogs are seen and the collapse is reported, naming the modules.
        with tempfile.TemporaryDirectory() as tmp:
            for module in ('mod_a', 'mod_b'):
                d = os.path.join(tmp, module, 'i18n')
                os.makedirs(d)
                with open(os.path.join(d, 'es.po'), 'w') as fh:
                    fh.write(
                        PO_HEADER.format(lang='es_ES', plural=SPANISH_PLURAL)
                        + entry('State', 'Estado')
                        + entry('Status', 'Estado')
                    )
            catalogs = collect_glossary_catalogs(
                Path(tmp), modules=[Path(tmp) / 'mod_a', Path(tmp) / 'mod_b']
            )
        self.assertEqual(len(catalogs), 2, 'both es.po files must be kept, not collapsed')
        problems = check_glossary(catalogs)
        self.assertTrue(
            any('collapse' in problem for problem in problems),
            f'the State/Status collapse must be detected: {problems}',
        )
        self.assertTrue(
            any('mod_a' in problem and 'mod_b' in problem for problem in problems),
            f'the report must name both modules: {problems}',
        )

    def test_correct_catalogs_are_not_reported(self):
        from validate_i18n import collect_glossary_catalogs
        import tempfile
        import os

        with tempfile.TemporaryDirectory() as tmp:
            d = os.path.join(tmp, 'mod_ok', 'i18n')
            os.makedirs(d)
            with open(os.path.join(d, 'es.po'), 'w') as fh:
                fh.write(
                    PO_HEADER.format(lang='es_ES', plural=SPANISH_PLURAL)
                    + entry('State', 'Estado')
                    + entry('Status', 'Situación')
                    + entry('Artifact', 'Artefacto')
                )
            catalogs = collect_glossary_catalogs(
                Path(tmp), modules=[Path(tmp) / 'mod_ok']
            )
        self.assertEqual(check_glossary(catalogs), [])

    def test_collect_glossary_catalogs_skips_non_catalog_files(self):
        from validate_i18n import collect_glossary_catalogs
        import tempfile
        import os

        with tempfile.TemporaryDirectory() as tmp:
            d = os.path.join(tmp, 'mod', 'i18n')
            os.makedirs(d)
            with open(os.path.join(d, 'en.po'), 'w') as fh:
                fh.write('msgid ""\nmsgstr ""\n')
            with open(os.path.join(d, 'notes.txt'), 'w') as fh:
                fh.write('ignore me')
            catalogs = collect_glossary_catalogs(Path(tmp), modules=[Path(tmp) / 'mod'])
        self.assertEqual(catalogs, {}, 'en.po and non-.po files are not catalogs')


class PoSyntaxStrictnessTests(unittest.TestCase):
    """po.parse_string must reject what msgfmt and polib reject (r3 defect).

    Security lens NRA-6257 / Código NRA-6260: the parser silently dropped
    bare text lines (no ``#``, not a field, not a continuation), so the gate
    exited 0 over 91 catalogs that ``msgfmt -c`` rejects with a fatal error
    and that Odoo's PoFileReader (polib) cannot load at all — the UI stayed
    in English with no error anywhere. A gate that cannot see broken files
    is worse than no gate: it certifies unloadable catalogs as valid.
    """

    def test_bare_text_line_is_rejected_with_its_line_number(self):
        import po as po_lib

        text = 'Translation for demo.\nmsgid ""\nmsgstr ""\n'
        with self.assertRaises(po_lib.PoSyntaxError) as ctx:
            po_lib.parse_string(text)
        self.assertEqual(ctx.exception.line_number, 1)

    def test_bare_line_after_valid_entries_is_rejected(self):
        import po as po_lib

        text = (
            'msgid ""\nmsgstr ""\n\n'
            'msgid "Hello"\nmsgstr "Hola"\n\n'
            'Stray text line\n'
        )
        with self.assertRaises(po_lib.PoSyntaxError) as ctx:
            po_lib.parse_string(text)
        self.assertEqual(ctx.exception.line_number, 7)

    def test_orphan_continuation_line_is_rejected(self):
        # A quoted line before any field has nothing to continue into.
        import po as po_lib

        text = '"orphan continuation"\nmsgid "Hello"\nmsgstr "Hola"\n'
        with self.assertRaises(po_lib.PoSyntaxError) as ctx:
            po_lib.parse_string(text)
        self.assertEqual(ctx.exception.line_number, 1)

    def test_valid_po_text_still_parses(self):
        # Hardening must not break well-formed files: comments, entries,
        # multi-line fields and obsolete entries all keep working.
        import po as po_lib

        text = (
            PO_HEADER
            + entry('Hello', 'Hola')
            + '\nmsgid "Wrapped"\n" message"\nmsgstr "Envuelto"\n'
            + '\n#~ msgid "Gone"\n#~ msgstr "Parti"\n'
        )
        entries = po_lib.parse_string(text)
        self.assertEqual(
            [e.msgid for e in entries], ['', 'Hello', 'Wrapped message', 'Gone']
        )
        self.assertTrue(entries[3].obsolete)
        self.assertEqual(entries[3].msgstr, 'Parti')

    def test_error_carries_the_offending_line(self):
        import po as po_lib

        text = 'msgid ""\nmsgstr ""\n\nOops not a field\n'
        with self.assertRaises(po_lib.PoSyntaxError) as ctx:
            po_lib.parse_string(text)
        self.assertIn('Oops not a field', str(ctx.exception))


class GateSyntaxTests(unittest.TestCase):
    """The gate must see malformed catalogs, not pass them (r3 false green).

    UI lens NRA-6259: 91 catalogs failed msgfmt and polib — Odoo could not
    load a single one — while validate_i18n.py exited 0 ("i18n validation
    passed"). The gate now checks PO syntax and the multi-line gettext
    header form that validate_addon.py requires and Odoo's exporter writes.
    """

    def _check(self, catalogs: dict[str, str], module: str = 'broken_module') -> list[str]:
        """Run check_module over a synthetic module holding the given catalogs."""
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            mod = Path(tmp) / module
            i18n = mod / 'i18n'
            i18n.mkdir(parents=True)
            (mod / '__manifest__.py').write_text(
                "{'name': 'broken', 'version': '18.0.1.0.0'}"
            )
            (i18n / f'{module}.pot').write_text(template('Hello'))
            for name, text in catalogs.items():
                (i18n / name).write_text(text)
            return validate_i18n.check_module(mod)

    def test_bare_lines_in_a_catalog_are_reported(self):
        # The exact r3 shape: two bare lines before the header.
        text = (
            'Translation for broken_module.\n'
            'This file is distributed under the same license as the module.\n'
            + PO_HEADER.format(lang='de_DE', plural=PLURAL_FORMS['de_DE'])
            + entry('Hello', 'Hallo')
        )
        problems = self._check({'de_DE.po': text})
        joined = '\n'.join(problems)
        # Fail-fast, like msgfmt and polib: the first offending line is
        # named with its number and excerpt.
        self.assertIn('syntax', joined.lower(), problems)
        self.assertIn('line 1', joined, problems)
        self.assertIn('Translation for broken_module.', joined, problems)

    def test_a_bare_line_hides_the_entries_after_it(self):
        # The false green was not only silence: the dropped lines also made
        # the catalog look truncated. The syntax problem must be reported so
        # the file is never semantically "checked" over a misparse.
        text = (
            PO_HEADER.format(lang='fr_FR', plural=FRENCH_PLURAL)
            + entry('Hello', 'Bonjour')
            + '\nThis line is bare and must be rejected\n'
        )
        problems = self._check({'fr_FR.po': text})
        self.assertTrue(
            any('syntax' in p.lower() for p in problems),
            f'a bare line inside an otherwise valid catalog must be reported: {problems}',
        )

    def test_single_line_header_is_reported(self):
        # Valid PO syntax, but the header is one long msgstr line: msgfmt
        # accepts it, yet validate_addon.py rejects it ("missing a gettext
        # header") and it diverges from every shipped catalog (r3 defect).
        text = (
            '# Translation of demo.\n'
            '#\n'
            'msgid ""\n'
            'msgstr "Project-Id-Version: demo 18.0\\n'
            'Language: de_DE\\n'
            'Plural-Forms: nplurals=2; plural=(n != 1);\\n"\n'
            '\n'
            'msgid "Hello"\n'
            'msgstr "Hallo"\n'
        )
        problems = self._check({'de_DE.po': text})
        self.assertTrue(
            any('header' in p.lower() for p in problems),
            f'a single-line header must be reported: {problems}',
        )

    def test_missing_language_field_is_reported(self):
        text = (
            '# Translation of demo.\n'
            '#\n'
            'msgid ""\n'
            'msgstr ""\n'
            '"Project-Id-Version: demo 18.0\\n"\n'
            '"Plural-Forms: nplurals=2; plural=(n != 1);\\n"\n'
            '\n'
            'msgid "Hello"\n'
            'msgstr "Hallo"\n'
        )
        problems = self._check({'de_DE.po': text})
        self.assertTrue(
            any('Language' in p for p in problems),
            f'a header without a Language field must be reported: {problems}',
        )

    def test_clean_catalogs_have_no_syntax_or_header_problems(self):
        # Guard against over-strictness: well-formed catalogs must stay clean.
        catalogs = all_languages_po(entry('Hello', 'Hola-{lang}'))
        problems = self._check(catalogs)
        self.assertEqual(problems, [])

    def test_the_shipped_tree_parses_under_the_strict_parser(self):
        # r3 evidence, pinned: every catalog and template the product ships
        # must be loadable PO. Before the r4 fix this listed 91 failures.
        import po as po_lib

        bad = []
        for path in sorted(validate_i18n.ROOT.glob('*/i18n/*.po')) + sorted(
            validate_i18n.ROOT.glob('*/i18n/*.pot')
        ):
            try:
                po_lib.parse_po(path)
            except po_lib.PoSyntaxError as exc:
                bad.append(f'{path.relative_to(validate_i18n.ROOT)}: {exc}')
        self.assertEqual(bad, [], f'{len(bad)} shipped files are not loadable PO')


class KnownLanguagesTests(unittest.TestCase):
    def test_the_nine_languages_are_listed(self):
        self.assertEqual(
            sorted(KNOWN_LANGUAGES),
            ['ca_ES', 'de_DE', 'en_US', 'es_ES', 'fr_FR', 'gl_ES', 'it_IT', 'pt_BR', 'pt_PT'],
        )

    def test_every_language_has_a_plural_rule(self):
        for lang in KNOWN_LANGUAGES:
            self.assertIn(lang, PLURAL_FORMS, lang)
            self.assertTrue(PLURAL_FORMS[lang].startswith('nplurals='))

    def test_required_files_use_full_codes_and_es_base(self):
        # es.po is the base fallback Odoo loads for es_ES; the seven new
        # languages use their full res_lang code so pt.po never collapses
        # pt_PT and pt_BR into one catalog.
        self.assertEqual(REQUIRED_FILES[0], 'es.po')
        self.assertNotIn('es_ES.po', REQUIRED_FILES)
        self.assertNotIn('en_US.po', REQUIRED_FILES)
        self.assertIn('pt_PT.po', REQUIRED_FILES)
        self.assertIn('pt_BR.po', REQUIRED_FILES)
        self.assertNotIn('pt.po', REQUIRED_FILES)

    def test_es_po_resolves_to_es_es(self):
        from validate_i18n import _lang_of

        self.assertEqual(_lang_of('es.po'), 'es_ES')
        self.assertEqual(_lang_of('mail_bot_odooclaw/es.po'), 'es_ES')
        self.assertEqual(_lang_of('fr_FR.po'), 'fr_FR')
        self.assertIsNone(_lang_of('eu.po'))
        self.assertIsNone(_lang_of('en.po'))

    def test_a_bare_pt_po_is_not_treated_as_a_language(self):
        # pt.po would be loaded by Odoo for BOTH pt_PT and pt_BR; the gate must
        # not silently accept it as a catalog for either.
        from validate_i18n import _lang_of

        self.assertIsNone(_lang_of('pt.po'))


if __name__ == '__main__':
    unittest.main(verbosity=2)