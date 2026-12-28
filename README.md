# Odoo Addons

Public Odoo addon repository.

This repository contains installable Odoo addons intended to be consumed through a standard Odoo addons path, Git aggregator, submodule, deployment template, or any other Odoo-compatible source management flow.

This is the **16.0** branch. The `mail_bot_odooclaw` family and `odooclaw_mcp` are ported from the 18.0 line; `odoo_agent` is not available on this branch.

## Available addons

| Addon | Odoo versions | Summary | Documentation |
| --- | --- | --- | --- |
| `mail_bot_odooclaw` | 16.0 | OdooClaw AI bot integration with Odoo Discuss via webhooks. Requires `odooclaw_mcp`. | [`mail_bot_odooclaw/README.md`](mail_bot_odooclaw/README.md) |
| `odooclaw_mcp` | 16.0 | MCP endpoint served by Odoo, whose tools are declared as server actions. | [`odooclaw_mcp/README.md`](odooclaw_mcp/README.md) |
| `mail_bot_odooclaw_account` | 16.0 | Proactive assistance: Accounting areas. Requires `mail_bot_odooclaw`. | [`mail_bot_odooclaw/README.md`](mail_bot_odooclaw/README.md#proactive-assistance--one-module-per-area) |
| `mail_bot_odooclaw_sale` | 16.0 | Proactive assistance: Sales areas. | ↑ |
| `mail_bot_odooclaw_crm` | 16.0 | Proactive assistance: CRM areas. | ↑ |
| `mail_bot_odooclaw_helpdesk` | 16.0 | Proactive assistance: Helpdesk areas. Requires `helpdesk_mgmt`. | ↑ |
| `mail_bot_odooclaw_purchase` | 16.0 | Proactive assistance: Purchase areas. | ↑ |
| `mail_bot_odooclaw_stock` | 16.0 | Proactive assistance: Inventory areas. | ↑ |
| `mail_bot_odooclaw_hr` | 16.0 | Proactive assistance: Human resources areas. | ↑ |
| `mail_bot_odooclaw_expense` | 16.0 | Proactive assistance: Expenses areas. | ↑ |
| `mail_bot_odooclaw_project` | 16.0 | Proactive assistance: Projects areas. | ↑ |
| `mail_bot_odooclaw_fleet` | 16.0 | Proactive assistance: Fleet areas. | ↑ |
| `mail_bot_odooclaw_knowledge` | 16.0 | OdooClaw answers from the `document_page` knowledge base, citing the page it used. Requires `mail_bot_odooclaw` and `document_page`. | [`mail_bot_odooclaw/README.md`](mail_bot_odooclaw/README.md#knowledge-answers-from-the-document-pages) |
| `account_dynamic_rules` | 16.0 | Dynamic rules for account, product and payment terms mapping. | [`account_dynamic_rules/readme/DESCRIPTION.rst`](account_dynamic_rules/readme/DESCRIPTION.rst) |
| `odooclaw_evolution` | 16.0 | Ledger of hot changes on fields, views, server actions and menus, with snapshot, apply and rollback, plus the `/api/fields`, `/api/context`, `/api/records` and `/api/change` endpoints the engine uses. | [`odooclaw_evolution/README.md`](odooclaw_evolution/README.md) |
| `odooclaw_tower` | 16.0 | 3D tower embedded in Discuss, fed live by the database: offices, counters, alerts and shortcuts. | [`odooclaw_tower/README.md`](odooclaw_tower/README.md) |

## Repository strategy

This repository contains Odoo addons only.

Runtime daemons, OS installers, service files, and machine-side execution code live in a separate repository:

- Runtime: `https://github.com/nicolasramos/odoo-agent-runtime`

This separation keeps each project clean:

| Repository | Owns | Release rhythm |
| --- | --- | --- |
| `odoo-addons` | Odoo modules, manifests, XML views, models, security, Odoo tests, addon docs. | Odoo-versioned releases, for example `16.0.1.9.0`. |
| `odoo-agent-runtime` | Cross-platform daemon, installers, OS service integration, runtime docs, smoke tests. | Runtime semver releases, for example `0.1.0`. |

## Branches

Each Odoo major version has its own branch:

| Branch | Contains |
| --- | --- |
| `16.0` | `mail_bot_odooclaw` family, `odooclaw_mcp`, `account_dynamic_rules`, `odooclaw_evolution` |
| `17.0` | `mail_bot_odooclaw` family, `odooclaw_mcp`, `account_dynamic_rules` |
| `18.0` | `odoo_agent`, `mail_bot_odooclaw` family, `odooclaw_mcp`, `account_dynamic_rules` |
| `19.0` | `mail_bot_odooclaw` family, `odooclaw_mcp`, `account_dynamic_rules` |

Each branch is self-contained: install the modules from the branch that matches your Odoo version.

## Installation pattern

Add this repository to your Odoo addons path and install the desired module.

Example:

```ini
[options]
addons_path = /opt/odoo/odoo/addons,/opt/odoo/odoo-addons
```

Then install one or more modules:

```bash
odoo-bin -d <database> -i mail_bot_odooclaw --stop-after-init
```

The helpdesk and knowledge area modules need the OCA addons on the addons path:

- `helpdesk_mgmt` from `https://github.com/OCA/helpdesk` (branch 16.0)
- `document_page` from `https://github.com/OCA/knowledge` (branch 16.0)

## Documentation

- [`docs/repository-structure.md`](docs/repository-structure.md) — how this repository is organized.
- [`docs/release-policy.md`](docs/release-policy.md) — release and compatibility policy.
- [`mail_bot_odooclaw/README.md`](mail_bot_odooclaw/README.md) — mail_bot_odooclaw addon documentation.

## Validate

```bash
# Static validation for all addons
python3 .github/scripts/validate_addon.py
python3 -m compileall -q mail_bot_odooclaw odooclaw_mcp
```

Full validation requires Odoo, and runs the two suites separately because they need
different databases:

```bash
# OdooClaw family — no demo data
odoo-bin -d <database> -i odooclaw_mcp,mail_bot_odooclaw --test-enable --stop-after-init --without-demo

# account_dynamic_rules — demo data required
odoo-bin -d <other-database> -i account_dynamic_rules --test-enable --test-tags=/account_dynamic_rules --stop-after-init
```

`account_dynamic_rules` needs demo data because its suite assumes an installed chart of
accounts and journals: on a chartless company, `account.tax` falls back to a NULL country
and `account.move` finds no journal, so the whole suite errors before testing anything.

## Author

Maintained by **Nicolás Ramos** ([nicolasramos.es](https://nicolasramos.es), [@nicolasramos_es](https://twitter.com/nicolasramos_es)).

## License

This repository contains modules under different licenses. Check each addon's `__manifest__.py` for the applicable license.
