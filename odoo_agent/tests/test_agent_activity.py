# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo.tests import tagged

from .common import AgentTestMixin


@tagged('post_install', '-at_install')
class TestAgentActivity(AgentTestMixin):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.agent_user = cls.env['res.users'].create({
            'name': 'Activity Agent User',
            'login': 'activity_agent_user',
            'groups_id': [(6, 0, [
                cls.env.ref('base.group_user').id,
                cls.env.ref('base.group_partner_manager').id,
            ])],
        })
        cls.agent.write({'user_id': cls.agent_user.id, 'dispatch_on_activity': True})
        cls.partner = cls.env['res.partner'].create({'name': 'Activity Target'})

    def _executions(self):
        return self.env['odoo.agent.execution'].search([
            ('res_model', '=', 'res.partner'),
            ('res_id', '=', self.partner.id),
        ])

    def _schedule(self, env_user=None):
        partner = self.partner.with_user(env_user) if env_user else self.partner
        return partner.activity_schedule(
            'mail.mail_activity_data_todo',
            summary='Write the post',
            user_id=self.agent_user.id,
        )

    def test_activity_assigned_to_agent_user_queues_execution(self):
        activity = self._schedule()
        execution = self._executions()
        self.assertEqual(len(execution), 1)
        self.assertEqual(execution.source, 'activity')
        self.assertEqual(execution.activity_id, activity)
        self.assertIn('Write the post', execution.prompt)

    def test_activity_ignored_when_dispatch_disabled(self):
        self.agent.dispatch_on_activity = False
        self._schedule()
        self.assertFalse(self._executions())

    def test_activity_scheduled_by_agent_itself_is_ignored(self):
        self._schedule(env_user=self.agent_user)
        self.assertFalse(self._executions())

    def test_completion_marks_activity_done_with_result(self):
        activity = self._schedule()
        execution = self._executions()
        execution.action_start()
        execution.action_complete(result='Post drafted')
        self.assertFalse(activity.exists())
        message = self.partner.message_ids.filtered(lambda m: 'Post drafted' in (m.body or ''))
        self.assertEqual(len(message), 1)
        self.assertEqual(message.author_id, self.agent_user.partner_id)

    def test_failure_keeps_activity_open(self):
        activity = self._schedule()
        execution = self._executions()
        execution.action_start()
        execution.with_context(agent_no_auto_retry=True).action_fail(error_message='No access')
        self.assertTrue(activity.exists())
        self.assertTrue(self.partner.message_ids.filtered(lambda m: 'No access' in (m.body or '')))
