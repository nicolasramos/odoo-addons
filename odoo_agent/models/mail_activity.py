# Part of Odoo. See LICENSE file for full copyright and licensing details.

import logging

from odoo import api, models
from odoo.tools import html2plaintext

from .odoo_agent_mixin import ACTIVE_EXECUTION_STATES

_logger = logging.getLogger(__name__)


class MailActivity(models.Model):
    _inherit = 'mail.activity'

    @api.model_create_multi
    def create(self, vals_list):
        activities = super().create(vals_list)
        activities._agent_dispatch_activities()
        return activities

    def write(self, vals):
        result = super().write(vals)
        if vals.get('user_id'):
            self._agent_dispatch_activities()
        return result

    def _agent_dispatch_activities(self):
        if self.env.context.get('agent_skip_auto_dispatch'):
            return self.env['odoo.agent.execution']
        if not self.env.user.has_group('base.group_user'):
            # Portal and public users must never wake an internal agent.
            return self.env['odoo.agent.execution']
        executions = self.env['odoo.agent.execution']
        Agent = self.env['odoo.agent'].sudo()
        for activity in self.filtered('user_id'):
            if activity.user_id == self.env.user:
                # An agent scheduling its own activity must not wake itself.
                continue
            agent = Agent.search([
                ('user_id', '=', activity.user_id.id),
                ('dispatch_on_activity', '=', True),
                ('runtime_id', '!=', False),
            ], limit=1)
            if not agent:
                continue
            executions |= activity._agent_dispatch_execution(agent)
        return executions

    def _agent_dispatch_execution(self, agent):
        self.ensure_one()
        Execution = self.env['odoo.agent.execution'].sudo()
        if Execution.search_count([
            ('activity_id', '=', self.id),
            ('agent_id', '=', agent.id),
            ('status', 'in', ACTIVE_EXECUTION_STATES),
        ]):
            return Execution
        record = self.env[self.res_model].sudo().browse(self.res_id).exists()
        if not record:
            return Execution
        company = record.company_id if 'company_id' in record._fields and record.company_id else agent.company_id
        vals = {
            'name': self.summary or self.activity_type_id.name or record.display_name,
            'prompt': self._agent_execution_prompt(record),
            'agent_id': agent.id,
            'runtime_id': agent.runtime_id.id,
            'requested_by_id': self.env.user.id,
            'company_id': company.id,
            'source': 'activity',
            'res_model': self.res_model,
            'res_id': self.res_id,
            'activity_id': self.id,
        }
        if self.res_model == 'project.task':
            vals['task_id'] = self.res_id
        return Execution.create(vals)

    def _agent_execution_prompt(self, record):
        self.ensure_one()
        parts = [
            '%s: %s' % (self.activity_type_id.name or '', self.summary or ''),
            '%s (%s,%s)' % (record.display_name, self.res_model, self.res_id),
        ]
        if self.date_deadline:
            parts.append('Deadline: %s' % self.date_deadline)
        if self.note:
            parts.append(html2plaintext(self.note).strip())
        return '\n\n'.join(part for part in parts if part.strip())
