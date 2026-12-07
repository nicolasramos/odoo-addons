# Part of Odoo. See LICENSE file for full copyright and licensing details.
"""Tests for atomic claim, single transition table, idempotency and /status.

NRA-5853: Claim con lease, maquina de estados unica e idempotencia.
"""

from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.tests import HttpCase, tagged

from .common import AgentTestMixin


@tagged('post_install', '-at_install')
class TestExecutionLease(AgentTestMixin):
    """Model-level tests for lease fields, transitions and idempotency."""

    def test_claim_sets_lease_and_running(self):
        execution = self.env['odoo.agent.execution'].create({
            'name': 'Lease Claim',
            'prompt': 'Claim me.',
            'agent_id': self.agent.id,
            'runtime_id': self.runtime.id,
            'task_id': self.task.id,
            'company_id': self.company.id,
            'timeout_seconds': 300,
        })
        self.assertEqual(execution.status, 'queued')
        self.assertFalse(execution.lease_until)

        execution.claim(runtime=self.runtime)

        self.assertEqual(execution.status, 'running')
        self.assertTrue(execution.lease_until)
        self.assertEqual(execution.claimed_by_runtime_id, self.runtime)
        self.assertTrue(execution.started_at)
        # lease_until should be approximately now + timeout_seconds
        expected = fields.Datetime.now() + timedelta(seconds=300)
        delta = abs((execution.lease_until - expected).total_seconds())
        self.assertLess(delta, 5)

    def test_double_claim_returns_409(self):
        execution = self.env['odoo.agent.execution'].create({
            'name': 'Double Claim',
            'prompt': 'Claim twice.',
            'agent_id': self.agent.id,
            'runtime_id': self.runtime.id,
            'task_id': self.task.id,
            'company_id': self.company.id,
            'timeout_seconds': 600,
        })

        execution.claim(runtime=self.runtime)
        first_lease = execution.lease_until

        # Second claim from a different runtime should fail
        other_runtime = self.env['odoo.agent.runtime'].create({
            'name': 'Other Runtime',
            'machine_id': 'other-runtime-lease',
            'company_id': self.company.id,
        })
        other_runtime.action_generate_api_key()

        with self.assertRaises(Exception) as ctx:
            execution.claim(runtime=other_runtime)

        self.assertIn('409', str(ctx.exception))
        self.assertIn('already', str(ctx.exception).lower())
        # Lease should not have changed
        self.assertEqual(execution.lease_until, first_lease)

    def test_invalid_transition_raises_409(self):
        execution = self.env['odoo.agent.execution'].create({
            'name': 'Invalid Transition',
            'prompt': 'Cannot complete from queued.',
            'agent_id': self.agent.id,
            'runtime_id': self.runtime.id,
            'task_id': self.task.id,
            'company_id': self.company.id,
        })
        self.assertEqual(execution.status, 'queued')

        # completed from queued is not allowed
        with self.assertRaises(Exception) as ctx:
            execution._transition('completed')

        self.assertIn('409', str(ctx.exception))
        self.assertEqual(execution.status, 'queued')  # no write happened

    def test_transition_table_is_single_source(self):
        # Verify the TRANSITIONS dict exists and is used
        from odoo_agent.models.agent_execution import AgentExecution
        self.assertTrue(hasattr(AgentExecution, 'TRANSITIONS'))
        transitions = AgentExecution.TRANSITIONS
        self.assertIn('queued', transitions)
        self.assertIn('running', transitions['queued'])

    def test_idempotent_complete_leaves_one_note(self):
        execution = self.env['odoo.agent.execution'].create({
            'name': 'Idempotent Complete',
            'prompt': 'Complete twice.',
            'agent_id': self.agent.id,
            'runtime_id': self.runtime.id,
            'task_id': self.task.id,
            'company_id': self.company.id,
        })

        execution.action_start()
        self.assertEqual(execution.status, 'running')

        execution.action_complete(result='First call.')
        completed_at = execution.completed_at
        message_count = len(self.task.message_ids)

        execution.action_complete(result='Second call.')

        # completed_at should not change
        self.assertEqual(execution.completed_at, completed_at)
        # Only one note should have been posted (from the first call)
        self.assertEqual(len(self.task.message_ids), message_count)
        # Result should be from the first call
        self.assertEqual(execution.result, 'First call.')

    def test_heartbeat_extends_lease(self):
        execution = self.env['odoo.agent.execution'].create({
            'name': 'Heartbeat Lease',
            'prompt': 'Extend lease.',
            'agent_id': self.agent.id,
            'runtime_id': self.runtime.id,
            'task_id': self.task.id,
            'company_id': self.company.id,
            'timeout_seconds': 120,
        })
        execution.claim(runtime=self.runtime)
        original_lease = execution.lease_until

        # Simulate heartbeat: the runtime is still alive
        execution.extend_lease(runtime=self.runtime)

        # Lease should have been extended
        self.assertGreater(execution.lease_until, original_lease)

    def test_expired_lease_allows_reclaim(self):
        execution = self.env['odoo.agent.execution'].create({
            'name': 'Expired Lease',
            'prompt': 'Lease expired.',
            'agent_id': self.agent.id,
            'runtime_id': self.runtime.id,
            'task_id': self.task.id,
            'company_id': self.company.id,
            'timeout_seconds': 60,
        })
        execution.claim(runtime=self.runtime)

        # Expire the lease
        execution.write({'lease_until': fields.Datetime.now() - timedelta(seconds=10)})

        # Another runtime can now claim it
        other_runtime = self.env['odoo.agent.runtime'].create({
            'name': 'Reclaim Runtime',
            'machine_id': 'reclaim-runtime',
            'company_id': self.company.id,
        })
        other_runtime.action_generate_api_key()

        execution.claim(runtime=other_runtime)

        self.assertEqual(execution.status, 'running')
        self.assertEqual(execution.claimed_by_runtime_id, other_runtime)


@tagged('post_install', '-at_install')
class TestExecutionStatusEndpoint(HttpCase):
    """HTTP endpoint tests for /claim and /status."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.runtime = cls.env['odoo.agent.runtime'].create({
            'name': 'Status Runtime',
            'machine_id': 'status-runtime',
            'company_id': cls.company.id,
        })
        cls.runtime.action_generate_api_key()
        cls.agent = cls.env['odoo.agent'].create({
            'name': 'Status Agent',
            'runtime_id': cls.runtime.id,
            'engine': 'opencode',
            'cli_command': 'opencode run {instruction}',
            'company_id': cls.company.id,
        })
        cls.execution = cls.env['odoo.agent.execution'].create({
            'name': 'Status Execution',
            'prompt': 'Check status.',
            'agent_id': cls.agent.id,
            'runtime_id': cls.runtime.id,
            'company_id': cls.company.id,
        })

    def _json_request(self, path, api_key=None, payload=None, headers=None):
        import json
        request_headers = {'Content-Type': 'application/json'}
        request_headers.update(headers or {})
        if api_key:
            request_headers['X-API-Key'] = api_key
        response = self.url_open(
            path,
            data=json.dumps(payload or {}).encode(),
            headers=request_headers,
        )
        data = json.loads(response.content)
        return response.status_code, data

    def test_status_endpoint_returns_state(self):
        status, payload = self._json_request(
            f'/api/agent/execution/{self.execution.id}/status',
            api_key=self.runtime.api_key,
        )

        self.assertEqual(status, 200)
        self.assertEqual(payload.get('status'), 'queued')
        self.assertFalse(payload.get('cancel_requested'))
        self.assertIsNone(payload.get('lease_until'))

    def test_status_endpoint_shows_cancel_requested(self):
        self.execution.action_request_cancel()

        status, payload = self._json_request(
            f'/api/agent/execution/{self.execution.id}/status',
            api_key=self.runtime.api_key,
        )

        self.assertEqual(status, 200)
        self.assertEqual(payload.get('status'), 'cancel_requested')
        self.assertTrue(payload.get('cancel_requested'))

    def test_claim_endpoint_sets_lease(self):
        status, payload = self._json_request(
            f'/api/agent/execution/{self.execution.id}/claim',
            api_key=self.runtime.api_key,
        )

        self.assertEqual(status, 200)
        self.assertEqual(payload.get('status'), 'ok')
        self.execution.invalidate_recordset()
        self.assertEqual(self.execution.status, 'running')
        self.assertTrue(self.execution.lease_until)

    def test_claim_endpoint_conflict_returns_409(self):
        # First claim
        self.execution.claim(runtime=self.runtime)

        # Second claim from same runtime should succeed (renewal)
        status, payload = self._json_request(
            f'/api/agent/execution/{self.execution.id}/claim',
            api_key=self.runtime.api_key,
        )
        self.assertEqual(status, 200)

        # Claim from different runtime should fail
        other_runtime = self.env['odoo.agent.runtime'].create({
            'name': 'Conflict Runtime',
            'machine_id': 'conflict-runtime',
            'company_id': self.company.id,
        })
        other_runtime.action_generate_api_key()

        status, payload = self._json_request(
            f'/api/agent/execution/{self.execution.id}/claim',
            api_key=other_runtime.api_key,
        )
        self.assertEqual(status, 409)
        self.assertIn('error', payload)

    def test_poll_with_claim_flag_claims_executions(self):
        status, payload = self._json_request(
            '/api/agent/runtime/poll',
            api_key=self.runtime.api_key,
            payload={'claim': True, 'limit': 5},
        )

        self.assertEqual(status, 200)
        self.assertEqual(payload.get('status'), 'ok')
        # The execution should now be claimed
        self.execution.invalidate_recordset()
        self.assertEqual(self.execution.status, 'running')
        self.assertTrue(self.execution.lease_until)

    def test_poll_without_claim_flag_preserves_compatibility(self):
        status, payload = self._json_request(
            '/api/agent/runtime/poll',
            api_key=self.runtime.api_key,
            payload={'limit': 5},
        )

        self.assertEqual(status, 200)
        self.assertEqual(payload.get('status'), 'ok')
        self.assertIn('executions', payload)
        # Execution should still be queued (not claimed)
        self.execution.invalidate_recordset()
        self.assertEqual(self.execution.status, 'queued')
        self.assertFalse(self.execution.lease_until)