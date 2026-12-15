# Configure and Invoke an A2A Agent

This guide publishes one Cognition agent through A2A 1.0, configures its Agent
Card, and sends a message through the JSON-RPC endpoint.

For the implementation model and design boundaries, start with
[A2A in Cognition](../concepts/a2a/index.md).

## 1. Enable A2A

Cognition enables inbound A2A routes by default. Set
`COGNITION_A2A_ENABLED=false` to disable them. Each Agent also needs
`a2a.exposed: true`. Check that the runtime has an admitted
[provider binding](configuration.md#provider-bindings) before sending work.

The API examples represent requests **after** trusted ingress has verified
the caller and injected the account scope. To reproduce them on a trusted
local server, set `COGNITION_SCOPING_ENABLED=true` and
`COGNITION_SCOPE_KEYS='["account"]'` and provision the Agent and provider in
the `acme` account. For the unscoped [quick start](getting-started.md), omit
the scope headers and keep the Agent and provider in the empty scope.

## 2. Configure the agent

All agent-level A2A settings live under `a2a`. `display_name` and `description`
remain at the root because they are general agent presentation fields.

```yaml
# .cognition/agents/document-agent.yaml
name: document-agent
display_name: Document Intelligence
description: Analyzes business documents.
mode: primary
a2a:
  exposed: true
  public_interface_url: https://agents.example.com/document-intelligence/a2a
  default_input_modes: [text/plain, application/json]
  default_output_modes: [text/plain, application/json]
  skills:
    - id: document-analysis
      name: Document Analysis
      description: Extracts and summarizes PDF documents.
      tags: [documents, pdf, extraction]
      examples:
        - Summarize the attached contract.
      input_modes: [application/pdf]
      output_modes: [text/plain, application/json]
system_prompt: |
  Analyze documents using the tools and policies available to you.
```

The same definition can be created through the API:

```bash
curl -X POST http://localhost:8000/agents \
  -H 'Content-Type: application/json' \
  -H 'X-Cognition-Scope-Account: acme' \
  --data @- <<'JSON'
{
  "name": "document-agent",
  "display_name": "Document Intelligence",
  "description": "Analyzes business documents.",
  "mode": "primary",
  "system_prompt": "Analyze documents using the tools and policies available to you.",
  "a2a": {
    "exposed": true,
    "public_interface_url": "https://agents.example.com/document-intelligence/a2a",
    "default_input_modes": ["text/plain", "application/json"],
    "default_output_modes": ["text/plain", "application/json"],
    "skills": [
      {
        "id": "document-analysis",
        "name": "Document Analysis",
        "description": "Extracts and summarizes PDF documents.",
        "tags": ["documents", "pdf", "extraction"],
        "examples": ["Summarize the attached contract."],
        "input_modes": ["application/pdf"],
        "output_modes": ["text/plain", "application/json"]
      }
    ]
  }
}
JSON
```

Use [Agent Cards and Public Skills](../concepts/a2a/agent-cards.md) to choose
accurate media modes and keep public capabilities separate from runtime skills.
The exact field contract is listed in the
[API Reference](api-reference.md#post-agents).

## 3. Configure authentication discovery

If a gateway protects the public endpoint, configure canonical A2A ProtoJSON:

```bash
COGNITION_A2A_SECURITY_SCHEMES='{"oauth2":{"oauth2SecurityScheme":{"flows":{"clientCredentials":{"tokenUrl":"https://auth.example.com/oauth/token","scopes":{"a2a.invoke":"Invoke the agent"}}}}}}'
COGNITION_A2A_SECURITY_REQUIREMENTS='[{"schemes":{"oauth2":{}}}]'
```

Cognition publishes this metadata; the gateway must enforce the matching
authentication policy. See [Security and Scoping](../concepts/a2a/security-and-scoping.md)
before exposing an agent publicly.

## 4. Retrieve the Agent Card

Use the same trusted scope used when the agent was created:

```bash
curl \
  -H 'X-Cognition-Scope-Account: acme' \
  http://localhost:8000/a2a/document-agent/.well-known/agent-card.json
```

Confirm that the response advertises the expected public name, interface URL,
MIME modes, skills, and authentication requirements.

## 5. Send a message

```bash
curl -X POST http://localhost:8000/a2a/document-agent \
  -H 'Content-Type: application/json' \
  -H 'A2A-Version: 1.0' \
  -H 'X-Cognition-Scope-Account: acme' \
  --data @- <<'JSON'
{
  "jsonrpc": "2.0",
  "id": "request-1",
  "method": "SendMessage",
  "params": {
    "message": {
      "messageId": "message-1",
      "role": "ROLE_USER",
      "parts": [
        {
          "text": "Summarize this document.",
          "mediaType": "text/plain",
          "metadata": {"responseMediaType": "application/json"}
        },
        {"data": {"priority": 3}, "mediaType": "application/json"},
        {"url": "https://files.example.com/contract.pdf", "filename": "contract.pdf", "mediaType": "application/pdf"}
      ]
    }
  }
}
JSON
```

Check the JSON-RPC envelope for `error` even on HTTP `200`. Use
`Content-Type: application/json` and `A2A-Version: 1.0`. A numeric patch such
as `1.0.1` negotiates to `1.0`. Unsupported versions return `-32009` and
unsupported media types return `-32005`.

For a task response, save `result.task.id` and `result.task.contextId`.
`GetTask` takes `{"id":"<task-id>"}` as its params and returns the task
directly in `result`. Compare [the response shapes](api-reference.md#a2a-protocol)
before extracting status or timestamps.

See [Message Parts and Artifacts](../concepts/a2a/message-parts.md) before
accepting files or remote references. URL Parts are stored as references and are
not downloaded automatically. Part and Message metadata are preserved as
untrusted application context; they never override Cognition scope or policy.

## 6. Stream a response

For a new turn, use `method: SendStreamingMessage` with a fresh `messageId`.
Reuse an ID only to retry the same delivery. The response is an
A2A JSON-RPC event stream containing ordered task, status, message, and artifact
updates. Use `SubscribeToTask` to reconnect to an existing non-terminal task.

See [Tasks and Streaming](../concepts/a2a/tasks-and-streaming.md) for durable
identity, continuation, cancellation, and replay behavior.

### Durability and resource controls

Cognition coalesces model tokens into bounded artifact updates. Each update is
persisted before it is emitted, so a disconnected subscriber can replay ordered
updates through `SubscribeToTask`; disconnecting does not cancel execution.
Tune the deployment without changing Agent Cards:

| Environment variable | Default | Purpose |
|---|---:|---|
| `COGNITION_A2A_MAX_PARTS` | `64` | Maximum Parts in one inbound message |
| `COGNITION_A2A_MAX_MESSAGE_BYTES` | `16777216` | Aggregate decoded inbound bytes |
| `COGNITION_A2A_MAX_TEXT_PART_BYTES` | `2097152` | Maximum UTF-8 bytes in one text Part |
| `COGNITION_A2A_MAX_DATA_PART_BYTES` | `2097152` | Maximum canonical JSON bytes in one data Part |
| `COGNITION_A2A_MAX_RAW_PART_BYTES` | `10485760` | Maximum decoded bytes in one raw Part |
| `COGNITION_A2A_MAX_OUTPUT_ARTIFACTS` | `100` | Maximum distinct artifacts per execution |
| `COGNITION_A2A_MAX_OUTPUT_BYTES` | `16777216` | Aggregate output limit per execution |
| `COGNITION_A2A_STREAM_CHUNK_BYTES` | `4096` | Target size for durable text chunks |
| `COGNITION_A2A_STREAM_FLUSH_INTERVAL_SECONDS` | `0.25` | Maximum active-stream coalescing interval |
| `COGNITION_A2A_TERMINAL_TASK_TTL_SECONDS` | `0` | Terminal task retention; zero disables deletion |
| `COGNITION_A2A_CLEANUP_INTERVAL_SECONDS` | `3600` | Minimum cleanup interval per active agent/scope |
| `COGNITION_A2A_CLEANUP_BATCH_SIZE` | `100` | Maximum tasks removed per cleanup pass |
| `COGNITION_A2A_CLEANUP_GRACE_SECONDS` | `300` | Additional terminal-state safety window |

Cleanup runs opportunistically for exact agent/scope namespaces receiving A2A
traffic. It never deletes active tasks or unrelated data in a shared context.
After a retained task is deleted, its former message-id idempotency key may be
used for a new task.

## 7. Verify isolation

Before deployment, repeat discovery and task/artifact reads with a different
scope and verify that Cognition returns not found or an empty scoped collection.
Use the same authorized scope for creation, discovery, invocation,
continuation, listing, subscription, and cancellation.

## Troubleshooting

| Symptom | Check |
|---|---|
| Agent Card returns `404` | Confirm `a2a.exposed: true`, an eligible `primary` or `all` mode, visibility, and the exact scope headers. |
| Card advertises a private URL | Set `a2a.public_interface_url` to the externally routed JSON-RPC endpoint. |
| Media type is rejected | Confirm valid MIME syntax and that the card or selected public skill advertises the format. |
| Raw Part is rejected | Check `COGNITION_A2A_MAX_RAW_PART_BYTES` and base64 validity. |
| Retry returns invalid parameters | A `messageId` was reused with execution-relevant content that differs from the original request. |
| URL content is not available | URL Parts are references; provide an explicit authorized retrieval tool if remote fetching is required. |
| Authentication metadata is missing | Configure both security environment values and restart Cognition so startup validation runs. |

For complete JSON-RPC requests, responses, headers, and errors, see the
[A2A API Reference](api-reference.md#a2a-protocol).

## Conformance testing

Cognition validates the A2A adapter against the official
[`a2aproject/a2a-tck`](https://github.com/a2aproject/a2a-tck) at the revision
pinned in `.github/workflows/a2a-conformance.yml`. The official TCK checkout is
not patched. Transport selection is driven by the deterministic fixture's Agent
Card, as recommended by the TCK, instead of forcing a transport on the command
line.

CI runs the `MUST` suite on ordinary pull requests and the full suite on
PRs from `release/*`, pre-release checks and releases. The fixture uses
Cognition's Python 3.12 environment. The official TCK runs in a separate
Python 3.15 environment with its upstream lockfile. This change leaves
Cognition's supported runtime versions unchanged.

The GitHub summary and the release archive separate passed, failed, skipped,
untested and manual requirements. The TCK counts untested requirements in
the automated score and excludes skipped and manual checks. A successful run
can therefore score below 100%. Compare scores only for the same suite and
scoring rules. Review the listed manual checks against the target deployment.
Compatibility findings are advisory. Missing or invalid evidence fails CI.

Each failed requirement receives a Cognition assessment in the manifest and
explanation. A finding is classified as an upstream harness defect only for an
explicit requirement and pinned TCK revision with a documented protocol
conflict and upstream issue. Every other new failure is marked unassessed and
requires Cognition-owner review; the reporting workflow does not automatically
waive it.

The system under test is `tests/support/a2a_tck_sut.py`, a deterministic,
test-only Cognition agent definition. It exercises Cognition's real Agent Card,
JSON-RPC, persistence, task lifecycle, artifact, and streaming paths without
introducing model-provider or OAuth-gateway availability into protocol
conformance. Exploratory production-agent runs remain outside repeatable
release reporting. The deterministic fixture is never mounted in the
production application.

Each run produces a versioned evidence archive containing the official HTML,
JSON, and JUnit reports, a redacted fixture log, a machine-readable manifest,
and `COGNITION-EXPLANATION.md`. Cognition's optional SendMessage idempotency
extension remains enabled and independently tested in production code; only
the deterministic TCK fixture disables it because official scenarios reuse
message IDs as test data.

## Optional discovery metadata

Use `a2a.discovery_extensions` on a builder-managed agent to publish data on its
Agent Card. For example:

```yaml
a2a:
  exposed: true
  discovery_extensions:
    - uri: https://example.org/extensions/languages/v1
      params:
        languages: [en, fr]
```

Use a unique absolute HTTP(S) identifier for each extension and public JSON
values for its parameters. Cognition advertises each as optional. Reading the
card requires no extension negotiation. Request handlers and authentication
retain their existing behavior. Omit the list or pass an empty list to remove
these declarations when replacing the agent's A2A configuration.

## Delegate a task to a peer

Enable `COGNITION_OUTBOUND_A2A_ENABLED=true` and configure a verified
`api_client_id` scope key. For this example, the trusted gateway maps the
caller to `report-service`. Restrict network egress to approved peer origins
or use `COGNITION_OUTBOUND_A2A_GATEWAY_URL` to enforce destination policy.
Add the following to the document Agent configuration.

```yaml
a2a:
  exposed: true
  outbound_peer:
    enabled: true
    allowed_api_clients: [report-service]
```

Omitting `allowed_api_clients` allows any caller already authorized for the
Agent. An empty list denies everyone. Blocking or excluding `a2a_peer_send`
also removes the extension from discovery. The operator switch, Agent grant
and caller permission must still apply on continuation.

Send the following request to `/a2a/document-agent` with the headers from
step 5 and `A2A-Extensions: https://cognicellai.com/extensions/outbound-peer/v1`.
Use your own reachable peer URL. The host binds the destination to the task.
The model chooses the message content.

```json
{
  "jsonrpc": "2.0", "id": "start", "method": "SendMessage",
  "params": {"message": {
    "messageId": "report-1", "role": "ROLE_USER",
    "metadata": {
      "https://cognicellai.com/extensions/outbound-peer/v1": {
        "url": "https://reports.example.com/a2a"
      }
    },
    "parts": [{"text": "Use a2a_peer_send to request the quarterly report."}]
  }}
}
```

Read `result.task.status`. If the state is `TASK_STATE_AUTH_REQUIRED`,
complete approval at the peer, then send a new message to the same local
Agent. Substitute the returned `result.task.id` and `result.task.contextId`.
Use a new message ID for each new answer.

```json
{
  "jsonrpc": "2.0", "id": "resume", "method": "SendMessage",
  "params": {"message": {
    "messageId": "report-2", "role": "ROLE_USER",
    "taskId": "local-task-id", "contextId": "local-context-id",
    "parts": [{"text": "Check approval"}]
  }}
}
```

Authorization continuations poll the original peer task. For
`TASK_STATE_INPUT_REQUIRED`, read the status message before responding.

| Status message | Action |
| --- | --- |
| Peer requires input | Reply with the answer. Cognition forwards it to the peer task with a new, stable message ID. |
| Peer is still working | Continue the same local task to refresh its state after the polling budget expires. |
| Delivery is uncertain | Check the peer before taking another action. A continuation can check an existing peer task. Without a task ID, reconcile externally and cancel the local task, or use the explicit retry described below when offered. |

To inspect the final result, send `GetTask` with `params.id` set to the local
task ID. Read `result.status.state` and `result.artifacts`. Start unrelated
work in another context while this one is paused. Canceling a local task
does not undo a message already sent to a peer.

Enable `COGNITION_OUTBOUND_A2A_PEER_IDEMPOTENT_MESSAGE_ID` only when every
reachable peer guarantees deduplication. In that case, replying exactly
`retry` after an uncertain initial send repeats the original message ID.
An inbound metadata flag cannot grant this permission. Exact replays recover
the stored result. Reusing the same tool call ID for different content or a
different peer within one task fails. Task deletion and session retention
remove the associated peer records.

Embedded hosts supply a stable `task_id`, `session_id`, thread and scope in
`CognitionContext`. Custom transports can implement `send_input` with the
`send_message` arguments plus `external_task_id` and `external_context_id`.
Without that method, a peer request for input returns an explicit unsupported
tool result.

## Authenticated outbound peer discovery

A deployment can install a Python package that registers a factory under the
`cognition.outbound_peer` entry point and select it with
`COGNITION_OUTBOUND_A2A_MIDDLEWARE`. For a run with a bound outbound peer,
Cognition calls the factory with the invocation context, governed send tool and
denied tool names. Return a fresh middleware instance for this invocation, or
`None` to decline. Existing deployments can leave the setting unset.

The context's outbound transport exposes `get_extended_agent_card`. It returns
the unverified card and SHA-256 digest of the exact request bytes. The adapter
verifies the peer identity, caller and response binding before presenting
actions. Actions delegate through the existing peer tool so its limits and
continuation handling apply. The host binds the destination through the
authorized A2A peer extension.

Installed middleware compatible with command-backed MicroVM file tools may
declare `requires_bounded_files = False`. Every custom instance must explicitly
opt in. Agent permissions, execution approvals and child file policy still
select the bounded transport when required.
