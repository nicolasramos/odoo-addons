# Copyright 2026 Nicolás Ramos
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Estado real de la Torre: plantas, salas y contadores leidos de ESTA base de datos.

Portado del generador estado_odoo.py (que iba por XML-RPC): mismas plantas,
mismas salas del catalogo curado, mismas senales por modelo; lo que cambia es
que ahora lo calcula el modulo con env, contra la BD del cliente y al servir
la pagina: el cliente sale de la compania y los contadores de sus datos.
"""
import datetime

from odoo import fields


PLANTAS = [
    ("pb", "Planta baja", "Recepción y servicio"),
    ("p1", "Planta 1", "Comercial"),
    ("p2", "Planta 2", "Compras y almacén"),
    ("p3", "Planta 3", "Finanzas"),
    ("p4", "Planta 4", "Operaciones y personas"),
]

# senales: (clave, etiqueta, modelo, dominio)
# apps instaladas sin sala propia en el catalogo curado: planta, nombre, apps, estilo, color
EXTRA = {
    "contacts": ("pb", "Contactos", "Agenda comun", "reunion", "#9c6b8e"),
    "survey": ("pb", "Encuestas", "Cuestionarios", "escritorio", "#5c3d55"),
    "website_slides": ("pb", "Cursos", "Formacion online", "estanterias", "#26b4b0"),
    "point_of_sale": ("p1", "TPV", "Ventas en tienda", "mostrador", "#b48aa8"),
    "hr_attendance": ("p4", "Asistencia", "Fichajes", "reunion", "#8a7a85"),
    "hr_contract": ("p4", "Contratos", "Altas y contratos", "archivo", "#a77b9b"),
    "hr_holidays": ("p4", "Vacaciones", "Ausencias y permisos", "reunion", "#9c6b8e"),
    "hr_recruitment": ("p4", "Seleccion", "Candidaturas", "escritorio", "#5c3d55"),
    "hr_skills": ("p4", "Habilidades", "Cursos y perfiles", "estanterias", "#875a7b"),
    "project_todo": ("p4", "Mis tareas", "Lista personal", "pizarra", "#00a09d"),
    "website_hr_recruitment": ("p4", "Empleo web", "Ofertas publicadas", "escritorio", "#017e84"),
}
PALETA_EXTRA = ["#875a7b", "#00a09d", "#9c6b8e", "#017e84", "#a77b9b"]


def planta_de(mod):
    if mod.startswith(("sale", "crm", "point_of_sale", "website_sale")):
        return "p1"
    if mod.startswith(("purchase", "stock", "mrp", "product")):
        return "p2"
    if mod.startswith("account"):
        return "p3"
    if mod.startswith(("hr", "project", "fleet", "maintenance")):
        return "p4"
    return "pb"


SALAS = [
    dict(id="recepcion", planta="pb", nombre="Recepción", apps="Correo · Avisos", modulo="mail", estilo="recepcion", color="#714b67",
         senales=[("contactos", "Contactos en la agenda", "res.partner", [])]),
    dict(id="web", planta="pb", nombre="Web", apps="Páginas publicadas", modulo="website", estilo="archivo", color="#875a7b",
         senales=[("paginas", "Páginas publicadas", "website.page", [("is_published", "=", True)])]),
    dict(id="calendario", planta="pb", nombre="Calendario", apps="Agenda de la semana", modulo="calendar", estilo="reunion", color="#9c6b8e",
         senales=[("eventos", "Eventos esta semana", "calendar.event", [("start", ">=", "$now"), ("start", "<=", "$now7")])]),
    dict(id="conocimiento", planta="pb", nombre="Conocimiento", apps="Base de conocimiento", modulo="knowledge", estilo="estanterias", color="#5c3d55",
         senales=[]),
    dict(id="soporte", planta="pb", nombre="Soporte", apps="Tickets al cliente", modulo="helpdesk_mgmt", estilo="mostrador", color="#017e84",
         senales=[]),

    dict(id="oportunidades", planta="p1", nombre="Oportunidades", apps="CRM · Embudo", modulo="crm", estilo="pizarra", color="#714b67",
         senales=[("abiertas", "Oportunidades abiertas", "crm.lead", [("type", "=", "opportunity"), ("active", "=", True)]),
                  ("estancadas", "Estancadas más de 30 días", "crm.lead", [("type", "=", "opportunity"), ("active", "=", True), ("date_last_stage_update", "<", "$minus30")])]),
    dict(id="presupuestos", planta="p1", nombre="Presupuestos", apps="Borradores", modulo="sale", estilo="escritorio", color="#875a7b",
         senales=[("borrador", "Presupuestos en borrador", "sale.order", [("state", "=", "draft")])]),
    dict(id="enviados", planta="p1", nombre="Presupuestos enviados", apps="Esperando respuesta", modulo="sale", estilo="escritorio", color="#9c6b8e",
         senales=[("enviados", "Enviados sin confirmar", "sale.order", [("state", "=", "sent")])]),
    dict(id="pedidos", planta="p1", nombre="Pedidos de venta", apps="Confirmados", modulo="sale", estilo="archivo", color="#b48aa8",
         senales=[("confirmados", "Pedidos confirmados", "sale.order", [("state", "=", "sale")])]),
    dict(id="clientes", planta="p1", nombre="Clientes", apps="Cartera", modulo="sale", estilo="reunion", color="#6b4a63",
         senales=[("clientes", "Clientes activos", "res.partner", [("customer_rank", ">", 0)])]),

    dict(id="proveedores", planta="p2", nombre="Proveedores", apps="Cartera", modulo="purchase", estilo="reunion", color="#017e84",
         senales=[("proveedores", "Proveedores", "res.partner", [("supplier_rank", ">", 0)])]),
    dict(id="compras", planta="p2", nombre="Pedidos de compra", apps="Borradores", modulo="purchase", estilo="escritorio", color="#00a09d",
         senales=[("borrador", "Pedidos en borrador", "purchase.order", [("state", "=", "draft")])]),
    dict(id="compras_env", planta="p2", nombre="Compras enviadas", apps="Esperando confirmación", modulo="purchase", estilo="escritorio", color="#26b4b0",
         senales=[("enviados", "Enviados sin confirmar", "purchase.order", [("state", "=", "sent")])]),
    dict(id="recepciones", planta="p2", nombre="Recepciones", apps="Mercancía por entrar", modulo="stock", estilo="palets", color="#4fc3c0",
         senales=[("pendientes", "Recepciones pendientes", "stock.picking", [("picking_type_code", "=", "incoming"), ("state", "in", ["assigned", "confirmed", "waiting"])])]),
    dict(id="almacen", planta="p2", nombre="Almacén", apps="Stock · Almacenes", modulo="stock", estilo="estanterias", color="#0c5f63",
         senales=[("negativos", "Productos en stock negativo", "product.product", [("qty_available", "<", 0), ("is_storable", "=", True)])]),

    dict(id="facturacion", planta="p3", nombre="Facturación", apps="Facturas emitidas", modulo="account", estilo="archivo", color="#714b67",
         senales=[("emitidas", "Facturas emitidas", "account.move", [("move_type", "=", "out_invoice"), ("state", "=", "posted")])]),
    dict(id="facturas_prov", planta="p3", nombre="Facturas de proveedor", apps="Registradas", modulo="account", estilo="archivo", color="#017e84",
         senales=[("recibidas", "Facturas de proveedor", "account.move", [("move_type", "=", "in_invoice"), ("state", "=", "posted")])]),
    dict(id="cobros", planta="p3", nombre="Cobros", apps="Pendiente de cobro", modulo="account", estilo="mostrador", color="#875a7b",
         senales=[("pendientes", "Facturas sin cobrar", "account.move", [("move_type", "=", "out_invoice"), ("state", "=", "posted"), ("payment_state", "in", ["not_paid", "partial"])])]),
    dict(id="bancos", planta="p3", nombre="Bancos", apps="Conciliación", modulo="account", estilo="mostrador", color="#5c3d55",
         senales=[("sin_conciliar", "Movimientos sin conciliar", "account.bank.statement.line", [("is_reconciled", "=", False)])]),
    dict(id="gastos", planta="p3", nombre="Gastos", apps="Aprobación · Reembolsos", modulo="hr_expense", estilo="mostrador", color="#9c6b8e",
         senales=[("por_aprobar", "Gastos esperando aprobación", "hr.expense", [("state", "in", ["submitted", "approved"])]),
                  ("borrador", "Gastos en borrador", "hr.expense", [("state", "in", ["draft", "reported"])])]),

    dict(id="proyectos", planta="p4", nombre="Proyectos", apps="Tareas · Plazos", modulo="project", estilo="pizarra", color="#017e84",
         senales=[("vencidas", "Tareas vencidas", "project.task", [("date_deadline", "<", "$today"), ("state", "not in", ["1_done", "1_canceled"])]),
                  ("urgentes", "Tareas urgentes", "project.task", [("priority", "=", "1"), ("state", "not in", ["1_done", "1_canceled"])])]),
    dict(id="rrhh", planta="p4", nombre="RRHH", apps="Ausencias · Contratos", modulo="hr", estilo="reunion", color="#a77b9b",
         senales=[("ausencias", "Ausencias pendientes", "hr.leave", [("state", "in", ["confirm", "validate1"])])]),
    dict(id="flota", planta="p4", nombre="Flota", apps="Vehículos · Contratos", modulo="fleet", estilo="flota", color="#00a09d",
         senales=[("sin_matricular", "Vehículos sin matricular", "fleet.vehicle", [("state_id.name", "in", ["New Request", "To Order"])])]),
    dict(id="mantenimiento", planta="p4", nombre="Mantenimiento", apps="Equipos · Visitas", modulo="maintenance", estilo="taller", color="#8a7a85",
         senales=[("abiertas", "Solicitudes abiertas", "maintenance.request", [("stage_id.fold", "=", False)])]),
    dict(id="fabricacion", planta="p4", nombre="Fabricación", apps="Órdenes de producción", modulo="mrp", estilo="maquina", color="#5c3d55",
         senales=[("abiertas", "Órdenes abiertas", "mrp.production", [("state", "not in", ["done", "cancel"])])]),
]


# detalle por sala: (orden asc, campos a leer, campo de importe o None)
DETALLE = {
    "oportunidades": ("create_date asc", ["name", "partner_id", "expected_revenue", "create_date"], "expected_revenue"),
    "presupuestos": ("date_order asc", ["name", "partner_id", "amount_total", "date_order"], "amount_total"),
    "enviados": ("date_order asc", ["name", "partner_id", "amount_total", "date_order"], "amount_total"),
    "pedidos": ("date_order asc", ["name", "partner_id", "amount_total", "date_order"], "amount_total"),
    "clientes": ("create_date asc", ["name", "create_date"], None),
    "proveedores": ("create_date asc", ["name", "create_date"], None),
    "compras": ("date_order asc", ["name", "partner_id", "amount_total", "date_order"], "amount_total"),
    "compras_env": ("date_order asc", ["name", "partner_id", "amount_total", "date_order"], "amount_total"),
    "recepciones": ("scheduled_date asc", ["name", "partner_id", "scheduled_date"], None),
    "almacen": ("qty_available asc", ["name", "qty_available"], None),
    "facturacion": ("invoice_date asc", ["name", "partner_id", "amount_total", "invoice_date"], "amount_total"),
    "facturas_prov": ("invoice_date asc", ["name", "partner_id", "amount_total", "invoice_date"], "amount_total"),
    "cobros": ("invoice_date_due asc", ["name", "partner_id", "amount_residual", "invoice_date_due"], "amount_residual"),
    "bancos": ("date asc", ["payment_ref", "amount", "date"], "amount"),
    "gastos": ("date asc", ["name", "employee_id", "total_amount", "date"], "total_amount"),
    "proyectos": ("date_deadline asc", ["name", "project_id", "date_deadline"], None),
    "rrhh": ("date_from asc", ["name", "employee_id", "date_from"], None),
    "flota": ("id asc", ["name", "license_plate", "driver_id"], None),
    "fabricacion": ("date_start asc", ["name", "product_id", "product_qty", "date_start"], None),
}


def _sustituir(valor, ahora):
    if isinstance(valor, str):
        if valor == "$today":
            return ahora.strftime("%Y-%m-%d")
        if valor == "$now":
            return ahora.strftime("%Y-%m-%d %H:%M:%S")
        if valor == "$now7":
            return (ahora + datetime.timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")
        if valor == "$minus30":
            return (ahora - datetime.timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S")
        return valor
    if isinstance(valor, (list, tuple)):
        return [_sustituir(v, ahora) for v in valor]
    return valor


def build_state(env, ahora=None):
    """Estado de la torre para la compania del usuario actual."""
    ahora = ahora or fields.Datetime.now()
    Mod = env["ir.module.module"].sudo()
    rows = Mod.search_read(
        [("state", "=", "installed")], ["name", "application", "shortdesc"], limit=5000
    )
    mods = {r["name"] for r in rows}
    apps = len([r for r in rows if r.get("application")])

    def count(model, domain):
        try:
            return int(env[model].sudo().search_count(domain))
        except Exception:  # noqa: BLE001 - model not installed or bad field: signal omitted
            return None

    def read(model, domain, campos, orden=None, limite=None):
        try:
            return env[model].sudo().search_read(domain, campos, limit=limite, order=orden)
        except Exception:  # noqa: BLE001
            return []

    salas_por_planta = {p[0]: [] for p in PLANTAS}
    for s in SALAS:
        instalado = s["modulo"] in mods or (s["modulo"] == "sale" and "sale_management" in mods)
        contadores = []
        for clave, etiqueta, modelo, dominio in s["senales"]:
            n = count(modelo, _sustituir(dominio, ahora))
            if isinstance(n, int):
                contadores.append({"clave": clave, "etiqueta": etiqueta, "valor": n})
        contadores.sort(key=lambda c: -c["valor"])
        total = sum(c["valor"] for c in contadores)
        personas = 0 if (not instalado or total == 0) else (2 if total >= 20 else 1)
        detalle = None
        if instalado and contadores and s["id"] in DETALLE:
            principal = contadores[0]
            sig = next(x for x in s["senales"] if x[0] == principal["clave"])
            orden, campos, imp = DETALLE[s["id"]]
            campo_ord = orden.split()[0]
            dom = _sustituir(sig[3], ahora)
            rows2 = read(sig[2], dom, campos, orden=orden, limite=3)
            top = []
            for r in rows2:
                nom = r.get("name") or r.get("license_plate") or r.get("payment_ref") or ""
                extra = ""
                for k in ("partner_id", "employee_id", "project_id", "driver_id", "product_id"):
                    v = r.get(k)
                    if isinstance(v, (list, tuple)) and len(v) > 1:
                        extra = v[1]
                        break
                fval = str(r.get(campo_ord) or "")
                fdate = fval[:10] if len(fval) >= 10 and fval[4] == "-" and fval[7] == "-" else ""
                top.append({
                    "n": nom or extra,
                    "x": extra,
                    "f": fdate,
                    "i": round(r.get(imp), 2) if (imp and r.get(imp) is not None) else None,
                })
            suma = None
            if imp:
                rows_t = read(sig[2], dom, [imp], limite=2000)
                suma = round(sum((r.get(imp) or 0.0) for r in rows_t), 2)
            detalle = {"top": top, "total": suma}
        sala_json = {
            "id": s["id"], "nombre": s["nombre"], "apps": s["apps"], "modulo": s["modulo"],
            "estado": "abierta" if instalado else "obras", "estilo": s["estilo"], "color": s["color"],
            "personas": personas,
            "principal": contadores[0] if contadores else None,
            "extra": contadores[1:],
        }
        if detalle:
            sala_json["detalle"] = detalle
        salas_por_planta[s["planta"]].append(sala_json)

    usados = {s["modulo"] for s in SALAS} | {"sale_management"}
    for r in sorted(rows, key=lambda x: x.get("name") or ""):
        if not r.get("application") or r["name"] in usados:
            continue
        mod = r["name"]
        if mod in EXTRA:
            planta, nombre, apps_txt, estilo, color = EXTRA[mod]
        else:
            planta = planta_de(mod)
            nombre = (r.get("shortdesc") or mod)[:24]
            apps_txt = "Modulo instalado"
            estilo = "escritorio"
            color = PALETA_EXTRA[len(salas_por_planta[planta]) % len(PALETA_EXTRA)]
        salas_por_planta[planta].append({
            "id": "app_" + mod, "nombre": nombre, "apps": apps_txt, "modulo": mod,
            "estado": "abierta", "estilo": estilo, "color": color, "personas": 0,
            "principal": None, "extra": [],
        })

    return {
        "version": 2,
        "generado": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "cliente": (env.company.name or "").strip(),
        "edificio": {"nombre": "Torre OdooClaw", "apps_instaladas": apps},
        "nucleo": {
            "modelo": env["ir.config_parameter"].sudo().get_param("odooclaw.tower_nucleo")
            or "agente-odoo",
        },
        "plantas": [
            {"id": pid, "nombre": nom, "subtitulo": sub, "salas": salas_por_planta[pid]}
            for pid, nom, sub in PLANTAS
        ],
    }
