# Copyright 2026 Nicolás Ramos
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Adopt the legacy ownerless scheduled jobs (18.0.1.13.0).

Jobs born before the gateway stamped ``payload.sessionUser`` are invisible to
the per-user list of every user. This migration asks the gateway for every
job, resolves the owner from the chat each one delivers to (a private bot
chat names one person) and asks the gateway to stamp it. Every adopted
user's mirror is synchronized right after.

Safe to re-run: only jobs without owner are touched and the gateway adopt
call is idempotent. A gateway without the scope=all surface (older release)
is ignored: the migration never blocks the upgrade.
"""

import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    adopted = env["odooclaw.cron.job"]._adopt_orphan_jobs()
    _logger.info("odooclaw: %d cron jobs adopted (%s)", len(adopted), version)
    removed = env["odooclaw.session"]._drop_legacy_sessions_page()
    _logger.info("odooclaw: %d legacy sessions page records removed", removed)
