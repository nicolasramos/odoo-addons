# Copyright 2026 Nicolás Ramos
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo.tests import tagged

from .common import TestAreaCounters


@tagged("post_install", "-at_install")
class TestExpenseAreaCounters(TestAreaCounters):
    AREA_XMLID = "mail_bot_odooclaw_expense.area_expenses"
    SIGNAL_KEY = "draft_expenses"
    MODEL = "hr.expense"
    DOMAIN = [("state", "in", ["draft"])]

    def _employee(self):
        # hr_employee_user_uniq allows only ONE employee per user, so reuse it
        # instead of creating another one for the same login.
        employee = self.env["hr.employee"].search(
            [("user_id", "=", self.env.user.id)], limit=1
        )
        if not employee:
            employee = self.env["hr.employee"].create({"name": "Expense Owner"})
        return employee

    def _product(self):
        # Odoo 20's _check_required_fields demands a product on every
        # non-draft expense. Without it the ValidationError surfaces during
        # the flush triggered by the counter search, gets swallowed by the
        # area's degradation and the count silently stays 0.
        product = self.env["product.product"].search([], limit=1)
        if not product:
            product = self.env["product.product"].create({"name": "Counter Item"})
        return product

    def _create_matching(self):
        # A freshly created expense starts in draft: "To Report".
        self.env["hr.expense"].create(
            {
                "name": "Draft expense",
                "employee_id": self._employee().id,
                "total_amount": 100.0,
                "payment_mode": "own_account",
            }
        )

    def _create_non_matching(self):
        # `state` is computed from `approval_state`; a submitted expense is
        # no longer waiting for the employee to report it (same on 20).
        expense = self.env["hr.expense"].create(
            {
                "name": "Submitted expense",
                "employee_id": self._employee().id,
                "product_id": self._product().id,
                "total_amount": 100.0,
                "payment_mode": "own_account",
            }
        )
        expense.write({"approval_state": "submitted"})


@tagged("post_install", "-at_install")
class TestExpenseApprovalCounters(TestAreaCounters):
    AREA_XMLID = "mail_bot_odooclaw_expense.area_expenses_awaiting_approval"
    SIGNAL_KEY = "expenses_awaiting_approval"
    MODEL = "hr.expense"
    DOMAIN = [("state", "in", ["submitted", "approved"])]

    def _employee(self):
        employee = self.env["hr.employee"].search(
            [("user_id", "=", self.env.user.id)], limit=1
        )
        if not employee:
            employee = self.env["hr.employee"].create({"name": "Expense Owner"})
        return employee

    def _product(self):
        # Odoo 20's _check_required_fields demands a product on every
        # non-draft expense; see the note in TestExpenseAreaCounters.
        product = self.env["product.product"].search([], limit=1)
        if not product:
            product = self.env["product.product"].create({"name": "Counter Item"})
        return product

    def _new_expense(self):
        return self.env["hr.expense"].create(
            {
                "name": "Expense",
                "employee_id": self._employee().id,
                # harmless on the draft (non-matching) record too
                "product_id": self._product().id,
                "total_amount": 50.0,
                "payment_mode": "own_account",
            }
        )

    def _create_matching(self):
        # The approval state drives the visible state (same on 20).
        self._new_expense().write({"approval_state": "submitted"})

    def _create_non_matching(self):
        # A draft expense has not reached approval yet.
        self._new_expense()
