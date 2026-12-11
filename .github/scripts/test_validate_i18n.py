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

    def test_warn_mode_reports_problems_but_exits_zero(self):
        # odooclaw_mcp/es.po currently has empty msgstrs: warn mode must
        # surface them and still exit 0 (staged rollout, spec E1).
        code, out, err = self._run(['validate_i18n.py', '--warn', 'odooclaw_mcp'])
        self.assertEqual(code, 0)
        self.assertIn('warning', err)

    def test_strict_mode_exits_nonzero_on_the_same_module(self):
        code, out, err = self._run(['validate_i18n.py', 'odooclaw_mcp'])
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