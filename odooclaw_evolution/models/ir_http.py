# Copyright 2026 Nicolás Ramos
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Let the OdooClaw evolution controller answer with its own HTTP response on 14.0.

Same carrier pattern as mail_bot_odooclaw: Odoo 14 picks the request class from
the Content-Type before routing, so a JSON body always becomes a JsonRequest
that wraps the answer in a 200 envelope. Raising ResponseCarrier lets ir.http
return the response untouched.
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
