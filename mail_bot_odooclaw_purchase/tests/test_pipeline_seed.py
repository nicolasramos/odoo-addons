# Copyright 2026 Nicolás Ramos
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestPipelineSeed(TransactionCase):
    """A module that ships an area must also ship its pipeline.

    Without this row an administrator opens Pipelines, finds nothing, and has
    to build the same default by hand in every installation.
    """

    def test_area_ships_a_draft_pipeline(self):
        area = self.env.ref("mail_bot_odooclaw_purchase.area_purchases")
        pipeline = self.env["mail.odooclaw.pipeline"].search(
            [("area_id", "=", area.id)], limit=1
        )
        self.assertTrue(pipeline, "the area ships no pipeline")
        self.assertEqual(
            pipeline.mode, "draft", "the seeded pipeline must not answer on its own"
        )
