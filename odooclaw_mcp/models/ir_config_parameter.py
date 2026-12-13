from odoo import api, models


class IrConfigParameter(models.Model):
    _inherit = "ir.config_parameter"

    @api.model
    def get_param(self, key, default=False):
        """Return the value of a config parameter, or ``default``.

        Compatibility shim: Odoo 20 removed the untyped ``get_param`` /
        ``set_param`` helpers in favour of the typed ``get_str`` / ``set_str``
        family. This keeps the 19 semantics (a missing parameter, or one
        stored empty, falls back to ``default``) for every OdooClaw call
        site. The same shim lives in odooclaw_evolution on purpose: the two
        modules are independent (no shared dependency) and each must keep
        working on its own.
        """
        self.browse().check_access('read')
        value, _param_id = self._get(key, 'str')
        return value or default

    @api.model
    def set_param(self, key, value):
        """Set a config parameter; return its previous value or ``False``.

        Compatibility shim for Odoo 20 (see ``get_param`` above): keeps the
        19 semantics, including removing the parameter when ``value`` is
        False or None. Cache invalidation of the ``stable`` cache used by
        ``_get`` is automatic (``_clear_cache_name`` on create/write/unlink).
        """
        param = self.search([('key', '=', key)])
        if param:
            old = param.value
            if value is not False and value is not None:
                if str(value) != old:
                    param.write({'value': value})
            else:
                param.unlink()
            return old
        if value is not False and value is not None:
            self.create({'key': key, 'value': value})
        return False
