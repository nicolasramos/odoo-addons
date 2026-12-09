#!/usr/bin/env python3
"""i18n gate for the OdooClaw product family.

`validate_addon.py` only checks that a PO file is well formed and that its
msgid/msgstr counts match. That gate passes on an empty catalog, so it cannot
tell a translated module from an untranslated one. This script is the real
gate; it fails on the defects this product has actually shipped:

* a required language with no catalog at all;
* a ``msgid`` present in the template but missing from a catalog, or a catalog
  entry with no template entry behind it;
* a fuzzy entry, an empty ``msgstr``, or a ``msgstr`` still equal to the
  ``msgid`` (outside a closed whitelist of product and technical terms);
* an obsolete entry (``#~``), which silently drops a translation;
* a plural entry with a missing ``msgstr[n]``;
* a ``Plural-Forms`` header that is empty or that belongs to another language;
* a source string written in Spanish, which breaks ``en_US``;
* a glossary term with more than one form, or ``State``/``Status`` collapsing.

Exit status is non-zero when any check fails.

Usage:
    python3 .github/scripts/validate_i18n.py             # whole product family
    python3 .github/scripts/validate_i18n.py <module>   # one module
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import po as po_lib  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]

# The languages the product ships. Verified against res_lang in Odoo 18: the
# file name must match the res_lang code exactly or Odoo never loads it.
KNOWN_LANGUAGES = (
    'ca_ES',
    'de_DE',
    'en_US',
    'es_ES',
    'fr_FR',
    'gl_ES',
    'it_IT',
    'pt_BR',
    'pt_PT',
)

# Odoo's get_po_paths() loads "<base>.po" first and "<lang>.po" second, where
# base is the part before the underscore (verified against odoo 18: es_ES ->
# ['es', 'es_ES'], pt_PT -> ['pt', 'pt_PT'], ...). Two consequences drive the
# file naming here:
#
#   * es_ES is already served by the existing es.po (base fallback), so the
#     seven NEW languages are added, not eight;
#   * a bare "pt.po" would be loaded for BOTH pt_PT and pt_BR, collapsing them
#     into one catalog. Each new language therefore uses its full res_lang code
#     (pt_PT.po, pt_BR.po, ...), which is also what the spec's criterion 1 and
#     risk R9 require.
#
# en_US needs no file: it is served straight from the msgid, and an en_US.po
# would be msgstr == msgid on every entry — the defect this gate exists to
# catch.
#
# REQUIRED_FILES lists the i18n/ file names every product module must carry.
REQUIRED_FILES = ('es.po',) + tuple(
    f'{lang}.po' for lang in KNOWN_LANGUAGES if lang not in ('es_ES', 'en_US')
)

# gettext plural rules, one per language. The rule shipped in the repo was the
# Spanish one everywhere, which is wrong for French and Portuguese.
PLURAL_FORMS = {
    'ca_ES': 'nplurals=2; plural=(n != 1);',
    'de_DE': 'nplurals=2; plural=(n != 1);',
    'en_US': 'nplurals=2; plural=(n != 1);',
    'es_ES': 'nplurals=2; plural=(n != 1);',
    'fr_FR': 'nplurals=2; plural=(n > 1);',
    'gl_ES': 'nplurals=2; plural=(n != 1);',
    'it_IT': 'nplurals=2; plural=(n != 1);',
    'pt_BR': 'nplurals=2; plural=(n > 1);',
    'pt_PT': 'nplurals=2; plural=(n > 1);',
}

# Terms that stay in English in every language: product names and technical
# words with no accepted translation. Everything else is translated.
UNTRANSLATED_WHITELIST = frozenset(
    {
        'CRM',
        'Endpoint',
        'ID',
        'JSON',
        'MCP',
        'Odoo',
        'OdooClaw',
        'OdooClaw Evolution',
        'OdooClaw Live',
        'Overlay',
        'Overlays',
        'Plan',
        'Res',
        'Token',
    }
)

# One canonical form per glossary term and per language. The five terms with no
# occurrence today (Session, Gate, Proposal, Scheduled task, Channel) are
# rules for new strings, not checks: the gate cannot verify an absence.
GLOSSARY = {
    'Artifact': {
        'ca_ES': 'Artefacte',
        'de_DE': 'Artefakt',
        'en_US': 'Artifact',
        'es_ES': 'Artefacto',
        'fr_FR': 'Artefact',
        'gl_ES': 'Artefacto',
        'it_IT': 'Artefatto',
        'pt_BR': 'Artefato',
        'pt_PT': 'Artefacto',
    },
    'Stage': {
        'ca_ES': 'Etapa',
        'de_DE': 'Phase',
        'en_US': 'Stage',
        'es_ES': 'Etapa',
        'fr_FR': 'Étape',
        'gl_ES': 'Etapa',
        'it_IT': 'Fase',
        'pt_BR': 'Etapa',
        'pt_PT': 'Etapa',
    },
}

# Two distinct msgids that both collapsed to "Estado" in Spanish. They must not
# collapse again.
DISTINCT_TERM_PAIRS = (('State', 'Estado'), ('Status', 'Situación'))

# Words that mark a source string as Spanish. A msgid containing one of these
# is a defect: en_US is served from the msgid, so a Spanish source ships
# Spanish to every language.
SOURCE_LANGUAGE_MARKERS = (
    '¿',
    '¡',
    'á',
    'é',
    'í',
    'ó',
    'ú',
    'ñ',
    'Ñ',
    'Abriendo',
    'Abrir',
    'Cancelar',
    'Sugerencias',
    'avisaré',
    'Quieres',
    'qué',
)

# Modules in the product family. Everything else in the repo belongs to another
# product and is out of scope.
PRODUCT_MODULES = (
    'mail_bot_odooclaw',
    'mail_bot_odooclaw_account',
    'mail_bot_odooclaw_crm',
    'mail_bot_odooclaw_expense',
    'mail_bot_odooclaw_fleet',
    'mail_bot_odooclaw_helpdesk',
    'mail_bot_odooclaw_hr',
    'mail_bot_odooclaw_project',
    'mail_bot_odooclaw_purchase',
    'mail_bot_odooclaw_sale',
    'mail_bot_odooclaw_stock',
    'odooclaw_evolution',
    'odooclaw_mcp',
)

# Files in i18n/ that are not a language catalog.
NON_LANGUAGE_FILES = frozenset({'en.po'})

# Base names Odoo loads as a fallback for exactly one target language. The
# product ships es.po, which serves es_ES (odoo get_po_paths: ['es', 'es_ES']).
BASE_NAME_LANGUAGES = {'es': 'es_ES'}


def _msgids(text: str) -> set[str]:
    """Every non-header msgid declared in a PO/POT text."""
    return {entry.msgid for entry in po_lib.parse_string(text) if entry.msgid}


def _lang_of(file_name: str) -> str | None:
    """Return the language code of an i18n file name, or None if not a catalog.

    Accepts a bare file name (``es_ES.po``) or a module-qualified path
    (``mail_bot_odooclaw/es_ES.po``); the language is the last path segment
    without its extension. Base names that Odoo loads as a fallback for a
    single language (``es.po`` -> ``es_ES``) resolve to that language.
    """
    base = file_name.rsplit('/', 1)[-1]
    if not base.endswith('.po') or base in NON_LANGUAGE_FILES:
        return None
    stem = base[:-3]
    if stem in BASE_NAME_LANGUAGES:
        return BASE_NAME_LANGUAGES[stem]
    return stem if stem in KNOWN_LANGUAGES else None


def check_translation_coverage(
    module: str,
    pot_text: str,
    catalogs: dict[str, str],
    required: tuple[str, ...] = REQUIRED_FILES,
) -> list[str]:
    """Every required catalog file must be present and non-empty."""
    problems: list[str] = []
    pot_ids = _msgids(pot_text)
    present = {name.rsplit('/', 1)[-1] for name in catalogs if name.endswith('.po')}

    for file_name in required:
        if file_name not in present:
            problems.append(f'{module}: missing required catalog {file_name}')

    for name, text in sorted(catalogs.items()):
        lang = _lang_of(name)
        if lang is None:
            continue
        entries = [entry for entry in po_lib.parse_string(text) if entry.msgid]
        if not entries:
            problems.append(
                f'{module}/{name}: catalog has no translation while the '
                f'template has {len(pot_ids)} msgids'
            )
    return problems


def check_catalog(
    lang: str,
    module: str,
    po_text: str,
    pot_text: str,
    untranslated_whitelist: frozenset[str] = UNTRANSLATED_WHITELIST,
) -> list[str]:
    """Check one catalog against its template."""
    problems: list[str] = []
    entries = po_lib.parse_string(po_text)
    pot_ids = _msgids(pot_text)
    nplurals = _nplurals(lang)

    catalog_ids: set[str] = set()
    for entry in entries:
        if entry.obsolete:
            problems.append(
                f'{module}/{lang}.po: obsolete entry #~ "{entry.msgid[:40]}"'
            )
            continue
        if not entry.msgid:
            continue  # the header
        catalog_ids.add(entry.msgid)

        if entry.fuzzy:
            problems.append(f'{module}/{lang}.po: fuzzy entry "{entry.msgid[:40]}"')

        if entry.msgid_plural:
            for index in range(nplurals):
                if not entry.plurals.get(index):
                    problems.append(
                        f'{module}/{lang}.po: missing plural form {index} '
                        f'for "{entry.msgid[:40]}"'
                    )
        elif not entry.msgstr:
            problems.append(f'{module}/{lang}.po: empty msgstr for "{entry.msgid[:40]}"')
        elif entry.msgstr == entry.msgid and entry.msgid not in untranslated_whitelist:
            problems.append(f'{module}/{lang}.po: untranslated "{entry.msgid[:40]}"')

    for msgid in sorted(pot_ids - catalog_ids):
        problems.append(f'{module}/{lang}.po: msgid missing from the catalog "{msgid[:40]}"')
    for msgid in sorted(catalog_ids - pot_ids):
        problems.append(f'{module}/{lang}.po: msgstr with no template entry "{msgid[:40]}"')
    return problems


def _nplurals(lang: str) -> int:
    """Number of plural forms the language declares, defaulting to 2."""
    rule = PLURAL_FORMS.get(lang, '')
    match = re.search(r'nplurals=(\d+)', rule)
    return int(match.group(1)) if match else 2


def check_plural_forms(module: str, lang: str, po_text: str) -> list[str]:
    """The Plural-Forms header must be present and correct for the language."""
    expected = PLURAL_FORMS.get(lang)
    if expected is None:
        return []
    problems: list[str] = []
    declared = ''
    for entry in po_lib.parse_string(po_text):
        if entry.msgid:
            continue
        for line in entry.msgstr.splitlines():
            if line.strip().startswith('Plural-Forms:'):
                declared = line.split(':', 1)[1].strip()
        break
    if not declared:
        problems.append(f'{module}/{lang}.po: Plural-Forms header is empty')
    elif declared != expected:
        problems.append(
            f'{module}/{lang}.po: Plural-Forms is "{declared}", expected "{expected}"'
        )
    return problems


def check_no_spanish_source(module: str, pot_text: str) -> list[str]:
    """No source string may be Spanish: en_US is served from the msgid."""
    problems: list[str] = []
    for entry in po_lib.parse_string(pot_text):
        if not entry.msgid:
            continue
        for marker in SOURCE_LANGUAGE_MARKERS:
            if marker in entry.msgid:
                problems.append(
                    f'{module}: source string is Spanish (contains "{marker}"): '
                    f'"{entry.msgid[:50]}"'
                )
                break
    return problems


def check_glossary(catalogs: dict[str, str]) -> list[str]:
    """One form per glossary term, and State/Status must stay distinct.

    ``catalogs`` is keyed by i18n file name (``es_ES.po``), as read from disk.
    """
    problems: list[str] = []
    by_lang: dict[str, dict[str, set[str]]] = {}
    for name, text in catalogs.items():
        lang = _lang_of(name)
        if lang is None:
            continue
        for entry in po_lib.parse_string(text):
            if entry.obsolete or not entry.msgid or not entry.msgstr:
                continue
            by_lang.setdefault(lang, {}).setdefault(entry.msgid, set()).add(entry.msgstr)

    for lang, terms in sorted(by_lang.items()):
        for msgid, forms in sorted(terms.items()):
            if len(forms) > 1:
                problems.append(
                    f'glossary: "{msgid}" has {len(forms)} forms in {lang}: {sorted(forms)}'
                )
            expected = GLOSSARY.get(msgid, {}).get(lang)
            if expected and forms != {expected}:
                problems.append(
                    f'glossary: "{msgid}" in {lang} is {sorted(forms)}, expected ["{expected}"]'
                )

    for lang, terms in sorted(by_lang.items()):
        first, second = DISTINCT_TERM_PAIRS
        left, right = terms.get(first[0]), terms.get(second[0])
        if left and right and left & right:
            problems.append(
                f'glossary: {first[0]} and {second[0]} collapse to '
                f'{sorted(left & right)} in {lang}'
            )
    return problems


def check_module(module_dir: Path, required: tuple[str, ...] = REQUIRED_FILES) -> list[str]:
    """Run every check over one module directory."""
    name = module_dir.name
    i18n = module_dir / 'i18n'
    pot_path = i18n / f'{name}.pot'
    if not pot_path.exists():
        return [f'{name}: no template {pot_path.name}']

    pot_text = pot_path.read_text(encoding='utf-8', errors='replace')
    problems = check_no_spanish_source(name, pot_text)

    catalogs = {
        path.name: path.read_text(encoding='utf-8', errors='replace')
        for path in sorted(i18n.glob('*.po'))
    }
    problems += check_translation_coverage(name, pot_text, catalogs, required)
    for file_name, text in sorted(catalogs.items()):
        lang = _lang_of(file_name)
        if lang is None:
            continue
        problems += check_catalog(lang, name, text, pot_text)
        problems += check_plural_forms(name, lang, text)
    return problems


def discover_modules(root: Path) -> list[Path]:
    """Return the product module directories that exist under root."""
    return [
        root / name
        for name in PRODUCT_MODULES
        if (root / name / '__manifest__.py').exists()
    ]


def main(argv: list[str]) -> int:
    if len(argv) > 1:
        modules = [ROOT / argv[1]]
    else:
        modules = discover_modules(ROOT)

    problems: list[str] = []
    glossary_catalogs: dict[str, str] = {}
    for module_dir in modules:
        if not module_dir.is_dir():
            print(f'skip {module_dir}: not a directory', file=sys.stderr)
            continue
        module_problems = check_module(module_dir)
        problems += module_problems
        i18n = module_dir / 'i18n'
        if i18n.exists():
            for path in sorted(i18n.glob('*.po')):
                glossary_catalogs[path.name] = path.read_text(encoding='utf-8', errors='replace')
        status = 'ok' if not module_problems else f'{len(module_problems)} problem(s)'
        print(f'{module_dir.name}: {status}')

    problems += check_glossary(glossary_catalogs)

    if problems:
        warn = '--warn' in argv
        verb = 'warning' if warn else 'failed'
        print(
            f'\ni18n validation {verb}: {len(problems)} problem(s)',
            file=sys.stderr,
        )
        for problem in problems:
            print(f'  - {problem}', file=sys.stderr)
        # --warn reports without failing the build. It exists for the staged
        # rollout the spec describes (E1 lands the gate in warning mode while
        # E2-E4 add the catalogs); once the catalogs exist it is removed and the
        # gate is strict.
        return 0 if warn else 1
    print('\ni18n validation passed')
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv))