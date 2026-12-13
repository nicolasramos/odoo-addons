#!/usr/bin/env python3
"""Static validation for Odoo addons without requiring an Odoo DB."""

from pathlib import Path
import ast
import csv
import re
import sys
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[2]


def discover_addons():
    """Discover Odoo addon directories by looking for __manifest__.py."""
    addons = []
    for entry in ROOT.iterdir():
        if entry.is_dir() and (entry / '__manifest__.py').exists():
            addons.append(entry)
    return sorted(addons)


def _read_bytes(path):
    """Read file as bytes to avoid encoding issues."""
    return path.read_bytes()


def _decode_bytes(data, path):
    """Decode bytes with fallback encoding."""
    try:
        return data.decode('utf-8')
    except UnicodeDecodeError:
        try:
            return data.decode('latin-1')
        except UnicodeDecodeError:
            return data.decode('ascii', errors='ignore')


def check_python(addon):
    """Check Python files parse correctly."""
    for path in addon.rglob('*.py'):
        if path.name.startswith('._'):
            continue
        data = _read_bytes(path)
        text = _decode_bytes(data, path)
        try:
            ast.parse(text, filename=str(path))
        except SyntaxError as exc:
            raise AssertionError(f'{path}: {exc}')


def check_xml(addon):
    """Check XML files parse correctly."""
    for path in addon.rglob('*.xml'):
        if path.name.startswith('._'):
            continue
        data = _read_bytes(path)
        try:
            ET.fromstring(data)
        except ET.ParseError as exc:
            raise AssertionError(f'{path}: {exc}')


def check_access_csv(addon):
    """Check that access CSV files have all required columns and valid values.

    Two formats coexist in this repository: the legacy ir.model.access.csv
    (pre-20.0 branches, kept by modules not ported to 20.0) and the Odoo 20
    ir.access.csv, whose operations are a subset of 'crud' and which may carry
    an optional record domain.
    """
    legacy = addon / 'security' / 'ir.model.access.csv'
    if legacy.exists():
        with legacy.open(newline='', encoding='utf-8', errors='ignore') as csvfile:
            rows = list(csv.DictReader(csvfile))
        if rows:
            required = {
                'id', 'name', 'model_id:id', 'group_id:id',
                'perm_read', 'perm_write', 'perm_create', 'perm_unlink',
            }
            missing = required - set(rows[0])
            if missing:
                raise AssertionError(f'{legacy} missing columns: {sorted(missing)}')
            for row in rows:
                for column in ('perm_read', 'perm_write', 'perm_create', 'perm_unlink'):
                    if row.get(column, '') not in {'0', '1'}:
                        raise AssertionError(
                            f'{legacy}: {row.get("id", "unknown")} has invalid {column}={row.get(column, "unknown")}'
                        )

    modern = addon / 'security' / 'ir.access.csv'
    if modern.exists():
        with modern.open(newline='', encoding='utf-8', errors='ignore') as csvfile:
            rows = list(csv.DictReader(csvfile))
        if rows:
            required = {'id', 'name', 'model_id', 'group_id/id', 'operation'}
            missing = required - set(rows[0])
            if missing:
                raise AssertionError(f'{modern} missing columns: {sorted(missing)}')
            for row in rows:
                operation = row.get('operation', '')
                if not operation or len(set(operation)) != len(operation) or set(operation) - set('crud'):
                    raise AssertionError(
                        f'{modern}: {row.get("id", "unknown")} has invalid operation={operation!r}'
                    )


def check_i18n_files(addon):
    """Check i18n PO/POT files are well-formed."""
    i18n_dir = addon / 'i18n'
    if not i18n_dir.exists():
        return
    for path in i18n_dir.glob('*.po'):
        if path.name.startswith('._'):
            continue
        data = _read_bytes(path)
        content = _decode_bytes(data, path)
        if 'msgid ""\nmsgstr ""' not in content:
            raise AssertionError(f'{path} is missing a gettext header')
        msgids = content.count('\nmsgid ')
        msgstrs = content.count('\nmsgstr ')
        if msgids != msgstrs:
            raise AssertionError(
                f'{path} has {msgids} msgid entries and {msgstrs} msgstr entries'
            )
    pot = i18n_dir / f'{addon.name}.pot'
    if pot.exists():
        data = _read_bytes(pot)
        pot_content = _decode_bytes(data, pot)
        if f'Project-Id-Version: {addon.name}' not in pot_content:
            raise AssertionError(f'{pot} does not look like the addon template')


def check_no_forbidden_branding(addon):
    """Check that OCA branding is not present in addon files."""
    forbidden = ''.join(('O', 'C', 'A'))
    for path in addon.rglob('*'):
        if path.name.startswith('._'):
            continue
        if path.is_file() and path.suffix in {'.py', '.xml', '.csv', '.md', '.txt'}:
            data = _read_bytes(path)
            text = _decode_bytes(data, path)
            if forbidden in text:
                raise AssertionError(
                    f'Forbidden external branding found in {path}'
                )


def _manifest_mapping(addon):
    """Return the addon manifest as a dict, parsed without importing Odoo."""
    path = addon / '__manifest__.py'
    text = _decode_bytes(_read_bytes(path), path)
    tree = ast.parse(text, filename=str(path))
    for node in tree.body:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Dict):
            return ast.literal_eval(node.value)
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == '__manifest__'
            for target in node.targets
        ):
            return ast.literal_eval(node.value)
    raise AssertionError(f'{path} does not define a manifest mapping')


MODEL_REF = re.compile(r'ref="([a-z0-9_]+)\.(model_[a-z0-9_.]+)"')

# Present in every database, so referencing their models never needs a dependency.
ALWAYS_AVAILABLE_MODULES = {'base', 'web'}


def check_declared_dependencies(addon):
    """Check that models referenced from loaded data come from declared modules.

    A `<field ref="sale.model_sale_order"/>` in a file listed under 'data' is
    resolved while the module is being installed. If 'sale' is not in
    'depends' the model is not in the registry yet and the install aborts with
    "External ID not found". Installing the addon together with others that
    pull those modules hides the defect, so it is checked statically here
    instead of being left to a shared test database.
    """
    manifest = _manifest_mapping(addon)
    depends = set(manifest.get('depends') or [])
    undeclared = set()
    for relative in manifest.get('data') or []:
        if not relative.endswith('.xml'):
            continue
        path = addon / relative
        if not path.exists():
            continue
        content = _decode_bytes(_read_bytes(path), path)
        for module, model in MODEL_REF.findall(content):
            if module in ALWAYS_AVAILABLE_MODULES or module == addon.name or module in depends:
                continue
            undeclared.add(f'{relative}: ref="{module}.{model}" needs \'{module}\' in depends')
    if undeclared:
        raise AssertionError(
            'undeclared model references: ' + '; '.join(sorted(undeclared))
        )


def main():
    addons = discover_addons()
    if not addons:
        print('No Odoo addons discovered')
        return

    for addon in addons:
        check_python(addon)
        check_xml(addon)
        check_access_csv(addon)
        check_declared_dependencies(addon)
        check_i18n_files(addon)
        check_no_forbidden_branding(addon)
        print(f'{addon.name} static validation passed')


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print(f'validation failed: {exc}', file=sys.stderr)
        raise
