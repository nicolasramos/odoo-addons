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