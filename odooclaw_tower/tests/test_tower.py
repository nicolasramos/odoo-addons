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

    def test_state_levels_priority_and_extra_distribution(self):
        st = build_state(self.env)
        self.assertIn("es_admin", st)
        self.assertIn("modo", st)
        salas = [s for p in st["plantas"] for s in p["salas"]]
        for s in salas:
            self.assertIn(s["nivel"], ("alerta", "cola", "info"))
            if s["principal"] is not None:
                self.assertIn(s["principal"]["nivel"], ("alerta", "cola", "info"))
        if st["prioridad"]:
            self.assertTrue(any(s["id"] == st["prioridad"]["sala"] for s in salas))
        # el reparto de apps extra no deja una planta desbordada frente a las demas
        largos = [len(p["salas"]) for p in st["plantas"]]
        self.assertLessEqual(max(largos) - min(largos), 30)

    def test_planta_de_prefixes(self):
        from odoo.addons.odooclaw_tower.models.tower_estado import planta_de
        self.assertEqual(planta_de("pos_restaurant"), "p1")
        self.assertEqual(planta_de("product_image_import"), "p2")
        self.assertEqual(planta_de("mis_builder"), "p3")
        self.assertIsNone(planta_de("something_else"))

    def test_delta_against_yesterday_snapshot(self):
        import datetime

        from odoo import fields

        hoy = fields.Date.context_today(self.env.user)
        st = build_state(self.env)
        recep = next(s for p in st["plantas"] for s in p["salas"] if s["id"] == "recepcion")
        self.assertIsNotNone(recep["principal"])
        self.env["odooclaw.tower.snapshot"].sudo().create({
            "fecha": hoy - datetime.timedelta(days=1),
            "company_id": self.env.company.id,
            "sala": "recepcion",
            "valor": recep["principal"]["valor"] - 4,
            "total": 0,
        })
        st2 = build_state(self.env)
        recep2 = next(s for p in st2["plantas"] for s in p["salas"] if s["id"] == "recepcion")
        self.assertEqual(recep2["delta"]["d"], 4)

    def test_chat_body_keeps_line_breaks_and_escapes_html(self):
        from odoo.addons.odooclaw_tower.controllers.main import chat_body_html
        html = str(chat_body_html("Hola <b>mundo</b>\n\nContexto: «aquí»"))
        self.assertIn("<br><br>", html)
        self.assertNotIn("&lt;br&gt;", html)
        self.assertIn("&lt;b&gt;", html)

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
        self.assertIn("prioridad", estado)
        self.assertIn("nivel", json.dumps(estado))


@tagged("post_install", "-at_install")
class TestTowerAlertConfig(TransactionCase):
    """Alertas configurables y atajos por sala (Ajustes > Torre OdooClaw)."""

    def _sala(self, st, sid):
        return next(s for p in st["plantas"] for s in p["salas"] if s["id"] == sid)

    def _claves(self, sala):
        lista = ([sala["principal"]] if sala.get("principal") else []) + list(sala.get("extra") or [])
        return [c["clave"] for c in lista]

    def test_alerts_are_seeded(self):
        A = self.env["odooclaw.tower.alert"].sudo()
        self.assertGreaterEqual(A.search_count([]), 1)
        self.assertTrue(A.search_count([("sala", "=", "recepcion"), ("clave", "=", "contactos"), ("level", "=", "info")]))

    def test_disabled_alert_leaves_the_state(self):
        A = self.env["odooclaw.tower.alert"].sudo()
        al = A.search([("sala", "=", "recepcion"), ("clave", "=", "contactos")], limit=1)
        self.assertTrue(al)
        st = build_state(self.env)
        self.assertIn("contactos", self._claves(self._sala(st, "recepcion")))
        al.active = False
        st2 = build_state(self.env)
        self.assertNotIn("contactos", self._claves(self._sala(st2, "recepcion")))

    def test_custom_alert_level_and_toggle(self):
        ir_model = self.env["ir.model"].sudo().search([("model", "=", "res.company")], limit=1)
        al = self.env["odooclaw.tower.alert"].sudo().create({
            "sala": "recepcion", "clave": "socios", "name": "Socios (empresas)",
            "model_id": ir_model.id, "domain": "[]",
            "level": "alerta", "sequence": 1,
        })
        al.action_test()
        self.assertFalse(al.last_error)
        st = build_state(self.env)
        recep = self._sala(st, "recepcion")
        self.assertEqual(recep["nivel"], "alerta")
        self.assertIn("socios", self._claves(recep))
        al.active = False
        st2 = build_state(self.env)
        self.assertNotIn("socios", self._claves(self._sala(st2, "recepcion")))

    def test_shortcut_seeded_and_editable(self):
        st = build_state(self.env)
        acc = self._sala(st, "recepcion").get("acceso")
        self.assertTrue(acc)
        self.assertEqual(acc["modelo"], "res.partner")
        self.assertIn("view_mode", acc)
        S = self.env["odooclaw.tower.shortcut"].sudo()
        sc = S.search([("sala", "=", "recepcion")], limit=1)
        self.assertTrue(sc)
        sc.write({"name": "Empresas", "domain": "[('is_company', '=', True)]"})
        st2 = build_state(self.env)
        acc2 = self._sala(st2, "recepcion")["acceso"]
        self.assertEqual(acc2["nombre"], "Empresas")
        self.assertEqual(acc2["dominio"], [["is_company", "=", True]])
        sc.active = False
        st3 = build_state(self.env)
        self.assertIsNone(self._sala(st3, "recepcion")["acceso"])
