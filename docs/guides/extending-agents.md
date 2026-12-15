# Extending Agents

Choose where to configure each capability based on who controls it.

| Capability | Where to configure it |
| --- | --- |
| Memory | Paths in the Agent's `memory` list |
| Skills | Workspace directories with `SKILL.md` |
| Agents | Scoped `/agents` API or deployment-owned files under `.cognition/agents/` |
| Middleware | Supported names and options in the Agent definition |
| External tools | Agent-owned remote MCP servers and deployment bindings |
| A2A exposure | `a2a.exposed` on an eligible Agent |
| Model access | Provider configuration and a matching operator grant |

## 1. Memory (AGENTS.md)

Place an `AGENTS.md` file in the Agent's workspace and include its path in the Agent's `memory` list.

Use memory for:
- Project-specific rules and conventions
- Architecture decisions
- Code style guidelines
- Workflow instructions

```markdown
# My Project

This is a Django REST API. All models live in `myapp/models/`.
Use Python 3.11 type hints everywhere. Tests run with pytest.
The database is PostgreSQL — never use SQLite in tests.

## Conventions
- Prefer `select_related` over multiple queries
- All API views inherit from `BaseAPIView`
- Migrations must be reviewed before merging
```

In an Agent definition, list paths visible in the workspace.

```yaml
name: reviewer
mode: primary
system_prompt: Review changes and report the tests that cover them.
memory:
  - AGENTS.md
  - docs/architecture.md
```

---

## 2. Skills (SKILL.md)

Skills are modular instruction sets for domain-specific tasks. The agent sees a skill's name and description and loads the full content only when it is relevant to the current task (progressive disclosure).

### Install a Skill in the workspace

Mount a directory under `<sandbox workspace>/skills/` before the run.
For example, create these two files in the workspace visible to the Agent.

```text
skills/
  review-changes/
    SKILL.md
    references/
      checklist.md
```

### SKILL.md Format

```markdown
---
name: review-changes
description: Review a proposed change against the project checklist.
---

Read references/checklist.md before reviewing the diff.
Report the affected behavior and the tests that exercise it.
```

Put the checklist in `references/checklist.md`. Keep any scripts and
supporting files in the same Skill directory. The builder supplies the
workspace and controls access to it. Cognition passes the
[configured workspace](configuration.md#workspace) Skills directory to
Deep Agents. The Agent API has no top-level `skills` field.

Use [`a2a.skills`](../concepts/a2a/agent-cards.md) to describe public
capabilities for discovery. A card entry alone does not install a Skill.

---

## 3. Custom Agents

Place deployment-owned definitions in `.cognition/agents/` as Markdown or YAML files. The server loads them at startup. File definitions can be visible across scopes. Provision scope-specific Agents through the [Agents API](api-reference.md#agents).

### Markdown Format

The filename (without extension) becomes the agent name. The YAML frontmatter provides fields; the Markdown body becomes the system prompt.

```markdown
---
# .cognition/agents/security-auditor.md
mode: subagent
description: Audits code for security vulnerabilities and reports findings with severity ratings
config:
  model: gpt-4o
  temperature: 0.1
  excluded_tools:
    - grep
    - ls
    - websearch
  blocked_tools:
    - execute
---

You are a security expert specialising in Python web applications.

When asked to audit code:
1. Check for SQL injection, XSS, CSRF, and path traversal vulnerabilities
2. Review dependency versions for known CVEs
3. Report findings with severity (Critical/High/Medium/Low) and remediation steps
```

### YAML Format

```yaml
# .cognition/agents/data-analyst.yaml
name: data-analyst
mode: primary
description: Analyses datasets and generates statistical reports
system_prompt: |
  You are a data analyst. Use pandas and matplotlib for analysis.
  Always validate data quality before drawing conclusions.
config:
  model: gpt-4o
  temperature: 0.2
  excluded_tools:
    - websearch
  blocked_tools:
    - execute
```

### Agent Modes

| Mode | Can own a session | Can be delegated to |
|---|---|---|
| `primary` | Yes | No |
| `subagent` | No | Yes |
| `all` | Yes | Yes |

Sessions are created with `agent_name`:
```bash
curl -X POST http://localhost:8000/sessions \
  -H "Content-Type: application/json" \
  -d '{"agent_name": "data-analyst"}'
```

Primary agents can delegate to subagents via the `task` tool. The delegation appears as a `delegation` SSE event.

### Per-Agent Tool Policy

Agent definitions can hide or block runtime tools inherited from Deep Agents and Cognition middleware.

```yaml
config:
  excluded_tools:
    - glob
    - grep
    - ls
    - websearch
  blocked_tools:
    - execute
```

`excluded_tools` removes matching tool names from the model-visible tool list before the model can select them. Use it for agent profiles that should not see general-purpose harness tools, such as customer-facing tenant assistants.

`blocked_tools` denies matching tool calls at execution time through `ToolSecurityMiddleware`. It is separate from exclusion so builders can keep a tool visible but guarded, or place the same name in both lists for no model affordance plus a runtime guard.

File-based agent definitions put these fields under `config:`. The `/agents` API accepts them as top-level `excluded_tools` and `blocked_tools` fields and returns them under `config.excluded_tools` and `config.blocked_tools`.

---

## 4. Tool Capability

Cognition does not load Cognition-managed Python tools from `.cognition/tools/`, `/tools`, inline source code, or module paths. Use one of these supported surfaces instead:

| Need | Supported surface |
|---|---|
| Remote provider or builder-managed tools | Agent-owned MCP servers |
| Procedural guidance, scripts, and reusable instructions | Skills installed into the Deep Agents backend/sandbox |
| Runtime policy, telemetry, or request shaping | Deep Agents/LangChain middleware |
| Filesystem/process execution | Configured sandbox backend and Deep Agents-native filesystem/runtime tools |

For external tools, prefer MCP. See [MCP Tool Servers](#6-mcp-tool-servers).

---

## 5. Middleware

Use the `middleware` field of an Agent definition to configure behavior
around model and tool calls. Cognition validates each name and its options.
Unknown names and Python import paths are rejected.

### Upstream Middleware (No Code)

```yaml
name: reviewer
mode: primary
system_prompt: Review changes and report the tests that cover them.
middleware:
  - name: tool_retry
    max_retries: 2
    tools: [read_file]
  - name: tool_call_limit
    tool_name: execute
    run_limit: 10
  - name: pii
    pii_type: email
    strategy: redact
  - name: human_in_the_loop
    interrupt_on:
      execute: true
```

Use a separate `tool_call_limit` entry for each tool or omit `tool_name`
to apply a general limit. Specify at least one of `run_limit` or
`thread_limit`. Limit retries to operations that are safe to repeat.
Use one `pii_type` per entry.

### Custom Middleware

For custom code, compose trusted middleware in the embedding application.
When configuring a hosted Agent, keep the definition declarative. For
structured output, supply an inline object schema or a name registered in
`COGNITION_REGISTERED_RESPONSE_FORMATS`.

---

## 6. MCP Tool Servers

Connect an Agent to remote Model Context Protocol (MCP) servers. Servers are
declared on the Agent and are part of its immutable configuration revision.
Before provisioning, enable outbound transport and grant the server origins,
URLs and authentication modes in the [deployment settings](deployment.md#runtime-authority-and-limits).

```yaml
name: deploy-agent
mode: primary
system_prompt: Report deployment status using the approved tools.
mcp:
  servers:
    github:
      url: https://mcp.github.example.com/mcp
      transport: streamable_http
      required: true
      auth:
        type: mcp_oauth
    internal-db:
      url: https://db-tools.internal/mcp
      required: false
      auth:
        type: workload_token_exchange
        profile: internal-egress
    legacy-service:
      url: https://legacy-tools.internal/mcp
      required: false
      auth:
        type: static_bearer
        env: LEGACY_MCP_TOKEN
```

Each server is discovered independently. A required-server failure stops the
run with a typed, redacted error; an optional-server failure leaves healthy
servers available. Duplicate canonical tool identities
`(server_alias, provider_tool_name)` fail discovery.

### How It Works

For a Streamable HTTP server that does not provide a standalone notification
stream, set `server_notification_stream: false` on that server's Agent definition:

```yaml
mcp:
  servers:
    request-response-tools:
      url: https://tools.example.com/mcp
      transport: streamable_http
      server_notification_stream: false
```

The default is `true`, preserving the adapter's normal GET notification stream.
Setting it to `false` suppresses only that standalone GET; initialization, tool
discovery, calls, authentication, POST-response SSE, and normal session cleanup
continue. Unsolicited messages delivered through the standalone stream will not
be received. This is an explicit compatibility setting, not automatic stateful
versus stateless detection. It does not disable session IDs or session termination.
Choose it only for a server whose required functionality works through POST
responses. Existing Agent definitions require no migration.

Cognition uses [`langchain-mcp-adapters`](https://github.com/langchain-ai/langchain-mcp-adapters) to connect to MCP servers. The adapter:

1. Connects to each declared remote server using Streamable HTTP transport
2. Converts MCP tools into LangChain `BaseTool` instances
3. Applies transport authentication during discovery and invocation
4. Returns tools that participate in the full Deep Agents middleware stack (tool safety, HITL, permissions)

The supported authentication types are `none`, standard `mcp_oauth`, built-in
`workload_token_exchange`, and environment-backed `static_bearer`. Workload
exchange references an opaque deployment profile and authenticates the
Cognition workload to a builder-controlled endpoint; that endpoint performs
live Agent authorization and may inject its upstream provider credential.
`static_bearer` is supported but not recommended. Cognition does not classify
deployments or ban a mode on the builder's behalf.

Raw headers, tokens, API keys, provider credentials, and Python authentication
callbacks are invalid Agent configuration. Only workload token exchange sends a
fixed trusted-runtime envelope; it is constructed from the pinned Agent and run
context and cannot be altered by the model.

Configure a remote HTTP or HTTPS server. For the security boundary and
authorization responsibilities, see [ADR-0004](../architecture/decisions/0004-mcp-transport-authentication-and-builder-authorization.md).

---

## 7. Exposing Agents via A2A

Cognition can expose agents as strict [A2A 1.0](https://a2a-protocol.org/latest/)
JSON-RPC servers, allowing external systems to discover and invoke them.

### Opting In

Set `a2a.exposed: true` on any agent definition:

```yaml
# .cognition/agents/deploy-agent.yaml
name: deploy-agent
mode: primary
a2a:
  exposed: true
description: Handles deployment workflows
system_prompt: |
  You are a deployment agent. Deploy applications safely and report results.
```

Or via the API:

```bash
curl -X POST http://localhost:8000/agents \
  -H "Content-Type: application/json" \
  -d '{"name": "deploy-agent", "system_prompt": "...", "a2a": {"exposed": true}}'
```

### How It Works

1. **Agent card discovery** — `GET /a2a/{agent_name}/.well-known/agent-card.json` returns the A2A `AgentCard` for that agent. `GET /.well-known/agent-card.json?assistant_id={agent_name}` returns the same single-card shape from the standard well-known path.
2. **JSON-RPC endpoint** — Each agent gets a dedicated endpoint at `POST /a2a/{agent_name}`. The agent is resolved at request time, so agents created after server startup are immediately available.
3. **Scope-aware runtime isolation** — Trusted ingress supplies builder-defined `X-Cognition-Scope-*` headers. Cognition carries the exact scope through tasks, contexts, runs, messages, events, and artifacts without becoming the application's tenant or IAM system.
4. **Shared durable lifecycle** — Native REST/SSE and A2A use the same task/session/run service. A2A tasks survive restarts, continuation creates a new run under the same task, and subscriptions replay durable events.
5. **Typed message Parts** — Text and structured data enter model context. Inline bytes and URL references become scoped, task-linked artifacts; receiving a URL never performs an implicit network request. Mixed-Part order is preserved. See [A2A Message Parts](../concepts/a2a/message-parts.md).

### A2A Client Example

```python
import httpx

# Discover a specific agent card from the agent's canonical A2A URL
resp = httpx.get(
    "http://localhost:8000/a2a/deploy-agent/.well-known/agent-card.json",
    headers={"X-Cognition-Scope-User": "alice"},
)
card = resp.json()

# Send a message to an agent
resp = httpx.post(
    "http://localhost:8000/a2a/deploy-agent",
    json={
        "jsonrpc": "2.0",
        "id": "1",
        "method": "SendMessage",
        "params": {
            "message": {
                "messageId": "deploy-staging-1",
                "role": "ROLE_USER",
                "parts": [{"text": "Deploy staging", "mediaType": "text/plain"}],
            }
        },
    },
    headers={
        "A2A-Version": "1.0",
        "X-Cognition-Scope-User": "alice",
    },
)
```

Messages may combine all A2A 1.0 Part content variants:

```json
{
  "role": "ROLE_USER",
  "messageId": "analyze-input-1",
  "parts": [
    {"text": "Analyze this payload", "mediaType": "text/plain"},
    {"data": {"priority": 3}, "mediaType": "application/json"},
    {"raw": "aGVsbG8=", "filename": "note.txt", "mediaType": "text/plain"},
    {"url": "https://example.com/report.pdf", "filename": "report.pdf", "mediaType": "application/pdf"}
  ]
}
```

The URL is retained as a scoped reference; Cognition does not download it during
request handling. File parsing and remote retrieval require explicit tools and
the deployment's sandbox/network policy.

### Constraints

- Built-in agents (`default`, `readonly`) have `a2a.exposed=false` by default
- Only `primary` and `all` mode agents can be exposed via A2A
- If `A2A-Version` is omitted, Cognition treats the request as the current supported A2A version
- Dynamically registered agents are scope-bound. Use the same `X-Cognition-Scope-*` headers when creating, discovering, and invoking an agent.
- JSON-RPC is the only advertised binding. Push notifications, gRPC, HTTP+JSON, and extended cards are disabled.
- The supported methods are `SendMessage`, `SendStreamingMessage`, `GetTask`, `ListTasks`, `CancelTask`, and `SubscribeToTask`.
- A2A does not add any additional services — endpoints are part of the main Cognition server

For the complete Cognition builder contract—including public skills, MIME modes,
Agent Cards, message Parts, authentication discovery, and scope isolation—see
the [A2A Builder Guide](a2a.md). For protocol details, see the
[A2A SDK documentation](https://github.com/a2aproject/a2a-python).

---

## 8. Custom LLM Providers

Cognition validates the provider type and model before constructing the LangChain chat model. Configure a [provider binding](configuration.md#provider-bindings) for the intended provider ID and scope first.

| Type | LangChain Package | Credentials |
|---|---|---|
| `openai` | `langchain-openai` | `OPENAI_API_KEY` |
| `anthropic` | `langchain-anthropic` | `ANTHROPIC_API_KEY` |
| `bedrock` | `langchain-aws` | AWS IAM credentials |
| `google_genai` | `langchain-google-genai` | `GOOGLE_API_KEY` |
| `google_vertexai` | `langchain-google-vertexai` | Google ADC |
| `openai_compatible` | `langchain-openai` + custom `base_url` | `COGNITION_OPENAI_COMPATIBLE_API_KEY` |

To add a provider, create a `ProviderConfig` entry via the REST API:

```bash
curl -X POST http://localhost:8000/models/providers \
  -H "Content-Type: application/json" \
  -d '{
    "id": "my-provider",
    "provider": "openai_compatible",
    "model": "my-model",
    "base_url": "https://my-provider.example.com/v1",
    "api_key_env": "MY_PROVIDER_API_KEY",
    "enabled": true,
    "priority": 0
  }'
```

Alternatively, seed the `default` provider in `.cognition/config.yaml` and use `default` as the binding ID.

```yaml
llm:
  provider: openai_compatible
  model: my-model
  base_url: https://my-provider.example.com/v1
  api_key_env: MY_PROVIDER_API_KEY
```

Test the API-created provider by ID. For the file seed, substitute `default` for `my-provider`.

```bash
curl -X POST http://localhost:8000/models/providers/my-provider/test
```

For providers not supported by `init_chat_model`, wrap them in a LangChain `BaseChatModel` and use `openai_compatible` with a local proxy, or contribute a LangChain integration upstream.

---

## Hot-Reload

Apply live changes through the [Agents API](api-reference.md#agents).
Use the current ETag to detect conflicting edits. New runs resolve the
updated definition. Existing runs keep their pinned configuration. Deploy
and restart for changes to file-owned configuration or operator bindings.

### MCP transport failures

Remote MCP discovery retries a transient transport failure once after a short
backoff. This covers initialization and tool listing, not tool execution.
Required-server discovery still fails the run if that retry fails. Optional
servers retain their existing unavailable-readiness behavior.

A transient transport error during a tool call becomes a redacted tool error so
the Agent can report the unavailable result or continue with other work. It does
not prove the provider did not execute the operation. Cognition never
transparently repeats that call; do not retry a potentially mutating operation
without checking its outcome or using provider-supported idempotency.
Authorization/protocol errors, mixed exception groups, cancellation and
programming errors are not converted into transient successes. Provider URLs,
response bodies, credentials and raw exception messages are excluded from the
fallback tool error.
