# Copyright 2026 Nicolás Ramos
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
import json

from odoo.tests import HttpCase, TransactionCase, tagged

from odoo.addons.odooclaw_tower.models.tower_estado import build_state


@tagged("post_install", "-at_install")
class TestTowerMenu(TransactionCase):
    def test_state_comes_from_this_database(self):
        st = build_state(self.env)
        self.assertEqual(st["cliente"], self.env.company.name)
        self.assertGreaterEqual(st["edificio"]["apps_instaladas"], 1)
        self.assertEqual(len(st["plantas"]), 5)
        salas = [s for p in st["plantas"] for s in p["salas"]]
        self.assertTrue(any(s["id"] == "recepcion" for s in salas))
        self.assertNotIn("(demo)", json.dumps(st, ensure_ascii=False))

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
        self.assertNotIn("JJ Gestiones", res.text)
        self.assertIn(json.dumps(self.env.company.name), res.text)
        estado = json.loads(self.url_open("/odooclaw/tower/estado").text)
        self.assertEqual(estado["cliente"], self.env.company.name)
