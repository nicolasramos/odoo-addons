# Copyright 2026 Nicolás Ramos
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
import json
import pathlib
import re
import time

from urllib.parse import urlparse

from markupsafe import Markup, escape as html_escape

from odoo import http
from odoo.http import request
from odoo.tools import html2plaintext

from ..models.tower_estado import build_state

TOWER_FILE = pathlib.Path(__file__).resolve().parent.parent / "static" / "tower" / "torre-odooclaw.html"
MARKER = 'window.__TOWER_CHAT__ = "";'
GATEWAY = 'window.__TOWER_CHAT__ = "/odooclaw/tower";'

_ESTADO_RE = re.compile(r"window\.__ESTADO = .*?;\s*</script>", re.S)
_ESTADO_CACHE = {}
_ESTADO_TTL = 30  # segundos; el frontend refresca cada 60 s
_SUBTITULO_RE = re.compile(r'(<div id="subtitulo">).*?(</div>)')


def _config_rev(env):
    """Fingerprint of the tower configuration (alerts + shortcuts) for the state cache."""
    try:
        alerts = env["odooclaw.tower.alert"].sudo()
        shortcuts = env["odooclaw.tower.shortcut"].sudo()
        la = alerts.search([], order="write_date desc", limit=1)
        ls = shortcuts.search([], order="write_date desc", limit=1)
        return (alerts.search_count([]), la.write_date, shortcuts.search_count([]), ls.write_date)
    except Exception:  # noqa: BLE001 - modelos ausentes durante una instalacion
        return None


def chat_body_html(texto):
    """El texto del chat de la torre como HTML seguro, con saltos reales.

    escape() devuelve Markup y Markup.replace() vuelve a escapar un "<br>"
    plano: el salto acababa como &lt;br&gt; dentro del mensaje. Se unen las
    lineas con un "<br>" que ya es Markup.
    """
    return Markup("<br>").join(
        html_escape(linea) for linea in (texto or "").split("\n")
    )


def render_estado(html, estado):
    """Embed the live state (calculated from this database) in the tower page."""
    salas = sum(len(p["salas"]) for p in estado["plantas"])
    sub = "%s · %d apps · %d salas" % (
        estado["cliente"], estado["edificio"]["apps_instaladas"], salas)
    js = json.dumps(estado, ensure_ascii=False).replace("</", "<\\/")
    html = _ESTADO_RE.sub(lambda m: "window.__ESTADO = " + js + ";\n</script>", html, count=1)
    html = _SUBTITULO_RE.sub(
        lambda m: m.group(1) + str(html_escape(sub)) + m.group(2), html, count=1)
    return html


class OdooClawTower(http.Controller):
    def _bot(self):
        return request.env.ref("mail_bot_odooclaw.odooclaw_bot", raise_if_not_found=False)

    def _chat_channel(self, user, bot):
        Channel = request.env["discuss.channel"].with_user(user)
        ch = Channel.search(
            [
                ("channel_type", "=", "chat"),
                ("channel_member_ids.partner_id", "in", [user.partner_id.id]),
                ("channel_member_ids.partner_id", "in", [bot.partner_id.id]),
            ],
            limit=1,
        )
        if not ch:
            ch = Channel.create(
                {
                    "name": "Chat with OdooClaw",
                    "channel_type": "chat",
                    "channel_member_ids": [
                        (0, 0, {"partner_id": user.partner_id.id}),
                        (0, 0, {"partner_id": bot.partner_id.id}),
                    ],
                }
            )
        return ch

    @staticmethod
    def _modo(kwargs):
        modo = kwargs.get("modo")
        return modo if modo in ("empresa", "mio") else "empresa"

    @staticmethod
    def _estado(modo):
        env = request.env
        ahora = time.monotonic()
        key = (env.cr.dbname, env.uid, env.company.id, modo, _config_rev(env))
        hit = _ESTADO_CACHE.get(key)
        if hit and ahora - hit[0] < _ESTADO_TTL:
            return hit[1]
        estado = build_state(env, modo=modo)
        if len(_ESTADO_CACHE) > 200:
            _ESTADO_CACHE.clear()
        _ESTADO_CACHE[key] = (ahora, estado)
        return estado

    @http.route("/odooclaw/tower", type="http", auth="user", methods=["GET"], csrf=False)
    def tower(self, **kwargs):
        """Serve the one-file tower. Optional ir.config_parameter odooclaw.tower_url redirects elsewhere."""
        target = request.env["ir.config_parameter"].sudo().get_param("odooclaw.tower_url")
        if target:
            return request.redirect(target, local=True)
        data = render_estado(TOWER_FILE.read_text(encoding="utf-8"), build_state(request.env, modo=self._modo(kwargs)))
        if MARKER in data:
            data = data.replace(MARKER, GATEWAY, 1)
        return request.make_response(
            data,
            headers=[
                ("Content-Type", "text/html; charset=utf-8"),
                ("Cache-Control", "private, max-age=0"),
            ],
        )

    @http.route("/odooclaw/tower/estado", type="http", auth="user", methods=["GET"], csrf=False)
    def tower_estado(self, **kwargs):
        """Live state as JSON: the same payload the page embeds at render time (cache TTL 30 s)."""
        return request.make_json_response(self._estado(self._modo(kwargs)))

    @staticmethod
    def _contexto_sala(sala):
        """Nota de contexto con los contadores reales de la sala que envia el chat."""
        base = "Contexto: «aquí» es la sala «" + sala + "»."
        try:
            estado = build_state(request.env)
        except Exception:  # noqa: BLE001
            return "(" + base + ")"
        encontrada = None
        for pl in estado["plantas"]:
            for sl in pl["salas"]:
                if sl["nombre"] == sala or sl["id"] == sala:
                    encontrada = sl
                    break
            if encontrada:
                break
        if not encontrada:
            return "(" + base + ")"
        partes = []
        pr = encontrada.get("principal")
        if pr:
            partes.append("%s: %s" % (pr["etiqueta"], pr["valor"]))
        for x in (encontrada.get("extra") or [])[:2]:
            partes.append("%s: %s" % (x["etiqueta"], x["valor"]))
        det = encontrada.get("detalle") or {}
        tops = [t.get("n") for t in (det.get("top") or []) if t.get("n")][:3]
        extra = ""
        if partes:
            extra += " Datos: " + "; ".join(partes) + "."
        if tops:
            extra += " Primeros registros: " + ", ".join(tops) + "."
        return "(" + base + extra + ")"

    @http.route("/odooclaw/tower/ask", type="http", auth="user", methods=["POST"], csrf=False)
    def tower_ask(self, **kwargs):
        """Post the question to the OdooClaw bot chat and return the channel to poll."""
        # Cross-site POSTs cannot send the custom header; an Origin from another
        # site is refused as well (CSRF guard on a csrf=False JSON route).
        if request.httprequest.headers.get("X-Tower") != "1":
            return request.make_json_response({"error": "origen no permitido"}, status=403)
        origin = request.httprequest.headers.get("Origin") or ""
        if origin and urlparse(origin).netloc != request.httprequest.host:
            return request.make_json_response({"error": "origen no permitido"}, status=403)
        try:
            payload = json.loads(request.httprequest.get_data(as_text=True) or "{}")
        except ValueError:
            return request.make_json_response({"error": "json invalido"}, status=400)
        if not isinstance(payload, dict):
            return request.make_json_response({"error": "json invalido"}, status=400)
        texto = payload.get("texto")
        texto = texto.strip()[:2000] if isinstance(texto, str) else ""
        if not texto:
            return request.make_json_response({"error": "texto vacio"}, status=400)
        bot = self._bot()
        if not bot:
            return request.make_json_response({"error": "OdooClaw no instalado"})
        user = request.env.user
        ch = self._chat_channel(user, bot)
        # The question goes in as written (no interface prefix: the model took
        # "Torre" for a customer name), escaped for HTML so newlines survive.
        # "aquí" en la pregunta apunta a la sala de la torre; nota al final, no etiqueta
        sala = payload.get("sala")
        sala = sala.strip()[:60] if isinstance(sala, str) else ""
        if sala:
            texto = texto + "\n\n" + self._contexto_sala(sala)
        cuerpo = chat_body_html(texto)
        msg = ch.with_user(user).message_post(
            body=cuerpo, message_type="comment", subtype_xmlid="mail.mt_comment"
        )
        return request.make_json_response({"canal": ch.id, "desde": msg.id})

    @http.route("/odooclaw/tower/reply", type="http", auth="user", methods=["GET"], csrf=False)
    def tower_reply(self, canal=None, despues=0, **kwargs):
        """Bot answers posted after the question."""
        bot = self._bot()
        try:
            cid, after = int(canal or 0), int(despues or 0)
        except (TypeError, ValueError):
            return request.make_json_response({"mensajes": []})
        if not cid or not bot:
            return request.make_json_response({"mensajes": []})
        ch = request.env["discuss.channel"].browse(cid)
        try:
            if hasattr(ch, "check_access"):
                ch.check_access("read")
            else:  # Odoo 16 has no check_access
                ch.check_access_rights("read")
                ch.check_access_rule("read")
        except Exception:  # noqa: BLE001 - a foreign channel is just no answer
            return request.make_json_response({"mensajes": []})
        # Only the caller's own bot chat: rejects foreign channels and internal
        # notes (a read grant somewhere else must not leak the bot thread).
        if ch.id != self._chat_channel(request.env.user, bot).id:
            return request.make_json_response({"mensajes": []})
        msgs = (
            request.env["mail.message"]
            .sudo()
            .search(
                [
                    ("model", "=", "discuss.channel"),
                    ("res_id", "=", cid),
                    ("id", ">", after),
                    ("author_id", "=", bot.partner_id.id),
                    ("message_type", "in", ["comment", "email"]),
                    ("is_internal", "=", False),
                ],
                order="id asc",
                limit=10,
            )
        )
        out = [{"id": m.id, "texto": html2plaintext(m.body or "").strip()[:4000]} for m in msgs]
        return request.make_json_response({"mensajes": out, "ultimo": msgs[-1].id if msgs else after})
