# Copyright 2026 Nicolás Ramos
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Alertas configurables de la torre OdooClaw.

Cada fila es un contador de una sala (``sala``) con su nivel (alerta/cola/info)
y su dominio. Las alertas por defecto se siembran desde las senales fijas de
``tower_estado.SALAS`` y desde Ajustes se pueden apagar, encender, cambiar de
nivel o afinar con umbrales (``$days`` / ``$threshold``). El estado de la torre
lee estas reglas: una sala con filas en esta tabla usa solo sus filas activas
(si estan todas apagadas, la sala se queda sin contadores); una sala sin filas
cae a las senales historicas de ``SALAS``.
"""

import logging
import time

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from .tower_estado import SALAS, _nivel_senal, dominio_de_texto

_logger = logging.getLogger(__name__)

NIVELES = [("alerta", "Alerta"), ("cola", "Cola"), ("info", "Info")]


class TowerAlert(models.Model):
    _name = "odooclaw.tower.alert"
    _description = "OdooClaw Tower alert"
    _order = "sequence, id"

    name = fields.Char(string="Label", required=True, translate=True)
    sala = fields.Selection(selection="_selection_sala", string="Room", required=True, index=True)
    clave = fields.Char(string="Key", required=True)
    model_id = fields.Many2one("ir.model", string="Model", required=True, ondelete="cascade")
    model_name = fields.Char(related="model_id.model", store=True, readonly=True)
    domain = fields.Text(
        string="Domain", default="[]",
        help="Odoo domain. Placeholders: $today, $now, $now7, $minus30, $days, $threshold.",
    )
    level = fields.Selection(NIVELES, string="Level", required=True, default="cola")
    days = fields.Integer(string="Days", default=0, help="Value for $days in the domain.")
    threshold = fields.Float(string="Threshold", default=0.0, help="Value for $threshold in the domain.")
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    company_id = fields.Many2one("res.company", string="Company", index=True, help="Empty = every company.")
    last_value = fields.Integer(string="Last value", readonly=True)
    last_error = fields.Char(string="Last error", readonly=True)
    last_run = fields.Datetime(string="Last run", readonly=True)
    last_duration_ms = fields.Integer(string="Duration (ms)", readonly=True)

    @api.model
    def _selection_sala(self):
        return [(s["id"], s["nombre"]) for s in SALAS]

    @api.constrains("sala", "clave", "company_id")
    def _check_unique(self):
        for rec in self.sudo():
            otros = self.sudo().search([
                ("id", "!=", rec.id),
                ("sala", "=", rec.sala),
                ("clave", "=", rec.clave),
                ("company_id", "=", rec.company_id.id or False),
            ], limit=1)
            if otros:
                raise ValidationError(
                    _("There is already an alert for %(sala)s / %(clave)s.")
                    % {"sala": rec.sala, "clave": rec.clave}
                )

    @api.constrains("domain", "days", "threshold")
    def _check_domain(self):
        for rec in self:
            if dominio_de_texto(rec.domain, fields.Datetime.now(), rec.days, rec.threshold) is None:
                raise ValidationError(_("The domain is not a valid list: %s") % (rec.domain or ""))

    def _evaluate(self):
        """Count the rows for this alert with the current user's environment."""
        self.ensure_one()
        t0 = time.monotonic()
        valor, error = 0, ""
        try:
            if self.model_name not in self.env:
                raise ValueError("model %s is not installed" % self.model_name)
            M = self.env[self.model_name]
            dom = dominio_de_texto(self.domain, fields.Datetime.now(), self.days, self.threshold)
            if dom is None:
                raise ValueError("invalid domain")
            if "company_id" in M._fields:
                dom = list(dom) + [("company_id", "in", [self.env.company.id, False])]
            valor = int(M.search_count(dom))
        except Exception as exc:  # noqa: BLE001 - a broken alert is a visible error, never a crash
            error = str(exc)[:255]
        return valor, error, int((time.monotonic() - t0) * 1000)

    def action_test(self):
        """Test button: count now and store value, duration and error on the row."""
        for rec in self:
            valor, error, ms = rec._evaluate()
            rec.sudo().write({
                "last_value": valor,
                "last_error": error,
                "last_run": fields.Datetime.now(),
                "last_duration_ms": ms,
            })
        return True

    @api.model
    def _seed_defaults(self):
        """One row per historic signal of SALAS (idempotent)."""
        Alert = self.sudo()
        existentes = {(r.sala, r.clave) for r in Alert.search([])}
        ir_model = self.env["ir.model"].sudo()
        vals = []
        seq = 10
        for s in SALAS:
            for clave, etiqueta, modelo, dominio in s["senales"]:
                if (s["id"], clave) in existentes:
                    continue
                mid = ir_model.search([("model", "=", modelo)], limit=1)
                if not mid:
                    continue
                vals.append({
                    "sala": s["id"],
                    "clave": clave,
                    "name": etiqueta,
                    "model_id": mid.id,
                    "domain": repr(list(dominio)),
                    "level": _nivel_senal(s["id"], clave) or "cola",
                    "sequence": seq,
                })
                seq += 10
        return Alert.create(vals) if vals else Alert.browse()
