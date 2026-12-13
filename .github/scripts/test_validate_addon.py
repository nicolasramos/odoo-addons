#!/usr/bin/env python3
"""Tests for the declared-dependency rule of validate_addon.py.

The rule exists because a missing dependency is invisible in a shared test
database: the module installs fine as long as something else pulled the model.
Each case below is one way that could hide or misfire.
"""

import importlib.util
import sys
import tempfile
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / 'validate_addon.py'
_spec = importlib.util.spec_from_file_location('validate_addon', SCRIPT)
validate_addon = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(validate_addon)

RECORD = """<?xml version="1.0"?>
<odoo>
    <record id="tool_search" model="ir.actions.server">
        <field name="model_id" ref="%s"/>
    </record>
</odoo>
"""


def build(root, name, depends, files):
    """Create an addon on disk with the given manifest and data files."""
    addon = root / name
    addon.mkdir(parents=True)
    (addon / '__manifest__.py').write_text(
        repr({
            'name': name,
            'version': '18.0.1.0.0',
            'depends': depends,
            'data': sorted(files),
        }),
        encoding='utf-8',
    )
    for relative, content in files.items():
        path = addon / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding='utf-8')
    return addon


def expect_failure(addon, needle):
    try:
        validate_addon.check_declared_dependencies(addon)
    except AssertionError as exc:
        message = str(exc)
        assert needle in message, f'expected {needle!r} in {message!r}'
        return
    raise AssertionError(f'{addon.name}: expected the rule to fail, it passed')


def expect_pass(addon):
    validate_addon.check_declared_dependencies(addon)


def test_undeclared_external_model_fails():
    with tempfile.TemporaryDirectory() as tmp:
        addon = build(
            Path(tmp), 'sample_mcp', ['base', 'web'],
            {'data/tools.xml': RECORD % 'sale.model_sale_order'},
        )
        expect_failure(addon, "needs 'sale' in depends")


def test_declared_external_model_passes():
    with tempfile.TemporaryDirectory() as tmp:
        addon = build(
            Path(tmp), 'sample_mcp', ['base', 'web', 'sale'],
            {'data/tools.xml': RECORD % 'sale.model_sale_order'},
        )
        expect_pass(addon)


def test_every_undeclared_module_is_reported():
    with tempfile.TemporaryDirectory() as tmp:
        addon = build(
            Path(tmp), 'sample_mcp', ['product'],
            {'data/tools.xml': RECORD % 'sale.model_sale_order'
                             + RECORD % 'purchase.model_purchase_order'},
        )
        expect_failure(addon, "needs 'sale' in depends")
        expect_failure(addon, "needs 'purchase' in depends")


def test_base_and_web_need_no_dependency():
    with tempfile.TemporaryDirectory() as tmp:
        addon = build(
            Path(tmp), 'sample_mcp', ['base'],
            {'data/tools.xml': RECORD % 'base.model_res_partner'},
        )
        expect_pass(addon)


def test_own_models_need_no_dependency():
    with tempfile.TemporaryDirectory() as tmp:
        addon = build(
            Path(tmp), 'sample_mcp', ['base'],
            {'data/tools.xml': RECORD % 'sample_mcp.model_sample_tool'},
        )
        expect_pass(addon)


def test_unloaded_xml_is_ignored():
    """A file that the manifest never lists is not read at install time."""
    with tempfile.TemporaryDirectory() as tmp:
        addon = build(
            Path(tmp), 'sample_mcp', ['base'],
            {'data/tools.xml': RECORD % 'base.model_res_partner'},
        )
        (addon / 'data' / 'scratch.xml').write_text(
            RECORD % 'sale.model_sale_order', encoding='utf-8'
        )
        expect_pass(addon)


def test_access_csv_is_not_a_model_reference():
    with tempfile.TemporaryDirectory() as tmp:
        addon = build(
            Path(tmp), 'sample_mcp', ['base'],
            {'security/ir.model.access.csv':
                'id,name,model_id:id,group_id:id,perm_read,perm_write,'
                'perm_create,perm_unlink\n'
                'access_sample_tool,access_sample_tool,'
                'model_sample_mcp_tool,base.group_user,1,0,0,0\n'},
        )
        expect_pass(addon)


def main():
    tests = [value for key, value in sorted(globals().items())
             if key.startswith('test_') and callable(value)]
    for test in tests:
        test()
        print(f'{test.__name__} passed')
    print(f'{len(tests)} declared-dependency tests passed')
    return 0


if __name__ == '__main__':
    sys.exit(main())
