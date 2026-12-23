# Copyright 2026 Nicolás Ramos
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""The Sessions code strings must stay wired into the i18n catalogs (NRA-6669).

Odoo 16 loads Python-string translations from the ``.po`` files by keeping the
rows whose reference is of type ``code`` (``odoo/tools/translate.py``), so a
msgid that only carries ``model:``/``model_terms:`` references never reaches
``_("User")`` and the pages render in English even with ``es_ES`` installed.
The Sessions port initially deduplicated the baseline msgids (User, State,
Document, Session) against the entries the Artifacts port had already put in
the catalogs and dropped the ``code:`` occurrence they carry in 18.0 — this
test pins the wiring so a future dedup cannot silently untranslate the
section again.
"""

import ast
import os

from odoo.tests import TransactionCase

CONTROLLER = os.path.join("controllers", "sessions.py")
POT = os.path.join("i18n", "mail_bot_odooclaw.pot")
ES_PO = os.path.join("i18n", "es.po")
CODE_REF_PREFIX = "code:addons/mail_bot_odooclaw/controllers/sessions.py"


def _addon_root():
    """The addon directory: tests/ lives directly inside it."""
    return os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))


def _code_strings():
    """Every msgid passed to ``_()`` in controllers/sessions.py, read via ast."""
    with open(os.path.join(_addon_root(), CONTROLLER), encoding="utf-8") as fh:
        tree = ast.parse(fh.read())
    found = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "_"
        ):
            for arg in node.args:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    found.add(arg.value)
    return found


def _catalog_entries(path):
    """msgid -> (markers, references, msgstr) for one .po/.pot catalog.

    Minimal gettext-catalog reader: ``#.`` lines are markers, ``#:`` lines are
    references, and a ``msgid ""`` followed by ``"..."`` lines is one msgid
    split over several lines.
    """
    entries = {}
    markers, refs, msgid, msgstr, mode = [], [], None, None, None

    def flush():
        nonlocal markers, refs, msgid, msgstr, mode
        if msgid is not None:
            entries[msgid] = (list(markers), list(refs), msgstr or "")
        markers, refs, msgid, msgstr, mode = [], [], None, None, None

    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.rstrip("\n")
            if line.startswith("#."):
                markers.append(line[2:].strip())
            elif line.startswith("#:"):
                refs.append(line[2:].strip())
            elif not line:
                flush()
            elif line.startswith("msgid "):
                mode = "msgid"
                msgid = line[len("msgid "):].strip('"')
            elif line.startswith("msgstr "):
                mode = "msgstr"
                msgstr = line[len("msgstr "):].strip('"')
            elif line.startswith('"'):
                value = line.strip().strip('"')
                if mode == "msgid":
                    msgid += value
                elif mode == "msgstr":
                    msgstr += value
    flush()
    return entries


class TestSessionsI18nWiring(TransactionCase):
    def _assert_code_wiring(self, catalog_relpath, require_translation):
        entries = _catalog_entries(os.path.join(_addon_root(), catalog_relpath))
        gaps = []
        for msgid in sorted(_code_strings()):
            markers, refs, msgstr = entries.get(msgid, ([], [], ""))
            if not any(ref.startswith(CODE_REF_PREFIX) for ref in refs):
                gaps.append(
                    "%r: no %s:0 occurrence in %s" % (msgid, CODE_REF_PREFIX, catalog_relpath)
                )
            elif "odoo-python" not in markers:
                gaps.append("%r: missing the '#. odoo-python' marker in %s" % (msgid, catalog_relpath))
            if require_translation and not msgstr:
                gaps.append("%r: empty msgstr in %s" % (msgid, catalog_relpath))
        self.assertFalse(
            gaps,
            "Sessions code strings not wired for code translations:\n" + "\n".join(gaps),
        )

    def test_pot_keeps_a_code_occurrence_for_every_session_string(self):
        self._assert_code_wiring(POT, require_translation=False)

    def test_es_po_keeps_a_code_occurrence_and_translation_for_every_session_string(self):
        self._assert_code_wiring(ES_PO, require_translation=True)