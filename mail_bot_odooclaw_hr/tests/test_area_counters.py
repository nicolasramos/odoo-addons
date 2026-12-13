# Copyright 2026 Nicolás Ramos
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo.tests import tagged

from .common import TestAreaCounters


@tagged("post_install", "-at_install")
class TestHrAreaCounters(TestAreaCounters):
    AREA_XMLID = "mail_bot_odooclaw_hr.area_hr"
    SIGNAL_KEY = "pending_leave_requests"
    MODEL = "hr.leave"
    DOMAIN = [("state", "in", ["confirm", "validate1"])]

    def setUp(self):
        super().setUp()
        # A leave needs an employee and a leave type. Odoo 20 REMOVED
        # "hr.leave.type": leave types are now "hr.work.entry.type" records
        # (hr_holidays extends them with "leave_validation_type" and
        # "requires_allocation", both still booleans/selections as on 19). A
        # type with "no_validation" auto-approves the leave straight to
        # "validate", so the counter never sees "confirm".
        self.employee = self.env["hr.employee"].search([], limit=1)
        if not self.employee:
            # A --without-demo database ships no employee and hr.leave
            # refuses to be created without one.
            self.employee = self.env["hr.employee"].create(
                {"name": "Leave Owner"}
            )
        self.leave_type = self.env["hr.work.entry.type"].search([]).filtered(
            lambda t: not t.requires_allocation
            and t.leave_validation_type != "no_validation"
        )[:1]
        if not self.leave_type:
            self.leave_type = self.env["hr.work.entry.type"].create(
                {
                    "name": "Counter leave",
                    # required on 20, unique per (code, country_id)
                    "code": "counter_leave_test",
                    "requires_allocation": False,
                    "leave_validation_type": "both",
                }
            )

    def _make_leave(self, state, day):
        # Odoo 20: "holiday_status_id" is gone — hr.leave requires
        # "work_entry_type_id". create() also auto-approves a leave created
        # by a time-off officer for ANOTHER employee (the test runs as the
        # superuser), which would land every record in "validate" and the
        # counter at 0; the leave_fast_create context skips the approval
        # step so the record keeps the state asked for.
        return self.env["hr.leave"].with_context(leave_fast_create=True).create(
            {
                "name": "Counter test",
                "employee_id": self.employee.id,
                "work_entry_type_id": self.leave_type.id,
                "state": state,
                "request_date_from": day,
                "request_date_to": day,
            }
        )

    def _create_matching(self):
        # hr.leave has NO 'draft' state. 'confirm' is "To Approve", which is
        # exactly what this counter is about.
        self._make_leave("confirm", "2027-03-01")

    def _create_non_matching(self):
        self._make_leave("cancel", "2027-04-01")
