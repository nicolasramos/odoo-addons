import ast
import json
from shutil import which
from unittest import mock, skipUnless

from odoo.exceptions import UserError, ValidationError
from odoo.release import series as ODOO_SERIES
from odoo.tests.common import TransactionCase


class TestOdooClawChange(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Change = cls.env['odooclaw.change']

    def _change(self, kind, payload, level='n1'):
        return self.Change.create({
            'name': 'Test %s' % kind,
            'kind': kind,
            'level': level,
            'target_model': payload.get('model', ''),
            'payload': json.dumps(payload),
        })

    def test_field_cycle(self):
        change = self._change('field', {
            'model': 'res.partner',
            'name': 'x_evo_test_field',
            'ttype': 'char',
            'field_description': 'Evo Test Field',
            'help': 'Campo de prueba del ciclo de evolucion.',
        })
        self.assertEqual(change.status, 'draft')
        change.action_validate()
        self.assertEqual(change.status, 'validated')
        change.action_apply()
        self.assertEqual(change.status, 'applied')
        self.assertIn(
            'x_evo_test_field',
            self.env['res.partner'].fields_get(['x_evo_test_field']),
        )
        change.action_rollback()
        self.assertEqual(change.status, 'rolled_back')
        self.assertNotIn(
            'x_evo_test_field',
            self.env['res.partner'].fields_get(['x_evo_test_field']),
        )

    def test_view_cycle(self):
        view_change = self._change('view', {
            'model': 'res.partner',
            'inherit_xmlid': 'base.view_partner_form',
            'name': 'res.partner.evo.view',
            'arch': (
                '<data><xpath expr="//field[@name=\'comment\']" position="after">'
                '<div name="evo_marker">EVO</div>'
                '</xpath></data>'
            ),
        })
        view_change.action_validate()
        view_change.action_apply()
        snapshot = json.loads(view_change.snapshot)
        view = self.env['ir.ui.view'].browse(snapshot['view_id'])
        self.assertEqual(view.inherit_id.id, self.env.ref('base.view_partner_form').id)
        self.assertEqual(view.mode, 'extension')
        self.assertEqual(view.model, 'res.partner')
        self.assertEqual(view.type, 'form')
        self.assertTrue(view.active)
        self.assertIn('evo_marker', view.arch)

        view_change.action_rollback()
        self.assertFalse(view.exists())

    def _view_change(self, arch, name='res.partner.evo.atomic.view'):
        return self._change('view', {
            'model': 'res.partner',
            'inherit_xmlid': 'base.view_partner_form',
            'name': name,
            'arch': arch,
        })

    def test_view_with_unknown_field_creates_no_view(self):
        change = self._view_change(
            '<data><xpath expr="//field[@name=\'comment\']" position="after">'
            '<field name="coment"/></xpath></data>'
        )
        change.action_validate()
        views_before = self.env['ir.ui.view'].search_count([])
        # assertRaises rolls its savepoint back, which would hide the state the
        # failed apply leaves in the ledger; catch the error to inspect it.
        message = ''
        try:
            change.action_apply()
        except UserError as error:
            message = str(error)
        else:
            self.fail('an arch with an unknown field must not be applied')
        self.assertIn('res.partner.coment', message)
        self.assertIn('comment', message)
        self.assertEqual(change.status, 'failed')
        self.assertIn('res.partner.coment', change.note)
        self.assertFalse(
            self.env['ir.ui.view'].search(
                [('name', '=', 'res.partner.evo.atomic.view')]
            )
        )
        self.assertEqual(self.env['ir.ui.view'].search_count([]), views_before)

    def test_view_failure_after_creation_removes_the_created_view(self):
        change = self._view_change(
            '<data><xpath expr="//field[@name=\'comment\']" position="after">'
            '<div name="evo_atomic">EVO</div></xpath></data>'
        )
        change.action_validate()
        original = type(change)._apply_payload

        def apply_then_fail(record, payload, created_views=None):
            original(record, payload, created_views)
            raise RuntimeError('simulated failure after the view was created')

        views_before = self.env['ir.ui.view'].search_count([])
        with mock.patch.object(type(change), '_apply_payload', apply_then_fail):
            try:
                change.action_apply()
            except RuntimeError as error:
                self.assertIn('simulated failure', str(error))
            else:
                self.fail('the simulated failure must abort the apply')
        self.assertEqual(self.env['ir.ui.view'].search_count([]), views_before)
        self.assertFalse(
            self.env['ir.ui.view'].search(
                [('name', '=', 'res.partner.evo.atomic.view')]
            )
        )
        self.assertEqual(change.status, 'failed')
        self.assertIn('simulated failure', change.note)

    def test_view_fields_inside_x2many_subview_use_the_comodel(self):
        good = (
            '<data><field name="order_line"><list>'
            '<field name="product_id"/></list></field></data>'
        )
        change = self._view_change(good)
        change._check_view_fields({'model': 'sale.order', 'arch': good})
        bad = (
            '<data><field name="order_line"><list>'
            '<field name="product_id"/><field name="x_missing_line_field"/>'
            '</list></field></data>'
        )
        with self.assertRaises(UserError) as caught:
            change._check_view_fields({'model': 'sale.order', 'arch': bad})
        message = str(caught.exception)
        self.assertIn('sale.order.line.x_missing_line_field', message)
        self.assertNotIn('sale.order.product_id', message)

    def test_position_marker_validates_inserted_fields_against_the_view_model(self):
        # The auto placement of a new field builds exactly this arch: the
        # anchor is a many2one, so following the relation used to check the
        # inserted field against the comodel and reject a valid view.
        field_change = self._change('field', {
            'model': 'sale.order',
            'name': 'x_evo_customer_note',
            'ttype': 'char',
            'field_description': 'Evo customer note',
            'help': 'Nota de cliente creada por la evolucion.',
        })
        field_change.action_validate()
        field_change.action_apply()
        arch = (
            '<data><field name="partner_id" position="after">'
            '<field name="x_evo_customer_note"/></field></data>'
        )
        field_change._check_view_fields({'model': 'sale.order', 'arch': arch})
        self.assertIn('x_evo_customer_note', self.env['sale.order']._fields)

    def test_position_marker_on_plain_field_ignores_its_children(self):
        change = self._view_change(
            '<data><field name="name" position="after">'
            '<field name="x_not_a_data_field"/></field></data>'
        )
        change._check_view_fields({
            'model': 'sale.order',
            'arch': (
                '<data><field name="name" position="after">'
                '<field name="x_not_a_data_field"/></field></data>'
            ),
        })

    def test_unknown_field_inside_position_marker_is_rejected(self):
        change = self._view_change('<data/>')
        arch = (
            '<data><field name="partner_id" position="after">'
            '<field name="x_missing_after"/></field></data>'
        )
        with self.assertRaises(UserError) as caught:
            change._check_view_fields({'model': 'sale.order', 'arch': arch})
        message = str(caught.exception)
        self.assertIn('sale.order.x_missing_after', message)
        self.assertNotIn('sale.order.partner_id', message)

    def test_position_marker_with_subview_validates_against_the_comodel(self):
        change = self._view_change('<data/>')
        good = (
            '<data><field name="order_line" position="after"><list>'
            '<field name="product_id"/></list></field></data>'
        )
        change._check_view_fields({'model': 'sale.order', 'arch': good})
        bad = (
            '<data><field name="order_line" position="after"><list>'
            '<field name="x_missing_line_field"/></list></field></data>'
        )
        with self.assertRaises(UserError) as caught:
            change._check_view_fields({'model': 'sale.order', 'arch': bad})
        message = str(caught.exception)
        self.assertIn('sale.order.line.x_missing_line_field', message)
        inside = (
            '<data><field name="order_line" position="inside">'
            '<field name="x_missing_inside"/></field></data>'
        )
        with self.assertRaises(UserError) as caught:
            change._check_view_fields({'model': 'sale.order', 'arch': inside})
        self.assertIn(
            'sale.order.line.x_missing_inside', str(caught.exception)
        )

    def test_action_cycle(self):
        change = self._change('action', {
            'model': 'res.partner',
            'name': 'Evo Action',
            'code': "record.write({'comment': record.comment})",
        })
        change.action_validate()
        change.action_apply()
        action = self.env['ir.actions.server'].search(
            [('name', '=', 'Evo Action')], limit=1
        )
        self.assertTrue(action)
        change.action_rollback()
        self.assertFalse(action.exists())

    def test_menu_cycle(self):
        change = self._change('menu', {
            'name': 'Evo Menu',
        })
        change.action_validate()
        change.action_apply()
        snapshot = json.loads(change.snapshot)
        menu = self.env['ir.ui.menu'].browse(snapshot['menu_id']).exists()
        self.assertTrue(menu)
        change.action_rollback()
        self.assertFalse(menu.exists())

    def test_invalid_field_name(self):
        change = self._change('field', {
            'model': 'res.partner',
            'name': 'evo_bad',
            'ttype': 'char',
        })
        with self.assertRaises(ValidationError):
            change.action_validate()

    def test_forbidden_code(self):
        change = self._change('action', {
            'model': 'res.partner',
            'name': 'Bad Action',
            'code': "record.sudo().write({'comment': 'x'})",
        })
        with self.assertRaises(ValidationError):
            change.action_validate()

    def test_rollback_requires_applied(self):
        change = self._change('field', {
            'model': 'res.partner',
            'name': 'x_evo_not_applied',
            'ttype': 'char',
            'help': 'Campo de prueba del rollback.',
        })
        change.action_validate()
        with self.assertRaises(UserError):
            change.action_rollback()

    def test_field_without_help_is_refused(self):
        change = self._change('field', {
            'model': 'res.partner',
            'name': 'x_evo_needs_help',
            'ttype': 'char',
            'field_description': 'No help',
        })
        with self.assertRaises(ValidationError):
            change.action_validate()
        self.assertEqual(change.status, 'draft')

    def test_field_help_can_be_disabled_by_setting(self):
        self.env['ir.config_parameter'].sudo().set_param(
            'odooclaw.require_field_help', 'False'
        )
        change = self._change('field', {
            'model': 'res.partner',
            'name': 'x_evo_no_help_allowed',
            'ttype': 'char',
            'field_description': 'No help, setting off',
        })
        change.action_validate()
        self.assertEqual(change.status, 'validated')

    @skipUnless(which('git'), 'the git binary is required to push a generated module')
    def test_module_push_to_configured_repository(self):
        import os
        import shutil
        import subprocess
        import tempfile

        base = tempfile.mkdtemp(prefix="oc_repo_test_")
        bare = os.path.join(base, "bare.git")
        subprocess.run(["git", "init", "--bare", bare], check=True, capture_output=True)
        module_path = os.path.join(base, "oc_push_demo")
        os.makedirs(module_path)
        with open(os.path.join(module_path, "__manifest__.py"), "w") as fh:
            fh.write("{'name': 'Push demo', 'version': '19.0.1.0.0'}")
        icp = self.env["ir.config_parameter"].sudo()
        icp.set_param("odooclaw.repo.url", "file://" + bare)
        icp.set_param("odooclaw.repo.token", "not-needed-local")
        icp.set_param("odooclaw.repo.branch", "main")
        icp.set_param("odooclaw.repo.author", "OdooClaw <bot@example.com>")
        change = self.Change.create({
            "name": "Push demo",
            "kind": "module",
            "level": "n2",
            "payload": json.dumps({"module": "oc_push_demo"}),
        })
        sha = change._push_module_to_repo("oc_push_demo", module_path)
        try:
            self.assertTrue(sha, "the push must return the commit hash")
            log = subprocess.run(
                ["git", "--git-dir", bare, "log", "--oneline", "main"],
                capture_output=True, text=True,
            )
            self.assertIn("oc_push_demo", log.stdout)
        finally:
            shutil.rmtree(base, ignore_errors=True)

    def _module_change(self, files):
        return self.Change.create({
            "name": "Module gate",
            "kind": "module",
            "level": "n2",
            "payload": json.dumps({"module": "oc_help_gate", "files": files}),
        })

    def _module_files(self, field_line):
        return {
            "__manifest__.py": "{'name': 'Gate', 'version': '%s.1.0.0', 'depends': ['base'], 'installable': True}" % ODOO_SERIES,
            "__init__.py": "from . import models\n",
            "models/__init__.py": "from . import demo\n",
            "models/demo.py": (
                "from odoo import fields, models\n\n\n"
                "class Demo(models.Model):\n"
                "    _name = 'x_gate_demo'\n"
                "    " + field_line + "\n"
            ),
        }

    def test_generated_field_without_help_is_refused(self):
        change = self._module_change(self._module_files("name = fields.Char()"))
        with self.assertRaises(ValidationError):
            change.action_validate()
        self.assertEqual(change.status, "draft")

    def test_generated_field_with_help_passes_validation(self):
        change = self._module_change(
            self._module_files('name = fields.Char(help="Nombre del registro.")')
        )
        change.action_validate()
        self.assertEqual(change.status, "validated")

    def _module_payload(self, files_extra=None):
        files = {
            '__manifest__.py': (
                "{'name': 'QA', 'version': '19.0.1.0.0', "
                "'depends': ['base'], 'installable': True}"
            ),
            '__init__.py': 'from . import models\n',
            'models/__init__.py': 'from . import thing\n',
            'models/thing.py': (
                'from odoo import fields, models\n\n\n'
                'class Thing(models.Model):\n'
                "    _name = 'oc.qa.acl'\n"
                "    _description = 'QA'\n\n"
                "    name = fields.Char(help='Name.')\n"
            ),
        }
        if files_extra:
            files.update(files_extra)
        return {'module': 'oc_qa_acl', 'files': files}

    def test_module_acl_is_generated(self):
        # A model nobody can read is dead on arrival: the generator writes its
        # access rules when the module does not ship a CSV.
        change = self._change('module', self._module_payload(), level='n2')
        normalized = change._ensure_module_acl(change._parse_payload())
        csv = normalized['files']['security/ir.access.csv']
        self.assertIn('access_oc_qa_acl_user', csv)
        self.assertIn('oc.qa.acl', csv)
        manifest = ast.literal_eval(normalized['files']['__manifest__.py'])
        self.assertIn('security/ir.access.csv', manifest['data'])

    def test_module_keeps_its_own_acl(self):
        own = 'id,name,model_id,group_id/id,operation,domain\n'
        change = self._change(
            'module',
            self._module_payload({'security/ir.access.csv': own}),
            level='n2',
        )
        normalized = change._ensure_module_acl(change._parse_payload())
        self.assertEqual(normalized['files']['security/ir.access.csv'], own)

    def test_module_without_models_needs_no_acl(self):
        payload = {
            'module': 'oc_qa_no_model',
            'files': {
                '__manifest__.py': (
                    "{'name': 'QA', 'version': '%s.1.0.0', "
                    "'depends': ['base'], 'installable': True}" % ODOO_SERIES
                ),
                '__init__.py': '',
            },
        }
        change = self._change('module', payload, level='n2')
        normalized = change._ensure_module_acl(change._parse_payload())
        self.assertNotIn('security/ir.access.csv', normalized['files'])

    # The series guard and the generator must not diverge (NRA-6289 r1 UX
    # blocker): a module change carrying the series of the running Odoo has to
    # validate, and a manifest from a foreign series has to be refused.

    def test_module_manifest_current_series_passes_validation(self):
        files = self._module_files('name = fields.Char(help="Nombre del registro.")')
        files['__manifest__.py'] = (
            "{'name': 'Gate', 'version': '%s.1.0.0', "
            "'depends': ['base'], 'installable': True}" % ODOO_SERIES
        )
        change = self._module_change(files)
        change.action_validate()
        self.assertEqual(change.status, "validated")

    def test_module_manifest_foreign_series_is_refused(self):
        files = self._module_files('name = fields.Char(help="Nombre del registro.")')
        files['__manifest__.py'] = (
            "{'name': 'Gate', 'version': '18.0.1.0.0', "
            "'depends': ['base'], 'installable': True}"
        )
        change = self._module_change(files)
        with self.assertRaises(ValidationError):
            change.action_validate()
        self.assertEqual(change.status, "draft")

    # An applied change is only as true as the artifact it points at: these
    # tests cover the ledger after someone deletes that artifact outside it.

    def test_applied_view_with_intact_artifact_is_left_alone(self):
        change = self._view_change(
            '<data><xpath expr="//field[@name=\'comment\']" position="after">'
            '<div name="evo_intact">EVO</div></xpath></data>',
            name='res.partner.evo.intact.view',
        )
        change.action_validate()
        change.action_apply()
        first_snapshot = json.loads(change.snapshot)
        views_before = self.env['ir.ui.view'].search_count([])
        change.action_apply()
        self.assertEqual(change.status, 'applied')
        self.assertEqual(self.env['ir.ui.view'].search_count([]), views_before)
        self.assertEqual(json.loads(change.snapshot)['view_id'], first_snapshot['view_id'])

    def test_applied_view_with_deleted_view_is_reapplied(self):
        change = self._view_change(
            '<data><xpath expr="//field[@name=\'comment\']" position="after">'
            '<div name="evo_reapply">EVO</div></xpath></data>',
            name='res.partner.evo.reapply.view',
        )
        change.action_validate()
        change.action_apply()
        first_snapshot = json.loads(change.snapshot)
        self.env['ir.ui.view'].browse(first_snapshot['view_id']).unlink()
        self.assertTrue(change._missing_artifacts(change._parse_payload()))

        change.action_apply()

        self.assertEqual(change.status, 'applied')
        second_snapshot = json.loads(change.snapshot)
        self.assertNotEqual(second_snapshot['view_id'], first_snapshot['view_id'])
        self.assertTrue(self.env['ir.ui.view'].browse(second_snapshot['view_id']).exists())
        self.assertIn('reapplied', (change.note or '').lower())

    def test_applied_field_with_deleted_field_is_reapplied(self):
        change = self._change('field', {
            'model': 'res.partner',
            'name': 'x_evo_reapply_field',
            'ttype': 'char',
            'field_description': 'Evo reapply field',
            'help': 'Campo de prueba de la reaplicacion.',
        })
        change.action_validate()
        change.action_apply()
        field = self.env['ir.model.fields'].search([
            ('model', '=', 'res.partner'),
            ('name', '=', 'x_evo_reapply_field'),
        ], limit=1)
        self.assertTrue(field)
        # Odoo refuses to drop a field a view still names, so remove the auto
        # placed view first: both are the artifact the change created.
        self.env['ir.ui.view'].search([
            ('name', '=', 'odooclaw.res.partner.x_evo_reapply_field'),
        ]).unlink()
        field.unlink()

        change.action_apply()

        self.assertEqual(change.status, 'applied')
        self.assertTrue(self.env['ir.model.fields'].search_count([
            ('model', '=', 'res.partner'),
            ('name', '=', 'x_evo_reapply_field'),
        ]))

    def test_applied_change_without_payload_fails_as_artifact_missing(self):
        # The bot was told "already applied" for a change whose view had been
        # reverted. With no payload left there is nothing to reapply, so the
        # ledger must say failed and why, never applied.
        change = self.Change.create({
            'name': 'Missing artifact',
            'kind': 'view',
            'level': 'n1',
            'payload': '{}',
            'status': 'applied',
            'snapshot': json.dumps({'kind': 'view', 'view_id': 99999999}),
        })
        message = ''
        try:
            change.action_apply()
        except UserError as error:
            message = str(error)
        else:
            self.fail('an applied change with a missing artifact must not pass')
        self.assertIn('artifact missing', message.lower())
        self.assertIn('ir.ui.view', message)
        self.assertEqual(change.status, 'failed')
        self.assertIn('artifact missing', (change.note or '').lower())

    def test_missing_module_artifact_needs_the_directory_and_the_install(self):
        change = self.Change.create({
            'name': 'Module artifact',
            'kind': 'module',
            'level': 'n2',
            'payload': json.dumps({'module': 'oc_artifact_gate', 'files': {}}),
            'status': 'applied',
            'snapshot': json.dumps({
                'kind': 'module',
                'module': 'oc_artifact_gate',
                'path': '/nonexistent/oc_artifact_gate',
            }),
        })
        missing = change._missing_artifacts({'module': 'oc_artifact_gate'})
        self.assertTrue(any('directory' in item for item in missing))
        self.assertTrue(any('not installed' in item for item in missing))

    def _sync_files(self, version='19.0.1.0.0', content='name = 1\n'):
        return {
            '__manifest__.py': (
                "{'name': 'Sync', 'version': '%s', "
                "'depends': ['base'], 'installable': True}" % version
            ),
            '__init__.py': '',
            'models/demo.py': content,
        }

    def test_existing_module_with_identical_files_is_left_untouched(self):
        import os
        import tempfile

        base = tempfile.mkdtemp(prefix='oc_sync_')
        path = os.path.join(base, 'oc_sync_demo')
        change = self._change('module', {'module': 'oc_sync_demo', 'files': {}}, level='n2')
        files = self._sync_files()
        change._sync_module_files(path, files)
        manifest = os.path.join(path, '__manifest__.py')
        before = os.path.getmtime(manifest)

        sync = change._sync_module_files(path, files)

        self.assertEqual(sync['changed'], [])
        self.assertTrue(sync['existed'])
        self.assertEqual(sync['version'], '19.0.1.0.0')
        self.assertEqual(os.path.getmtime(manifest), before)

    def test_existing_module_with_changed_files_is_rewritten_and_bumped(self):
        import os
        import tempfile

        base = tempfile.mkdtemp(prefix='oc_sync_')
        path = os.path.join(base, 'oc_sync_demo')
        change = self._change('module', {'module': 'oc_sync_demo', 'files': {}}, level='n2')
        change._sync_module_files(path, self._sync_files())
        changed_files = self._sync_files(content='name = 2\n')

        sync = change._sync_module_files(path, changed_files)

        self.assertEqual(sync['changed'], ['models/demo.py'])
        self.assertEqual(sync['version'], '19.0.1.0.1')
        with open(os.path.join(path, 'models/demo.py'), encoding='utf-8') as handle:
            self.assertEqual(handle.read(), 'name = 2\n')
        manifest = ast.literal_eval(
            change._read_module_file(os.path.join(path, '__manifest__.py'))
        )
        self.assertEqual(manifest['version'], '19.0.1.0.1')
        self.assertEqual(manifest['name'], 'Sync')

    def test_bumped_version_alone_is_not_a_file_change(self):
        # A reapply bumps the version; the next reapply of the same payload
        # must see the module as identical instead of bumping forever.
        import os
        import tempfile

        base = tempfile.mkdtemp(prefix='oc_sync_')
        path = os.path.join(base, 'oc_sync_demo')
        change = self._change('module', {'module': 'oc_sync_demo', 'files': {}}, level='n2')
        files = self._sync_files()
        change._sync_module_files(path, files)
        change._sync_module_files(path, self._sync_files(content='name = 3\n'))

        sync = change._sync_module_files(path, self._sync_files(content='name = 3\n'))

        self.assertEqual(sync['changed'], [])
        self.assertEqual(sync['version'], '19.0.1.0.1')
