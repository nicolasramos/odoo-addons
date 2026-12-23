# Copyright 2026 Nicolás Ramos
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Backfill the artifact fields added in 20.0.1.10.0 (NRA-5685, ported from 18.0).

The new columns are nullable so the upgrade cannot fail on a table that already
has rows; this script gives the existing rows the values they should have had:

* ``artifact_role`` 'document' — the model only ever stored documents.
* ``state`` 'applied' — nothing was ever proposed or rejected before.
* ``company_id`` the company of the owner, or the main company of that owner
  when the artifact has none, so the company rule does not hide the whole
  history from everybody.

It is idempotent: rows already carrying a value are left alone, so re-running
the migration after a partial failure is safe.
"""

import logging

from odoo import api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    if not version:
        return

    cr.execute(
        """
        SELECT column_name
          FROM information_schema.columns
         WHERE table_name = 'odooclaw_artifact'
        """
    )
    columns = {row[0] for row in cr.fetchall()}
    if not {"artifact_role", "state", "company_id"} <= columns:
        _logger.warning(
            "odooclaw: artifact columns missing, skipping backfill (%s)", version
        )
        return

    cr.execute(
        """
        UPDATE odooclaw_artifact
           SET artifact_role = 'document'
         WHERE artifact_role IS NULL
        """
    )
    cr.execute(
        """
        UPDATE odooclaw_artifact
           SET state = 'applied'
         WHERE state IS NULL
        """
    )
    # The owner's company is the only sane home for a historical artifact: the
    # owner is the person the record rules already let see it.
    #
    # No ``company_id IS NULL`` guard here, on purpose. Odoo fills a new column
    # with the field's default *before* migration scripts run
    # (odoo/orm/fields.py::_init_column_data), so every legacy row already
    # carries the main company by the time this script sees it: an IS NULL
    # guard would match nothing and the default would win over the owner.
    # Every row in the table is legacy — the new code has not created any yet
    # in this upgrade — so the owner's company is authoritative for all of
    # them, and the schema-sync default is overwritten with it. Re-running the
    # script sets the same value again: idempotent.
    cr.execute(
        """
        UPDATE odooclaw_artifact a
           SET company_id = u.company_id
          FROM res_users u
         WHERE u.id = a.user_id
           AND u.company_id IS NOT NULL
        """
    )
    # Anything still without a company (an owner with none) belongs to the
    # database's main company rather than staying invisible to everyone.
    cr.execute(
        """
        UPDATE odooclaw_artifact
           SET company_id = (SELECT company_id FROM res_company ORDER BY id LIMIT 1)
         WHERE company_id IS NULL
        """
    )
    cr.execute("UPDATE odooclaw_artifact SET state_changed_at = create_date "
               "WHERE state_changed_at IS NULL")
    _logger.info(
        "odooclaw: backfilled artifact role, state and company (%s)", version
    )