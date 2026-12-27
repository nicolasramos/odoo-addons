# Copyright 2026 Nicolás Ramos
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
import json
import pathlib
import re

from urllib.parse import urlparse

from markupsafe import escape as html_escape

from odoo import http
from odoo.http import request
from odoo.tools import html2plaintext

from ..models.tower_estado import build_state

TOWER_FILE = pathlib.Path(__file__).resolve().parent.parent / "static" / "tower" / "torre-odooclaw.html"
MARKER = 'window.__TOWER_CHAT__ = "";'
GATEWAY = 'window.__TOWER_CHAT__ = "/odooclaw/tower";'

_ESTADO_RE = re.compile(r"window\.__ESTADO = .*?;\s*</script>", re.S)
_SUBTITULO_RE = re.compile(r'(<div id="subtitulo">).*?(</div>)')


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

    @http.route("/odooclaw/tower", type="http", auth="user", methods=["GET"], csrf=False)
    def tower(self, **kwargs):
        """Serve the one-file tower. Optional ir.config_parameter odooclaw.tower_url redirects elsewhere."""
        target = request.env["ir.config_parameter"].sudo().get_param("odooclaw.tower_url")
        if target:
            return request.redirect(target, local=True)
        data = render_estado(TOWER_FILE.read_text(encoding="utf-8"), build_state(request.env))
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
        """Live state as JSON: the same payload the page embeds at render time."""
        return request.make_json_response(build_state(request.env))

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
            texto = texto + "\n\n(Contexto: «aquí» es la sala «" + sala + "».)"
        cuerpo = html_escape(texto).replace("\n", "<br>")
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
