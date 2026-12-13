# Odoo 20 test environment (NRA-6289)

Reproducible local environment to install and test the 14 OdooClaw modules
against Odoo 20. It replicates what the `Odoo 20 Tests` CI workflow does, on
any Docker host (the reference run for this issue was on the N100 at
192.168.1.14, without touching the other services running there).

Everything is namespaced `nra6289`: compose project, volumes and (optionally)
containers. No existing container, network or port is reused.

## Facts

- Database name: **`nra6289`** (clean install, `--without-demo`).
- Test suite database: **`nra6289_test`** (second clean database, install +
  tests in one shot, like CI).
- Published port: **28069** (host) → 8069 (container), Odoo web/JSON-RPC.
- Images: `odoo:20.0` and `postgres:16-alpine`.
- Addons: this repository (branch `20.0`) plus `helpdesk_mgmt` and
  `document_page` from the OCA `helpdesk` and `knowledge` repositories,
  branch `20.0`.

## Commands

Run them in order. `NRA6289_HOME` points at the host directory that holds the
three addons clones; the commands below use `~/nra6289`.

```bash
# 1. Clone the addons (host side). Shallow clones are enough.
export NRA6289_HOME=~/nra6289
mkdir -p "$NRA6289_HOME"
git clone --branch 20.0 --depth 1 https://github.com/nicolasramos/odoo-addons.git "$NRA6289_HOME/odoo-addons"
git clone --branch 20.0 --depth 1 https://github.com/OCA/helpdesk.git "$NRA6289_HOME/oca-helpdesk"
git clone --branch 20.0 --depth 1 https://github.com/OCA/knowledge.git "$NRA6289_HOME/oca-knowledge"

# 2. Start the database and wait for it to be healthy.
cd "$NRA6289_HOME/odoo-addons/tools/odoo20"
docker compose up -d db
docker compose exec db sh -c 'until pg_isready -U odoo; do sleep 1; done'

# 3. Clean install of the 14 modules into database `nra6289`.
MODULES=odooclaw_mcp,odooclaw_evolution,mail_bot_odooclaw,mail_bot_odooclaw_account,mail_bot_odooclaw_crm,mail_bot_odooclaw_expense,mail_bot_odooclaw_fleet,mail_bot_odooclaw_helpdesk,mail_bot_odooclaw_hr,mail_bot_odooclaw_knowledge,mail_bot_odooclaw_project,mail_bot_odooclaw_purchase,mail_bot_odooclaw_sale,mail_bot_odooclaw_stock
docker compose run --rm odoo odoo \
  --addons-path=/mnt/addons-odooclaw,/mnt/addons-helpdesk,/mnt/addons-knowledge \
  -d nra6289 \
  -i "$MODULES" \
  --stop-after-init --without-demo 2>&1 | tee install-nra6289.log

# 4. Verify the install: the log must end with "Modules loaded" and contain
#    no ERROR/CRITICAL lines, and the 14 rows must be installed.
grep -cE "ERROR|CRITICAL" install-nra6289.log   # must print 0
NAMES=$(echo "$MODULES" | sed "s/,/','/g")
docker compose exec db psql -U odoo -d nra6289 -tAc \
  "SELECT count(*) FROM ir_module_module WHERE state='installed' AND name IN ('$NAMES');"
#    must print 14

# 5. Test suite into a second clean database `nra6289_test` (install + tests
#    in one shot, same as CI). Expect at least the 19.0 baseline of 210 tests
#    with 0 failures and 0 errors.
TAGS=/odooclaw_mcp,/odooclaw_evolution,/mail_bot_odooclaw,/mail_bot_odooclaw_account,/mail_bot_odooclaw_crm,/mail_bot_odooclaw_expense,/mail_bot_odooclaw_fleet,/mail_bot_odooclaw_helpdesk,/mail_bot_odooclaw_hr,/mail_bot_odooclaw_knowledge,/mail_bot_odooclaw_project,/mail_bot_odooclaw_purchase,/mail_bot_odooclaw_sale,/mail_bot_odooclaw_stock
docker compose run --rm odoo odoo \
  --addons-path=/mnt/addons-odooclaw,/mnt/addons-helpdesk,/mnt/addons-knowledge \
  -d nra6289_test \
  -i "$MODULES" \
  --test-enable --test-tags="$TAGS" \
  --stop-after-init --without-demo --log-level=test 2>&1 | tee tests-nra6289_test.log

# 6. Server mode (for gateway round trips and manual checks). The compose
#    file already carries the server command against database `nra6289`.
docker compose up -d odoo
#    Odoo listens on http://<host>:28069 (XML-RPC and /web/dataset/call_kw).

# 7. Tear down everything, volumes included, to reproduce from scratch
#    (both databases live inside the PostgreSQL volume).
docker compose down -v --remove-orphans
```

## Notes

- `account_dynamic_rules` is deliberately not installed: it is out of scope
  for the 20.0 port (phantom dependency on a module that does not exist in
  the Odoo core; tracked separately).
- The steps above are the ones NRA-6289 acceptance criteria reference:
  step 3–4 = clean install, step 5 = test suite, step 6 = gateway target.
