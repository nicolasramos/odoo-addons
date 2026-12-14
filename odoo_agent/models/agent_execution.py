# Part of Odoo. See LICENSE file for full copyright and licensing details.

import re
from datetime import timedelta

from markupsafe import Markup, escape

from odoo import _, api, fields, models
from odoo.exceptions import UserError

# Default lease when an execution does not define ``timeout_seconds``.
DEFAULT_LEASE_SECONDS = 3600

# Hard ceiling for a single execution: no amount of heartbeat renewals can keep
# a lease alive past ``started_at + MAX_LEASE_SECONDS``. Without it a runtime
# that never finishes could hold an execution forever.
MAX_LEASE_SECONDS = 86400


class ExecutionConflictError(UserError):
    """Raised when a claim or a state transition is rejected.

    The runtime API maps this exception to HTTP 409. It is a dedicated class so
    controllers can tell a legitimate conflict apart from an internal error
    instead of catching every ``Exception``.
    """


class AgentExecution(models.Model):
    _name = 'odoo.agent.execution'
    _description = 'Agent Execution'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'create_date desc, id'
    _check_company_auto = True

    name = fields.Char(string='Title', required=True, tracking=True)
    prompt = fields.Text(string='Prompt')
    agent_id = fields.Many2one(
        'odoo.agent',
        string='Agent',
        required=True,
        ondelete='restrict',
        index=True,
        tracking=True,
        check_company=True,
    )
    runtime_id = fields.Many2one(
        'odoo.agent.runtime',
        string='Runtime',
        required=True,
        ondelete='restrict',
        index=True,
        tracking=True,
        check_company=True,
    )
    project_id = fields.Many2one(
        'project.project',
        string='Project',
        ondelete='set null',
        index=True,
        check_company=True,
    )
    task_id = fields.Many2one(
        'project.task',
        string='Project Task',
        ondelete='set null',
        index=True,
        check_company=True,
    )
    res_model = fields.Char(
        string='Target Model',
        index=True,
        copy=False,
        help='Model of the record this execution works on. '
             'Project tasks keep using task_id for backward compatibility.',
    )
    res_id = fields.Integer(
        string='Target Record ID',
        index=True,
        copy=False,
    )
    target_display_name = fields.Char(
        string='Target',
        compute='_compute_target_display_name',
    )
    requested_by_id = fields.Many2one(
        'res.users',
        string='Requested By',
        required=True,
        default=lambda self: self.env.user,
        index=True,
    )
    parent_id = fields.Many2one(
        'odoo.agent.execution',
        string='Parent Execution',
        ondelete='set null',
        index=True,
        check_company=True,
    )
    child_ids = fields.One2many(
        'odoo.agent.execution',
        'parent_id',
        string='Child Executions',
    )
    child_execution_count = fields.Integer(
        string='Delegated Executions',
        compute='_compute_child_execution_count',
    )
    mentioned_agent_ids = fields.Many2many(
        'odoo.agent',
        'agent_execution_mentioned_agent_rel',
        'execution_id',
        'agent_id',
        string='Mentioned Agents',
        copy=False,
        help='Agents mentioned in the prompt with @handle.',
    )
    legacy_agent_task_id = fields.Many2one(
        'odoo.agent.task',
        string='Legacy Agent Task',
        ondelete='set null',
        index=True,
        copy=False,
    )
    source = fields.Selection(
        [
            ('task', 'Project Task'),
            ('chat', 'Chat'),
            ('manual', 'Manual'),
            ('mention', 'Chatter Mention'),
            ('stage', 'Stage Entry'),
            ('activity', 'Activity'),
        ],
        string='Source',
        default='task',
        required=True,
        index=True,
        copy=False,
    )
    chat_message_id = fields.Many2one(
        'odoo.agent.chat.message',
        string='Source Chat Message',
        ondelete='set null',
        index=True,
        copy=False,
        check_company=True,
    )
    activity_id = fields.Many2one(
        'mail.activity',
        string='Source Activity',
        ondelete='set null',
        index=True,
        copy=False,
    )
    chat_message_ids = fields.One2many(
        'odoo.agent.chat.message',
        'execution_id',
        string='Chat Messages',
    )
    status = fields.Selection(
        [
            ('queued', 'Queued'),
            ('running', 'Running'),
            ('waiting_input', 'Waiting for Input'),
            ('completed', 'Completed'),
            ('failed', 'Failed'),
            ('cancel_requested', 'Cancel Requested'),
            ('cancelled', 'Cancelled'),
        ],
        string='Status',
        default='queued',
        required=True,
        index=True,
        tracking=True,
        copy=False,
    )
    result = fields.Text(string='Result', copy=False)
    error_message = fields.Text(string='Error Message', copy=False)
    cancellation_reason = fields.Text(string='Cancellation Reason', copy=False)
    started_at = fields.Datetime(string='Started At', copy=False)
    completed_at = fields.Datetime(string='Completed At', copy=False)
    last_heartbeat_at = fields.Datetime(string='Last Heartbeat', copy=False)
    attempt = fields.Integer(string='Attempt', default=1, required=True, copy=False)
    timeout_seconds = fields.Integer(string='Timeout (seconds)', default=3600)
    retry_limit = fields.Integer(string='Retry Limit', default=0)
    engine = fields.Selection(
        related='agent_id.engine',
        string='Engine',
        readonly=True,
        store=True,
    )
    log_ids = fields.One2many(
        'odoo.agent.log',
        'execution_id',
        string='Logs',
    )
    log_count = fields.Integer(string='Log Count', compute='_compute_log_count')
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        default=lambda self: self.env.company,
        required=True,
        index=True,
    )
    lease_until = fields.Datetime(
        string='Lease Until',
        copy=False,
        help='Lease expiration time (naive UTC). The owning runtime renews it with heartbeats while the execution is running. In any other state (e.g. cancel_requested) it is not renewed and the execution cannot be reclaimed: it waits for the runtime acknowledgement or a manual close.',
    )
    claimed_by_runtime_id = fields.Many2one(
        'odoo.agent.runtime',
        string='Claimed By Runtime',
        ondelete='set null',
        index=True,
        copy=False,
        help='Runtime that currently holds the claim on this execution.',
    )

    # Single source of truth for allowed state transitions
    TRANSITIONS = {
        'queued': {'running', 'cancel_requested', 'failed', 'cancelled'},
        'running': {'completed', 'failed', 'cancel_requested', 'waiting_input', 'cancelled'},
        'waiting_input': {'running', 'completed', 'failed', 'cancel_requested', 'cancelled'},
        'cancel_requested': {'cancelled', 'failed', 'running'},
        'completed': set(),  # terminal
        'failed': set(),     # terminal
        'cancelled': set(),  # terminal
    }

    @api.model
    def _auto_init(self):
        res = super()._auto_init()
        self.env.cr.execute('''
            CREATE INDEX IF NOT EXISTS idx_agent_execution_runtime_status_create
            ON odoo_agent_execution (runtime_id, status, create_date)
        ''')
        self.env.cr.execute('''
            CREATE INDEX IF NOT EXISTS idx_agent_execution_create_date
            ON odoo_agent_execution (create_date)
        ''')
        self.env.cr.execute('''
            CREATE INDEX IF NOT EXISTS idx_agent_execution_target
            ON odoo_agent_execution (res_model, res_id)
        ''')
        # Index for lease-based queries (finding expired leases)
        self.env.cr.execute('''
            CREATE INDEX IF NOT EXISTS idx_agent_execution_lease_until
            ON odoo_agent_execution (lease_until)
            WHERE lease_until IS NOT NULL
        ''')
        return res

    @api.depends('res_model', 'res_id', 'task_id')
    def _compute_target_display_name(self):
        for execution in self:
            record = execution._agent_target_record()
            execution.target_display_name = record.display_name if record else False

    @api.depends('log_ids')
    def _compute_log_count(self):
        for execution in self:
            execution.log_count = len(execution.log_ids)

    @api.depends('child_ids')
    def _compute_child_execution_count(self):
        for execution in self:
            execution.child_execution_count = len(execution.child_ids)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            agent = self.env['odoo.agent'].browse(vals.get('agent_id')) if vals.get('agent_id') else False
            task = self.env['project.task'].browse(vals.get('task_id')) if vals.get('task_id') else False
            if agent:
                vals.setdefault('runtime_id', agent.runtime_id.id)
                vals.setdefault('timeout_seconds', agent.timeout_seconds)
                vals.setdefault('retry_limit', agent.retry_limit)
                vals.setdefault('company_id', agent.company_id.id or self.env.company.id)
            if task:
                vals.setdefault('project_id', task.project_id.id)
                vals.setdefault('company_id', task.company_id.id or self.env.company.id)
                vals.setdefault('res_model', 'project.task')
                vals.setdefault('res_id', task.id)
            if not vals.get('runtime_id'):
                raise UserError(_('The selected agent must have a runtime before creating an execution.'))
        executions = super().create(vals_list)
        for execution in executions:
            mentioned_agents = execution._get_prompt_mentioned_agents()
            if mentioned_agents:
                execution.mentioned_agent_ids = [(6, 0, mentioned_agents.ids)]
            execution._post_queued_note()
            if not self.env.context.get('skip_agent_mentions'):
                execution._create_mentioned_agent_executions(mentioned_agents)
            execution._sync_project_task_stage()
            execution._notify_execution_event('execution_updated')
        return executions

    def write(self, vals):
        result = super().write(vals)
        if {'status', 'result', 'error_message', 'cancellation_reason', 'last_heartbeat_at'} & set(vals):
            for execution in self:
                execution._notify_execution_event('execution_updated')
        return result

    # ------------------------------------------------------------------
    # Target record helpers
    # ------------------------------------------------------------------
    def _agent_target_record(self):
        self.ensure_one()
        if self.task_id:
            return self.task_id
        if self.res_model and self.res_id:
            record = self.env[self.res_model].sudo().browse(self.res_id)
            return record.exists()
        return self.env['project.task']

    def _post_queued_note(self):
        self.ensure_one()
        if self.task_id:
            self.task_id.latest_execution_id = self.id
        record = self._agent_target_record()
        if not record or not hasattr(record, '_agent_post'):
            return
        record._agent_post(
            Markup(_('Agent execution queued for <b>%s</b>.')) % escape(self.agent_id.display_name),
            subject=_('Agent execution queued'),
        )

    def _cron_mark_stale(self):
        """Fail executions whose runtime stopped reporting heartbeats.

        A runtime is considered gone when no log or heartbeat arrived for longer
        than the execution timeout plus a safety margin. The cron is the only
        writer of ``failed`` for this case, so a dead daemon cannot leave tasks
        stuck in ``running`` forever.
        """
        now = fields.Datetime.now()
        stale = self.browse()
        for execution in self.search([('status', '=', 'running')]):
            margin = 600
            reference = execution.last_heartbeat_at or execution.started_at or execution.create_date
            deadline = (execution.timeout_seconds or 0) + margin
            if reference and reference < now - timedelta(seconds=deadline):
                stale |= execution
        for execution in stale:
            execution.with_context(agent_no_auto_retry=True).action_fail(
                error_message=_(
                    'Runtime heartbeat timeout: no activity for more than %(seconds)s seconds.',
                    seconds=(execution.timeout_seconds or 0) + 600,
                )
            )
        return len(stale)

    @api.model
    def get_queued_for_runtime(self, runtime, limit=10):
        return self.search([
            ('status', '=', 'queued'),
            ('runtime_id', '=', runtime.id),
        ], order='create_date asc, id asc', limit=limit)

    def _lease_seconds(self):
        """Lease duration for this execution, floored at one minute."""
        self.ensure_one()
        return max(int(self.timeout_seconds or DEFAULT_LEASE_SECONDS), 60)

    def _lease_deadline(self, now):
        """Lease deadline for ``now``, capped at ``started_at + MAX_LEASE_SECONDS``.

        The cap is what stops an endless heartbeat from keeping an execution
        claimed forever: once the ceiling is reached the deadline stops moving.
        """
        self.ensure_one()
        deadline = now + timedelta(seconds=self._lease_seconds())
        if self.started_at:
            ceiling = self.started_at + timedelta(seconds=MAX_LEASE_SECONDS)
            deadline = min(deadline, ceiling)
        return deadline

    @api.model
    def _claim_ids(self, runtime, execution_ids, limit):
        """Atomically claim executions and return the ids that were claimed.

        A single ``UPDATE`` guarded by ``status``/``lease_until`` is the unit of
        atomicity: Postgres locks the row while evaluating the ``WHERE``, so two
        concurrent claims on the same execution cannot both see it as free. The
        inner ``FOR UPDATE SKIP LOCKED`` select lets a batch claim skip rows
        another worker already holds instead of blocking on them.

        ``flush_all()`` first: the statement below is raw SQL, so it only sees
        what Postgres holds. Pending ORM writes (a caller that just expired
        ``lease_until``, say) still live in the cache until flushed, and without
        this the claim would evaluate a stale row.
        """
        self.env.flush_all()
        now = fields.Datetime.now()
        self.env.cr.execute(
            """
            WITH candidates AS (
                SELECT id
                  FROM odoo_agent_execution
                 WHERE runtime_id = %(runtime_id)s
                   AND id = ANY(%(ids)s)
                   AND (
                        status = 'queued'
                     OR (status = 'running'
                         AND lease_until IS NOT NULL
                         AND lease_until < %(now)s)
                   )
                 ORDER BY create_date, id
                 LIMIT %(limit)s
                   FOR UPDATE SKIP LOCKED
            )
            UPDATE odoo_agent_execution e
               SET status = 'running',
                   lease_until = LEAST(
                       %(now)s + COALESCE(NULLIF(e.timeout_seconds, 0), %(default_lease)s) * interval '1 second',
                       COALESCE(e.started_at, %(now)s) + %(max_lease)s * interval '1 second'
                   ),
                   claimed_by_runtime_id = %(runtime_id)s,
                   started_at = COALESCE(e.started_at, %(now)s),
                   last_heartbeat_at = %(now)s
              FROM candidates
             WHERE e.id = candidates.id
            RETURNING e.id
            """,
            {
                'runtime_id': runtime.id,
                'now': now,
                'ids': list(execution_ids),
                'limit': limit,
                'default_lease': DEFAULT_LEASE_SECONDS,
                'max_lease': MAX_LEASE_SECONDS,
            },
        )
        claimed_ids = [row[0] for row in self.env.cr.fetchall()]
        if claimed_ids:
            # The rows changed behind the ORM: drop the cached values so readers
            # see the new status/lease instead of the pre-claim snapshot.
            self.env['odoo.agent.execution'].browse(claimed_ids).invalidate_recordset()
        return claimed_ids

    def claim(self, runtime):
        """Claim this execution for ``runtime``.

        The claim is a single guarded ``UPDATE`` (see :meth:`_claim_ids`), so it
        is atomic: a second runtime claiming the same execution gets no row back
        and this method raises :class:`ExecutionConflictError`, which the runtime
        API turns into HTTP 409.

        Calling it again from the runtime that already holds the lease renews the
        lease instead of conflicting, and reclaims an execution whose lease has
        expired. ``started_at`` is only ever set once (``COALESCE``), so repeat
        claims cannot overwrite it.
        """
        self.ensure_one()
        # Re-claim by the runtime that already holds a live lease is a renewal,
        # not a conflict: the CTE below only accepts rows it does not already own.
        if (self.status == 'running'
                and self.claimed_by_runtime_id == runtime
                and (not self.lease_until or self.lease_until >= fields.Datetime.now())):
            self.extend_lease(runtime)
            return self

        claimed_ids = self._claim_ids(runtime, [self.id], 1)
        if not claimed_ids:
            raise ExecutionConflictError(_(
                'Execution %s is already claimed or its current state does not '
                'allow claiming (status: %s).') % (self.display_name, self.status))
        self.invalidate_recordset()
        self.agent_id.status = 'working'
        self._sync_project_task_stage()
        return self

    @api.model
    def claim_queued_for_runtime(self, runtime, limit=10):
        """Atomically claim up to ``limit`` queued executions for ``runtime``.

        Returns the executions that were actually claimed; rows another worker
        already holds are skipped rather than returned twice.
        """
        queued = self.get_queued_for_runtime(runtime, limit=limit)
        if not queued:
            return self.env['odoo.agent.execution']
        claimed_ids = self._claim_ids(runtime, queued.ids, limit)
        if not claimed_ids:
            return self.env['odoo.agent.execution']
        # Keep the queue order (oldest first) rather than the RETURNING order.
        claimed = (queued | self.browse(claimed_ids)).filtered(
            lambda execution: execution.id in claimed_ids)
        claimed.agent_id.status = 'working'
        return claimed

    def extend_lease(self, runtime):
        """Extend the lease from a heartbeat, capped at ``MAX_LEASE_SECONDS``.

        Only the runtime that holds the claim can renew it, and only while the
        execution is still ``running``.
        """
        self.ensure_one()
        if self.status != 'running' or self.claimed_by_runtime_id != runtime:
            return False
        now = fields.Datetime.now()
        deadline = self._lease_deadline(now)
        self.write({
            'lease_until': deadline,
            'last_heartbeat_at': now,
        })
        return True

    def _transition(self, to_status, reason=None):
        """Validate and apply a state transition.

        Raises :class:`ExecutionConflictError` (HTTP 409 in the runtime API) when
        ``TRANSITIONS`` does not allow moving from the current status. Calling it
        with the status the execution already has is a no-op, which is what makes
        closing an execution twice safe: no extra write, no duplicate chatter.
        """
        self.ensure_one()
        from_status = self.status

        # Idempotent: already in the target state.
        if from_status == to_status:
            return False

        allowed = self.TRANSITIONS.get(from_status, set())
        if to_status not in allowed:
            raise ExecutionConflictError(_(
                'Transition from %s to %s is not allowed.') % (from_status, to_status))

        vals = {'status': to_status}
        if to_status in ('completed', 'failed', 'cancelled'):
            vals['completed_at'] = fields.Datetime.now()
        if reason:
            vals['cancellation_reason'] = reason

        self.write(vals)
        return True

    def action_start(self):
        """Move to ``running``. Idempotent and routed through the transition table."""
        for execution in self:
            if execution.status == 'running':
                continue
            if not execution._transition('running'):
                continue
            execution.write({
                'started_at': execution.started_at or fields.Datetime.now(),
                'last_heartbeat_at': fields.Datetime.now(),
            })
            execution.agent_id.status = 'working'
            execution._sync_project_task_stage()

    def action_complete(self, result=None):
        for execution in self:
            # Idempotent: if already completed, do nothing
            if execution.status == 'completed':
                continue
            # Use transition table to validate
            execution._transition('completed')
            # Clear error message and set result
            vals = {'error_message': False}
            if result is not None:
                vals['result'] = result
            execution.write(vals)
            execution._create_chat_reply(result)
            closed = execution._close_source_activity()
            execution = execution.with_context(agent_activity_closed=bool(closed))
            execution._after_finished(Markup(_('<p>Agent <b>%s</b> completed execution <b>%s</b>.</p>')) % (
                escape(execution.agent_id.display_name),
                escape(execution.display_name),
            ))

    def action_fail(self, error_message=None):
        for execution in self:
            # Idempotent: if already in terminal state, do nothing
            if execution.status in ('completed', 'failed', 'cancelled'):
                continue
            # Use transition table to validate
            execution._transition('failed')
            # Set error message
            if error_message:
                execution.write({'error_message': error_message})
            execution._mark_chat_failed()
            execution._note_source_activity_failure()
            execution._after_finished(Markup(_('<p>Agent <b>%s</b> failed execution <b>%s</b>.</p><p>%s</p>')) % (
                escape(execution.agent_id.display_name),
                escape(execution.display_name),
                escape(error_message or ''),
            ))
            execution._schedule_auto_retry()

    def _schedule_auto_retry(self):
        self.ensure_one()
        if self.env.context.get('agent_no_auto_retry'):
            return self.env['odoo.agent.execution']
        if not self.retry_limit or self.attempt > self.retry_limit:
            return self.env['odoo.agent.execution']
        return self.action_retry()

    def action_request_cancel(self):
        for execution in self:
            # Idempotent: if already in terminal state, do nothing
            if execution.status in ('completed', 'failed', 'cancelled'):
                continue
            # Use transition table to validate
            reason = execution.cancellation_reason or _('Cancellation requested from Odoo.')
            execution._transition('cancel_requested', reason=reason)
            execution._sync_project_task_stage()

    def action_ack_cancelled(self, reason=None):
        for execution in self:
            # Use transition table to validate
            execution._transition('cancelled', reason=reason)
            execution._mark_chat_failed()
            execution._after_finished(
                Markup(_('<p>Agent execution <b>%s</b> was cancelled.</p>')) % escape(execution.display_name)
            )

    def action_retry(self):
        self.ensure_one()
        return self.env['odoo.agent.execution'].create({
            'name': self.name,
            'prompt': self.prompt,
            'agent_id': self.agent_id.id,
            'runtime_id': self.agent_id.runtime_id.id,
            'project_id': self.project_id.id,
            'task_id': self.task_id.id,
            'parent_id': self.id,
            'attempt': self.attempt + 1,
            'requested_by_id': self.env.user.id,
            'company_id': self.company_id.id,
            'source': self.source,
            'chat_message_id': self.chat_message_id.id,
            'res_model': self.res_model,
            'res_id': self.res_id,
        })

    def action_view_logs(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Execution Logs'),
            'res_model': 'odoo.agent.log',
            'view_mode': 'list,form',
            'domain': [('execution_id', '=', self.id)],
            'context': {'default_execution_id': self.id},
        }

    def action_view_child_executions(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Delegated Executions'),
            'res_model': 'odoo.agent.execution',
            'view_mode': 'list,form',
            'domain': [('parent_id', '=', self.id)],
            'context': {
                'default_parent_id': self.id,
                'default_project_id': self.project_id.id,
                'default_task_id': self.task_id.id,
            },
        }

    def _extract_mention_tokens(self):
        self.ensure_one()
        return re.findall(r'@([A-Za-z0-9_.-]+)', self.prompt or '')

    def _get_prompt_mentioned_agents(self):
        self.ensure_one()
        return self.env['odoo.agent'].resolve_mention_tokens(
            self._extract_mention_tokens(),
            company=self.company_id,
        )

    def _create_mentioned_agent_executions(self, mentioned_agents):
        self.ensure_one()
        if self.parent_id or not mentioned_agents:
            return self.env['odoo.agent.execution']

        child_vals = []
        skipped_agents = self.env['odoo.agent']
        for agent in mentioned_agents:
            if agent == self.agent_id:
                continue
            if not agent.runtime_id:
                skipped_agents |= agent
                continue
            child_vals.append({
                'name': _('%(parent)s → %(agent)s') % {
                    'parent': self.name,
                    'agent': agent.display_name,
                },
                'prompt': self._build_delegated_prompt(agent),
                'agent_id': agent.id,
                'runtime_id': agent.runtime_id.id,
                'project_id': self.project_id.id,
                'task_id': self.task_id.id,
                'res_model': self.res_model,
                'res_id': self.res_id,
                'parent_id': self.id,
                'requested_by_id': self.requested_by_id.id,
                'company_id': self.company_id.id,
            })

        children = self.env['odoo.agent.execution'].with_context(skip_agent_mentions=True).create(child_vals)
        record = self._agent_target_record()
        if record and children and hasattr(record, '_agent_post'):
            body = Markup(_('<p><b>%s</b> delegated work to: %s.</p>')) % (
                escape(self.agent_id.display_name),
                Markup(', ').join(Markup('<b>%s</b>') % escape(agent.display_name) for agent in children.agent_id),
            )
            record._agent_post(body, subject=_('Agent delegation created'))
        if record and skipped_agents and hasattr(record, '_agent_post'):
            body = Markup(_('<p>Skipped mentioned agents without runtime: %s.</p>')) % (
                Markup(', ').join(Markup('<b>%s</b>') % escape(agent.display_name) for agent in skipped_agents)
            )
            record._agent_post(body, subject=_('Agent delegation skipped'))
        return children

    def _build_delegated_prompt(self, agent):
        self.ensure_one()
        return _(
            'You were mentioned from execution "%(execution)s" by agent "%(agent)s".\n\n'
            'Focus only on the part of the task that matches your role.\n\n'
            'Original prompt:\n%(prompt)s'
        ) % {
            'execution': self.display_name,
            'agent': self.agent_id.display_name,
            'prompt': self.prompt or '',
        }

    def _after_finished(self, task_message):
        self.ensure_one()
        self.agent_id._refresh_status_from_executions()
        self._sync_project_task_stage()
        record = self._agent_target_record()
        if record and hasattr(record, '_agent_post'):
            body = task_message if isinstance(task_message, Markup) else escape(task_message)
            if self.result and not self.env.context.get('agent_activity_closed'):
                body += Markup('<p><b>Result:</b></p><pre style="white-space:pre-wrap">%s</pre>') % escape(self.result)
            record._agent_post(body, subject=_('Agent execution finished'))
        self._notify_execution_event('execution_updated')

    def _close_source_activity(self):
        """Mark the source activity done; Odoo posts the feedback on its record."""
        self.ensure_one()
        activity = self.activity_id.exists()
        if self.source != 'activity' or not activity:
            return False
        user = self.agent_id.user_id or activity.user_id
        return activity.with_user(user).sudo().action_feedback(feedback=self.result or False)

    def _note_source_activity_failure(self):
        """Leave the activity open and tell its record why, when the mixin cannot."""
        self.ensure_one()
        activity = self.activity_id.exists()
        if self.source != 'activity' or not activity:
            return False
        record = self._agent_target_record()
        if not record or hasattr(record, '_agent_post') or not hasattr(record, 'message_post'):
            return False
        body = Markup(_('<p>Agent <b>%s</b> failed activity <b>%s</b>.</p><p>%s</p>')) % (
            escape(self.agent_id.display_name),
            escape(activity.display_name),
            escape(self.error_message or ''),
        )
        return record.sudo().message_post(body=body, subtype_xmlid='mail.mt_note')

    def _create_chat_reply(self, result=None):
        self.ensure_one()
        if self.source != 'chat' or not result:
            return self.env['odoo.agent.chat.message']
        existing = self.env['odoo.agent.chat.message'].search([
            ('execution_id', '=', self.id),
            ('author_type', '=', 'agent'),
        ], limit=1)
        if existing:
            return existing
        if self.chat_message_id:
            self.chat_message_id.delivery_state = 'delivered'
        return self.env['odoo.agent.chat.message'].sudo().send_agent_message(
            self.agent_id.id,
            result,
            project_task_id=self.task_id.id,
            execution_id=self.id,
            author_id=self.requested_by_id.id,
        )

    def _mark_chat_failed(self):
        self.ensure_one()
        if self.source == 'chat' and self.chat_message_id:
            self.chat_message_id.delivery_state = 'failed'

    def _notify_execution_event(self, event_name):
        self.ensure_one()
        payload = {
            'event': event_name,
            'execution_id': self.id,
            'status': self.status,
            'agent_id': self.agent_id.id,
            'runtime_id': self.runtime_id.id,
            'source': self.source,
            'chat_message_id': self.chat_message_id.id if self.chat_message_id else None,
            'task_id': self.task_id.id if self.task_id else None,
        }
        self.env['bus.bus']._sendone(f'odoo_agent.execution.{self.id}', 'odoo_agent', payload)
        self.env['bus.bus']._sendone(f'odoo_agent.agent.{self.agent_id.id}', 'odoo_agent', payload)
        if self.task_id:
            self.env['bus.bus']._sendone(f'odoo_agent.project_task.{self.task_id.id}', 'odoo_agent', payload)

    def _sync_project_task_stage(self):
        self.ensure_one()
        task = self._agent_target_record()
        if not task or task._name != 'project.task':
            return
        stage = self.env['odoo.agent.stage.map'].get_stage_for_status(
            self.status,
            company_id=self.company_id.id,
            project=task.project_id,
        )
        if stage:
            # Prevent an incoming stage from re-triggering automatic dispatch.
            task.with_context(agent_skip_auto_dispatch=True).stage_id = stage.id

    def to_runtime_payload(self):
        self.ensure_one()
        record = self._agent_target_record()
        record_payload = {}
        if record and hasattr(record, '_agent_context_payload'):
            record_payload = record._agent_context_payload()
        return {
            'id': self.id,
            'name': self.name,
            'prompt': self.prompt or self.task_id.description or '',
            'status': self.status,
            'attempt': self.attempt,
            'source': self.source,
            'chat_message_id': self.chat_message_id.id if self.chat_message_id else None,
            'timeout_seconds': self.timeout_seconds,
            # Lease deadline travels with the payload so a daemon can schedule
            # its renewals against the real value (naive UTC), not its own clock.
            'lease_until': fields.Datetime.to_string(self.lease_until) if self.lease_until else None,
            'retry_limit': self.retry_limit,
            'project_id': self.project_id.id if self.project_id else None,
            'task_id': self.task_id.id if self.task_id else None,
            'res_model': self.res_model or (record._name if record else None),
            'res_id': self.res_id or (record.id if record else None),
            'record': record_payload,
            'parent_execution_id': self.parent_id.id if self.parent_id else None,
            'child_execution_ids': self.child_ids.ids,
            'mentioned_agents': [
                {
                    'id': agent.id,
                    'name': agent.name,
                    'mention_key': agent.mention_key,
                }
                for agent in self.mentioned_agent_ids
            ],
            'created_at': fields.Datetime.to_string(self.create_date) if self.create_date else None,
            'conversation': self._conversation_runtime_payload(),
            'agent': self.agent_id.to_runtime_config(),
        }

    def _conversation_runtime_payload(self):
        self.ensure_one()
        if self.source != 'chat':
            return []
        domain = [('agent_id', '=', self.agent_id.id)]
        if self.task_id:
            domain.append(('project_task_id', '=', self.task_id.id))
        messages = self.env['odoo.agent.chat.message'].sudo().search(
            domain,
            order='timestamp desc, id desc',
            limit=20,
        )
        return [
            message.to_runtime_payload()
            for message in reversed(messages)
        ]
