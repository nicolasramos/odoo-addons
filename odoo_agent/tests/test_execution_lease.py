# Part of Odoo. See LICENSE file for full copyright and licensing details.

import json
from datetime import timedelta

from odoo import fields
from odoo.tests import HttpCase, tagged

from ..models.agent_execution import (
    MAX_LEASE_SECONDS,
    ExecutionConflictError,
)
from .common import AgentTestMixin


@tagged('post_install', '-at_install')
class TestExecutionLease(AgentTestMixin):
    """Claim, single transition table, idempotency and lease ceiling."""

    def _new_execution(self, name, **vals):
        base = {
            'name': name,
            'prompt': 'Lease test.',
            'agent_id': self.agent.id,
            'runtime_id': self.runtime.id,
            'task_id': self.task.id,
            'company_id': self.company.id,
            'timeout_seconds': 300,
        }
        base.update(vals)
        return self.env['odoo.agent.execution'].create(base)

    def _other_runtime(self, machine_id):
        runtime = self.env['odoo.agent.runtime'].create({
            'name': machine_id,
            'machine_id': machine_id,
            'company_id': self.company.id,
        })
        runtime.action_generate_api_key()
        return runtime

    # ------------------------------------------------------------------
    # Claim
    # ------------------------------------------------------------------
    def test_claim_sets_running_and_lease(self):
        execution = self._new_execution('Claim sets lease')

        execution.claim(self.runtime)

        self.assertEqual(execution.status, 'running')
        self.assertEqual(execution.claimed_by_runtime_id, self.runtime)
        self.assertTrue(execution.started_at)
        self.assertTrue(execution.lease_until)
        # Lease spans the execution timeout.
        self.assertGreater(execution.lease_until, fields.Datetime.now())

    def test_second_claim_conflicts_and_leaves_the_row_untouched(self):
        execution = self._new_execution('Double claim')
        execution.claim(self.runtime)
        lease_until = execution.lease_until
        started_at = execution.started_at

        other = self._other_runtime('other-claim-runtime')
        with self.assertRaises(ExecutionConflictError):
            execution.claim(other)

        execution.invalidate_recordset()
        # The losing runtime changed nothing.
        self.assertEqual(execution.claimed_by_runtime_id, self.runtime)
        self.assertEqual(execution.lease_until, lease_until)
        self.assertEqual(execution.started_at, started_at)
        self.assertEqual(
            self.env['odoo.agent.execution'].search_count([('status', '=', 'running')]),
            1,
        )

    def test_claim_by_owner_renews_instead_of_conflicting(self):
        execution = self._new_execution('Owner renewal')
        execution.claim(self.runtime)
        first_lease = execution.lease_until

        execution.claim(self.runtime)

        execution.invalidate_recordset()
        self.assertEqual(execution.status, 'running')
        self.assertEqual(execution.claimed_by_runtime_id, self.runtime)
        self.assertGreaterEqual(execution.lease_until, first_lease)

    def test_expired_lease_is_reclaimable_by_a_second_daemon(self):
        # An execution belongs to one runtime, so the daemon that reclaims after
        # a crash is another process of that same runtime, not a foreign one.
        execution = self._new_execution('Expired lease')
        execution.claim(self.runtime)
        execution.write({'lease_until': fields.Datetime.now() - timedelta(seconds=10)})

        # Simulate the crash: the daemon never wrote anything, its lease simply
        # aged out in the database while it was gone.
        execution.claim(self.runtime)

        execution.invalidate_recordset()
        self.assertEqual(execution.status, 'running')
        self.assertEqual(execution.claimed_by_runtime_id, self.runtime)
        self.assertGreater(execution.lease_until, fields.Datetime.now())

    def test_claim_by_a_foreign_runtime_conflicts(self):
        execution = self._new_execution('Foreign claim')
        execution.claim(self.runtime)

        other = self._other_runtime('foreign-claim-runtime')
        with self.assertRaises(ExecutionConflictError):
            execution.claim(other)

    def test_claim_of_a_finished_execution_conflicts(self):
        execution = self._new_execution('Finished claim')
        execution.action_start()
        execution.action_complete(result='Done.')

        other = self._other_runtime('finished-claim-runtime')
        with self.assertRaises(ExecutionConflictError):
            execution.claim(other)

    def test_claim_queued_for_runtime_claims_each_execution_once(self):
        first = self._new_execution('Queue one')
        second = self._new_execution('Queue two')

        claimed = self.env['odoo.agent.execution'].claim_queued_for_runtime(self.runtime, limit=10)

        self.assertEqual(claimed, first | second)
        self.assertEqual(
            self.env['odoo.agent.execution'].search_count([('status', '=', 'running')]), 2)

        # A second poll finds nothing left to claim.
        again = self.env['odoo.agent.execution'].claim_queued_for_runtime(self.runtime, limit=10)
        self.assertFalse(again)

    # ------------------------------------------------------------------
    # Transition table
    # ------------------------------------------------------------------
    def test_transition_table_covers_every_status(self):
        statuses = dict(self.env['odoo.agent.execution']._fields['status'].selection)
        self.assertEqual(set(self.env['odoo.agent.execution'].TRANSITIONS), set(statuses))

    def test_completed_from_queued_is_rejected_and_writes_nothing(self):
        execution = self._new_execution('Invalid transition')
        before = execution.status

        with self.assertRaises(ExecutionConflictError):
            execution._transition('completed')

        execution.invalidate_recordset()
        self.assertEqual(execution.status, before)
        self.assertFalse(execution.completed_at)

    def test_transition_is_idempotent(self):
        execution = self._new_execution('Idempotent transition')
        execution.action_start()
        execution.action_complete(result='First.')
        completed_at = execution.completed_at

        # Closing twice is a no-op, not a second transition.
        self.assertFalse(execution._transition('completed'))
        execution.invalidate_recordset()
        self.assertEqual(execution.completed_at, completed_at)

    def test_action_start_does_not_overwrite_started_at(self):
        execution = self._new_execution('Start twice')
        execution.action_start()
        started_at = execution.started_at

        execution.action_start()

        execution.invalidate_recordset()
        self.assertEqual(execution.started_at, started_at)

    # ------------------------------------------------------------------
    # Lease ceiling
    # ------------------------------------------------------------------
    def test_lease_cannot_grow_past_the_ceiling(self):
        execution = self._new_execution('Lease ceiling', timeout_seconds=3600)
        execution.claim(self.runtime)
        # Started beyond the ceiling: renewals must stop moving the deadline.
        execution.write({'started_at': fields.Datetime.now() - timedelta(seconds=MAX_LEASE_SECONDS + 60)})

        execution.extend_lease(self.runtime)
        capped = execution.lease_until
        execution.extend_lease(self.runtime)
        execution.invalidate_recordset()

        self.assertEqual(execution.lease_until, capped)
        self.assertLessEqual(
            execution.lease_until,
            execution.started_at + timedelta(seconds=MAX_LEASE_SECONDS),
        )

    def test_extend_lease_ignores_a_runtime_that_does_not_hold_the_claim(self):
        execution = self._new_execution('Foreign renewal')
        other = self._other_runtime('foreign-renewal-runtime')

        self.assertFalse(execution.extend_lease(other))

        execution.claim(self.runtime)
        self.assertTrue(execution.extend_lease(self.runtime))
        self.assertFalse(execution.extend_lease(other))

    # ------------------------------------------------------------------
    # Heartbeat renewal
    # ------------------------------------------------------------------
    def test_heartbeat_extends_the_lease_of_owned_executions(self):
        execution = self._new_execution('Heartbeat renewal')
        execution.claim(self.runtime)
        execution.write({'lease_until': fields.Datetime.now() - timedelta(seconds=60)})

        self.runtime.write({'last_seen': fields.Datetime.now()})
        execution.extend_lease(self.runtime)
        execution.invalidate_recordset()

        self.assertGreater(execution.lease_until, fields.Datetime.now())

    # ------------------------------------------------------------------
    # Lease visibility (round-2 UX review, NRA-6316)
    # ------------------------------------------------------------------
    def test_runtime_payload_exposes_the_lease_deadline(self):
        """A daemon reading the poll payload must be able to schedule its
        renewals against the real deadline instead of guessing with its own
        clock: ``lease_until`` travels with the execution."""
        execution = self._new_execution('Payload lease deadline')

        queued_payload = execution.to_runtime_payload()
        self.assertIn('lease_until', queued_payload)
        self.assertIsNone(queued_payload['lease_until'])

        execution.claim(self.runtime)
        payload = execution.to_runtime_payload()
        self.assertEqual(
            payload['lease_until'],
            fields.Datetime.to_string(execution.lease_until),
        )

    def test_cancel_requested_lease_is_neither_renewable_nor_reclaimable(self):
        """Failure path pinned by the UX review: in ``cancel_requested`` nobody
        renews the lease and nobody can reclaim the execution. The old field
        help claimed the runtime "loses the claim"; that never happens."""
        execution = self._new_execution('Cancel requested lease')
        execution.claim(self.runtime)
        execution.action_request_cancel()
        stale = fields.Datetime.now() - timedelta(seconds=30)
        execution.write({'lease_until': stale})

        self.assertFalse(execution.extend_lease(self.runtime))
        execution.invalidate_recordset()
        self.assertEqual(execution.lease_until, stale)

        with self.assertRaises(ExecutionConflictError):
            execution.claim(self.runtime)


@tagged('post_install', '-at_install')
class TestExecutionLeaseApi(HttpCase):
    """``/claim`` and ``/status`` over HTTP."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.runtime = cls.env['odoo.agent.runtime'].create({
            'name': 'Lease API Runtime',
            'machine_id': 'lease-api-runtime',
            'company_id': cls.company.id,
        })
        cls.runtime.action_generate_api_key()
        cls.other_runtime = cls.env['odoo.agent.runtime'].create({
            'name': 'Lease API Other Runtime',
            'machine_id': 'lease-api-other-runtime',
            'company_id': cls.company.id,
        })
        cls.other_runtime.action_generate_api_key()
        cls.agent = cls.env['odoo.agent'].create({
            'name': 'Lease API Agent',
            'runtime_id': cls.runtime.id,
            'engine': 'opencode',
            'cli_command': 'opencode run {instruction}',
            'company_id': cls.company.id,
        })
        cls.execution = cls.env['odoo.agent.execution'].create({
            'name': 'Lease API Execution',
            'prompt': 'Check the status.',
            'agent_id': cls.agent.id,
            'runtime_id': cls.runtime.id,
            'company_id': cls.company.id,
            'timeout_seconds': 300,
        })

    def _json_request(self, path, api_key=None, payload=None, method='POST'):
        headers = {'Content-Type': 'application/json'}
        if api_key:
            headers['X-API-Key'] = api_key
        if method == 'GET':
            response = self.url_open(path, headers=headers)
        else:
            response = self.url_open(
                path, data=json.dumps(payload or {}).encode(), headers=headers)
        return response.status_code, json.loads(response.content)

    def test_status_endpoint_reports_queued_without_cancel(self):
        status, payload = self._json_request(
            f'/api/agent/execution/{self.execution.id}/status',
            api_key=self.runtime.api_key, method='GET')

        self.assertEqual(status, 200)
        self.assertEqual(payload['status'], 'queued')
        self.assertFalse(payload['cancel_requested'])
        self.assertIsNone(payload['lease_until'])

    def test_status_endpoint_reports_cancel_requested(self):
        self.execution.action_request_cancel()

        status, payload = self._json_request(
            f'/api/agent/execution/{self.execution.id}/status',
            api_key=self.runtime.api_key, method='GET')

        self.assertEqual(status, 200)
        self.assertEqual(payload['status'], 'cancel_requested')
        self.assertTrue(payload['cancel_requested'])

    def test_claim_endpoint_claims_then_renews(self):
        status, payload = self._json_request(
            f'/api/agent/execution/{self.execution.id}/claim', api_key=self.runtime.api_key)
        self.assertEqual(status, 200)
        self.assertEqual(payload['new_status'], 'running')
        self.assertTrue(payload['lease_until'])

        # Claiming again from the owning runtime renews the lease: still 200.
        status, payload = self._json_request(
            f'/api/agent/execution/{self.execution.id}/claim', api_key=self.runtime.api_key)
        self.assertEqual(status, 200)
        self.assertEqual(payload['new_status'], 'running')

    def test_claim_endpoint_returns_409_once_the_execution_is_finished(self):
        self.execution.action_start()
        self.execution.action_complete(result='Done.')

        status, payload = self._json_request(
            f'/api/agent/execution/{self.execution.id}/claim', api_key=self.runtime.api_key)

        self.assertEqual(status, 409)
        self.assertEqual(payload.get('code'), 'claim_conflict')
        self.execution.invalidate_recordset()
        self.assertEqual(self.execution.status, 'completed')

    def test_claim_by_a_foreign_runtime_is_forbidden(self):
        # Ownership is checked before claiming, so a runtime that does not own
        # the execution gets 403 rather than a claim conflict.
        status, _ = self._json_request(
            f'/api/agent/execution/{self.execution.id}/claim', api_key=self.other_runtime.api_key)
        self.assertEqual(status, 403)

    def test_claim_endpoint_requires_api_key(self):
        status, _ = self._json_request(f'/api/agent/execution/{self.execution.id}/claim')
        self.assertEqual(status, 401)

    def test_poll_with_claim_claims_and_poll_without_does_not(self):
        status, payload = self._json_request(
            '/api/agent/runtime/poll', api_key=self.runtime.api_key, payload={'claim': True})
        self.assertEqual(status, 200)
        self.assertEqual([item['id'] for item in payload['executions']], [self.execution.id])

        self.execution.invalidate_recordset()
        self.assertEqual(self.execution.status, 'running')
        self.assertTrue(self.execution.lease_until)

    def test_poll_without_claim_leaves_the_execution_queued(self):
        status, payload = self._json_request(
            '/api/agent/runtime/poll', api_key=self.runtime.api_key, payload={})
        self.assertEqual(status, 200)
        self.assertEqual([item['id'] for item in payload['executions']], [self.execution.id])

        self.execution.invalidate_recordset()
        self.assertEqual(self.execution.status, 'queued')
        self.assertFalse(self.execution.lease_until)

    def test_poll_claim_response_carries_the_lease_deadline(self):
        # Round-2 UX review: the daemon that claims through poll must receive
        # the deadline with the execution, so it can schedule renewals against
        # it instead of guessing with its own clock.
        status, payload = self._json_request(
            '/api/agent/runtime/poll', api_key=self.runtime.api_key, payload={'claim': True})
        self.assertEqual(status, 200)
        item = payload['executions'][0]
        self.assertIn('lease_until', item)
        self.assertTrue(item['lease_until'])

    def test_status_endpoint_lease_expired_false_when_not_running(self):
        # Documented combination: ``lease_expired`` is only true for ``running``
        # rows. A ``cancel_requested`` execution with a past deadline reports
        # ``lease_expired: false`` — nobody can reclaim it, it waits for ack.
        self.execution.action_request_cancel()
        self.execution.write({'lease_until': fields.Datetime.now() - timedelta(seconds=30)})

        status, payload = self._json_request(
            f'/api/agent/execution/{self.execution.id}/status',
            api_key=self.runtime.api_key, method='GET')

        self.assertEqual(status, 200)
        self.assertEqual(payload['status'], 'cancel_requested')
        self.assertTrue(payload['lease_until'])
        self.assertFalse(payload['lease_expired'])