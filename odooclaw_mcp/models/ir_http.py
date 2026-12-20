"""Let the OdooClaw MCP controller answer with its own HTTP response on 14.0.

Odoo 14 picks the request class from the Content-Type *before* routing: a body
sent as ``application/json`` always becomes a ``JsonRequest``. Two consequences
the 16+ branch does not have:

* a ``type="http"`` route is never reached: ``JsonRequest._call_function``
  raises ``BadRequest`` because the route declares another type;
* a ``type="json"`` route cannot choose its status code or body: whatever the
  controller returns is wrapped in the JSON-RPC envelope and answered with 200.

The ``/mcp`` endpoint is called by MCP clients with ``application/json`` and
must answer with real status codes (401 on a bad key) and a flat JSON-RPC
body, so the controller raises ``ResponseCarrier`` with the response already
built and this hook returns it verbatim, exactly as ``HttpRequest`` would have
done on 16+. Same hook as ``mail_bot_odooclaw``; harmless when both modules are
installed (each checks the attribute, then delegates to ``super``).
"""

from odoo import models


class IrHttp(models.AbstractModel):
    _inherit = "ir.http"

    @classmethod
    def _handle_exception(cls, exception):
        response = getattr(exception, "odooclaw_response", None)
        if response is not None:
            return response
        return super()._handle_exception(exception)