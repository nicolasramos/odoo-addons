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
#
# Beyond the spec §4.3 list, three additions are needed for the delivered
# catalogs and are declared here so the decision is auditable:
#   * "Error" is the identical Spanish word (Odoo's own base catalog keeps it);
#   * "OdooClaw MCP" is a product name built from two whitelisted terms;
#   * "Pipeline"/"Pipelines" brand the product's feature — translating them to
#     «Canal» would collide with Channel→«Canal» (spec §4), and no other accepted
#     Spanish term exists, so the product name stands.
UNTRANSLATED_WHITELIST = frozenset(
    {
        'CRM',
        'Endpoint',
        'Error',
        'ID',
        'JSON',
        'MCP',
        'Odoo',
        'OdooClaw',
        'OdooClaw Evolution',
        'OdooClaw Live',
        'OdooClaw MCP',
        'OdooClaw Pipeline',
        'OdooClaw Pipelines',
        'Overlay',
        'Overlays',
        'Pipeline',
        'Pipelines',
        'Plan',
        'Res',
        'Token',
        # Standard terms where the Odoo base catalog has msgstr == msgid in some
        # languages (e.g., "Document" in French, "Mode" in French, "Type" in
        # French). These are legitimate translations, not untranslated strings.
        'Action',
        'Actions',
        'Area',
        'Assistant',  # fr_FR: l'assistant s'écrit 'Assistant' (msgstr == msgid)
        'Cadence',  # fr_FR: «Cadence» est le terme exact (NRA-6603)
        'Code',
        'Contact',
        'Conversation',
        'Description',
        'Document',
        'Documents',
        'Forge',
        'Helpdesk',
        'Instructions',
        'Level',
        'Log',
        'Menu',
        'Message',
        'Minutes',  # fr_FR: le pluriel exact (NRA-6603)
        'Mode',
        'Session',  # fr_FR: la session se llama 'Session' (msgstr == msgid)
        'Sessions',  # fr_FR and ca_ES: the plural is spelled like the msgid
        'Model',
        'Module',
        'Name',
        'Note',
        'Notes',
        'Pause',  # de_DE/fr_FR: «Pause» est le terme exact (NRA-6603)
        'Payload',
        'Plans',
        'Rollback',
        'Snapshot',
        'Status',
        'Type',
        # NRA-6604: the proof card labels a JSON key "version". German and
        # French keep it identical to the source ("Version"), exactly as the
        # Odoo base catalog does — a legitimate translation, not an
        # untranslated string. Same mechanism as "Module"/"Mode" above.
        'Version',
        'Workspace',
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

# Terms whose translation legitimately differs by module because the English
# word is context-dependent. Odoo 18 ignores msgctxt in .po loading, so the
# module is the only disambiguator and these are exempt from the cross-module
# uniformity check. "Run": noun «Ejecución» (mail_bot pipeline run record) vs
# button «Ejecutar» (odooclaw_evolution overlay action) — spec §4.2.
# "Check": noun «Verificación» (artifact role: a check that ran) vs button
# «Comprobar» (odooclaw_evolution overlay action).
CONTEXT_DEPENDENT_TERMS = frozenset({'Run', 'Check'})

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


# The multi-line gettext header form: a line ``msgid ""`` followed by a line
# ``msgstr ""`` (empty), then one header field per continuation line. This is
# what validate_addon.py requires (CI static job), what Odoo's exporter
# writes, and what the r3 catalogs got wrong — they shipped a single-line
# ``msgstr "Project-Id-Version: ..."`` that validate_addon.py rejects while
# the gate stayed green (r4 fix, lenses NRA-6257/6260).
HEADER_FORM = 'msgid ""\nmsgstr ""'


def check_po_syntax(module: str, name: str, text: str) -> list[str]:
    """Report the first line msgfmt/polib would reject, if any.

    The r3 false green: po.parse_string used to drop bare text lines
    silently, so 91 catalogs that msgfmt fails with a fatal error and that
    Odoo's PoFileReader (polib) cannot open passed the gate with exit 0 and
    the UI stayed in English with no error anywhere. The gate now names the
    exact line instead of certifying unloadable files.
    """
    try:
        po_lib.parse_string(text)
    except po_lib.PoSyntaxError as exc:
        return [f'{module}/{name}: invalid PO syntax — {exc}']
    return []


def check_header_format(module: str, name: str, text: str) -> list[str]:
    """The catalog header must use the multi-line gettext form and declare Language.

    Callers must have run check_po_syntax first: a file with a syntax error
    cannot be parsed, and its syntax problem is the actionable report.
    """
    problems: list[str] = []
    if HEADER_FORM not in text:
        problems.append(
            f'{module}/{name}: header is not in multi-line gettext form '
            f'(expected a line \'msgid ""\' followed by \'msgstr "")'
        )
        return problems
    try:
        entries = po_lib.parse_string(text)
    except po_lib.PoSyntaxError:
        return problems  # already reported by check_po_syntax
    if not po_lib.header(entries).get('Language'):
        problems.append(f'{module}/{name}: header is missing the Language field')
    return problems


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
        try:
            entries = [entry for entry in po_lib.parse_string(text) if entry.msgid]
        except po_lib.PoSyntaxError:
            continue  # loadability is reported by check_po_syntax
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


def check_pot_markers(module: str, pot_text: str) -> list[str]:
    """Every template entry with a ``code:`` occurrence needs its source marker.

    Odoo 18 resolves ``_()`` at runtime only for catalog entries whose
    comments carry the extracted marker (``odoo/tools/translate.py``,
    ``PYTHON_TRANSLATION_COMMENT`` / ``JS_TRANSLATION_COMMENT``), and
    ``PoFileReader`` merges the ``.pot`` over the ``.po`` replacing comments —
    so the template is the one place to enforce it (NRA-6602 review: the gate
    passed green while es_ES rendered the whole Sessions section in English
    because the marker was missing). Python sources (``*.py`` occurrences)
    need ``#. odoo-python``; JS/QWeb template sources (``static/``) need
    ``#. odoo-javascript``.
    """
    problems: list[str] = []
    for entry in po_lib.parse_string(pot_text):
        if not entry.msgid or entry.obsolete:
            continue
        markers = {
            comment.strip()
            for comment in entry.comments
            if comment.strip().startswith('#. odoo-')
        }
        for comment in entry.comments:
            if not comment.startswith('#: code:addons/'):
                continue
            expected = (
                '#. odoo-python'
                if '.py:' in comment
                else '#. odoo-javascript'
            )
            if expected not in markers:
                problems.append(
                    f'{module}: code entry missing "{expected}" marker in the '
                    f'template: "{entry.msgid[:50]}"'
                )
    return problems


def check_glossary(catalogs: dict[str, str]) -> list[str]:
    """One form per glossary term, and State/Status must stay distinct.

    ``catalogs`` is keyed by module-qualified i18n path
    (``odooclaw_evolution/es.po``), so a problem names the module it came from
    and one module's catalog can never mask another's.
    """
    problems: list[str] = []
    # lang -> (msgid, msgctxt) -> (forms, modules). The key carries the msgctxt
    # so a msgid legitimately disambiguated by context (Run as noun vs button,
    # spec §4.2) is not reported as a glossary violation.
    by_lang: dict[str, dict[tuple[str, str | None], tuple[set[str], set[str]]]] = {}
    for name, text in catalogs.items():
        lang = _lang_of(name)
        if lang is None:
            continue
        module = name.split('/', 1)[0] if '/' in name else name.rsplit('/', 1)[-1]
        try:
            parsed = po_lib.parse_string(text)
        except po_lib.PoSyntaxError:
            continue  # loadability is reported by check_po_syntax
        for entry in parsed:
            if entry.obsolete or not entry.msgid or not entry.msgstr:
                continue
            forms, modules = by_lang.setdefault(lang, {}).setdefault(
                (entry.msgid, entry.msgctxt), (set(), set())
            )
            forms.add(entry.msgstr)
            modules.add(module)

    for lang, terms in sorted(by_lang.items()):
        for (msgid, _msgctxt), (forms, _modules) in sorted(terms.items()):
            # Context-dependent terms are exempt from cross-module uniformity:
            # "Run" is a noun («Ejecución») in mail_bot and a button
            # («Ejecutar») in odooclaw_evolution. Odoo 18 ignores msgctxt in
            # .po loading (the exporter never emits it, and a msgctxt entry
            # mismatches the pot and is marked obsolete), so the module is the
            # only disambiguator and the two forms are correct, not a drift.
            if msgid in CONTEXT_DEPENDENT_TERMS:
                continue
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
        left = terms.get((first[0], None))
        right = terms.get((second[0], None))
        if left and right and left[0] & right[0]:
            modules = sorted(left[1] | right[1])
            problems.append(
                f'glossary: {first[0]} and {second[0]} collapse to '
                f'{sorted(left[0] & right[0])} in {lang} ({", ".join(modules)})'
            )
    return problems


def check_module(module_dir: Path, required: tuple[str, ...] = REQUIRED_FILES) -> list[str]:
    """Run every check over one module directory.

    Loadability comes first (r3 false green): a catalog that msgfmt/polib
    reject is reported as such and is never semantically checked over a
    misparse — Odoo would load nothing from it, so every downstream "problem
    count" on it would be fiction.
    """
    name = module_dir.name
    i18n = module_dir / 'i18n'
    pot_path = i18n / f'{name}.pot'
    if not pot_path.exists():
        return [f'{name}: no template {pot_path.name}']

    pot_text = pot_path.read_text(encoding='utf-8', errors='replace')
    problems = check_po_syntax(name, f'{name}.pot', pot_text)
    if problems:
        # A broken template makes every msgid-based check meaningless. Still
        # syntax-check the catalogs so one bad file does not hide another.
        for path in sorted(i18n.glob('*.po')):
            problems += check_po_syntax(
                name, path.name, path.read_text(encoding='utf-8', errors='replace')
            )
        return problems

    problems += check_no_spanish_source(name, pot_text)
    problems += check_pot_markers(name, pot_text)

    catalogs = {
        path.name: path.read_text(encoding='utf-8', errors='replace')
        for path in sorted(i18n.glob('*.po'))
    }
    unloadable: set[str] = set()
    for file_name, text in sorted(catalogs.items()):
        syntax = check_po_syntax(name, file_name, text)
        if syntax:
            unloadable.add(file_name)
            problems += syntax
            continue
        if _lang_of(file_name) is not None:
            problems += check_header_format(name, file_name, text)

    problems += check_translation_coverage(name, pot_text, catalogs, required)
    for file_name, text in sorted(catalogs.items()):
        if file_name in unloadable:
            continue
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


def collect_glossary_catalogs(
    root: Path, modules: list[Path] | None = None
) -> dict[str, str]:
    """Every i18n catalog of every product module, keyed by module-qualified path.

    Keying by bare file name (``es.po``) collapses the thirteen product
    modules into one key — the last module read wins and the glossary check
    silently stops seeing the others (the r2 defect the UX lens caught). The
    key is ``<module>/<file>.po`` so each catalog is checked independently and
    a problem message names the module it came from.

    ``modules`` defaults to the product modules discovered under ``root``;
    tests may pass explicit directories.
    """
    if modules is None:
        modules = discover_modules(root)
    catalogs: dict[str, str] = {}
    for module_dir in modules:
        i18n = module_dir / 'i18n'
        if not i18n.exists():
            continue
        for path in sorted(i18n.glob('*.po')):
            if _lang_of(path.name) is None:
                continue  # en.po and other non-catalog files
            catalogs[f'{module_dir.name}/{path.name}'] = path.read_text(
                encoding='utf-8', errors='replace'
            )
    return catalogs


def _is_quality_problem(problem: str) -> bool:
    """True for the four criterion-17 quality defects, false for missing catalogs.

    Criterion 17 (spec §6) requires the CI job to FAIL when a regression
    reintroduces a Spanish source string, an empty ``msgstr``, an orphan
    ``msgid``, or a missing ``Plural-Forms``. Those are quality defects in
    what is delivered. A *missing* catalog file is coverage, not quality: it is
    the E3/E4 scope (the seven new languages not yet written), and failing the
    build on it before those stages land would block every unrelated PR. The
    gate therefore separates the two so CI can be strict on quality now and
    strict on coverage once E3/E4 complete.
    """
    return 'missing required catalog' not in problem


def main(argv: list[str]) -> int:
    # Split flags from positional module arguments BEFORE anything else: a
    # flag consumed as a module path made the gate fail open (r2 defect,
    # security lens NRA-6229). ``--warn`` and ``--strict-quality`` only change
    # the exit code; both still validate and report.
    flags = {a for a in argv[1:] if a.startswith('--')}
    args = [a for a in argv[1:] if not a.startswith('--')]
    warn = '--warn' in flags
    strict_quality = '--strict-quality' in flags

    if args:
        modules = []
        for name in args:
            module_dir = ROOT / name
            if not module_dir.is_dir():
                print(f'error: {name}: not a directory', file=sys.stderr)
                return 1
            modules.append(module_dir)
    else:
        modules = discover_modules(ROOT)

    problems: list[str] = []
    for module_dir in modules:
        module_problems = check_module(module_dir)
        problems += module_problems
        status = 'ok' if not module_problems else f'{len(module_problems)} problem(s)'
        print(f'{module_dir.name}: {status}')

    problems += check_glossary(collect_glossary_catalogs(ROOT))

    if problems:
        # Decide the exit code from the mode:
        #   --warn           never fails (staged rollout, spec E1);
        #   --strict-quality fails only on quality defects, tolerating the
        #                    missing E3/E4 catalogs;
        #   (default)        fails on any problem.
        quality = [p for p in problems if _is_quality_problem(p)]
        if warn:
            verb, failing = 'warning', False
        elif strict_quality:
            verb, failing = 'failed' if quality else 'warning', bool(quality)
        else:
            verb, failing = 'failed', True
        print(
            f'\ni18n validation {verb}: {len(problems)} problem(s)',
            file=sys.stderr,
        )
        for problem in problems:
            print(f'  - {problem}', file=sys.stderr)
        return 1 if failing else 0
    print('\ni18n validation passed')
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv))