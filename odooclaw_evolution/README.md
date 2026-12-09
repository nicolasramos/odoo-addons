# OdooClaw Evolution

Ledger and hot application of N0/N1 changes for Odoo 18.

## What it does

- `odooclaw.change`: one row per change, with level, kind, payload, snapshot, status and hash.
- `odooclaw.forge`: generates a new addon from a validated template, checks that Odoo sees it,
  installs it hot and uninstalls it.
- `odooclaw.overlay`: runs business logic from a separate host as a validated plan, with shadow,
  active and circuit-breaker modes.
- The generated addon ships manifest, model, views, ACL and a test.
- Applies manual fields, inherited views, server actions and menus.
- Rolls back the change from its logical snapshot.
- Exposes an internal API with `X-OdooClaw-Token`.

## Install on an existing Odoo

1. Copy `odooclaw_evolution` into an addons path directory.
2. Restart Odoo or reload the apps list.
3. Install with `-i odooclaw_evolution` or from Apps.

```bash
odoo -d <database> -i odooclaw_evolution --stop-after-init
```

## Install on Doodba

Doodba mounts `odoo/custom/src/private` as an addons path, so the module is visible when it is
copied there:

```bash
cp -R odooclaw_evolution odoo/custom/src/private/
docker compose run --rm odoo odoo -d <database> -i odooclaw_evolution --stop-after-init
```

If you keep modules in a separate addons repository, declare that repository in
`odoo/custom/src/repos.yaml` and list `odooclaw_evolution` under it in
`odoo/custom/src/addons.yaml`, then rebuild.

In the `odooclaw-doodba` repository the module already lives in
`odoo/custom/src/private/odooclaw_evolution`; build the stack, start it and install the module
against the target database.

## API

Generate a token and store it in `ir.config_parameter`:

```python
env['ir.config_parameter'].sudo().set_param('odooclaw_evolution.api_token', '<token>')
```

Call `POST /odooclaw_evolution/api/change` with the header `X-OdooClaw-Token` and a JSON body:

```json
{
  "jsonrpc": "2.0",
  "method": "call",
  "params": {
    "action": "propose",
    "name": "Add margin field",
    "kind": "field",
    "level": "n1",
    "target_model": "sale.order",
    "payload": {"model": "sale.order", "name": "x_margin", "ttype": "float"}
  }
}
```

## Batches

A real request usually needs several changes at once (a field, a view that
shows it, an automation). `POST /odooclaw_evolution/api/batch` groups
proposed changes into one unit that is applied once and rolled back once.

```json
{"jsonrpc": "2.0", "params": {"action": "create", "session_key": "telegram:123",
 "name": "Margin feature", "change_ids": [147, 148, 149]}}
```

- `action=create` links the changes (they must exist, be open, and belong to
  no other batch) and returns the batch with its `EVB-####` reference.
- `action=apply` validates every member first, then applies them inside a
  single savepoint: either all artifacts exist afterwards or none does. The
  answer carries the `proof` of each change (field/view/action ids, module
  version and probed rows) and the batch-level `proof` in application order.
- `action=rollback` reverts the whole batch in one call, in reverse order.
  Rolling back an already rolled-back batch is a no-op that answers
  `rolled_back`.
- `action=detail` returns the batch with each change's parsed proof.

A module change cannot share a batch with anything else: installing a module
commits and reloads the registry, so a module batch holds exactly that one
module. The API refuses a mixed batch in `create` and in `apply`.

Module payloads may declare a `probe` so the ledger counts the rows the
install created against the ORM itself:

```json
"probe": {"model": "res.partner", "domain": [["vat", "in", ["A123", "B456"]]]}
```

The count lands in the proof as `rows`; a broken probe is recorded as
`probe_error` and never fails the apply.

When a module breaks the registry, the apply error carries a structured
`failure` block (`module`, `model`, `dependency`, `file`, `line`, `message`)
so the gateway can memorize the attempt and refuse the same module before
the next request reaches Odoo.

## Tests

```bash
odoo -d <test_db> -i odooclaw_evolution --test-enable --test-tags /odooclaw_evolution --stop-after-init
```
