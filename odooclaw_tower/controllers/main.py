# Copyright 2026 Nicolás Ramos
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
import pathlib

from odoo import http
from odoo.http import request

TOWER_FILE = pathlib.Path(__file__).resolve().parent.parent / "static" / "tower" / "torre-odooclaw.html"


class OdooClawTower(http.Controller):
    @http.route("/odooclaw/tower", type="http", auth="user", methods=["GET"], csrf=False)
    def tower(self, **kwargs):
        """Serve the one-file tower. Optional ir.config_parameter odooclaw.tower_url redirects elsewhere."""
        target = request.env["ir.config_parameter"].sudo().get_param("odooclaw.tower_url")
        if target:
            return request.redirect(target, local=True)
        data = TOWER_FILE.read_bytes()
        return request.make_response(
            data,
            headers=[
                ("Content-Type", "text/html; charset=utf-8"),
                ("Cache-Control", "private, max-age=0"),
            ],
        )
