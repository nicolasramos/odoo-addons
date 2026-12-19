import json

from werkzeug.wrappers import Response


class ResponseCarrier(Exception):
    """Carry a ready-made HTTP response out of an Odoo 14 JSON controller.

    Odoo 14 chooses the request class from the Content-Type before routing, so a
    body sent as ``application/json`` is always handled by ``JsonRequest``: a
    ``type="http"`` route is rejected and a ``type="json"`` route wraps any
    returned value in the JSON-RPC envelope and answers 200. Raising this
    exception lets ``ir.http`` return the response untouched, which keeps the
    same flat JSON-RPC contract (real status code) as the 16+ branch.

    Same pattern as ``mail_bot_odooclaw``; kept module-local so ``odooclaw_mcp``
    stays installable without the core module.
    """

    def __init__(self, response):
        super().__init__("OdooClaw response")
        self.odooclaw_response = response


def _build_response(payload, status):
    # ``JsonRequest`` in 14.0 has no ``make_response`` helper (only
    # ``HttpRequest`` does) and ``odoo.http.Response`` needs a live request, so
    # the plain werkzeug response is built here: ``Root.get_response`` accepts
    # any response object and Odoo's WSGI layer serves it as-is.
    return Response(
        json.dumps(payload),
        status=status,
        headers=[("Content-Type", "application/json")],
    )


def json_response(payload, status=200):
    """Return the carrier that delivers ``payload`` as JSON with ``status``."""
    return ResponseCarrier(_build_response(payload, status))