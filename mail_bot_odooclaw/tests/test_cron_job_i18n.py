# Copyright 2026 Nicolás Ramos
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""NRA-6682: catalog invariants that make C14 true on 17.0.

The UX review (NRA-6698) rejected PR #135: the hand-merged catalogs
never carried the button ``help=`` / ``confirm`` strings, and the entries
that did exist carried references Odoo 17 does not emit — no
``field_description`` occurrence for the cron fields, no ``arch_db``
occurrence for the search view, ``model:`` instead of ``model_terms:``
for the action help — so with ``es_ES`` the section rendered in English
(field labels, filters, help, confirmation). A real ``--i18n-export`` of
Odoo 17 over the module is the source of truth for the catalogs; this
test pins what that export must guarantee, so the defect cannot come
back silently.
"""

import os
import re
from collections import Counter

from odoo.tests import TransactionCase

I18N_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "i18n"
)

# Strings the hand-merged catalogs never carried (NRA-6698 evidence:
# 307 msgids in a real export vs 303 in the PR pot).
MISSING_MSGIDS = [
    "Delete this task? The gateway job is removed too.",
    "Ask the gateway for your tasks again and refresh or remove the rows.",
    "Pause the task: the gateway stops scheduling it.",
    "Resume the task: the gateway computes its next run.",
]

# Every user-visible string of the cron section es_ES must render:
# field labels (list columns and form), view titles, buttons, groups,
# filters and the readable cadence. The empty-list help is pinned by its
# reference (test_catalogs_carry_the_odoo17_occurrence_references)
# because Odoo 17 may export it as one whole msgid.
REQUIRED_MSGIDS = MISSING_MSGIDS + [
    "Gateway ID",
    "Enabled",
    "Cadence type",
    "Once at",
    "Every (ms)",
    "Cron expression",
    "Timezone",
    "Every",
    "Unit",
    "Cadence",
    "Next run",
    "Last run",
    "Last status",
    "Session",
    "User",
    "Company",
    "Synchronized",
    "Name",
    "Message",
    "Scheduled Tasks",
    "Scheduled Task",
    "Synchronize",
    "Pause",
    "Resume",
    "Delete",
    "Task",
    "From the gateway",
    "Note",
    "Paused",
    "My tasks",
    "Group by",
    "Once: %s",
    "Every %s h",
    "Every %s min",
    "Every %s s",
    "Expression: %s",
]

HELP_REF = "ir.actions.act_window,help:mail_bot_odooclaw.action_odooclaw_cron_job"
SEARCH_VIEW_REF = "arch_db:mail_bot_odooclaw.view_odooclaw_cron_job_search"

_QUOTE_RE = re.compile(r'"((?:[^"\\]|\\.)*)"')
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\"}


def _unquote(chunk):
    """Join the quoted pieces of one (possibly multi-line) PO value."""
    out = []
    for piece in _QUOTE_RE.findall(chunk):
        i = 0
        while i < len(piece):
            ch = piece[i]
            if ch == "\\" and i + 1 < len(piece):
                out.append(_ESCAPES.get(piece[i + 1], piece[i + 1]))
                i += 2
            else:
                out.append(ch)
                i += 1
    return "".join(out)


def _parse_po(path):
    """Parse a PO file into [(refs, msgid, msgstr)], continuations joined.

    ``grep '^msgid' | uniq -d`` is NOT a duplicate check: ``msgid ""``
    opens the header and every multi-line entry, so it looks duplicated
    while the catalogs are clean. Parse the entries instead. Comments
    precede the entry they describe, so the ``#:`` lines buffered before
    a ``msgid`` line belong to THAT entry — attaching them to the
    previous one shifts every reference by one (found while analyzing
    the NRA-6698 export).
    """
    entries = []
    refs_buf, cur_refs = [], []
    msgid, msgstr, target = None, None, None

    with open(path, encoding="utf-8") as fh:
        for raw in fh:
            line = raw.rstrip("\n")
            if line.startswith("#:"):
                refs_buf.append(line[2:].strip())
            elif line.startswith("#"):
                continue
            elif line.startswith("msgid "):
                if msgid:
                    entries.append((cur_refs, msgid, msgstr or ""))
                cur_refs, refs_buf = refs_buf, []
                msgid, msgstr, target = _unquote(line[6:]), None, "msgid"
            elif line.startswith("msgid_plural"):
                target = None
            elif line.startswith("msgstr"):
                target = "msgstr"
                if msgstr is None:
                    msgstr = ""
                body = line[len("msgstr"):]
                msgstr += _unquote(body[body.index('"'):] if '"' in body else "")
            elif line.startswith('"') and target:
                if target == "msgid":
                    msgid += _unquote(line)
                elif target == "msgstr":
                    msgstr += _unquote(line)
    if msgid:
        entries.append((cur_refs, msgid, msgstr or ""))
    return entries


class TestCronJobI18nCatalog(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.pot = _parse_po(os.path.join(I18N_DIR, "mail_bot_odooclaw.pot"))
        cls.es = _parse_po(os.path.join(I18N_DIR, "es.po"))

    def _by_msgid(self, entries):
        return {msgid: (refs, msgstr) for refs, msgid, msgstr in entries if msgid}

    def _help_entries(self, entries):
        return [
            (refs, msgid, msgstr)
            for refs, msgid, msgstr in entries
            if any(HELP_REF in ref for ref in refs)
        ]

    def test_pot_carries_every_cron_string(self):
        pot_ids = {msgid for _, msgid, _ in self.pot}
        missing = [s for s in REQUIRED_MSGIDS if s not in pot_ids]
        self.assertEqual(
            missing, [], "the pot lacks strings C14 requires in es_ES"
        )

    def test_es_catalog_translates_every_cron_string(self):
        es = self._by_msgid(self.es)
        untranslated = [
            s
            for s in REQUIRED_MSGIDS
            if not es.get(s, ([], ""))[1].strip()
        ]
        self.assertEqual(
            untranslated, [], "es_ES would render these strings in English"
        )
        # The empty-list help must carry a translation too, whatever
        # msgid shape the real export gives it.
        for _refs, _msgid, msgstr in self._help_entries(self.es):
            self.assertTrue(
                msgstr.strip(), "the action help has no es_ES translation"
            )

    def test_catalogs_carry_the_odoo17_occurrence_references(self):
        pot = self._by_msgid(self.pot)
        # field_description occurrences: without them the translation
        # never attaches to the cron field and fields_get stays English.
        for msgid, field in (
            ("Enabled", "enabled"),
            ("User", "user_id"),
            ("Next run", "next_run_at"),
        ):
            refs = pot.get(msgid, ([], ""))[0]
            self.assertTrue(
                any(f"field_odooclaw_cron_job__{field}" in ref for ref in refs),
                f"{msgid!r} lacks the field_description occurrence for "
                f"field_odooclaw_cron_job__{field}",
            )
        # arch_db occurrences: the search-view filters translate only
        # when the entry points at this module's search view.
        for msgid in ("Group by", "Paused", "My tasks"):
            refs = pot.get(msgid, ([], ""))[0]
            self.assertTrue(
                any(SEARCH_VIEW_REF in ref for ref in refs),
                f"{msgid!r} lacks the arch_db occurrence of "
                "view_odooclaw_cron_job_search",
            )
        # The action help must use the reference type Odoo 17 emits
        # (model_terms:, not model:) or the import never attaches it.
        help_entries = self._help_entries(self.pot)
        self.assertTrue(
            help_entries, "no catalog entry carries the action help reference"
        )
        for refs, _msgid, _msgstr in help_entries:
            for ref in refs:
                if HELP_REF in ref:
                    self.assertTrue(
                        ref.startswith("model_terms:"),
                        f"wrong reference type for the action help: {ref}",
                    )

    def test_no_duplicate_msgids(self):
        for entries in (self.pot, self.es):
            ids = [msgid for _, msgid, _ in entries if msgid]
            dups = [m for m, n in Counter(ids).items() if n > 1]
            self.assertEqual(dups, [], "duplicate msgids in a catalog")