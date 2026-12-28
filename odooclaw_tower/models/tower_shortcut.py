# Copyright 2026 Nicolás Ramos
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Atajos por sala: el boton «Ir a ...» de cada oficina de la torre.

Cada fila dice a que modelo, dominio y vista lleva el boton de una sala. Se
siembra uno por sala del catalogo con su senal principal (kanban para el
embudo de oportunidades) y el administrador puede cambiarlo o apagarlo desde
Ajustes > OdooClaw > Torre > Accesos.
"""

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from .tower_estado import SALAS, dominio_de_texto

VISTAS = [("list", "List"), ("kanban", "Kanban"), ("form", "Form")]
# Salas cuya vista natural es el tablero (kanban) y no la lista.
KANBAN_POR_DEFECTO = {"oportunidades"}
# Salas cuyo atajo por defecto NO es su primera senal. La sala «Proyectos» es
# del modulo project, pero su senal son las tareas vencidas (project.task):
# el boton debe llevar a los proyectos (project.project).
ATAJO_POR_DEFECTO = {
    "proyectos": ("project.project", "[]", "list"),
}


class TowerShortcut(models.Model):
    _name = "odooclaw.tower.shortcut"
    _description = "OdooClaw Tower room shortcut"
    _order = "sequence, id"

    name = fields.Char(required=True, translate=True, help="Button text, e.g. Oportunidades")
    sala = fields.Selection(selection="_selection_sala", string="Room", required=True, index=True)
    model_name = fields.Char(string="Model", required=True)
    domain = fields.Text(
        default="[]",
        help="Odoo domain for the target view. Same placeholders as alerts.",
    )
    view_mode = fields.Selection(VISTAS, string="View", required=True, default="list")
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    company_id = fields.Many2one("res.company", string="Company", index=True, help="Empty = every company.")

    @api.model
    def _selection_sala(self):
        return [(s["id"], s["nombre"]) for s in SALAS]

    @api.constrains("domain")
    def _check_domain(self):
        for rec in self:
            if dominio_de_texto(rec.domain) is None:
                raise ValidationError(_("The domain is not a valid list: %s") % (rec.domain or ""))

    @api.model
    def _seed_defaults(self):
        """One shortcut per curated room, from its main historic signal (idempotent)."""
        S = self.sudo()
        existentes = {r.sala for r in S.search([])}
        ir_model = self.env["ir.model"].sudo()
        vals = []
        for s in SALAS:
            if s["id"] in existentes or not s["senales"]:
                continue
            if s["id"] in ATAJO_POR_DEFECTO:
                modelo, dominio, vista = ATAJO_POR_DEFECTO[s["id"]]
            else:
                clave, etiqueta, modelo, dominio = s["senales"][0]
                vista = "kanban" if s["id"] in KANBAN_POR_DEFECTO else "list"
            # ir.model (DB) y no ``modelo in self.env``: al actualizar solo este
            # modulo, los modelos de modulos que no son dependencia (crm, sale,
            # stock...) todavia no estan en el registro y se perdian sus atajos.
            if not ir_model.search_count([("model", "=", modelo)]):
                continue
            vals.append({
                "sala": s["id"],
                "name": s["nombre"],
                "model_name": modelo,
                "domain": dominio if isinstance(dominio, str) else repr(list(dominio)),
                "view_mode": vista,
            })
        return S.create(vals) if vals else S.browse()
