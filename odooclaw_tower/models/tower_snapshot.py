# Copyright 2026 Nicolás Ramos
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo import fields, models


class OdooClawTowerSnapshot(models.Model):
    """Foto diaria de los contadores principales de la torre (una fila por sala y dia)."""

    _name = "odooclaw.tower.snapshot"
    _description = "OdooClaw Tower: daily counter snapshot"
    _order = "fecha desc"

    fecha = fields.Date(required=True, index=True)
    company_id = fields.Many2one("res.company", required=True, index=True)
    sala = fields.Char(required=True, index=True)
    valor = fields.Integer()
    total = fields.Integer()
