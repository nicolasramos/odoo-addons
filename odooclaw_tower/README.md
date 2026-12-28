# OdooClaw Tower (`odooclaw_tower`)

Embeds the OdooClaw tower, a one-file 3D low-poly office building, inside Odoo Discuss. The building is fed live by the client's own database: there is no demo data, no separate backend and no external service.

## What you see

- Menu **Discuss > La Torre** (`ir.actions.client`, tag `odooclaw_tower`) opens the tower full screen.
- A **Torre** button in the systray opens the same tower in a dialog from any screen.
- Route `/odooclaw/tower` (auth=user) serves `static/tower/torre-odooclaw.html` rendered with the state of the current company and user.
- One office per domain and per installed app, with a live counter from the database. A room with something pending lights up and draws a ring on the floor.
- HUD by plants and rooms, with filters (company, **Solo mío**), **Lo que quema** (the room that needs attention first), day/night switch, and a room detail with counters, first records and chat.
- **Chat with OdooClaw** from the room: the question is posted in the user's private chat with the bot, with a context note carrying the room's real counters, and the answer is read back with `GET /odooclaw/tower/reply`. It needs `mail_bot_odooclaw` and its bot user.
- Bilingual page (Spanish/English); the addon ships `i18n/es.po`.

## How the state is built

- `models/tower_estado.py` defines the room catalogue (`SALAS`) and plants (`PLANTAS`), and `build_state(env, modo=...)` computes the state server-side: apps installed, rooms, counters, levels, detail lists, the priority room (`prioridad`) and attendance.
- `modo` is `empresa` or `mio` (the **Solo mío** filter).
- `odooclaw.tower.snapshot` stores a daily snapshot of each room's main counter per company, so the tower can show deltas against the previous day.
- `/odooclaw/tower/estado` returns the same state as JSON, cached for 30 seconds.
- The result is cached per (database, user, company, mode, config revision) and recalculated when alerts or shortcuts change.

## Routes

| Route | Method | Auth | Purpose |
| --- | --- | --- | --- |
| `/odooclaw/tower` | GET | user | Renders the tower with the live state. `ir.config_parameter` `odooclaw.tower_url` redirects elsewhere when set |
| `/odooclaw/tower/estado` | GET | user | Live state as JSON |
| `/odooclaw/tower/ask` | POST | user | Posts the tower chat question. Requires `X-Tower: 1` and same origin. Answers `{canal, desde}` |
| `/odooclaw/tower/reply` | GET | user | Reads the bot's replies after a message id in the user's own bot chat (`canal`, `despues`) |

## Configuration (administrators)

**Settings > Torre OdooClaw** (`base.group_system` for write; internal users read only):

### Alertas (`odooclaw.tower.alert`)

Each row is one counter of one room: `name` (label), `sala` (room), `clave` (key), `model_id` (model), `domain` (Odoo domain), `level` (`alerta`, `cola`, `info`), `days`, `threshold`, `sequence`, `active`, `company_id` (empty = every company). **Probar ahora** evaluates the alert without saving and writes `last_value`, `last_error`, `last_run`, `last_duration_ms`.

- Domain placeholders: `$today`, `$now`, `$now7`, `$minus30`, `$days`, `$threshold`.
- Defaults are seeded idempotently at install (`_seed_defaults`).
- A room with rows uses only its active rows; if all its rows are off, the room shows no counters. A room without rows keeps the built-in signals from `SALAS`.
- Duplicate (`sala`, `clave`, `company_id`) and invalid domains are rejected by constraints.

### Accesos directos (`odooclaw.tower.shortcut`)

The destination of the **Ir a ...** button of a room: `name` (button text), `sala`, `model_name`, `domain`, `view` (`list`, `kanban`, `form`), `sequence`, `active`, `company_id`. One shortcut per catalogued room is seeded with the parent view of its app (`ATAJO_POR_DEFECTO`), for example `project.project` for Proyectos and `crm.lead` in kanban for Oportunidades. Clicking the button raises `tower_open_list` and the Odoo client opens that list with that filter.

## System parameters

- `odooclaw.tower_url`: redirects `/odooclaw/tower` to another host (for example a staging tower).
- `odooclaw.tower_nucleo`: model name shown at the building's core (default `agente-odoo`).

## Compatibility, install and tests

- Branches 16.0, 17.0, 18.0, 19.0 and 20.0; module versions are `YY.0.1.0.x`.
- Depends on `mail` and `web`. No extra backend; the chat needs `mail_bot_odooclaw`.
- Install in an addons path and run:

```bash
odoo-bin -d <database> -i odooclaw_tower --stop-after-init
```

- Tests (`odoo-addons` suite): state from this database, levels and priority, plant prefixes, deltas against yesterday's snapshot, chat body escaping, menu under Discuss, tower route, seeded alerts, disabled alert leaving the state, custom alert level and toggle, seeded and editable shortcut.
- The tower HTML is a self-contained file. Regenerate it with the `odooclaw-tower` skill and copy it over `static/tower/torre-odooclaw.html`.
