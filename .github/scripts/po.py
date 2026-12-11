#!/usr/bin/env python3
"""Minimal gettext PO/POT reader shared by the i18n validation scripts.

Deliberately dependency-free: the CI runner only has python3, and the repo
has no vendored polib. It reads what Odoo and gettext write and nothing more.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

_ENTRY_LINE = re.compile(
    r'^(msgid_plural|msgctxt|msgid|msgstr\[(\d+)\]|msgstr)\s+"(.*)"$'
)
_CONTINUATION = re.compile(r'^"(.*)"$')


class PoSyntaxError(Exception):
    """A line gettext and polib would reject.

    The r3 catalogs (NRA-6113) shipped two bare text lines per file: msgfmt
    fails them with a fatal error and Odoo's PoFileReader (polib) raises
    OSError, so the module silently loads no translation at all. The old
    parser dropped such lines without a trace and the gate certified the
    files as valid — a false green. This error carries the line number so
    the gate can name the exact spot (r4 fix, lenses NRA-6257/6260).
    """

    def __init__(self, message: str, line_number: int, line: str):
        super().__init__(f'line {line_number}: {message}: {line[:60]!r}')
        self.line_number = line_number
        self.line = line


@dataclass
class Entry:
    msgid: str = ''
    msgid_plural: str | None = None
    msgstr: str = ''
    msgctxt: str | None = None
    plurals: dict[int, str] = field(default_factory=dict)
    references: list[str] = field(default_factory=list)
    comments: list[str] = field(default_factory=list)
    obsolete: bool = False
    fuzzy: bool = False

    @property
    def key(self) -> str:
        """Identity of the entry inside a catalog: context + msgid."""
        return f'{self.msgctxt}\x00{self.msgid}' if self.msgctxt else self.msgid


def _unescape(text: str) -> str:
    return (
        text.replace('\\n', '\n')
        .replace('\\t', '\t')
        .replace('\\"', '"')
        .replace('\\\\', '\\')
    )


def _escape(text: str) -> str:
    return (
        text.replace('\\', '\\\\')
        .replace('"', '\\"')
        .replace('\n', '\\n')
        .replace('\t', '\\t')
    )


def parse_po(path: str | Path) -> list[Entry]:
    """Parse a PO/POT file into entries, skipping the header block.

    Obsolete entries (``#~`` comments) are returned with ``obsolete=True`` so
    callers can report them instead of silently dropping them.
    """
    return parse_string(Path(path).read_text(encoding='utf-8', errors='replace'))


def parse_string(text: str) -> list[Entry]:
    """Parse PO/POT text into entries.

    Raises PoSyntaxError on the first line gettext and polib would reject:
    bare text (no ``#``, not a field, not a continuation string) or a
    continuation string with no field to continue into. The r3 false green
    came from dropping those lines silently (see PoSyntaxError).
    """
    entries: list[Entry] = []
    entry: Entry | None = None
    last_field: str | None = None
    obsolete_mode = False

    def flush() -> None:
        nonlocal entry
        # Emit the entry when it is real: either it has a msgid, or it is the
        # header (msgid == '' with a msgstr). A msgctxt seen before any msgid is
        # a provisional entry with neither, and is dropped — its msgid has not
        # arrived, so it is not a translatable string on its own.
        if entry is not None and (entry.msgid != '' or entry.msgstr != ''):
            entries.append(entry)
        entry = None

    pending_comments: list[str] = []
    pending_fuzzy = False

    for line_no, raw in enumerate(text.splitlines(), 1):
        line = raw.rstrip()
        if not line.strip():
            flush()
            obsolete_mode = False
            pending_comments = []
            pending_fuzzy = False
            continue

        if line.startswith('#~'):
            # An obsolete entry. Strip the marker and parse the rest normally
            # so it is reported instead of silently ignored. Flush only when
            # the obsolete block STARTS: consecutive ``#~`` lines are fields
            # of the SAME entry, and flushing between them splits it into an
            # entry plus an orphan msgstr pseudo-header.
            if not obsolete_mode:
                flush()
            obsolete_mode = True
            line = line[2:].strip()
            if not line:
                continue

        if line.startswith('#'):
            if obsolete_mode:
                continue
            # Comments precede the entry they describe, so they are buffered
            # until the msgid arrives.
            pending_comments.append(line)
            if 'fuzzy' in line:
                pending_fuzzy = True
            continue

        match = _ENTRY_LINE.match(line)
        if match:
            key, plural_index, value = match.group(1), match.group(2), match.group(3)
            if key == 'msgid':
                # A msgid always starts a new entry. Any msgctxt seen before it
                # (the PO convention: msgctxt precedes msgid) was buffered into
                # ``entry`` already; carry it over instead of dropping it.
                carried_ctxt = entry.msgctxt if entry is not None else None
                flush()
                entry = Entry(
                    comments=list(pending_comments),
                    fuzzy=pending_fuzzy,
                    obsolete=obsolete_mode,
                    msgctxt=carried_ctxt,
                )
                pending_comments = []
                pending_fuzzy = False
                last_field = 'msgid'
            elif entry is None:
                # msgctxt before any msgid: start the entry so the context is
                # not lost (PO files put msgctxt first).
                entry = Entry(
                    comments=list(pending_comments),
                    fuzzy=pending_fuzzy,
                    obsolete=obsolete_mode,
                )
                pending_comments = []
                pending_fuzzy = False
            if key == 'msgctxt':
                entry.msgctxt = _unescape(value)
                last_field = 'msgctxt'
            elif key == 'msgid':
                entry.msgid = _unescape(value)
                last_field = 'msgid'
            elif key == 'msgid_plural':
                entry.msgid_plural = _unescape(value)
                last_field = 'msgid_plural'
            elif key == 'msgstr':
                entry.msgstr = _unescape(value)
                last_field = 'msgstr'
            else:
                entry.plurals[int(plural_index)] = _unescape(value)
                last_field = f'msgstr[{plural_index}]'
            continue

        match = _CONTINUATION.match(line)
        if match:
            if entry is None or last_field is None:
                raise PoSyntaxError(
                    'continuation string with no field to continue', line_no, line
                )
            chunk = _unescape(match.group(1))
            if last_field == 'msgid':
                entry.msgid += chunk
            elif last_field == 'msgid_plural':
                entry.msgid_plural = (entry.msgid_plural or '') + chunk
            elif last_field == 'msgstr':
                entry.msgstr += chunk
            elif last_field == 'msgctxt':
                entry.msgctxt = (entry.msgctxt or '') + chunk
            elif last_field.startswith('msgstr['):
                index = int(last_field[len('msgstr['):-1])
                entry.plurals[index] = entry.plurals.get(index, '') + chunk
            continue

        # Nothing matched: bare text. msgfmt fails such a file with a fatal
        # error and polib refuses to open it, so the parser must not swallow
        # it — the r3 catalogs passed the gate this way while Odoo loaded
        # nothing (false green, lenses NRA-6257/6259/6260).
        raise PoSyntaxError(
            'unexpected line: not a comment, a field, or a continuation string',
            line_no,
            line,
        )
    flush()
    return entries


def header(entries: list[Entry]) -> dict[str, str]:
    """Return the pseudo-entry header as a mapping of field name to value."""
    for entry in entries:
        if entry.msgid == '':
            out: dict[str, str] = {}
            for line in entry.msgstr.splitlines():
                if ':' in line:
                    name, _, value = line.partition(':')
                    out[name.strip()] = value.strip()
            return out
    return {}


def render(entries: list[Entry]) -> str:
    """Serialize entries back to PO text, preserving order and comments.

    Comments must already carry their ``#`` prefix — render emits them
    verbatim (the r3 generator shipped header comments as bare text, which
    msgfmt rejects with a fatal error). The header entry (msgid == '') is
    written in the multi-line gettext form: ``msgid ""`` and an empty
    ``msgstr ""``, then one field per continuation line — the form
    validate_addon.py requires and Odoo's exporter writes.
    """
    chunks: list[str] = []
    for entry in entries:
        prefix = '#~ ' if entry.obsolete else ''
        lines: list[str] = []
        for comment in entry.comments:
            lines.append(f'{prefix}{comment}')
        if entry.msgctxt is not None:
            lines.append(f'{prefix}msgctxt {_quote(entry.msgctxt)}')
        if entry.msgid == '':
            lines.append(f'{prefix}msgid ""')
            lines.append(f'{prefix}msgstr ""')
            rest = entry.msgstr
            while rest:
                cut = rest.find('\n')
                if cut < 0:
                    lines.append(f'{prefix}{_quote(rest)}')
                    break
                lines.append(f'{prefix}{_quote(rest[: cut + 1])}')
                rest = rest[cut + 1 :]
            chunks.append('\n'.join(lines))
            continue
        lines.append(f'{prefix}msgid {_quote(entry.msgid)}')
        if entry.msgid_plural is not None:
            lines.append(f'{prefix}msgid_plural {_quote(entry.msgid_plural)}')
            for index in sorted(entry.plurals):
                lines.append(f'{prefix}msgstr[{index}] {_quote(entry.plurals[index])}')
        else:
            lines.append(f'{prefix}msgstr {_quote(entry.msgstr)}')
        chunks.append('\n'.join(lines))
    return '\n\n'.join(chunks) + '\n'


def _quote(value: str) -> str:
    return f'"{_escape(value)}"'


def discover_addons(root: str | Path = '.') -> list[Path]:
    """Return the addon directories under ``root``, sorted by name."""
    root = Path(root)
    return sorted(
        entry
        for entry in root.iterdir()
        if entry.is_dir() and (entry / '__manifest__.py').exists()
    )