import os
from unittest.mock import patch

from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestEnvTokenDefaults(TransactionCase):
    """The gateway and Odoo share their secrets through the environment."""

    def test_env_used_when_parameter_is_missing(self):
        icp = self.env["ir.config_parameter"].sudo()
        icp.search([("key", "=", "odooclaw.webhook_token")]).unlink()
        with patch.dict(os.environ, {"ODOOCLAW_WEBHOOK_TOKEN": "env-webhook"}):
            self.assertEqual(icp.get_param("odooclaw.webhook_token", ""), "env-webhook")

    def test_parameter_wins_over_env(self):
        icp = self.env["ir.config_parameter"].sudo()
        icp.set_param("odooclaw.reply_token", "from-param")
        with patch.dict(os.environ, {"ODOOCLAW_REPLY_TOKEN": "from-env"}):
            self.assertEqual(icp.get_param("odooclaw.reply_token", ""), "from-param")

    def test_unrelated_key_untouched(self):
        icp = self.env["ir.config_parameter"].sudo()
        with patch.dict(os.environ, {"ODOOCLAW_REPLY_TOKEN": "from-env"}):
            self.assertFalse(icp.get_param("some.other.key", False))
