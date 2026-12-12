# Copyright 2026 Nicolás Ramos
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo.tests import TransactionCase, tagged

EXPECTED = {
    "search_partners",
    "search_sale_orders",
    "search_purchase_orders",
    "search_invoices",
    "search_products",
}


@tagged("post_install", "-at_install")
class TestDefaultCatalog(TransactionCase):
    """The endpoint must not be empty on a fresh install.

    An empty MCP tools screen is indistinguishable from a broken one: the
    administrator cannot tell whether nothing is exposed or something failed to
    load. The baseline is read-only, so it is safe to ship enabled.
    """

    def test_baseline_tools_are_shipped(self):
        tools = self.env["odooclaw.mcp.tool"].search(
            [("name", "in", list(EXPECTED)), ("active", "=", True)]
        )
        self.assertEqual(set(tools.mapped("name")), EXPECTED)
        for tool in tools:
            self.assertFalse(tool.is_write, "%s must be read-only" % tool.name)
            self.assertEqual(tool.action_id.state, "code")
            self.assertTrue(tool.input_schema, "%s has no input schema" % tool.name)

    def test_partner_search_returns_records(self):
        self.env["res.partner"].create({"name": "Acme MCP Baseline"})
        tool = self.env.ref("odooclaw_mcp.tool_search_partners")
        result = (
            tool.action_id.with_user(self.env.user)
            .with_context(mcp_params={"query": "Acme MCP Baseline"})
            .run()
        )
        self.assertIn("records", result)
        self.assertTrue(any("Acme MCP Baseline" in row["name"] for row in result["records"]))
