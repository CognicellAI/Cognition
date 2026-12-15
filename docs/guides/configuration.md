# Configuration Reference

Cognition uses a 4-level configuration hierarchy. Higher levels override lower ones:

```
1. Built-in defaults       (hardcoded in server/app/settings.py)
2. Global YAML             (~/.cognition/config.yaml)
3. Project YAML            (.cognition/config.yaml — searched upward from CWD)
4. Environment variables   (highest precedence; overrides everything)
```

Use the exact YAML paths or environment variable names in the tables below.
For example, the sandbox backend maps to `server.sandbox_backend` in YAML
and `COGNITION_SANDBOX_BACKEND` in the environment. Keep credential values out
of version control. The `llm` mapping separately seeds a provider record.

---

## Server

Controls the HTTP server.

| YAML key | Environment variable | Default | Description |
|---|---|---|---|
| `server.host` | `COGNITION_HOST` | `127.0.0.1` | Bind address |
| `server.port` | `COGNITION_PORT` | `8000` | Listen port (1–65535) |
| `server.log_level` | `COGNITION_LOG_LEVEL` | `info` | `debug`, `info`, `warning`, `error` |

---

## Workspace

| YAML key | Environment variable | Default | Description |
|---|---|---|---|
| `workspace.root` | `COGNITION_LOCAL_WORKSPACE_ROOT` | `.` | Host-local root for development workspaces and local state |
| `server.sandbox_workspace_root` | `COGNITION_SANDBOX_WORKSPACE_ROOT` | `/workspace` | Builder-selected path visible inside remote sandboxes |

The local workspace root is resolved to an absolute path at startup. Remote
sandboxes use the separately configured sandbox workspace root. Builders mount
Skills under `<sandbox workspace root>/skills`; Cognition passes that directory
directly to Deep Agents. `COGNITION_WORKSPACE_ROOT` is injected inside each
sandbox for scripts and is not a Cognition server setting. Docker receives this
variable from Cognition; Kubernetes templates and Lambda MicroVM images must
set it to the same configured sandbox workspace root.

---

## Durable Storage

Builders select persistence and durable-file placement explicitly. Cognition
does not infer a production mode or silently change backends after a failure.
SQLite, in-memory state, and local files remain valid local/development choices.

For a distributed topology, select PostgreSQL-compatible persistence and an
S3-compatible durable-file backend:

```bash
COGNITION_PERSISTENCE_BACKEND=postgres
COGNITION_PERSISTENCE_URI=postgresql+asyncpg://cognition@database/cognition
COGNITION_DURABLE_FILE_BACKEND=s3
COGNITION_S3_BUCKET=cognition
COGNITION_S3_PREFIX=cognition
COGNITION_S3_SCOPE_HMAC_KEY=replace-with-a-deployment-secret
COGNITION_S3_REGION=us-east-1
```

Garage, MinIO, and similar deployments may also set:

```bash
COGNITION_S3_ENDPOINT_URL=http://garage:3900
COGNITION_S3_FORCE_PATH_STYLE=true
```

S3 credentials come from boto3's standard workload, environment, shared-file,
or instance-role provider chain. The scope HMAC key derives opaque object
prefixes; it is not an S3 credential and must be stable for the lifetime of the
stored data.

| Environment variable | Default | Description |
|---|---|---|
| `COGNITION_DURABLE_FILE_BACKEND` | `local` | `local` or `s3` |
| `COGNITION_S3_BUCKET` | — | Required when the selected backend is `s3` |
| `COGNITION_S3_PREFIX` | `cognition` | Builder-owned bucket prefix |
| `COGNITION_S3_SCOPE_HMAC_KEY` | — | Required key for opaque exact-scope prefixes |
| `COGNITION_S3_ENDPOINT_URL` | AWS SDK default | Optional S3-compatible endpoint |
| `COGNITION_S3_REGION` | AWS SDK default | Optional region |
| `COGNITION_S3_FORCE_PATH_STYLE` | `false` | Enable for compatible stores that require path-style addressing |

Skills are not stored by Cognition; builders mount them into the isolated
sandbox workspace. The `/artifacts/`, `/files/`, `/memories/`, `/contracts/`, `/evals/`,
and `/policies/` routes use database manifests and, when selected, immutable
digest-addressed S3 bodies. Startup and `/ready` fail explicitly when a selected
database or object store is unavailable.

---

## LLM Provider Configuration

Provider configuration has two parts. The deployment operator grants access
to credentials and destinations. The builder selects an allowed provider
for a run. Cognition resolves and validates that selection before constructing
the chat model used by Deep Agents.

### Provider bindings

Set `COGNITION_PROVIDER_BINDINGS` to a JSON object keyed by provider ID.
The default is `{}`, which grants no real model access. The
[quick start](getting-started.md) uses this local binding for its seeded
`default` provider. Export `OPENAI_API_KEY` separately in the server environment.

```sh
export OPENAI_API_BASE=https://api.openai.com/v1
export COGNITION_PROVIDER_BINDINGS='{"default":{"scope":{},"provider":"openai","models":["gpt-4o-mini"],"base_url":"https://api.openai.com/v1","api_key_env":"OPENAI_API_KEY"}}'
```

- A grant must match the provider, allowed model, effective endpoint,
  credential environment variable name, region and role. Exactly one matching
  grant is required. A registry entry alone cannot authorize a credential.
- All key-value pairs in a grant's `scope` must match the trusted request
  scope. In a grant, `{}` allows **any scope**. Provider lookup can inherit
  records from a broader scope, including an unscoped seed. Restrict each
  grant and select the intended binding explicitly in a shared deployment.
- For OpenAI-compatible gateways, see [scoped paths](deployment.md#model-gateways-with-scoped-paths)
  for using `base_url_template` with a fixed authority.

### How it works

1. On startup, a single `llm` mapping in `.cognition/config.yaml` seeds a
   provider named `default` in the empty scope if absent. An existing row
   keeps its values. A YAML sequence of providers is ignored.
2. Manage additional records with [the providers API](api-reference.md#models).
   Send `base_url` at the top level for `openai_compatible`.
3. Check `GET /models/providers`, then use
   `GET /models/providers/{id}/models` for discovery and
   `POST /models/providers/{id}/test` to exercise the connection.
4. Select the binding and model on the Agent. See [the scoped example](deployment.md#step-4-start-the-stack).

### Runtime selection precedence

When Cognition resolves a model for a session, it uses this precedence order:

1. `SessionConfig.provider_id`
2. `SessionConfig.provider` + `SessionConfig.model`
3. `AgentDefinition.config.provider` + `AgentDefinition.config.model`
4. first enabled `ProviderConfig` by ascending `priority`

The resolver uses this order for the values it receives. A session update
can lose `provider_id` before the next run. See [session configuration](#session-config-guidance).
There is no automatic failover when the selected provider fails.

### Supported provider types

| Type | Description |
|---|---|
| `openai` | OpenAI API (GPT-4o, o1, etc.) |
| `anthropic` | Anthropic API (Claude 3.5, Claude 4, etc.) |
| `bedrock` | AWS Bedrock (any model available in your region) |
| `openai_compatible` | Any OpenAI-compatible endpoint (OpenRouter, vLLM, LiteLLM, Ollama, Azure OpenAI, etc.) |
| `google_genai` | Google Generative AI (Gemini) |
| `google_vertexai` | Google Vertex AI |
| `mock` | Test-only provider; skipped during bootstrap |

### Provider-specific validation

| Rule | Effect |
|---|---|
| `openai_compatible` requires `base_url` | Invalid config is rejected |
| Non-`openai_compatible` providers reject `base_url` | Prevents mismatched transport config |
| `bedrock` requires `region` | Invalid config is rejected |
| `region` applies to `bedrock` and `google_vertexai` | Other providers reject this field |
| Non-`bedrock` providers reject `role_arn` | Prevents invalid cross-provider fields |

These rules apply to both create and update requests.

### config.yaml `llm:` section format

Use one mapping, paired with the [deployment binding](#provider-bindings).

```yaml
# .cognition/config.yaml
llm:
  provider: openai
  model: gpt-4o-mini
  api_key_env: OPENAI_API_KEY
```

| Field | Required | Description |
|---|---|---|
| `provider` | Yes | One of the supported provider types above |
| `model` | Yes | Model identifier (provider-specific) |
| `base_url` | No | Custom API endpoint (required for `openai_compatible`) |
| `api_key_env` | No | Name of the environment variable holding the API key |
| `region` | No | AWS region (`bedrock`) or GCP region (`google_vertexai`) |
| `role_arn` | No | AWS IAM role ARN for cross-account Bedrock access |

The `llm:` section is a bootstrap surface, not the long-term source of truth. After startup, the effective provider registry lives in the ConfigRegistry and can be changed through the API without restart.

For shared deployments, verify a complete turn in the intended scope after provisioning the provider and Agent.

### Credential environment variables

| Provider | Environment variable |
|---|---|
| `openai` | `OPENAI_API_KEY` |
| `anthropic` | `ANTHROPIC_API_KEY` |
| `bedrock` | AWS IAM credentials (`AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_REGION`) |
| `openai_compatible` | `COGNITION_OPENAI_COMPATIBLE_API_KEY` (or custom via `api_key_env`) |
| `google_genai` | `GOOGLE_API_KEY` |
| `google_vertexai` | GCP Application Default Credentials |

### Provider examples

**OpenAI:**

```yaml
llm:
  provider: openai
  model: gpt-4o
```

```bash
OPENAI_API_KEY=sk-...
```

**Anthropic:**

```yaml
llm:
  provider: anthropic
  model: claude-sonnet-4-20250514
```

```bash
ANTHROPIC_API_KEY=sk-ant-...
```

**AWS Bedrock:**

```yaml
llm:
  provider: bedrock
  model: anthropic.claude-3-sonnet-20240229-v1:0
  region: us-east-1
```

```bash
AWS_REGION=us-east-1
AWS_ACCESS_KEY_ID=AKIA...
AWS_SECRET_ACCESS_KEY=...
```

**OpenAI-Compatible (OpenRouter, vLLM, LiteLLM, Ollama, etc.):**

```yaml
llm:
  provider: openai_compatible
  model: google/gemini-pro
  base_url: https://openrouter.ai/api/v1
  api_key_env: COGNITION_OPENAI_COMPATIBLE_API_KEY
```

```bash
COGNITION_OPENAI_COMPATIBLE_API_KEY=sk-or-...
```

To use a local Ollama instance, configure it as an `openai_compatible` provider:

```yaml
llm:
  provider: openai_compatible
  model: llama3.2
  base_url: http://localhost:11434/v1
```

**Google Generative AI:**

```yaml
llm:
  provider: google_genai
  model: gemini-1.5-pro
```

```bash
GOOGLE_API_KEY=AI...
```

**Google Vertex AI:**

```yaml
llm:
  provider: google_vertexai
  model: gemini-1.5-pro
  region: us-central1
```

Set `COGNITION_VERTEX_PROJECT` and configure Application Default Credentials.

**Mock (testing only):**

No credentials required. Returns deterministic responses. Used by unit tests. The `mock` provider is skipped during bootstrap and cannot be seeded from config.yaml.

### Session config guidance

**Known limitation in the v0.18 candidate.** A session PATCH can accept
`config.provider_id` and return `200`, then fail on the next message because
the session update loses the provider ID. Use the binding name and model
on the Agent for a stable selection. For example, given the
[`demo` deployment binding](deployment.md#step-3-configure-environment),
include these top-level fields in the Agent API request.

```json
{"provider":"demo","model":"gpt-4o-mini"}
```

Send a message to confirm that the selected model works. A successful
configuration write alone only verifies admission of that request.

---

## Persistence

| YAML key | Environment variable | Default | Description |
|---|---|---|---|
| `persistence.backend` | `COGNITION_PERSISTENCE_BACKEND` | `sqlite` | `sqlite`, `postgres`, `memory` |
| `persistence.uri` | `COGNITION_PERSISTENCE_URI` | `.cognition/state.db` | File path (SQLite) or connection string (Postgres) |

**PostgreSQL connection string format:**

```env
COGNITION_PERSISTENCE_BACKEND=postgres
COGNITION_PERSISTENCE_URI=postgresql+asyncpg://user:password@host:5432/dbname
```

**Note:** An unknown `persistence.backend` value raises `StorageBackendError` at startup — there is no silent fallback to SQLite.

---

## Sandbox (Execution)

Cognition ships four sandbox backends:

| Backend | Isolation | Works on K8s? |
|---|---|---|
| `local` | None — commands run as server process user | Yes, but no isolation |
| `docker` | Container per session | No — requires Docker socket + privileged mode |
| `kubernetes` | Sandbox pod per session | Yes — K8s-native, no special privileges needed |
| `aws_lambda_microvm` | AWS Lambda MicroVM per sandbox runtime | Yes — if Cognition has AWS credentials |

### Common settings

| YAML key | Environment variable | Default | Description |
|---|---|---|---|
| `server.sandbox_backend` | `COGNITION_SANDBOX_BACKEND` | `local` | `local`, `docker`, `kubernetes`, or `aws_lambda_microvm` |
| (environment only) | `COGNITION_ALLOW_UNSAFE_LOCAL_EXECUTION` | `false` | Explicitly allow the `local` backend to run commands as the Cognition host process. Use only for standalone development. |
| `server.mcp_outbound_transport_enabled` | `COGNITION_MCP_OUTBOUND_TRANSPORT_ENABLED` | `false` | Explicitly permit remote MCP transport for Agent-owned MCP servers. |
| `server.mcp_allowed_origins` | `COGNITION_MCP_ALLOWED_ORIGINS` | `[]` | Deployment-approved MCP origins as `scheme://host[:port]`; paths remain Agent-owned server config. |

Production deployments should select `docker`, `kubernetes`, or
`aws_lambda_microvm`. The `local` backend is intentionally unsafe because model
directed file and process operations run where the Cognition server runs.
Strict defaults fail closed unless an operator opts into unsafe host-local
behavior.

### Docker settings (when `server.sandbox_backend = docker`)

| YAML key | Environment variable | Default | Description |
|---|---|---|---|
| `server.docker_image` | `COGNITION_DOCKER_IMAGE` | `cognition-sandbox:latest` | Docker image for the sandbox container |
| `server.docker_network` | `COGNITION_DOCKER_NETWORK` | `none` | Container network mode |
| `server.docker_memory_limit` | `COGNITION_DOCKER_MEMORY_LIMIT` | `512m` | Container memory limit |
| `server.docker_cpu_limit` | `COGNITION_DOCKER_CPU_LIMIT` | `1.0` | Container CPU limit (cores) |

### Kubernetes settings (when `server.sandbox_backend = kubernetes`)

| YAML key | Environment variable | Default | Description |
|---|---|---|---|
| `server.k8s_sandbox_template` | `COGNITION_K8S_SANDBOX_TEMPLATE` | `cognition-sandbox` | SandboxTemplate CR name defining the sandbox pod spec |
| `server.k8s_sandbox_namespace` | `COGNITION_K8S_SANDBOX_NAMESPACE` | `default` | Kubernetes namespace for sandbox CRs |
| `server.k8s_sandbox_router_url` | `COGNITION_K8S_SANDBOX_ROUTER_URL` | `http://sandbox-router-svc.default.svc.cluster.local:8080` | sandbox-router service URL |
| `server.k8s_sandbox_ttl` | `COGNITION_K8S_SANDBOX_TTL` | `3600` | Auto-cleanup after N seconds (safety net for abandoned sandboxes) |
| `server.k8s_sandbox_warm_pool` | `COGNITION_K8S_SANDBOX_WARM_POOL` | (none) | SandboxWarmPool CR name (reserved, not yet implemented) |

See [Kubernetes Sandbox](../concepts/sandboxes/kubernetes/index.md) for
architecture, prerequisites, and deployment details.

### AWS Lambda MicroVM settings (when `server.sandbox_backend = aws_lambda_microvm`)

| YAML key | Environment variable | Default | Description |
|---|---|---|---|
| (environment only) | `COGNITION_AWS_LAMBDA_MICROVM_DEFAULT_PROFILE` | `default` | SandboxProfile name used when an agent does not specify `sandbox_profile` |

Lambda MicroVM profiles are managed through the `sandbox_profiles:` YAML
section or the `/sandbox/profiles` API. File-seeded profiles are inserted only
when absent; API-managed profiles take precedence after startup.

```yaml
sandbox:
  backend: aws_lambda_microvm

sandbox_profiles:
  default-lambda:
    backend: aws_lambda_microvm
    image_arn: arn:aws:lambda:us-west-2:123456789012:microvm-image:cognition-runtime
    image_version: "1.0"
    region: us-west-2
    egress_mode: internet
    maximum_duration_seconds: 3600
    port: 8080
    token_expiration_minutes: 30
    idle_policy:
      max_idle_duration_seconds: 900
      suspended_duration_seconds: 300
      auto_resume_enabled: true
    logging:
      disabled: {}
    quota:
      max_concurrent_sessions: 10
      max_session_starts_per_minute: 30
    default_execution_role_arn: arn:aws:iam::123456789012:role/cognition-agent-runtime
```

For private egress, set `egress_mode: vpc` and provide explicit
`egress_network_connector_arns`.

For custom images that require transient initialization after allocation, set
`runtime_initialization_required: true` on the scoped profile (default `false`).
Configure the deployment-only `COGNITION_SANDBOX_INITIALIZATION_URL` (HTTPS,
without embedded credentials or fragment) and
`COGNITION_SANDBOX_INITIALIZATION_TOKEN` (bearer secret). Missing deployment
configuration rejects a required profile before allocation. Agent profiles cannot
choose callback URLs or store returned payloads.

Cognition POSTs `effective_scope`, `profile_name`, `image_arn`, `image_version`,
`maximum_duration_seconds` and `microvm_id` to that fixed endpoint. The authority
must authenticate Cognition, validate canonical binding eligibility and return
HTTP200 with the transient JSON object for the custom image. It must not trust a
VM ID alone as authorization. The response is limited to16KiB; the SDK also bounds
the final `/run` envelope to16KiB. Requests use a10-second HTTP timeout, no automatic
retries, redirects or environment proxy inheritance. For a private CA, set `COGNITION_SANDBOX_INITIALIZATION_CA_FILE` to a mounted PEM
trust anchor. TLS verification stays enabled and the trust setting is deployment-only. Payloads are not persisted in profiles or metadata.
The image must accept its ordinary provider hook while awaiting initialization.

Initialization failure blocks commands and requests teardown. The hook runs once
per allocation, not on every command or resume. It supplies no expiry revocation,
credential renewal or exclusive-writer guarantee. The external authority owns
policy and credentials. This mechanism is separate from completion callbacks and
does not send A2A messages or artifacts to the initialization authority.

Cost-sensitive Lambda MicroVM profile keys:

| Key | Cost impact |
|---|---|
| `maximum_duration_seconds` | Hard upper bound on billable MicroVM lifetime |
| `idle_policy` | Allows AWS to suspend idle MicroVMs instead of continuing active compute |
| `logging` | CloudWatch runtime logs may incur ingestion and retention cost; use `disabled: {}` unless needed |
| `quota` | Cognition-side cap on concurrent sandbox sessions and starts per minute for a profile/scope pair |
| `egress_mode` / `egress_network_connector_arns` | VPC connectors can add network path and data-transfer costs |
| `run_hook_payload` | Can trigger runtime image hook work during launch; keep hook behavior bounded |

```yaml
sandbox_profiles:
  private-lambda:
    backend: aws_lambda_microvm
    image_arn: arn:aws:lambda:us-west-2:123456789012:microvm-image:cognition-runtime
    region: us-west-2
    egress_mode: vpc
    egress_network_connector_arns:
      - arn:aws:lambda:us-west-2:123456789012:network-connector:private-egress
```

Agents select profiles and execution roles from trusted config:

```yaml
agents:
  - name: repo-maintainer
    system_prompt: "You maintain Python repositories."
    sandbox_profile: default-lambda
    sandbox_execution_role_arn: arn:aws:iam::123456789012:role/repo-maintainer-runtime
```

`sandbox_execution_role_arn` overrides the profile default role for that
agent. The role is never read from model-generated tool arguments.

See [AWS Lambda MicroVM Setup](../concepts/sandboxes/aws-lambda-microvm/setup.md)
for the end-to-end setup flow and Terraform example.

---

## Rate Limiting

| YAML key | Environment variable | Default | Description |
|---|---|---|---|
| `rate_limit.per_minute` | `COGNITION_RATE_LIMIT_PER_MINUTE` | `60` | Requests per minute per scope key |
| `rate_limit.burst` | `COGNITION_RATE_LIMIT_BURST` | `10` | Burst allowance above the per-minute rate |

---

## Observability

!!! note "Tracing design"

    The `COGNITION_OTLP_ENDPOINT`, trace detail/content, and OTLP metric export
    settings below are part of the accepted curated tracing plan in
    [ADR-0002](../architecture/decisions/0002-curated-opentelemetry-agent-tracing.md).
    Local observability validation remains a release gate.

| YAML key | Environment variable | Default | Description |
|---|---|---|---|
| — | `COGNITION_TRACING_ENABLED` | `false` | Enable OpenTelemetry tracing. `COGNITION_OTEL_ENABLED` remains a compatibility alias. |
| `observability.otel_endpoint` | `COGNITION_OTLP_ENDPOINT` | `null` | Canonical OTLP collector URL. `COGNITION_OTEL_ENDPOINT` remains a compatibility alias. |
| — | `COGNITION_OTLP_MAX_EXPORT_BYTES` | `3670016` | Maximum encoded OTLP trace export request size. Default is 3.5 MiB, below the common 4 MiB collector gRPC limit. `COGNITION_OTEL_MAX_EXPORT_BYTES` remains a compatibility alias. |
| `server.otlp_queue_size` | `COGNITION_OTLP_QUEUE_SIZE` | `2048` | Maximum queued trace spans for bounded OTLP export |
| `server.otlp_export_timeout_ms` | `COGNITION_OTLP_EXPORT_TIMEOUT_MS` | `30000` | Per-attempt OTLP trace export timeout in milliseconds |
| `server.otlp_metric_export_interval_ms` | `COGNITION_OTLP_METRIC_EXPORT_INTERVAL_MS` | `60000` | OTLP metric export interval |
| `server.trace_sample_ratio` | `COGNITION_TRACE_SAMPLE_RATIO` | `0.10` | Parent-based root trace sample ratio for normal runs |
| `server.trace_detail` | `COGNITION_TRACE_DETAIL` | `standard` | `standard` or `debug` span detail profile |
| `observability.metrics_enabled` | `COGNITION_METRICS_ENABLED` | `true` | Enable the Prometheus metrics endpoint independently from tracing |
| `observability.metrics_port` | `COGNITION_METRICS_PORT` | `9090` | Prometheus metrics scrape port |
| `server.log_format` | `COGNITION_LOG_FORMAT` | `json` | Structured log renderer: `json` or `console` |

---

## Runtime Safety and Cache Bounds

| YAML key | Environment variable | Default | Description |
|---|---|---|---|
| (environment only) | `COGNITION_CALLBACK_ALLOWED_ORIGINS` | `[]` | Comma-separated or JSON list of exact HTTPS origins allowed for per-message completion callbacks. Empty means callbacks are denied. |
| (environment only) | `COGNITION_AGENT_CACHE_MAX_ENTRIES` | `128` | Maximum compiled Agent graph cache entries. |
| (environment only) | `COGNITION_AGENT_CACHE_TTL_SECONDS` | `900` | Time-to-live for compiled Agent graph cache entries. |
| (environment only) | `COGNITION_SESSION_SERVICE_CACHE_MAX_ENTRIES` | `256` | Maximum cached per-session service entries. |
| (environment only) | `COGNITION_SESSION_SERVICE_CACHE_TTL_SECONDS` | `1800` | Time-to-live for cached per-session service entries. |

Per-message callbacks are runtime egress from a shared Cognition deployment.
They are denied unless the callback URL has an exact approved HTTPS origin such
as `https://builder.example.com`. URL paths, query strings, userinfo, fragments,
and non-HTTPS origins are not approval boundaries.

Agent graph cache keys include the effective scope fingerprint, Agent revision,
runtime manifest digest, sandbox backend identity, model identity, and relevant
runtime settings. A cached graph never owns a sandbox backend; each run supplies
its sandbox dynamically.

---

## MLflow

MLflow is configured as a downstream OTLP destination in the OpenTelemetry
Collector, not as a Cognition runtime setting. Configure the Collector's
`otlphttp/mlflow` exporter with the MLflow endpoint and
`x-mlflow-experiment-id` header. The local Compose stack reads
`MLFLOW_EXPERIMENT_ID` for that header and defaults to experiment `0`.

---

## CORS

| Environment variable | Default | Description |
| --- | --- | --- |
| `COGNITION_CORS_ORIGINS` | `["http://localhost:3000","http://localhost:8080"]` | Allowed browser origins |
| `COGNITION_CORS_CREDENTIALS` | `true` | Allow credentials for configured origins |

The server permits GET, POST, PUT, DELETE and PATCH and explicitly allows
`Content-Type` and `Authorization` headers. Keep scope headers under trusted
ingress control.

---

## Security

| YAML key | Environment variable | Default | Description |
|---|---|---|---|
| `server.blocked_tools` | `COGNITION_BLOCKED_TOOLS` | `[]` | Deployment-wide tool names no agent can invoke; merged with per-agent `blocked_tools` and enforced by `ToolSecurityMiddleware` |
| `server.a2a_enabled` | `COGNITION_A2A_ENABLED` | `true` | Enable/disable the A2A protocol adapter (`/.well-known/agent-card.json` + `/a2a/{agent_name}`) |
| — | `COGNITION_A2A_MAX_RAW_PART_BYTES` | `10485760` | Maximum decoded size of one inbound A2A `raw` Part; oversized Parts are rejected before a model run starts |
| — | `COGNITION_A2A_SECURITY_SCHEMES` | `{}` | Canonical A2A ProtoJSON map of public authentication scheme names to `SecurityScheme` objects |
| — | `COGNITION_A2A_SECURITY_REQUIREMENTS` | `[]` | Canonical A2A ProtoJSON array of `SecurityRequirement` objects applied to every generated card |

> **Note:** `COGNITION_TOOL_SECURITY` (`warn`/`strict`) was removed. AST scanning has been replaced with Gateway-level authorization. See [Security concepts](../concepts/security.md) for the current trust model.

`COGNITION_BLOCKED_TOOLS` is an execution-deny policy only. It does not remove tools from the model-visible schema. To hide tools for a specific agent, set `config.excluded_tools` on that agent definition or pass `excluded_tools` through the `/agents` API.

The A2A security variables publish authentication discovery metadata; they do
not make Cognition an OAuth server or enforce authentication. Enforcement
remains the responsibility of trusted ingress. Cognition validates their
canonical A2A protobuf JSON shape during startup and rejects requirements that
reference undeclared schemes. These public values must never contain client
secrets, access tokens, or other credentials.

---

## Builder-Defined Runtime Scoping

Scope keys are **builder-defined** — Cognition does not hardcode a vocabulary.
They isolate runtime data supplied by a host application; Cognition does not define
the host's tenant, membership, role, or entitlement model.

| YAML key | Environment variable | Default | Description |
|---|---|---|---|
| `server.scoping_enabled` | `COGNITION_SCOPING_ENABLED` | `false` | Enable scope header enforcement |
| `server.scope_keys` | `COGNITION_SCOPE_KEYS` | `["user"]` | Required scope key names (builder-defined; each key requires a matching `X-Cognition-Scope-{key}` header) |

---

## A2A Runtime Hardening

The deployment-level A2A durability, streaming, retention, and resource-limit
settings are documented in [Configure and Invoke an A2A Agent](a2a.md#durability-and-resource-controls).
They use the `COGNITION_A2A_*` namespace and do not alter agent-level Agent Card
configuration under `AgentDefinition.a2a`.

### Outbound A2A

[Delegating to a peer](a2a.md#delegate-a-task-to-a-peer) is independent of
inbound Agent Card publication. Enable only the capabilities your deployment
uses and keep workload credentials out of Agent definitions.

| Environment variable | Default | Effect |
| --- | --- | --- |
| `COGNITION_OUTBOUND_A2A_ENABLED` | `false` | Enable peer invocation for runs with a bound peer. |
| `COGNITION_OUTBOUND_A2A_GATEWAY_URL` | unset | Route outbound requests through a deployment gateway. |
| `COGNITION_OUTBOUND_A2A_WORKLOAD_TOKEN_FILE` | unset | Read the gateway bearer token from a mounted file. A configured file must be readable and nonempty. |
| `COGNITION_OUTBOUND_A2A_WORKLOAD_TOKEN` | unset | Supply a gateway bearer token when no file is configured. |
| `COGNITION_OUTBOUND_A2A_MIDDLEWARE` | unset | Select an installed `cognition.outbound_peer` [middleware entry point](a2a.md#authenticated-outbound-peer-discovery). |
| `COGNITION_OUTBOUND_A2A_PEER_IDEMPOTENT_MESSAGE_ID` | `false` | Permit explicit retries only if every reachable peer guarantees deduplication by `messageId`. |

---

## SSE Streaming

`COGNITION_SSE_HEARTBEAT_INTERVAL_SECONDS` sets the native stream heartbeat
interval (default 15 seconds). The stream uses a 3000 ms retry hint and
buffers up to 100 events in memory. See [run replay](api-reference.md#runs-and-events)
for durable recovery.

---

## Agent Defaults

Read or patch [scoped Agent defaults](api-reference.md#scoped-defaults)
for memory paths, subagents, approvals, permissions, response format and
context limits. Each session still requires a provisioned Agent.

Use the Agent definition for tool policy. In files, put `excluded_tools`
and `blocked_tools` under `config`. The [Agents API](api-reference.md#agents)
accepts these fields at the top level and returns them under `config`.
Use the [middleware guide](extending-agents.md#5-middleware) for supported
declarative options.

### Provider and Model Resolution Hierarchy

See [runtime selection precedence](#runtime-selection-precedence) for model
selection. When the resolver receives `provider_id`, it checks the visible registry first.
When no row exists, a matching deployment binding with exactly one model can
supply the target.

The session's `recursion_limit` overrides the Agent value. For `temperature`
and `max_tokens`, the resolver prefers an explicit Agent value, then the
session value.

---

## Agent MCP Servers

Remote MCP servers are part of an Agent definition, are pinned with its
configuration revision, and are not managed through a global server registry.
Only remote HTTP/HTTPS endpoints are supported; raw transport headers and
credentials are never stored in an Agent definition. See
[Extending Agents](./extending-agents.md#6-mcp-tool-servers) for the complete
configuration and authentication contract.

Each server declares one authentication type: `none`, `mcp_oauth`,
`workload_token_exchange`, or `static_bearer`. Workload exchange references an
opaque profile under deployment-owned `mcp_auth_profiles`; static bearer reads
a named environment variable and is supported but not recommended. Cognition
does not infer a production or multi-tenant mode or enforce the builder's
authentication-mode policy.

Define workload exchange outside the Agent:

```yaml
mcp_auth_profiles:
  production_egress:
    type: oauth_token_exchange
    token_endpoint: https://identity.internal/token
    subject_token_source: workload_identity
    audience: canonical_server_uri
```

Set `COGNITION_MCP_WORKLOAD_IDENTITY_TOKEN_FILE` to a projected, rotating
workload token file. `COGNITION_MCP_WORKLOAD_IDENTITY_TOKEN` is an environment
fallback when file projection is unavailable. Cognition rereads the projected
file for each uncached exchange and caches only the short-lived exchanged token
until its bounded expiry.

Token endpoints that require confidential-client authentication may add
`client_auth: client_secret_basic`, `client_id`, and `client_secret_env` to the
deployment profile. `client_secret_env` names an environment variable; its
value never enters YAML, Agent configuration, persistence, or telemetry.

Direct MCP OAuth uses deployment-owned client settings:

| Environment variable | Purpose |
|---|---|
| `COGNITION_MCP_OAUTH_ENCRYPTION_KEY` | Fernet key for encrypted token and dynamic-client state |
| `COGNITION_MCP_OAUTH_REDIRECT_URI` | Builder callback URI registered with the authorization server |
| `COGNITION_MCP_OAUTH_CLIENT_NAME` | OAuth client display name; defaults to `Cognition` |
| `COGNITION_MCP_OAUTH_CLIENT_METADATA_URL` | Optional HTTPS client metadata document URL |
| `COGNITION_MCP_OAUTH_TIMEOUT_SECONDS` | Short-lived authorization transaction timeout; defaults to 300 seconds |
| `COGNITION_MCP_READINESS_TTL_SECONDS` | Freshness window for scoped MCP discovery observations; defaults to 300 seconds |

Generate a key with `Fernet.generate_key()` from Python's `cryptography`
package and inject it as a secret environment value. Rotating the key makes
existing encrypted OAuth state inaccessible and requires reauthorization.

The builder starts authorization with:

```text
POST /mcp/oauth/agents/{agent_name}/servers/{server_alias}/authorizations
```

Cognition returns the SDK-generated authorization URL and an opaque flow ID.
The configured redirect URI belongs to the builder's user-facing callback. It
relays the authorization response to Cognition using the same authoritative
scope headers:

```http
POST /mcp/oauth/callback
Content-Type: application/json

{"code":"...","state":"..."}
```

Relay the code in the POST body to keep it out of Cognition's URL logs.
With a shared SQL store, another replica can process the expiring handoff.
Configure the same encryption key, redirect URI and MCP grants on each
replica. The callback consumes the state once in the initiating scope.
If the outcome is `exchange_uncertain`, let the handoff expire and start a
fresh authorization. See [database and session recovery](deployment.md#database-and-session-recovery).

---

## Model Catalog

Cognition integrates with [models.dev](https://models.dev) to provide enriched model metadata including context windows, tool call support, pricing, and modalities.

| Environment variable | Default | Description |
|---|---|---|
| `COGNITION_MODEL_CATALOG_URL` | `https://models.dev/api.json` | URL for the model catalog data source |
| `COGNITION_MODEL_CATALOG_TTL_SECONDS` | `3600` | Cache TTL for model catalog data (seconds) |

---

## Example: Development Setup

The [quick start](getting-started.md) shows the provider seed and matching
binding. For a trusted local process, these settings keep runtime state in
a SQLite file.

```sh
export COGNITION_HOST=127.0.0.1
export COGNITION_PERSISTENCE_BACKEND=sqlite
export COGNITION_PERSISTENCE_URI=.cognition/state.db
export COGNITION_SANDBOX_BACKEND=local
export COGNITION_ALLOW_UNSAFE_LOCAL_EXECUTION=true
```

## Example: Production Setup

This fragment assumes a host with Docker access and a prebuilt
[sandbox image](deployment.md#step-1-choose-the-execution-backend).
Supply `COGNITION_PERSISTENCE_URI` through your deployment secret store.
Configure the [durable file backend](#durable-storage) separately for
shared storage.

```sh
export COGNITION_PERSISTENCE_BACKEND=postgres
export COGNITION_SANDBOX_BACKEND=docker
export COGNITION_DOCKER_NETWORK=none
export COGNITION_DOCKER_MEMORY_LIMIT=1g
export COGNITION_DOCKER_CPU_LIMIT=2.0
export COGNITION_SCOPING_ENABLED=true
export COGNITION_SCOPE_KEYS='["user","project"]'
export COGNITION_RATE_LIMIT_PER_MINUTE=120
export COGNITION_RATE_LIMIT_BURST=20
```

## Example: Kubernetes Sandbox Setup

For Kubernetes, replace the Docker settings with the following values.
Use the namespace and router address from your
[Kubernetes deployment](deployment.md#kubernetes-sandbox-backend).

```sh
export COGNITION_SANDBOX_BACKEND=kubernetes
export COGNITION_K8S_SANDBOX_TEMPLATE=cognition-sandbox
export COGNITION_K8S_SANDBOX_NAMESPACE=cognition
export COGNITION_K8S_SANDBOX_ROUTER_URL=http://sandbox-router-svc.cognition.svc.cluster.local:8080
export COGNITION_K8S_SANDBOX_TTL=3600
```

---

## Runtime Configuration Changes

| What changes | How to apply or undo the change |
| --- | --- |
| Provider records and Agent definitions | Use the [models](api-reference.md#models) and [Agents](api-reference.md#agents) endpoints in the intended scope. Restore previous values through the same APIs. |
| Shared defaults within one scope | Read or patch [provider and Agent defaults](api-reference.md#scoped-defaults). Save the previous values before applying a change. |
| Bindings, rate limits, observability or storage | Deploy the desired configuration and restart the service. Roll back by restoring the prior deployment configuration. |

`GET /config` provides a read-only overview. The API has no deployment file
editor or backup restoration endpoint. Runs already in progress retain their
pinned configuration.
