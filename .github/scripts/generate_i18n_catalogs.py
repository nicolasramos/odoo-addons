#!/usr/bin/env python3
"""Generate i18n catalog (.po) files for all product modules.

Reads each module's .pot template and generates a .po file for each of the
7 target languages (ca_ES, de_DE, fr_FR, gl_ES, it_IT, pt_BR, pt_PT).

Translation sources (in priority order):
1. PRODUCT_TRANSLATIONS — product-specific translations (372 msgids × 7 langs)
2. i18n_base_tm.json — committed extract of 61 standard terms from the
   Odoo 18 server catalogs (r3 defect: this lived in /tmp/base_tm.json, so
   a fresh checkout regenerated 68/91 catalogs differently)
3. GL_SUPPLEMENT — Galician supplementary translations for standard terms
4. UNTRANSLATED_WHITELIST — terms that stay in English (msgstr = msgid)

Usage:
    python3 .github/scripts/generate_i18n_catalogs.py           # generate all
    python3 .github/scripts/generate_i18n_catalogs.py --check   # validate only
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import po as po_lib
import validate_i18n as v
from i18n_product_translations import PRODUCT_TRANSLATIONS, GL_SUPPLEMENT, LANGS

ROOT = Path(__file__).resolve().parents[2]

# Language codes for output filenames. These are the res_lang codes Odoo
# activates (odoo/addons/base/data/res.lang.csv); get_po_paths loads them
# after the bare-language fallback, so a full-code file is picked up for
# its region and es.po keeps serving es_ES.
OUTPUT_LANGS = ('ca_ES', 'de_DE', 'fr_FR', 'gl_ES', 'it_IT', 'pt_BR', 'pt_PT')

# Plural forms per language (from validate_i18n.PLURAL_FORMS)
PLURAL_FORMS = v.PLURAL_FORMS

# The base translation memory is committed next to this script so generation
# is reproducible from a fresh checkout (r3 defect: the generator read
# /tmp/base_tm.json and a missing file changed 68/91 outputs). Provenance:
# 61 standard terms extracted from the Odoo 18 server catalogs (odoo:18
# image; core/addon i18n files for de, fr, it, pt, pt_BR, ca, gl) on
# 2026-12-11. gl_ES is only 11/61 covered there; GL_SUPPLEMENT fills the
# rest with standard Galician terms.
BASE_TM_PATH = Path(__file__).resolve().parent / 'i18n_base_tm.json'


def load_base_tm() -> dict:
    """Load the committed Odoo base TM extract (i18n_base_tm.json)."""
    return json.loads(BASE_TM_PATH.read_text(encoding='utf-8'))


def get_translation(msgid: str, lang: str, base_tm: dict) -> str | None:
    """Look up translation for a msgid in the given language.

    Returns None if no translation found.
    """
    # 1. Product translations
    if msgid in PRODUCT_TRANSLATIONS:
        trans = PRODUCT_TRANSLATIONS[msgid]
        if lang in trans and trans[lang]:
            return trans[lang]

    # 2. Base TM
    if msgid in base_tm:
        trans = base_tm[msgid]
        if lang in trans and trans[lang]:
            return trans[lang]

    # 3. GL supplement (only for gl_ES)
    if lang == 'gl_ES' and msgid in GL_SUPPLEMENT:
        return GL_SUPPLEMENT[msgid]

    # 4. Whitelist — msgstr = msgid
    if msgid in v.UNTRANSLATED_WHITELIST:
        return msgid

    return None


def generate_po(pot_entries: list, lang: str, base_tm: dict, module_name: str) -> str:
    """Generate a .po file content from .pot entries for a given language.

    Uses po_lib.render() to preserve exact msgid formatting from the .pot.
    """
    # Header entry. render() emits it in the multi-line gettext form
    # (msgid "" / empty msgstr "" / one field per continuation line) — the
    # form validate_addon.py requires and Odoo's exporter writes. The r3
    # generator shipped a single-line msgstr, which validate_addon.py
    # rejects ("missing a gettext header").
    header_lines = [
        f'Project-Id-Version: {module_name} 18.0',
        'Report-Msgid-Bugs-To: ',
        'MIME-Version: 1.0',
        'Content-Type: text/plain; charset=UTF-8',
        'Content-Transfer-Encoding: 8bit',
        # The res_lang code the catalog is loaded for. It must NOT collapse
        # to the bare language: pt_BR and pt_PT are different languages in
        # Odoo (res.lang.csv), and the header matches the file name.
        f'Language: {lang}',
        f'Plural-Forms: {PLURAL_FORMS[lang]}',
    ]
    header_msgstr = '\n'.join(header_lines) + '\n'

    # Comments must carry their '#' prefix: render() emits them verbatim and
    # msgfmt rejects bare text with a fatal error (the r3 defect).
    header = po_lib.Entry(
        msgid='',
        msgstr=header_msgstr,
        comments=[
            '#',
            f'# Translation for {module_name}.',
            f'# This file is distributed under the same license as the {module_name} module.',
            '#',
        ],
    )

    # Build translation entries
    entries = [header]
    for entry in pot_entries:
        if not entry.msgid or entry.msgid == '':
            continue  # Skip header entry from .pot

        msgid = entry.msgid
        translation = get_translation(msgid, lang, base_tm)

        if translation is None:
            print(f'  WARNING: No translation for {lang}: {repr(msgid[:60])}', file=sys.stderr)
            translation = msgid  # Fallback: use msgid

        # Create new entry with translation, preserving msgid exactly
        new_entry = po_lib.Entry(
            msgid=msgid,
            msgstr=translation,
            comments=entry.comments,  # Preserve source comments
        )
        entries.append(new_entry)

    return po_lib.render(entries)


def generate_all(check_only: bool = False) -> int:
    """Generate .po files for all product modules."""
    base_tm = load_base_tm()
    errors = 0
    generated = 0

    for module in v.PRODUCT_MODULES:
        pot_path = ROOT / module / 'i18n' / f'{module}.pot'
        if not pot_path.exists():
            print(f'  SKIP {module}: no .pot found', file=sys.stderr)
            continue

        entries = po_lib.parse_po(str(pot_path))
        print(f'{module}: {len([e for e in entries if e.msgid])} msgids')

        for lang in OUTPUT_LANGS:
            po_path = ROOT / module / 'i18n' / f'{lang}.po'

            if check_only:
                # Just check if file exists and is valid
                if po_path.exists():
                    try:
                        parsed = po_lib.parse_po(str(po_path))
                        print(f'  {lang}.po: OK ({len([e for e in parsed if e.msgid])} entries)')
                    except Exception as e:
                        print(f'  {lang}.po: ERROR — {e}', file=sys.stderr)
                        errors += 1
                else:
                    print(f'  {lang}.po: MISSING', file=sys.stderr)
                    errors += 1
            else:
                content = generate_po(entries, lang, base_tm, module)
                po_path.write_text(content, encoding='utf-8')
                print(f'  Generated {po_path.name}')
                generated += 1

    if check_only:
        print(f'\nCheck complete: {errors} errors')
        return 1 if errors else 0
    else:
        print(f'\nGenerated {generated} files, {errors} errors')
        return 1 if errors else 0


def main():
    check_only = '--check' in sys.argv
    return generate_all(check_only)


if __name__ == '__main__':
    sys.exit(main())