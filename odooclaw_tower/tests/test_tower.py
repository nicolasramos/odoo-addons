# Copyright 2026 Nicolás Ramos
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo.tests import HttpCase, TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestTowerMenu(TransactionCase):
    def test_menu_hangs_from_discuss(self):
        menu = self.env.ref("odooclaw_tower.menu_odooclaw_tower")
        self.assertEqual(menu.parent_id, self.env.ref("mail.menu_root_discuss"))
        action = self.env.ref("odooclaw_tower.action_odooclaw_tower")
        self.assertEqual(action.tag, "odooclaw_tower")


@tagged("post_install", "-at_install")
class TestTowerRoute(HttpCase):
    def test_tower_route_serves_the_tower(self):
        user = self.env["res.users"].create(
            {
                "name": "Tower Test",
                "login": "tower_test_user",
                "password": "tower_test_pw",
            }
        )
        self.authenticate(user.login, "tower_test_pw")
        res = self.url_open("/odooclaw/tower")
        self.assertEqual(res.status_code, 200)
        self.assertIn("Torre OdooClaw", res.text)
