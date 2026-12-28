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
# Destino por defecto del atajo «Ir a ...» de cada sala: la vista madre de su
# aplicacion (modelo, dominio, vista), NO el filtro de su senal de alarma. La
# senal dice cuantas hay; el atajo lleva a la oficina (lista completa).
ATAJO_POR_DEFECTO = {
    "recepcion": ("res.partner", "[]", "list"),
    "web": ("website.page", "[]", "list"),
    "calendario": ("calendar.event", "[]", "list"),
    "conocimiento": ("knowledge.article", "[]", "list"),
    "soporte": ("helpdesk.ticket", "[]", "list"),
    "oportunidades": ("crm.lead", "[('type', '=', 'opportunity'), ('active', '=', True)]", "kanban"),
    "presupuestos": ("sale.order", "[('state', '=', 'draft')]", "list"),
    "enviados": ("sale.order", "[('state', '=', 'sent')]", "list"),
    "pedidos": ("sale.order", "[('state', '=', 'sale')]", "list"),
    "clientes": ("res.partner", "[('customer_rank', '>', 0)]", "list"),
    "proveedores": ("res.partner", "[('supplier_rank', '>', 0)]", "list"),
    "compras": ("purchase.order", "[]", "list"),
    "compras_env": ("purchase.order", "[('state', '=', 'sent')]", "list"),
    "recepciones": ("stock.picking", "[('picking_type_code', '=', 'incoming')]", "list"),
    "almacen": ("product.product", "[]", "list"),
    "facturacion": ("account.move", "[('move_type', '=', 'out_invoice')]", "list"),
    "facturas_prov": ("account.move", "[('move_type', '=', 'in_invoice')]", "list"),
    "cobros": ("account.move", "[('move_type', '=', 'out_invoice'), ('payment_state', 'in', ['not_paid', 'partial'])]", "list"),
    "bancos": ("account.bank.statement.line", "[]", "list"),
    "gastos": ("hr.expense", "[]", "list"),
    "proyectos": ("project.project", "[]", "list"),
    "rrhh": ("hr.employee", "[]", "list"),
    "flota": ("fleet.vehicle", "[]", "list"),
    "mantenimiento": ("maintenance.request", "[]", "list"),
    "fabricacion": ("mrp.production", "[]", "list"),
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
        """One shortcut per curated room: its application main view (idempotent)."""
        S = self.sudo()
        existentes = {r.sala for r in S.search([])}
        ir_model = self.env["ir.model"].sudo()
        vals = []
        for s in SALAS:
            if s["id"] in existentes:
                continue
            if s["id"] in ATAJO_POR_DEFECTO:
                modelo, dominio, vista = ATAJO_POR_DEFECTO[s["id"]]
            elif s["senales"]:
                clave, etiqueta, modelo, dominio = s["senales"][0]
                vista = "list"
            else:
                continue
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