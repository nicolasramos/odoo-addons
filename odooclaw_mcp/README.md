# OdooClaw MCP (`odooclaw_mcp`)

Odoo serves its own MCP (Model Context Protocol) endpoint. A tool is a data record, not code in the repository: a name, a description, an input schema and an Odoo server action. Nothing is exposed by default, write tools stay hidden until explicitly enabled, and the key carries its own scope (a normal Odoo API key does not open this endpoint).

## Records

### `odooclaw.mcp.key` (menu **OdooClaw MCP > MCP keys**)

| Field | Meaning |
| --- | --- |
| `name` | Who uses this key and for what |
| `user_id` | The key acts as this user: Odoo applies their permissions and record rules |
| `token` | Secret presented in the `X-MCP-Key` header (`mcp_` prefix, generated on create, `action_rotate` replaces it). It only opens `/mcp`, never the Odoo API |
| `active` | Disabled keys are refused |
| `last_used_at` | Updated on each authenticated call |

### `odooclaw.mcp.tool` (menu **OdooClaw MCP > MCP tools**)

| Field | Meaning |
| --- | --- |
| `name` | Name exposed over MCP (lowercase with underscores, e.g. `create_record`) |
| `description` | What the tool does and when to use it |
| `model_name` | Technical model it works on (for listing and gating) |
| `action_id` | Server action (`ir.actions.server`, state `code`) that runs the tool. It reads arguments from `env.context['mcp_params']` and returns an action dict |
| `input_schema` | JSON Schema of the arguments the MCP client sees |
| `is_write` | Write tools are hidden and uncallable until **Allow write tools** is enabled |
| `active` / `sequence` | Standard flags and ordering |

## Endpoint

`POST /mcp` speaks JSON-RPC 2.0 with MCP protocol version `2025-06-18` and server info `odooclaw-mcp`.

- Authentication: `X-MCP-Key: <token>`, or `Authorization: Bearer <token>`; must match an active key. Without a valid key the answer is HTTP 401 `{"jsonrpc":"2.0","id":null,"error":{"code":-32001,"message":"unauthorized"}}`.
- Methods: `initialize`, `ping`, `notifications/initialized`, `tools/list`, `tools/call`. Unknown methods answer `-32601`; invalid JSON answers `-32700`.
- `tools/list` returns only active tools, and only non-write tools unless writes are enabled.
- `tools/call` runs `action_id.with_user(key.user_id)` with `mcp_params=arguments`, so Odoo applies the key owner's ACLs and record rules. The action result is returned as a text content block with JSON.
- Writes: set system parameter `odooclaw.mcp.allow_writes` to `1`, `true` or `yes` to expose `is_write` tools. Anything else keeps them hidden.

## Menus and install

Menus live under **OdooClaw MCP** (Settings custom apps): **MCP keys** and **MCP tools**.

Depends on `base` and `web`; branches 17.0 and 18.0 also depend on `sale`, `purchase`, `account`, `product` and `stock` for their default catalog. Install in an addons path:

```bash
odoo-bin -d <database> -i odooclaw_mcp --stop-after-init
```

Tests: `test_mcp_endpoint` covers the endpoint (authentication, listing, call and write gating); the 18.0 branch also ships `test_default_catalog` for the default tool catalog.

The default catalog is loaded from `data/odooclaw_mcp_tools.xml`. Add more tools by creating `odooclaw.mcp.tool` records with a server action; exposing a tool is data, not a code change.
