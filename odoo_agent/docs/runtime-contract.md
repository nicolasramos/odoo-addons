# Runtime Contract

The Odoo addon and the external runtime communicate through a small JSON HTTP contract. The runtime is a separate process and should be treated as an untrusted integration client scoped by API key.

## Authentication

The runtime sends its API key through `X-API-Key` or `api_key`.

Odoo resolves the key to exactly one `odoo.agent.runtime`. Every execution/log operation must belong to that runtime.

## Poll response

`GET /api/agent/runtime/poll` returns queued executions:

```json
{
  "status": "ok",
  "executions": [
    {
      "id": 123,
      "name": "Task name",
      "prompt": "Full execution prompt",
      "timeout_seconds": 3600,
      "lease_until": null,
      "agent": {
        "engine": "opencode",
        "cli_command": "opencode run {instruction}",
        "instructions": "Agent rules",
        "skills": [],
        "mcp_servers": []
      }
    }
  ]
}
```

Legacy `tasks` remains only as compatibility fallback.

All datetime values in this API (`lease_until`, `created_at`, timestamps in
logs) are **naive UTC**: `YYYY-MM-DD HH:MM:SS` with no timezone suffix and no
local-time conversion. Compare them against a UTC clock, never against
`datetime.now()` in the server's local timezone.

### Atomic claim with lease

To prevent double-execution when multiple daemons poll the same runtime, use the `claim=true` parameter:

```
POST /api/agent/runtime/poll?claim=true
```

When `claim=true`, the queued executions are claimed by a single guarded `UPDATE`
whose candidate select uses `FOR UPDATE SKIP LOCKED`. Postgres locks the rows
while it evaluates the claim, so two daemons polling at the same time never
receive the same execution twice: only the rows actually claimed are returned.
Each claimed execution moves to `running` and gets a lease of
`lease_until = now + timeout_seconds`. The claimed execution in the response
carries its deadline in the `lease_until` key (naive UTC), so the daemon can
schedule its renewals against the real value instead of guessing with its own
clock.

Omit `claim` and the endpoint keeps returning the plain queued list without
claiming anything (`lease_until` is then `null`), so runtimes already installed
keep working.

Alternatively, claim one specific execution:

```
POST /api/agent/execution/{id}/claim
```

Returns 200 with the new deadline:

```json
{
  "status": "ok",
  "execution_id": 123,
  "new_status": "running",
  "lease_until": "2026-12-07 14:30:00"
}
```

Or 409 (`code: claim_conflict`) when the execution is `running` under a lease
that has not expired yet, or when its state does not allow claiming:
`cancel_requested`, `waiting_input`, `completed`, `failed`, `cancelled`, or a
`running` row with no lease set at all (an execution started through the UI
button, which never took a lease, is not handed out). Claiming again from the
runtime that already holds a live lease is a renewal, not a conflict. A runtime
that does not own the execution is rejected earlier with 403, before the claim
is even attempted.

### Lease renewal

Send heartbeats to extend the lease:

```
POST /api/agent/runtime/heartbeat
```

The heartbeat extends `lease_until` for every `running` execution claimed by the
runtime. Renewal is capped: the lease can never move past
`started_at + 86400` seconds, so a runtime that stops finishing cannot hold an
execution forever. Once the cap is reached the deadline stops advancing and the
execution becomes reclaimable by another daemon of the same runtime.

**When to renew**: before `lease_until`. The deadline travels with the execution
(in the `poll?claim=true` response and in the 200 body of `POST /claim`), so
schedule the heartbeat at an interval clearly shorter than the lease — a common
choice is `timeout_seconds / 3` — and treat a missed deadline as loss of the
claim: stop working on the execution and let the poll/claim cycle decide. Do
not compute the deadline from your own clock; read `lease_until`.

If the runtime stops sending heartbeats the lease expires, and another daemon of
the same runtime can reclaim the execution while it is still `running`. An
execution belongs to one runtime, so a different runtime never claims it.

### States other than `running`

The lease only means something while the execution is `running`:

- The heartbeat renews **only** `running` executions owned by the runtime. In
  any other state it is a no-op.
- The claim rejects every state that is not `queued`, and not `running` with an
  expired lease, with 409 — including `cancel_requested` and `waiting_input`.
- `cancel_requested` is reached from the Cancel button in the UI or from
  `POST /cancel`. Nobody renews its lease and nobody can reclaim the execution:
  it waits for the runtime to acknowledge the cancellation
  (`POST /api/agent/execution/{id}/cancel/ack`) or for a manual close in Odoo.
  The orphan cron (`_cron_mark_stale`) only sweeps `running` rows, so a
  `cancel_requested` execution whose runtime died stays parked until an
  operator closes it.
- `waiting_input` is reserved for runtimes that pause mid-execution; today no
  code path writes it. Its lease semantics would be the same as
  `cancel_requested`: no renewal, no reclaim.

### Status endpoint

Check the current status and lease of an execution:

```
GET /api/agent/execution/{id}/status
```

Returns:

```json
{
  "status": "running",
  "cancel_requested": false,
  "lease_until": "2026-12-07 14:30:00",
  "lease_expired": false
}
```

`lease_until` is naive UTC (see the note under "Poll response"). `lease_expired`
is only ever `true` for `running` rows: a `cancel_requested` execution whose
deadline has passed still reports `lease_expired: false`, because its lease is
not reclaimable — see "States other than `running`".

The runtime can poll this endpoint to detect `cancel_requested` without waiting for the next poll cycle.

## Lifecycle endpoints

| Action | Endpoint |
| --- | --- |
| Claim | `POST /api/agent/execution/{id}/claim` |
| Status | `GET /api/agent/execution/{id}/status` |
| Start | `POST /api/agent/execution/{id}/start` |
| Log | `POST /api/agent/execution/{id}/log` |
| Progress message | `POST /api/agent/execution/{id}/message` |
| Context | `GET /api/agent/execution/{id}/context` |
| Attachment | `GET /api/agent/execution/{id}/attachment/{attachment_id}` |
| Complete | `POST /api/agent/execution/{id}/complete` |
| Fail | `POST /api/agent/execution/{id}/fail` |
| Request cancel | `POST /api/agent/execution/{id}/cancel` |
| Acknowledge cancel | `POST /api/agent/execution/{id}/cancel/ack` |
| Read logs | `GET /api/agent/execution/{id}/logs` |

## Record context

Every execution payload includes a `record` block with the target record data.
Project tasks expose name, description, project, stage, tags, assignees and
attachments. Models that use `odoo.agent.mixin` can add their own fields by
overriding `_agent_context_payload()`.

```json
{
  "res_model": "project.task",
  "res_id": 42,
  "record": {
    "name": "Fix the invoice export",
    "description": "The CSV export misses the tax column.",
    "project": "Billing",
    "stage": "In progress",
    "tags": ["bug"],
    "attachments": [{"id": 7, "name": "trace.txt", "mimetype": "text/plain"}],
    "url": "https://odoo.example.com/web#id=42&model=project.task&view_type=form"
  }
}
```

## Runtime behavior expectations

- Use `prompt` as the primary execution input.
- Use `agent.cli_command` when present.
- Preserve long prompts as one CLI argument or pass them via an explicit file placeholder.
- If the configured CLI is missing, fail the execution.
- Never report fake success when the CLI was not executed.
- Stream useful logs back to Odoo while running.


## Chat execution contract

Chat messages are executed through the same `odoo.agent.execution` lifecycle used by Project tasks.

The main Odoo UI creates these messages from the Project task **Agent Communications** tab. External clients can use `POST /api/agent/{agent_id}/chat`.

When a user sends a chat message, Odoo creates:

- one `odoo.agent.chat.message` with `author_type=user`;
- one queued `odoo.agent.execution` with `source=chat`;
- a link from the message to the execution.

Runtime polling then returns the execution with additional chat context:

```json
{
  "source": "chat",
  "chat_message_id": 10,
  "conversation": [
    {"author_type": "user", "content": "Can you review this?"}
  ]
}
```

When the runtime completes the execution, Odoo creates an agent chat reply from the execution result.

For `source=chat`, runtimes should treat `prompt` as the current user message. They should not prepend the execution `name` or Project task title as the primary task instruction, otherwise short messages like "hello" can be incorrectly interpreted as requests to work on the task title.

The runtime can also send intermediate chat replies with:

```http
POST /api/agent/execution/{id}/message
```

Payload:

```json
{
  "message": "I am checking the logs now."
}
```

## Realtime notifications

The addon publishes Odoo bus notifications with notification type `odoo_agent`.

Events:

| Event | Meaning |
| --- | --- |
| `chat_message_created` | A chat message was created. |
| `chat_message_updated` | A chat message state changed. |
| `execution_updated` | Execution status/result/error changed. |
| `log_created` | Runtime created an execution log. |

Channels use these names:

```text
odoo_agent.agent.{agent_id}
odoo_agent.execution.{execution_id}
odoo_agent.project_task.{project_task_id}
```
