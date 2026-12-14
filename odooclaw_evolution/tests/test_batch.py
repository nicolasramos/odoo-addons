import json
import shutil
import tempfile
from unittest import mock

from odoo.exceptions import UserError
from odoo.tests.common import HttpCase, TransactionCase
from odoo.tools.convert import ParseError


class TestOdooClawBatch(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Change = cls.env['odooclaw.change']
        cls.Batch = cls.env['odooclaw.batch']

    def _change(self, kind, payload, level='n1'):
        change = self.Change.create({
            'name': 'Batch %s' % kind,
            'kind': kind,
            'level': level,
            'target_model': payload.get('model', ''),
            'payload': json.dumps(payload),
        })
        change.action_validate()
        return change

    def _field_change(self, name='x_nra6016_field'):
        return self._change('field', {
            'model': 'res.partner',
            'name': name,
            'ttype': 'char',
            'field_description': 'NRA 6016 field',
            'help': 'Campo de prueba del lote NRA-6016.',
        })

    def _view_change(self, name='res.partner.nra6016.view', arch=None):
        return self._change('view', {
            'model': 'res.partner',
            'inherit_xmlid': 'base.view_partner_form',
            'name': name,
            'arch': arch or (
                "<data><xpath expr=\"//field[@name='comment']\" position=\"after\">"
                "<div name=\"nra6016_marker\">6016</div></xpath></data>"
            ),
        })

    def _action_change(self):
        return self._change('action', {
            'model': 'res.partner',
            'name': 'NRA6016 Action',
            'code': "record.write({'comment': record.comment})",
        })

    def _batch(self, changes, **vals):
        base = {'name': 'NRA-6016 batch', 'session_key': 'telegram:6016'}
        base.update(vals)
        batch = self.Batch.create(base)
        batch.link_changes(changes)
        return batch

    def _module_payload(self, extra=None):
        payload = {
            'module': 'oc_nra6016_probe',
            'files': {
                '__manifest__.py': (
                    "{'name': 'NRA6016 probe', 'version': '18.0.1.0.0', "
                    "'depends': ['base'], 'installable': True}"
                ),
                '__init__.py': '',
            },
        }
        if extra:
            payload.update(extra)
        return payload

    def _mock_module_paths(self, module_name):
        """Keep the generated module inside a temp dir during the test."""
        base = tempfile.mkdtemp(prefix='nra6016_')
        self.addCleanup(shutil.rmtree, base, True)
        return base, mock.patch.object(
            type(self.Change), '_module_paths', lambda _self: (base, base)
        )

    # -- criterion 1: one apply for field + view + automation -----------------

    def test_batch_applies_field_view_and_action_once(self):
        batch = self._batch([
            self._field_change(), self._view_change(), self._action_change(),
        ])
        self.assertEqual(batch.status, 'draft')
        self.assertEqual(batch.kind, 'mixed')
        batch.action_apply()
        self.assertEqual(batch.status, 'applied')
        for change in batch.change_ids:
            self.assertEqual(change.status, 'applied')
        self.assertIn(
            'x_nra6016_field',
            self.env['res.partner'].fields_get(['x_nra6016_field']),
        )
        self.assertTrue(self.env['ir.ui.view'].search_count([
            ('name', '=', 'res.partner.nra6016.view'),
        ]))
        self.assertTrue(self.env['ir.actions.server'].search_count([
            ('name', '=', 'NRA6016 Action'),
        ]))
        proof = json.loads(batch.proof)
        self.assertEqual(len(proof), 3)
        self.assertEqual([item['kind'] for item in proof], ['field', 'view', 'action'])

    # -- criterion 2: one rollback reverts the whole batch --------------------

    def test_batch_rollback_reverts_every_change(self):
        batch = self._batch([
            self._field_change(), self._view_change(), self._action_change(),
        ])
        batch.action_apply()
        batch.action_rollback()
        self.assertEqual(batch.status, 'rolled_back')
        for change in batch.change_ids:
            self.assertEqual(change.status, 'rolled_back')
        self.assertEqual(self.env['ir.model.fields'].search_count([
            ('model', '=', 'res.partner'), ('name', '=', 'x_nra6016_field'),
        ]), 0)
        self.assertEqual(self.env['ir.ui.view'].search_count([
            ('name', '=', 'res.partner.nra6016.view'),
        ]), 0)
        self.assertEqual(self.env['ir.actions.server'].search_count([
            ('name', '=', 'NRA6016 Action'),
        ]), 0)
        self.assertTrue(batch.rolled_back_at)

    # -- criterion 3: an invalid change cancels the batch, no half artifacts --

    def test_invalid_change_cancels_the_batch_without_artifacts(self):
        field = self._field_change()
        bad_view = self._view_change(arch=(
            "<data><xpath expr=\"//field[@name='comment']\" position=\"after\">"
            "<field name=\"x_no_existe\"/></xpath></data>"
        ))
        action = self._action_change()
        batch = self._batch([field, bad_view, action])
        try:
            batch.action_apply()
        except UserError:
            pass
        else:
            self.fail('a batch with an invalid change must not apply')
        self.assertEqual(batch.status, 'failed')
        self.assertEqual(field.status, 'validated')
        self.assertEqual(bad_view.status, 'failed')
        self.assertEqual(action.status, 'validated')
        # Nothing survived: the savepoint rolled the field back with the rest.
        self.assertEqual(self.env['ir.model.fields'].search_count([
            ('model', '=', 'res.partner'), ('name', '=', 'x_nra6016_field'),
        ]), 0)
        self.assertEqual(self.env['ir.ui.view'].search_count([
            ('name', '=', 'res.partner.nra6016.view'),
        ]), 0)
        self.assertEqual(self.env['ir.actions.server'].search_count([
            ('name', '=', 'NRA6016 Action'),
        ]), 0)

    # -- criterion 4: rollback is idempotent -----------------------------------

    def test_batch_rollback_is_idempotent(self):
        batch = self._batch([self._field_change(), self._view_change()])
        batch.action_apply()
        batch.action_rollback()
        views_after_first = self.env['ir.ui.view'].search_count([])
        batch.action_rollback()  # must not raise and must not touch anything
        self.assertEqual(batch.status, 'rolled_back')
        self.assertEqual(self.env['ir.ui.view'].search_count([]), views_after_first)

    # -- criterion 5: a module cannot share a batch with anything else ---------

    def test_batch_refuses_a_module_mixed_with_other_kinds(self):
        module_change = self._change(
            'module', self._module_payload(), level='n2'
        )
        field = self._field_change()
        batch = self.Batch.create({'name': 'Mixed', 'session_key': 'telegram:6016'})
        with self.assertRaises(UserError):
            batch.link_changes([field, module_change])
        # A module-only batch is legal and gets kind='module'.
        other = self.Batch.create({'name': 'Module only', 'session_key': 'telegram:6016'})
        other.link_changes([module_change])
        self.assertEqual(other.kind, 'module')
        # An empty batch cannot be applied.
        empty = self.Batch.create({'name': 'Empty', 'session_key': 'telegram:6016'})
        with self.assertRaises(UserError):
            empty.action_apply()

    # -- criterion 6: proof carries the contract keys per kind -----------------

    def test_proof_for_each_kind_has_the_contract_keys(self):
        batch = self._batch([
            self._field_change(), self._view_change(), self._action_change(),
        ])
        batch.action_apply()
        proofs = {
            change.kind: json.loads(change.proof) for change in batch.change_ids
        }
        field = proofs['field']
        for key in ('model', 'field', 'ttype', 'field_id', 'view_id', 'view_created'):
            self.assertIn(key, field)
        self.assertEqual(field['model'], 'res.partner')
        self.assertEqual(field['field'], 'x_nra6016_field')
        self.assertEqual(field['ttype'], 'char')
        self.assertTrue(field['view_created'])
        view = proofs['view']
        for key in ('model', 'view_type', 'view_id', 'name', 'inherited_from'):
            self.assertIn(key, view)
        self.assertEqual(view['model'], 'res.partner')
        self.assertEqual(view['inherited_from'], 'base.view_partner_form')
        action = proofs['action']
        for key in ('action_id', 'name', 'model'):
            self.assertIn(key, action)
        self.assertEqual(action['name'], 'NRA6016 Action')

    # -- criterion 7: module proof carries version, state and probed rows ------

    def test_module_proof_records_version_state_and_rows(self):
        self.env['res.partner'].create([
            {'name': 'Probe A', 'vat': 'A123'},
            {'name': 'Probe B', 'vat': 'B456'},
        ])
        payload = self._module_payload({
            'probe': {'model': 'res.partner', 'domain': [['vat', 'in', ['A123', 'B456']]]},
        })
        module_change = self._change('module', payload, level='n2')
        base, paths_patch = self._mock_module_paths('oc_nra6016_probe')
        module = self.env['ir.module.module'].create({'name': 'oc_nra6016_probe'})
        Module = type(module)
        batch = self._batch([module_change])
        with paths_patch, \
                mock.patch.object(Module, 'update_list', lambda *a, **k: None), \
                mock.patch.object(
                    Module, 'button_immediate_install',
                    lambda rec: rec.write({'state': 'installed'}),
                ):
            batch.action_apply()
        self.assertEqual(batch.status, 'applied')
        proof = json.loads(module_change.proof)
        self.assertEqual(proof['module'], 'oc_nra6016_probe')
        self.assertEqual(proof['version'], '18.0.1.0.0')
        self.assertEqual(proof['state'], 'installed')
        self.assertEqual(
            proof['rows'], [{'model': 'res.partner', 'count': 2}]
        )
        self.assertFalse(proof.get('probe_error'))

    # -- criterion 8: a registry failure is recorded structured -----------------

    def test_registry_failure_is_structured(self):
        message = (
            'while parsing /opt/odoo/custom/src/private/oc_acl_x/security/oc_acl.xml:3, '
            'near <record id="access_sale_order" model="ir.model.access">'
        )
        module_change = self._change(
            'module',
            self._module_payload({'module': 'oc_acl_x'}),
            level='n2',
        )
        base, paths_patch = self._mock_module_paths('oc_acl_x')
        module = self.env['ir.module.module'].create({'name': 'oc_acl_x'})
        Module = type(module)
        batch = self._batch([module_change])

        def broken_install(rec):
            raise ParseError(message)

        with paths_patch, \
                mock.patch.object(Module, 'update_list', lambda *a, **k: None), \
                mock.patch.object(Module, 'button_immediate_install', broken_install):
            try:
                batch.action_apply()
            except ParseError:
                pass
            else:
                self.fail('a module that breaks the registry must not apply')
        self.assertEqual(batch.status, 'failed')
        self.assertEqual(module_change.status, 'failed')
        self.assertIn('while parsing', batch.note or '')
        failure = self.Change._registry_failure('oc_acl_x', message)
        self.assertEqual(failure['module'], 'oc_acl_x')
        self.assertEqual(failure['model'], 'ir.model.access')
        self.assertTrue(failure['file'].endswith('security/oc_acl.xml'))
        self.assertEqual(failure['line'], 3)
        self.assertIn('while parsing', failure['message'])

    # -- a remembered failure is queryable before the next attempt -------------

    def test_registry_failure_helper_returns_none_for_other_errors(self):
        self.assertIsNone(self.Change._registry_failure('oc_x', 'a plain validation error'))

    # -- NRA-6016 review: a failed batch must have a way out -------------------

    def _failed_batch(self):
        """A batch whose view member is invalid: it fails as a unit.

        The failure happens inside the apply (the savepoint rolls the unit
        back), so assertRaises would undo the ledger state the tests below
        inspect; the error is caught instead, exactly like the invalid-change
        criterion test above.
        """
        bad_view = self._view_change(
            name='res.partner.nra6016.bad',
            arch=(
                "<data><xpath expr=\"//field[@name='comment']\" position=\"after\">"
                "<field name=\"x_no_existe\"/></xpath></data>"
            ),
        )
        batch = self._batch([self._field_change(), bad_view])
        try:
            batch.action_apply()
        except UserError:
            pass
        else:
            self.fail('a batch with an invalid change must not apply')
        return batch

    def test_failed_batch_can_be_discarded_and_releases_its_changes(self):
        batch = self._failed_batch()
        self.assertEqual(batch.status, 'failed')
        members = batch.change_ids
        self.assertTrue(members.batch_id)
        # Remember which member failed before the discard resets it.
        failed_before = members.filtered(lambda c: c.status == 'failed')
        self.assertTrue(failed_before, 'the invalid member must be the failed one')

        batch.action_discard()

        self.assertEqual(batch.status, 'discarded')
        self.assertFalse(members.batch_id, 'a discarded batch must release its changes')
        for change in members:
            self.assertFalse(change.batch_sequence)
        # The member that failed goes back to draft so the next attempt
        # re-validates its payload instead of staying stuck on the old truth.
        self.assertEqual(failed_before.status, 'draft')

    def test_discard_is_idempotent_and_refuses_applied_batches(self):
        batch = self._failed_batch()
        batch.action_discard()
        batch.action_discard()  # no raise, no second effect
        self.assertEqual(batch.status, 'discarded')

        applied = self._batch([self._field_change(name='x_nra6016_disc')])
        applied.action_apply()
        with self.assertRaises(UserError):
            applied.action_discard()
        self.assertEqual(applied.status, 'applied')

    def test_discard_is_refused_on_a_rolled_back_batch(self):
        # B1 (Seguridad r2): discarding a completed rollback must not erase
        # the change<->batch link, must not leave rolled_back_at set on a
        # discarded batch, and must not orphan the member from the
        # action_rollback guard. The rollback trail is the ledger's audit.
        batch = self._batch([self._field_change(name='x_nra6016_rb_disc')])
        batch.action_apply()
        batch.action_rollback()
        self.assertEqual(batch.status, 'rolled_back')
        members = batch.change_ids
        rolled_back_at = batch.rolled_back_at
        self.assertTrue(rolled_back_at, 'the rollback must stamp its date')

        with self.assertRaises(UserError):
            batch.action_discard()

        # The ledger keeps the audit trail of the rollback intact.
        self.assertEqual(batch.status, 'rolled_back')
        self.assertEqual(batch.rolled_back_at, rolled_back_at)
        for change in members:
            self.assertEqual(change.batch_id, batch, 'the member stays linked')
            self.assertEqual(change.status, 'rolled_back')

    def test_a_member_of_a_failed_batch_can_join_a_new_batch(self):
        batch = self._failed_batch()
        failed = batch.change_ids.filtered(lambda c: c.status == 'failed')

        retry = self.Batch.create({'name': 'Retry', 'session_key': 'telegram:6016'})
        retry.link_changes(failed)

        self.assertEqual(failed.batch_id, retry)
        self.assertEqual(failed.status, 'draft')

    # -- NRA-6016 review: a change of a batch is never applied alone ----------

    def test_apply_is_refused_on_a_change_that_belongs_to_a_batch(self):
        batch = self._batch([self._field_change(name='x_nra6016_guard')])
        change = batch.change_ids
        with self.assertRaises(UserError):
            change.action_apply()
        self.assertEqual(change.status, 'validated')
        self.assertNotIn(
            'x_nra6016_guard', self.env['res.partner'].fields_get(['x_nra6016_guard'])
        )

    def test_rollback_is_refused_on_a_change_that_belongs_to_a_batch(self):
        batch = self._batch([self._field_change(name='x_nra6016_guard2')])
        change = batch.change_ids
        batch.with_context(skip_batch_guard=True).action_apply()
        self.assertEqual(change.status, 'applied')
        with self.assertRaises(UserError):
            change.action_rollback()
        self.assertEqual(change.status, 'applied')
        self.assertIn(
            'x_nra6016_guard2', self.env['res.partner'].fields_get(['x_nra6016_guard2'])
        )

    def test_a_batch_still_applies_and_rolls_back_its_members(self):
        # The guard must not break the batch itself: the batch applies its
        # members through the internal context.
        batch = self._batch([
            self._field_change(name='x_nra6016_guard3'), self._action_change(),
        ])
        batch.action_apply()
        self.assertEqual(batch.status, 'applied')
        for change in batch.change_ids:
            self.assertEqual(change.status, 'applied')
        batch.action_rollback()
        self.assertEqual(batch.status, 'rolled_back')
        for change in batch.change_ids:
            self.assertEqual(change.status, 'rolled_back')


class TestOdooClawBatchApi(HttpCase):
    """The batch endpoint contract: create, apply with proof, rollback.

    The endpoint writes through the HTTP thread, so the test runs with the
    registry's read-only test mode off; the database is created fresh for the
    suite and discarded after it.
    """

    readonly_enabled = False

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.token = 'batch-api-test-token'
        cls.env['ir.config_parameter'].sudo().set_param(
            'odooclaw_evolution.api_token', cls.token
        )

    def _call(self, path, params):
        body = json.dumps({'jsonrpc': '2.0', 'params': params})
        response = self.url_open(
            path, data=body,
            headers={'Content-Type': 'application/json', 'X-OdooClaw-Token': self.token},
        )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertNotIn('error', payload.get('result', payload), response.text)
        return payload['result']

    def _propose(self, kind, payload, level='n1'):
        return self._call('/odooclaw_evolution/api/change', {
            'action': 'propose', 'name': 'API batch change', 'kind': kind,
            'level': level, 'target_model': payload.get('model', ''),
            'payload': payload,
        })

    def test_batch_create_apply_rollback_with_proof(self):
        field = self._propose('field', {
            'model': 'res.partner', 'name': 'x_nra6016_api', 'ttype': 'char',
            'field_description': 'API field', 'help': 'Campo de prueba del lote por API.',
        })
        action = self._propose('action', {
            'model': 'res.partner', 'name': 'NRA6016 API Action',
            'code': "record.write({'comment': record.comment})",
        })
        created = self._call('/odooclaw_evolution/api/batch', {
            'action': 'create', 'session_key': 'telegram:6016',
            'name': 'API batch', 'change_ids': [field['id'], action['id']],
        })
        self.assertTrue(created['reference'].startswith('EVB-'))
        self.assertEqual(created['status'], 'draft')
        self.assertEqual(len(created['changes']), 2)

        applied = self._call('/odooclaw_evolution/api/batch', {
            'action': 'apply', 'batch_id': created['id'],
        })
        self.assertEqual(applied['status'], 'applied')
        self.assertEqual(len(applied['proof']), 2)
        for change in applied['changes']:
            self.assertEqual(change['status'], 'applied')
            self.assertIsInstance(change['proof'], dict)

        detail = self._call('/odooclaw_evolution/api/batch', {
            'action': 'detail', 'batch_id': created['id'],
        })
        self.assertEqual(detail['session_key'], 'telegram:6016')
        self.assertEqual(len(detail['changes']), 2)

        rolled = self._call('/odooclaw_evolution/api/batch', {
            'action': 'rollback', 'batch_id': created['id'],
        })
        self.assertEqual(rolled['status'], 'rolled_back')
        # Idempotent: a second rollback answers rolled_back, no exception.
        again = self._call('/odooclaw_evolution/api/batch', {
            'action': 'rollback', 'batch_id': created['id'],
        })
        self.assertEqual(again['status'], 'rolled_back')

    def test_change_detail_includes_proof(self):
        proposed = self._propose('field', {
            'model': 'res.partner', 'name': 'x_nra6016_detail', 'ttype': 'char',
            'field_description': 'Detail field', 'help': 'Campo para el detalle por API.',
        })
        applied = self._call('/odooclaw_evolution/api/change', {
            'action': 'apply', 'change_id': proposed['id'],
        })
        self.assertEqual(applied['status'], 'applied')
        self.assertIsInstance(applied['proof'], dict)
        self.assertEqual(applied['proof']['field'], 'x_nra6016_detail')
        detail = self._call('/odooclaw_evolution/api/change', {
            'action': 'detail', 'change_id': proposed['id'],
        })
        self.assertIsInstance(detail['proof'], dict)
        self.assertEqual(detail['proof']['model'], 'res.partner')
        self.assertIn('batch_id', detail)
        self.assertIn('batch_reference', detail)

    def test_batch_create_rejects_a_mixed_module_batch(self):
        field = self._propose('field', {
            'model': 'res.partner', 'name': 'x_nra6016_mix', 'ttype': 'char',
            'field_description': 'Mix field', 'help': 'Campo para probar el rechazo.',
        })
        module = self._propose('module', {
            'module': 'oc_nra6016_mix',
            'files': {
                '__manifest__.py': (
                    "{'name': 'Mix', 'version': '18.0.1.0.0', "
                    "'depends': ['base'], 'installable': True}"
                ),
                '__init__.py': '',
            },
        }, level='n2')
        response = self.url_open(
            '/odooclaw_evolution/api/batch',
            data=json.dumps({'jsonrpc': '2.0', 'params': {
                'action': 'create', 'session_key': 'telegram:6016',
                'name': 'Bad mix', 'change_ids': [field['id'], module['id']],
            }}),
            headers={'Content-Type': 'application/json', 'X-OdooClaw-Token': self.token},
        )
        result = response.json()['result']
        self.assertEqual(result.get('error'), 'invalid_batch')
        self.assertIn('module', result.get('message', '').lower())

    # -- NRA-6016 review hardening: batch_id must be a number -------------------

    def test_a_non_numeric_batch_id_is_a_structured_error_not_a_500(self):
        response = self.url_open(
            '/odooclaw_evolution/api/batch',
            data=json.dumps({'jsonrpc': '2.0', 'params': {
                'action': 'apply', 'batch_id': 'no-es-un-numero',
            }}),
            headers={'Content-Type': 'application/json', 'X-OdooClaw-Token': self.token},
        )
        # The route is JSON-RPC: the answer travels in the result envelope.
        # What matters is that a bad id is a structured client error, never
        # the 500 the bare int() used to raise.
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertNotIn('error', payload, 'a bad batch_id must not be a server error')
        result = payload['result']
        self.assertEqual(result.get('error'), 'invalid_batch')
        self.assertIn('batch_id', result.get('message', ''))

    # -- NRA-6016 review: a failed batch is recoverable through the endpoint ----

    def test_failed_batch_apply_then_discard_then_reapply(self):
        bad = self._propose('view', {
            'model': 'res.partner',
            'inherit_xmlid': 'base.view_partner_form',
            'name': 'res.partner.nra6016.badapi',
            'arch': (
                "<data><xpath expr=\"//field[@name='comment']\" position=\"after\">"
                "<field name=\"x_no_existe_api\"/></xpath></data>"
            ),
        })
        created = self._call('/odooclaw_evolution/api/batch', {
            'action': 'create', 'session_key': 'telegram:6016',
            'name': 'Recoverable batch', 'change_ids': [bad['id']],
        })
        failed = self._call('/odooclaw_evolution/api/batch', {
            'action': 'apply', 'batch_id': created['id'],
        })
        self.assertEqual(failed['status'], 'failed')
        self.assertEqual(failed['apply_error'], 'batch_failed')

        discarded = self._call('/odooclaw_evolution/api/batch', {
            'action': 'discard', 'batch_id': created['id'],
        })
        self.assertEqual(discarded['status'], 'discarded')

        # The failed change is free again: no batch, no sequence, back to a
        # status a new attempt can re-validate.
        detail = self._call('/odooclaw_evolution/api/change', {
            'action': 'detail', 'change_id': bad['id'],
        })
        self.assertIsNone(detail['batch_id'])
        self.assertIn(detail['status'], ('draft', 'validated'))

        # The session recovers: a fresh, valid batch applies and proves.
        fixed = self._propose('field', {
            'model': 'res.partner', 'name': 'x_nra6016_recover', 'ttype': 'char',
            'field_description': 'Recovered', 'help': 'Campo recuperado tras un fallo.',
        })
        retry = self._call('/odooclaw_evolution/api/batch', {
            'action': 'create', 'session_key': 'telegram:6016',
            'name': 'Retry batch', 'change_ids': [fixed['id']],
        })
        applied = self._call('/odooclaw_evolution/api/batch', {
            'action': 'apply', 'batch_id': retry['id'],
        })
        self.assertEqual(applied['status'], 'applied')
        self.assertEqual(len(applied['proof']), 1)

    def test_a_change_of_a_batch_cannot_be_applied_alone(self):
        field = self._propose('field', {
            'model': 'res.partner', 'name': 'x_nra6016_lonely', 'ttype': 'char',
            'field_description': 'Lonely', 'help': 'Cambio suyo dentro de un lote.',
        })
        created = self._call('/odooclaw_evolution/api/batch', {
            'action': 'create', 'session_key': 'telegram:6016',
            'name': 'Guard batch', 'change_ids': [field['id']],
        })
        response = self.url_open(
            '/odooclaw_evolution/api/change',
            data=json.dumps({'jsonrpc': '2.0', 'params': {
                'action': 'apply', 'change_id': field['id'],
            }}),
            headers={'Content-Type': 'application/json', 'X-OdooClaw-Token': self.token},
        )
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()['result']
        self.assertEqual(result.get('apply_error'), 'apply_failed')
        self.assertIn('batch', result.get('message', '').lower())
        detail = self._call('/odooclaw_evolution/api/change', {
            'action': 'detail', 'change_id': field['id'],
        })
        self.assertEqual(detail['status'], 'validated')
        self.assertEqual(detail['batch_id'], created['id'])

    def test_discard_of_a_rolled_back_batch_is_a_structured_error(self):
        # B1 (Seguridad r2) through the public route: the server guard is as
        # strong as the Go tool's, which already refuses rolled_back. The
        # endpoint answers a structured discard_failed and the ledger keeps
        # the rollback trail (batch rolled_back, member still linked).
        field = self._propose('field', {
            'model': 'res.partner', 'name': 'x_nra6016_rbdisc', 'ttype': 'char',
            'field_description': 'Rolled back then discarded',
            'help': 'The rollback trail must stay intact.',
        })
        created = self._call('/odooclaw_evolution/api/batch', {
            'action': 'create', 'session_key': 'telegram:6016',
            'name': 'Rollback trail batch', 'change_ids': [field['id']],
        })
        applied = self._call('/odooclaw_evolution/api/batch', {
            'action': 'apply', 'batch_id': created['id'],
        })
        self.assertEqual(applied['status'], 'applied')
        rolled = self._call('/odooclaw_evolution/api/batch', {
            'action': 'rollback', 'batch_id': created['id'],
        })
        self.assertEqual(rolled['status'], 'rolled_back')

        refused = self._call('/odooclaw_evolution/api/batch', {
            'action': 'discard', 'batch_id': created['id'],
        })
        self.assertEqual(refused.get('apply_error'), 'discard_failed')
        self.assertIn('rollback', refused.get('message', '').lower())

        detail = self._call('/odooclaw_evolution/api/batch', {
            'action': 'detail', 'batch_id': created['id'],
        })
        self.assertEqual(detail['status'], 'rolled_back')
        change_detail = self._call('/odooclaw_evolution/api/change', {
            'action': 'detail', 'change_id': field['id'],
        })
        self.assertEqual(change_detail['batch_id'], created['id'])
