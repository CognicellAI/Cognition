# Sessions & Messages

A **session** is the unit of conversation in Cognition. It owns a LangGraph thread, binds to a specific agent, carries optional builder-authorized runtime scope, and persists across restarts when backed by durable storage. Every message sent to a session creates a **run** and streams that run back over Server-Sent Events (SSE).

---

## Session Lifecycle

```
POST /sessions                →  Session created (status: idle)
    │
POST /sessions/{id}/messages  →  User message persisted, run starts (status: active)
    │                              (token events, tool calls, tool results, ...)
    │                              run.done event → session returns to idle
    │                              done event → assistant message persisted
    │
POST /sessions/{id}/resume    →  Continue a waiting_for_approval run
    │
POST /sessions/{id}/abort     →  In-progress run cancelled gracefully
    │
DELETE /sessions/{id}         →  Session and all messages deleted
```

Sessions start with `status: idle`. `active` means a run is currently executing. A successful run transitions the run to `done` and the session back to `idle`, so follow-up messages reuse the same `thread_id`. Terminal session states such as `aborted`, `failed`, `done`, and `expired` do not accept new messages.

---

## Session Model

Defined in `server/app/models.py:Session`:

| Field | Type | Description |
|---|---|---|
| `id` | `str` (UUID) | Unique session identifier |
| `thread_id` | `str` (UUID) | LangGraph checkpoint thread ID; one-to-one with the reusable conversation session |
| `title` | `str` | Human-readable session name |
| `status` | `SessionStatus` | `idle`, `active`, `waiting_for_approval`, `aborted`, `failed`, `done`, `expired`, or legacy aliases |
| `agent_name` | `str` | Required name of a provisioned Agent in this scope |
| `config` | `SessionConfig` | Per-session LLM overrides (provider, model, temperature) |
| `scopes` | `dict[str, str]` | Builder-defined scope key-value pairs (e.g. `{"user": "alice", "project": "proj-123"}`) |
| `metadata` | `dict[str, str]` | Arbitrary builder-defined correlation metadata |
| `created_at` | `datetime` | Creation timestamp |
| `updated_at` | `datetime` | Last-modified timestamp |
| `message_count` | `int` | Running count of messages in the session |
| `workspace_path` | `str` | Absolute path to the agent's workspace |

### Creating a Session

Provision a `primary` or `all` Agent first. The [quick start](../guides/getting-started.md)
creates `hello`. Every new session requires an explicit `agent_name` visible
in the same trusted scope. You can attach flat string metadata for correlation.

```bash
curl -fsS http://localhost:8000/sessions \
  -H "Content-Type: application/json" \
  -d '{
    "title": "PR review session",
    "agent_name": "hello",
    "metadata": {
      "workflow_id": "pr-review",
      "repository": "myorg/myrepo",
      "pr_number": "42"
    }
  }'
```

### Per-Session LLM Override

Use the [Agent's provider binding](../guides/configuration.md#session-config-guidance)
for a stable model selection. To adjust a generation parameter for this session,
patch its configuration. An explicit Agent temperature takes precedence.

```bash
curl -X PATCH http://localhost:8000/sessions/{id} \
  -H "Content-Type: application/json" \
  -d '{"config": {"temperature": 0.2}}'
```

### Session Metadata

Builders can attach arbitrary flat string metadata to a session at creation time or replace it later with `PATCH /sessions/{id}`. Cognition does not interpret these values; they are intended for correlation with external systems such as workflow engines, repositories, tickets, or billing units.

Example patch:

```bash
curl -X PATCH http://localhost:8000/sessions/{id} \
  -H "Content-Type: application/json" \
  -d '{
    "metadata": {
      "workflow_id": "pr-review",
      "repository": "myorg/myrepo",
      "pr_number": "42"
    }
  }'
```

### Filtering Sessions by Metadata

`GET /sessions` accepts query parameters of the form `metadata.<key>=<value>`.

Examples:

```bash
# Find sessions for a repository
curl "http://localhost:8000/sessions?metadata.repository=myorg/myrepo"

# Find a specific orchestration target
curl "http://localhost:8000/sessions?metadata.repository=myorg/myrepo&metadata.pr_number=42"
```

All supplied metadata predicates must match for a session to be returned.

---

## Message Model

Defined in `server/app/models.py:Message`:

| Field | Type | Description |
|---|---|---|
| `id` | `str` (UUID) | Unique message identifier |
| `session_id` | `str` | Parent session |
| `role` | `str` | `user`, `assistant`, `system`, or `tool` |
| `content` | `str` | Message text |
| `tool_calls` | `list[ToolCall]` | Tool invocations made by this assistant turn |
| `tool_call_id` | `str \| None` | For `tool` role messages, the call this responds to |
| `token_count` | `int \| None` | Legacy nullable per-message token field; final assistant messages no longer receive run-level token totals |
| `model_used` | `str \| None` | Model that produced this message |
| `parent_id` | `str \| None` | Parent message for threaded structure |
| `created_at` | `datetime` | Creation timestamp |

### Persistence Model

Cognition stores conversation history in two related forms:

1. **LangGraph checkpoint state** — the authoritative runtime state for a thread. This is what the agent relies on to resume, continue multi-step execution, and survive reconnects or restarts.
2. **Messages table** — a read-optimized projection used by the REST API for pagination, timestamps, token/model metadata, and per-message lookups.

Normal writes still happen in two stages:

1. **User message** — Written to the `StorageBackend` immediately when `POST /sessions/{id}/messages` is called, before the agent starts.
2. **Assistant message** — Accumulated as `token` events stream in. Written to the `StorageBackend` when the `done` event fires.

The important contract is that the checkpoint is authoritative and the messages table is derived. If a projection write is missed or becomes inconsistent, Cognition can rebuild the API-facing message projection from checkpoint state for that session/thread.

This gives Cognition a recovery path for cases like interrupted writes, projection drift, or future maintenance/migration tasks, while still preserving a query-friendly messages API.

---

## SSE Streaming

Cognition uses [Server-Sent Events](https://html.spec.whatwg.org/multipage/server-sent-events.html) for streaming. Every call to `POST /sessions/{id}/messages` returns a `text/event-stream` response.

### Wire Format

Each event follows the SSE protocol:

```
id: 42
event: token
data: {"content": "Here"}

id: 43
event: token
data: {"content": " is"}

id: 44
event: done
data: {"assistant_data": {...}}

```

### Event Types

All event types are defined in `server/app/agent/runtime.py` and serialized to SSE via `server/app/api/sse.py:EventBuilder`:

| Event | `event:` field | Key `data` fields | Description |
|---|---|---|---|
| Token | `token` | `content: str` | A single LLM output token |
| Tool call | `tool_call` | `name: str`, `args: dict`, `id: str` | Agent invoking a tool |
| Tool result | `tool_result` | `tool_call_id: str`, `output: str`, `exit_code: int` | Tool execution result |
| Planning | `planning` | `todos: list[str]` | Agent creating a task plan |
| Step complete | `step_complete` | `step_number: int`, `total_steps: int`, `description: str` | A plan step finished |
| Delegation | `delegation` | `target_agent: str`, `task: str` | Primary agent delegating to a subagent |
| Status | `status` | `status: "thinking" \| "idle"` | Agent status change |
| Usage | `usage` | `status`, `source`, nullable token fields, `model_calls`, `provider`, `model` | Provider-reported usage accounting |
| Error | `error` | `message: str`, `code: str` | Recoverable error |
| Done | `done` | `assistant_data: dict` | Stream complete; contains the full assistant message |

### Reading an SSE Stream

```bash
# -N disables curl buffering so tokens appear as they arrive
curl -N -X POST http://localhost:8000/sessions/${SESSION}/messages \
  -H "Content-Type: application/json" \
  -d '{"content": "List the files in this directory."}'
```

See the [Python and TypeScript examples](../guides/getting-started.md#read-the-stream-in-your-application)
for reading the event name and JSON data together, including interruptions
and stream errors.

### Async Completion Callback

If you do not want to keep the SSE connection open until the run completes, you can provide `callback_url` in `POST /sessions/{id}/messages`. Cognition will still stream SSE to the caller, but it will also send a best-effort `POST` to the callback URL when the run finishes.

Callbacks are denied by default. Operators must approve exact HTTPS origins with
`COGNITION_CALLBACK_ALLOWED_ORIGINS`; Cognition rejects unapproved origins,
non-HTTPS URLs, userinfo, fragments, and malformed ports before model execution
starts.

Example:

```bash
curl -X POST http://localhost:8000/sessions/{id}/messages \
  -H "Content-Type: application/json" \
  -d '{
    "content": "Review this PR and summarize the key risks.",
    "callback_url": "https://example.com/cognition-callback"
  }'
```

Completion payload shape:

```json
{
  "session_id": "sess_abc123",
  "message_id": "msg_xyz",
  "status": "done",
  "output": "The review has been posted to the PR.",
  "token_usage": { "input": 1840, "output": 412 },
  "model_used": "claude-3-5-sonnet",
  "completed_at": "2026-03-21T12:34:56Z"
}
```

The callback `status: "done"` describes the completed run. The session remains
available for follow-up messages unless it has been explicitly aborted,
failed, expired, or deleted.

Current behavior notes:
- delivery is best-effort and logged on failure
- retries, signatures, and persistent delivery tracking are not yet implemented

---

## Reconnection

Use the [run event stream](../guides/api-reference.md#runs-and-events)
to recover retained events after a disconnect. Find the run with
`GET /sessions/{session_id}/runs`, then request
`GET /sessions/{session_id}/runs/{run_id}/events/stream`. Save each
`runtime_event` ID and send it as `Last-Event-ID` to continue **after** that
sequence at the same visibility.

Native message streams have a separate in-memory event buffer. Their event IDs
are local to the stream. Repeating a message POST can start another run. Read
message history to recover the completed answer.

### Heartbeat

The server sends a keepalive comment every 15 seconds (configurable via `COGNITION_SSE_HEARTBEAT_INTERVAL_SECONDS`):

```
:heartbeat

```

This prevents proxies and load balancers from closing idle SSE connections. The comment is invisible to application-level event handlers.

See [SSE streaming settings](../guides/configuration.md#sse-streaming) for
the heartbeat setting and in-memory buffer size.

---

## Message Pagination

`GET /sessions/{id}/messages` returns messages in reverse-chronological order with offset-based pagination:

```bash
# First page (most recent 50)
curl "http://localhost:8000/sessions/${SESSION}/messages"

# Second page
curl "http://localhost:8000/sessions/${SESSION}/messages?limit=50&offset=50"
```

Response:

```json
{
  "messages": [],
  "total": 0,
  "has_more": false
}
```

---

## Abort

`POST /sessions/{id}/abort` cancels any in-progress agent operation. If a run is active, Cognition marks that run `aborted`, moves the session to terminal `aborted`, and releases any registered sandbox resources. A no-op abort on an idle session does not close the session.

```bash
curl -X POST http://localhost:8000/sessions/${SESSION}/abort
```

Response:

```json
{"success": true, "message": "Operation aborted"}
```

Abort is implemented via a thread-ID-based cancellation set in `DeepAgentRuntime`. On the next event-processing iteration, the runtime detects the abort flag and exits the stream loop cleanly.
