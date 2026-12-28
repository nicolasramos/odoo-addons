# Copyright 2026 Nicolás Ramos
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Estado real de la Torre: plantas, salas y contadores leidos de ESTA base de datos.

Portado del generador estado_odoo.py (que iba por XML-RPC): mismas plantas,
mismas salas del catalogo curado, mismas senales por modelo; lo que cambia es
que ahora lo calcula el modulo con env, contra la BD del cliente y al servir
la pagina: el cliente sale de la compania y los contadores de sus datos.
"""
import ast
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


# Nivel de una senal: alerta (vencido/negativo/estancado), info (volumen) o cola (resto)
SENALES_ALERTA = {
    ("oportunidades", "estancadas"),
    ("almacen", "negativos"),
    ("proyectos", "vencidas"),
    ("proyectos", "urgentes"),
    ("cobros", "pendientes"),
}
SENALES_INFO = {
    ("recepcion", "contactos"),
    ("web", "paginas"),
    ("calendario", "eventos"),
    ("clientes", "clientes"),
    ("proveedores", "proveedores"),
    ("pedidos", "confirmados"),
    ("facturacion", "emitidas"),
    ("facturas_prov", "recibidas"),
    ("oportunidades", "abiertas"),
}


def _nivel_senal(sala_id, clave):
    if (sala_id, clave) in SENALES_ALERTA:
        return "alerta"
    if (sala_id, clave) in SENALES_INFO:
        return "info"
    return "cola"


def planta_de(mod):
    """Planta por prefijo del modulo; None = sin dominio claro (se reparte por carga)."""
    if mod.startswith(("sale", "crm", "point_of_sale", "pos_", "website_sale", "marketing", "mass_mailing", "social", "event", "sms")):
        return "p1"
    if mod.startswith(("purchase", "stock", "mrp", "product", "repair", "quality", "delivery")):
        return "p2"
    if mod.startswith(("account", "mis_builder")):
        return "p3"
    if mod.startswith(("hr", "project", "fleet", "maintenance", "planning", "appointment", "lunch")):
        return "p4"
    return None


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


def _sustituir(valor, ahora, dias=None, umbral=None):
    if isinstance(valor, str):
        if valor == "$today":
            return ahora.strftime("%Y-%m-%d")
        if valor == "$now":
            return ahora.strftime("%Y-%m-%d %H:%M:%S")
        if valor == "$now7":
            return (ahora + datetime.timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")
        if valor == "$minus30":
            return (ahora - datetime.timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S")
        if valor == "$days":
            return int(dias or 0)
        if valor == "$threshold":
            return float(umbral or 0.0)
        return valor
    if isinstance(valor, (list, tuple)):
        return [_sustituir(v, ahora, dias, umbral) for v in valor]
    return valor


def sustituir_marcadores(texto, ahora, dias=0, umbral=0.0):
    """Replace the date/threshold placeholders inside a text domain."""
    txt = texto or "[]"
    txt = txt.replace("$now7", (ahora + datetime.timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S"))
    txt = txt.replace("$minus30", (ahora - datetime.timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S"))
    txt = txt.replace("$today", ahora.strftime("%Y-%m-%d"))
    txt = txt.replace("$now", ahora.strftime("%Y-%m-%d %H:%M:%S"))
    txt = txt.replace("$days", str(int(dias or 0)))
    txt = txt.replace("$threshold", repr(float(umbral or 0.0)))
    return txt


def dominio_de_texto(texto, ahora=None, dias=0, umbral=0.0):
    """Text domain -> list of leaves; None when it is not a literal list."""
    try:
        dom = ast.literal_eval(sustituir_marcadores(texto, ahora or fields.Datetime.now(), dias, umbral))
    except Exception:  # noqa: BLE001 - an unreadable rule is skipped, not fatal
        return None
    if not isinstance(dom, (list, tuple)):
        return None
    return list(dom)


try:  # serie mayor de Odoo para traducir la vista list/tree
    from odoo import release as _release
    _ODOO_MAJOR = int(str(_release.version).split(".")[0])
except Exception:  # noqa: BLE001
    _ODOO_MAJOR = 18


def _poner_deltas(env, salas, ahora):
    """Delta del contador principal frente a la foto de ayer y de hace 7 dias (si existen)."""
    try:
        Snap = env["odooclaw.tower.snapshot"].sudo()
    except Exception:  # noqa: BLE001 - modelo ausente durante instalacion
        return
    hoy = ahora.date()
    try:
        rows = Snap.search(
            [("company_id", "=", env.company.id), ("fecha", "<", hoy)],
            order="fecha desc",
            limit=4000,
        )
    except Exception:  # noqa: BLE001
        return
    prev, sem = {}, {}
    limite_sem = hoy - datetime.timedelta(days=7)
    for r in rows:
        prev.setdefault(r.sala, r.valor)
        if r.fecha <= limite_sem:
            sem.setdefault(r.sala, r.valor)
    for s in salas:
        pr = s.get("principal")
        if not pr:
            continue
        delta = {}
        if s["id"] in prev:
            delta["d"] = pr["valor"] - prev[s["id"]]
        if s["id"] in sem:
            delta["w"] = pr["valor"] - sem[s["id"]]
        if delta:
            s["delta"] = delta


def _guardar_snapshot(env, salas, ahora):
    """Foto diaria (perezosa: la primera lectura del dia la guarda) de los contadores principales."""
    try:
        Snap = env["odooclaw.tower.snapshot"].sudo()
        hoy = ahora.date()
        if Snap.search_count([("company_id", "=", env.company.id), ("fecha", "=", hoy)]):
            return
        vals = []
        for s in salas:
            pr = s.get("principal")
            if not pr:
                continue
            vals.append({
                "company_id": env.company.id,
                "fecha": hoy,
                "sala": s["id"],
                "valor": pr["valor"],
                "total": sum([pr["valor"]] + [c["valor"] for c in (s.get("extra") or [])]),
            })
        if vals:
            Snap.create(vals)
    except Exception:  # noqa: BLE001
        pass


def build_state(env, ahora=None, modo="empresa"):
    """Estado de la torre para la compania del usuario actual.

    Los recuentos van con el entorno del usuario (sin sudo) y acotados a su
    compania: permisos y reglas de registro deciden que se ve. Una senal sin
    permiso o sin campo se omite en vez de romper la sala.
    """
    ahora = ahora or fields.Datetime.now()
    Mod = env["ir.module.module"].sudo()
    rows = Mod.search_read(
        [("state", "=", "installed")], ["name", "application", "shortdesc"], limit=5000
    )
    mods = {r["name"] for r in rows}
    apps = len([r for r in rows if r.get("application")])

    def _con_compania(modelo, dominio, dias=None, umbral=None):
        M = env[modelo]
        dom = _sustituir(dominio, ahora, dias, umbral)
        if "company_id" in M._fields:
            dom = list(dom) + [("company_id", "in", [env.company.id, False])]
        return M, dom

    def count(model, domain, dias=None, umbral=None):
        try:
            M, dom = _con_compania(model, domain, dias, umbral)
            return int(M.search_count(dom))
        except Exception:  # noqa: BLE001 - ausente, sin permiso o campo raro: senal omitida
            return None

    def read(model, domain, campos, orden=None, limite=None, dias=None, umbral=None):
        try:
            M, dom = _con_compania(model, domain, dias, umbral)
            return M.search_read(dom, campos, limit=limite, order=orden)
        except Exception:  # noqa: BLE001
            return []

    mios = {}
    if modo == "mio":
        try:
            for r in env["mail.activity"].search_read(
                [("user_id", "=", env.user.id)], ["res_model"], limit=5000
            ):
                mios[r["res_model"]] = mios.get(r["res_model"], 0) + 1
        except Exception:  # noqa: BLE001
            pass

    # Configuracion de alertas y atajos (BD). Una sala con filas en
    # odooclaw.tower.alert usa solo sus filas activas; sin filas, las senales
    # historicas de SALAS. Los atajos son una fila por sala (la primera activa).
    salas_configuradas, reglas_por_sala, accesos = set(), {}, {}
    try:
        for r in env["odooclaw.tower.alert"].sudo().with_context(active_test=False).search(
            ["|", ("company_id", "=", False), ("company_id", "=", env.company.id)],
            order="sequence, id",
        ):
            salas_configuradas.add(r.sala)
            if r.active:
                reglas_por_sala.setdefault(r.sala, []).append(r)
    except Exception:  # noqa: BLE001 - modelo ausente en instalaciones a medias
        pass
    try:
        for r in env["odooclaw.tower.shortcut"].sudo().with_context(active_test=False).search(
            ["|", ("company_id", "=", False), ("company_id", "=", env.company.id)],
            order="sequence, id",
        ):
            if r.active and r.sala not in accesos:
                accesos[r.sala] = r
    except Exception:  # noqa: BLE001
        pass

    salas_por_planta = {p[0]: [] for p in PLANTAS}
    for s in SALAS:
        instalado = s["modulo"] in mods or (s["modulo"] == "sale" and "sale_management" in mods)
        niveles = {}
        if s["id"] in salas_configuradas:
            senales_sala = []
            for reg in reglas_por_sala.get(s["id"], []):
                dom = dominio_de_texto(reg.domain, ahora, reg.days, reg.threshold)
                if dom is None:
                    continue
                senales_sala.append((reg.clave, reg.name, reg.model_name, dom))
                niveles[reg.clave] = reg.level
        else:
            senales_sala = list(s["senales"])
        contadores = []
        for clave, etiqueta, modelo, dominio in senales_sala:
            n = count(modelo, dominio)
            if isinstance(n, int):
                contadores.append({
                    "clave": clave,
                    "etiqueta": etiqueta,
                    "valor": n,
                    "nivel": niveles.get(clave) or _nivel_senal(s["id"], clave),
                })
        contadores.sort(key=lambda c: -c["valor"])
        total = sum(c["valor"] for c in contadores)
        personas = 0 if (not instalado or total == 0) else (2 if total >= 20 else 1)
        nivel = "info"
        if any(c["nivel"] == "alerta" and c["valor"] > 0 for c in contadores):
            nivel = "alerta"
        elif any(c["nivel"] == "cola" and c["valor"] > 0 for c in contadores):
            nivel = "cola"
        detalle = None
        modelo_principal = None
        dominio_principal = None
        flujo = None
        if instalado and contadores and s["id"] in DETALLE:
            principal = contadores[0]
            sig = next(x for x in senales_sala if x[0] == principal["clave"])
            modelo_principal = sig[2]
            orden, campos, imp = DETALLE[s["id"]]
            campo_ord = orden.split()[0]
            dom = _sustituir(sig[3], ahora)
            dominio_principal = [[str(x[0]), str(x[1]), x[2]] for x in dom]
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
                    "m": sig[2],
                    "id": r.get("id"),
                })
            suma = None
            if imp:
                rows_t = read(sig[2], dom, [imp], limite=2000)
                suma = round(sum((r.get(imp) or 0.0) for r in rows_t), 2)
            detalle = {"top": top, "total": suma}
            ayer = (ahora - datetime.timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
            flujo = count(sig[2], list(dom) + [("write_date", ">=", ayer)])
        elif instalado and contadores:
            sig = next(x for x in senales_sala if x[0] == contadores[0]["clave"])
            modelo_principal = sig[2]
            dom = _sustituir(sig[3], ahora)
            dominio_principal = [[str(x[0]), str(x[1]), x[2]] for x in dom]
        acceso = None
        sc = accesos.get(s["id"])
        if sc is not None and sc.model_name in env:
            dom_sc = dominio_de_texto(sc.domain, ahora)
            if dom_sc is not None:
                v = sc.view_mode or "list"
                if _ODOO_MAJOR < 18:
                    view_mode = {"list": "tree,form", "kanban": "kanban,tree,form", "form": "form"}.get(v, "tree,form")
                else:
                    view_mode = {"list": "list,form", "kanban": "kanban,list,form", "form": "form"}.get(v, "list,form")
                acceso = {
                    "nombre": sc.name,
                    "modelo": sc.model_name,
                    "dominio": [[str(x[0]), str(x[1]), x[2]] for x in dom_sc],
                    "vista": v,
                    "view_mode": view_mode,
                }
        sala_json = {
            "id": s["id"], "nombre": s["nombre"], "apps": s["apps"], "modulo": s["modulo"],
            "estado": "abierta" if instalado else "obras", "estilo": s["estilo"], "color": s["color"],
            "personas": personas,
            "principal": contadores[0] if contadores else None,
            "extra": contadores[1:],
            "nivel": nivel,
            "modelo": modelo_principal,
            "dominio": dominio_principal,
            "flujo": flujo,
            "acceso": acceso,
        }
        if detalle:
            sala_json["detalle"] = detalle
        if modo == "mio" and senales_sala:
            sala_json["mios"] = mios.get(senales_sala[0][2], 0)
        salas_por_planta[s["planta"]].append(sala_json)

    usados = {s["modulo"] for s in SALAS} | {"sale_management"}
    extras = [r for r in sorted(rows, key=lambda x: x.get("name") or "") if r.get("application") and r["name"] not in usados]
    for r in extras:
        mod = r["name"]
        if mod in EXTRA:
            planta, nombre, apps_txt, estilo, color = EXTRA[mod]
        else:
            planta = planta_de(mod)
            if planta is None:  # sin prefijo claro: a la planta con menos salas
                planta = min(PLANTAS, key=lambda p: (len(salas_por_planta[p[0]]), p[0]))[0]
            nombre = (r.get("shortdesc") or mod)[:24]
            apps_txt = "Modulo instalado"
            estilo = "escritorio"
            color = PALETA_EXTRA[len(salas_por_planta[planta]) % len(PALETA_EXTRA)]
        salas_por_planta[planta].append({
            "id": "app_" + mod, "nombre": nombre, "apps": apps_txt, "modulo": mod,
            "estado": "abierta", "estilo": estilo, "color": color, "personas": 0,
            "principal": None, "extra": [], "nivel": "info",
            "modelo": None, "dominio": None, "flujo": None,
        })

    todas = [s for pid in salas_por_planta for s in salas_por_planta[pid]]

    # "Lo que quema": la sala con alerta y mayor contador principal; si no hay alertas, la cola mas cargada
    prioridad = None
    mejor = None
    for s in todas:
        pr = s.get("principal")
        if s["estado"] != "abierta" or not pr or pr["valor"] <= 0:
            continue
        peso = {"alerta": 0, "cola": 1, "info": 2}.get(s.get("nivel") or "info", 2)
        senal = pr
        if peso == 0:  # en una sala en alerta, la frase usa la senal en alerta (no el contador mayor)
            cands = [x for x in ([pr] + list(s.get("extra") or [])) if x.get("nivel") == "alerta" and x.get("valor", 0) > 0]
            if cands:
                senal = cands[0]
        cand = (peso, -senal["valor"], s["id"])
        if mejor is None or cand < mejor[0]:
            mejor = (cand, s, senal)
    if mejor:
        s = mejor[1]
        c = mejor[2]
        prioridad = {
            "sala": s["id"], "nombre": s["nombre"], "etiqueta": c["etiqueta"],
            "valor": c["valor"], "texto": "%s: %s %s" % (s["nombre"], c["valor"], (c["etiqueta"] or "").lower()),
        }

    presentes = None
    try:
        presentes = int(env["hr.attendance"].search_count([("check_out", "=", False)]))
    except Exception:  # noqa: BLE001
        presentes = None

    _poner_deltas(env, todas, ahora)
    _guardar_snapshot(env, todas, ahora)

    return {
        "version": 2,
        "generado": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "cliente": (env.company.name or "").strip(),
        "edificio": {"nombre": "Torre OdooClaw", "apps_instaladas": apps},
        "nucleo": {
            "modelo": env["ir.config_parameter"].sudo().get_param("odooclaw.tower_nucleo")
            or "agente-odoo",
        },
        "es_admin": bool(env.user.has_group("base.group_system")),
        "modo": modo,
        "presentes": presentes,
        "prioridad": prioridad,
        "plantas": [
            {"id": pid, "nombre": nom, "subtitulo": sub, "salas": salas_por_planta[pid]}
            for pid, nom, sub in PLANTAS
        ],
    }
