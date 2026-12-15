# Deployment Guide

This guide covers running Cognition in production with PostgreSQL persistence, Docker sandbox execution, and the full observability stack.

---

## Overview

The production topology includes 8 services:

| Service | Image | Purpose |
|---|---|---|
| `cognition` | `cognition:latest` | The API server |
| `postgres` | `postgres:16` | Durable session and message storage |
| `mlflow` | `ghcr.io/mlflow/mlflow:v3.10.0` | Experiment tracking |
| `prometheus` | `prom/prometheus:latest` | Metrics collection |
| `grafana` | `grafana/grafana:latest` | Dashboards |
| `otel-collector` | `otel/opentelemetry-collector-contrib:latest` | Trace collection and routing |
| `loki` | `grafana/loki:latest` | Log aggregation |
| `promtail` | `grafana/promtail:latest` | Log shipping from containers |

All services communicate on a `cognition-network` bridge network.

---

## Prerequisites

- Docker Engine 24+ and Docker Compose v2
- At least 4 GB free RAM for the full stack (2 GB minimum for Cognition + Postgres only)
- An LLM provider API key

---

## Step 1 — Build the Sandbox Image

The sandbox image is required when `COGNITION_SANDBOX_BACKEND=docker`. It defines the execution environment for agent code.

```bash
docker build -f Dockerfile.sandbox -t cognition-sandbox:latest .
```

The sandbox image is minimal by design: a read-only root filesystem, no shell, no network tools, and only the packages needed to run Python code.

---

## Step 2 — Build the Cognition Image

```bash
docker build -t cognition:latest .
```

The `Dockerfile` is a multi-stage build. The final image contains only the application and its runtime dependencies.

---

## Step 3 — Configure Environment

Copy `.env.example` to `.env` and fill in your values:

```bash
cp .env.example .env
```

Minimum required settings:

```bash
# LLM provider (set in .cognition/config.yaml or via API)
# Config.yaml llm: section is seeded into ConfigRegistry on first startup
OPENAI_API_KEY=sk-...

# Database (matches docker-compose.yml service)
COGNITION_PERSISTENCE_BACKEND=postgres
COGNITION_PERSISTENCE_URI=postgresql://cognition:cognition@postgres:5432/cognition
POSTGRES_USER=cognition
POSTGRES_PASSWORD=cognition
POSTGRES_DB=cognition

# Sandbox
COGNITION_SANDBOX_BACKEND=docker

# Observability (optional but recommended)
# NOTE: COGNITION_OTLP_ENDPOINT, OTLP metric export, and trace detail/content
# settings are proposed for v0.13 curated tracing pending ADR-0002 acceptance.
COGNITION_LOG_FORMAT=json
COGNITION_METRICS_ENABLED=true
COGNITION_METRICS_PORT=9090
COGNITION_TRACING_ENABLED=true
COGNITION_OTLP_ENDPOINT=http://otel-collector:4317
COGNITION_OTLP_MAX_EXPORT_BYTES=3670016
COGNITION_OTLP_QUEUE_SIZE=2048
COGNITION_OTLP_EXPORT_TIMEOUT_MS=30000
COGNITION_OTLP_METRIC_EXPORT_INTERVAL_MS=60000
COGNITION_TRACE_SAMPLE_RATIO=0.10
COGNITION_TRACE_DETAIL=standard
```

MLflow trace routing is configured on the OpenTelemetry Collector, not on the
Cognition server. Set the Collector's MLflow exporter endpoint and
`x-mlflow-experiment-id` header, or use the local Compose default:
`MLFLOW_EXPERIMENT_ID=0`.

---

## Step 4 — Start the Stack

### Full Stack (all 8 services)

```bash
docker-compose up -d
```

### Minimal Stack (Cognition + Postgres only)

```bash
docker-compose up -d cognition postgres
```

### Verify Health

```bash
# Cognition API
curl -s http://localhost:8000/health | jq .

# PostgreSQL
docker-compose exec postgres pg_isready -U cognition

# MLflow
curl -s http://localhost:5000/health

# Prometheus
curl -s http://localhost:9090/-/ready

# Grafana
curl -s http://localhost:3000/api/health
```

---

## Step 5 — Database Migrations

Cognition uses Alembic for schema management. Run migrations explicitly before
starting code that requires a newer schema. Server startup creates missing
tables for fresh development environments, but it does not replace ordered
Alembic upgrades for staging or production.

For the v0.13 multi-tenancy migration, drain active writes before upgrading.
The migration backfills canonical `scope_key` values and Agent revision
metadata for sessions, runs, events, artifacts, and config entities. Mixed
v0.12 and v0.13 writers are unsupported because v0.13 runtime isolation depends
on exact-scope columns and pinned run manifests. Existing sessions that
referenced removed built-in default Agents need compatible builder-provisioned
Agent definitions before cutover.

When upgrading a database created by v0.13 or a v0.14 release candidate to
v0.14.1 or later, migration `007` normalizes persisted Agent definitions for
the native Skills runtime. It removes retired top-level `skills` and `tools`
fields and nested subagent `tools`, then advances the affected Agent revision
and digest. Valid public capability declarations under `a2a.skills` are
preserved, as are historical run manifests and their recorded Agent revisions.

This conversion discards any inline Skill bundle content stored in an Agent
definition. Before restoring traffic, builders that still require those Skills
must install equivalent standard bundles under `<sandbox workspace>/skills`.
Back up the database, drain incompatible writers, run the migration, and verify
every Agent and generated Agent Card before admitting the new runtime.

For explicit migration management:

```bash
# Apply latest schema
docker compose run --rm --no-deps cognition cognition db upgrade

# Check current revision
docker compose run --rm --no-deps cognition cognition db current

# Create a new migration (after changing schema.py)
docker-compose exec cognition cognition db migrate "description"
```

---

## Service Configuration Details

### Cognition Server

The `cognition` service in `docker-compose.yml` mounts:
- `/var/run/docker.sock` — Required for the Docker sandbox backend to create containers
- `./workspace` — Host workspace directory mapped into the container

The Docker-in-Docker socket mount requires that the host's Docker daemon is accessible and that the `cognition` user has permission to use it.

### PostgreSQL

```yaml
postgres:
  image: postgres:16
  environment:
    POSTGRES_USER: cognition
    POSTGRES_PASSWORD: cognition
    POSTGRES_DB: cognition
  volumes:
    - pgdata:/var/lib/postgresql/data
  healthcheck:
    test: ["CMD-SHELL", "pg_isready -U cognition"]
    interval: 10s
    retries: 5
```

Data is persisted in the named `pgdata` volume. Back up this volume before upgrades.

### OTel Collector

The collector receives OTLP gRPC on port 4317, processes traces, and exports them to:
- MLflow (via OTLP HTTP)
- Loki (logs via the `loki` exporter)

Configuration: `docker/otel-collector-config.yml`.

### Grafana

Pre-built dashboards are provisioned automatically from `docker/grafana/dashboards/`. The Grafana admin UI is available at `http://localhost:3000` (default credentials: `admin`/`admin`).

---

## Production Hardening

### Network Isolation

Sandbox containers run with `--network none` by default, preventing agents from accessing the internet or internal services:

```env
COGNITION_DOCKER_NETWORK=none
```

If agents need internet access (e.g. for web search), create a dedicated restricted network instead of using `bridge`:

```bash
docker network create --driver bridge --opt com.docker.network.bridge.name=agent-net \
  --subnet 172.20.0.0/24 agent-restricted
```

```env
COGNITION_DOCKER_NETWORK=agent-restricted
```

### Resource Limits

Prevent runaway agent workloads from starving other services:

```env
COGNITION_DOCKER_MEMORY_LIMIT=1g
COGNITION_DOCKER_CPU_LIMIT=2.0
COGNITION_DOCKER_TIMEOUT=300
```

### Session Scoping

Enable exact runtime isolation for a multi-tenant host application with builder-defined scope keys:

```env
COGNITION_SCOPING_ENABLED=true
COGNITION_SCOPE_KEYS=["user", "project"]
```

Scope keys are builder-defined — choose keys that match your tenancy model. Your upstream API gateway or reverse proxy must inject `X-Cognition-Scope-{key}` headers for each configured key based on your authentication layer.

### TLS / Reverse Proxy

Cognition does not terminate TLS. Run it behind a reverse proxy (Nginx, Caddy, AWS ALB) that handles TLS termination.

Nginx example:

```nginx
location / {
    proxy_pass http://cognition:8000;
    proxy_http_version 1.1;
    proxy_set_header Connection "";     # Required for SSE
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_buffering off;                # Required for SSE
    proxy_cache off;                    # Required for SSE
    proxy_read_timeout 300s;            # Long timeout for SSE streams
}
```

**SSE requires `proxy_buffering off`.** Without this, tokens will not stream to clients.

### CORS

Set specific origins in production:

```env
COGNITION_CORS_ORIGINS=["https://app.example.com"]
COGNITION_CORS_ALLOW_CREDENTIALS=true
```

### Secret Management

Never put API keys in YAML config files. Use:
- `.env` files (for Docker Compose; excluded from version control via `.gitignore`)
- Docker secrets for Swarm deployments
- AWS Secrets Manager / HashiCorp Vault for Kubernetes

---

## Kubernetes

### Deployment

Start with one replica. PostgreSQL holds relational runtime state. Sandbox handles and in-flight response streams have process-local owners. Qualify the selected execution backend before scaling.

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: cognition
spec:
  replicas: 1
  template:
    spec:
      containers:
        - name: cognition
          image: cognition:latest
          ports:
            - containerPort: 8000
            - containerPort: 9090   # Prometheus metrics
          env:
            - name: COGNITION_PERSISTENCE_BACKEND
              value: postgres
            - name: COGNITION_PERSISTENCE_URI
              valueFrom:
                secretKeyRef:
                  name: cognition-secrets
                  key: database-url
```

### Kubernetes Sandbox Backend

When deploying Cognition on Kubernetes, the Docker sandbox backend does not work (the server pod runs with `readOnlyRootFilesystem: true`, `capabilities.drop: ["ALL"]`, and `runAsNonRoot: true`). Use the `kubernetes` sandbox backend instead, which creates isolated sandbox pods via the [agent-sandbox](https://github.com/kubernetes-sigs/agent-sandbox) CRD and controller.

**Prerequisites** (install before deploying Cognition):

| Prerequisite | Install | Purpose |
|---|---|---|
| agent-sandbox controller with the v1alpha1 template API (v0.3.10–v0.4.6) | `kubectl apply -f .../v0.4.6/manifest.yaml` | Reconciles Sandbox CRs into pods |
| agent-sandbox extensions | `kubectl apply -f .../v0.4.6/extensions.yaml` | SandboxTemplate, SandboxClaim CRDs |
| sandbox-router Deployment + Service | Deploy from [agent-sandbox router](https://github.com/kubernetes-sigs/agent-sandbox) | Proxies commands to sandbox pods |

These are cluster-scoped infrastructure and are **not** bundled in Cognition's Helm chart.

**SandboxTemplate** — create a CR defining the sandbox pod spec:

```yaml
apiVersion: extensions.agents.x-k8s.io/v1alpha1
kind: SandboxTemplate
metadata:
  name: cognition-sandbox
  namespace: cognition
spec:
  networkPolicyManagement: Managed
  podTemplate:
    spec:
      containers:
      - name: python-runtime
        image: us-central1-docker.pkg.dev/k8s-staging-images/agent-sandbox/python-runtime-sandbox:latest-main
        ports:
        - containerPort: 8888
        securityContext:
          readOnlyRootFilesystem: true
          runAsNonRoot: true
          capabilities:
            drop: ["ALL"]
        volumeMounts:
        - name: tmp
          mountPath: /tmp
        - name: workspace
          mountPath: /workspace
      volumes:
      - name: tmp
        emptyDir:
          sizeLimit: "128Mi"
      - name: workspace
        emptyDir:
          sizeLimit: "1Gi"
```

> The `/tmp` and `/workspace` emptyDir mounts are required. The runtime image uses `readOnlyRootFilesystem: true`, so without writable mount points, file operations that write temporary data will fail.

**Helm values** — enable the K8s sandbox backend:

```yaml
config:
  sandbox:
    backend: kubernetes
    k8s:
      template: cognition-sandbox
      namespace: cognition
      routerUrl: http://sandbox-router-svc.cognition.svc.cluster.local:8080
      ttl: 3600
      denyEgress: true    # Optional: deny all egress from sandbox pods
```

The Helm chart automatically creates the required RBAC (namespace-scoped Role for sandbox lifecycle + cluster-scoped ClusterRole for CRD reads) when `backend=kubernetes`.

**Startup validation** — Cognition checks at startup that the agent-sandbox CRDs exist and the router is reachable. If CRDs are missing, the server fails to start with a clear error message.

See [Kubernetes Sandbox](../concepts/sandboxes/kubernetes/index.md) for
architecture details, scoping labels, and the two-package design.

### Health Probes

```yaml
livenessProbe:
  httpGet:
    path: /health
    port: 8000
  initialDelaySeconds: 10
  periodSeconds: 30

readinessProbe:
  httpGet:
    path: /ready
    port: 8000
  initialDelaySeconds: 5
  periodSeconds: 10
```

---

## Monitoring

### Prometheus Scrape Config

```yaml
scrape_configs:
  - job_name: cognition
    static_configs:
      - targets: ["cognition:9090"]
    scrape_interval: 15s
```

### Key Metrics to Alert On

| Metric | Alert Condition | Description |
|---|---|---|
| `cognition_requests_total{status=~"5.."}` | Rate > 0 sustained | Server-side errors |
| `cognition_llm_call_duration_seconds` | p99 > 30s | LLM latency degradation |
| `cognition_tool_calls_total{status="error"}` | Rate spike | Tool execution failures |
| `cognition_active_sessions` | Near `COGNITION_MAX_SESSIONS` | Open non-terminal session limit approaching |

---

## Upgrading

1. Build the target revision with `docker compose build cognition` or select its immutable image in your deployment.
2. Drain and stop all Cognition writers, keep PostgreSQL running, and back up the database.
3. Run `docker compose run --rm --no-deps cognition cognition db upgrade` using the target image.
4. After the upgrade succeeds, start the service with `docker compose up -d --no-deps cognition` and check `/ready`.

PostgreSQL startup creates a fresh schema and records its Alembic revision. Existing Cognition databases must be at the revision bundled with the runtime. Startup stops before modifying a stale or unversioned schema.

## Runtime hardening branch cutover

The implementation branch starts from `f096674`. Treat one replica as the chart default. Explicit replica and autoscaler settings override it. Use PostgreSQL for shared runtime state. The shared PostgreSQL profile covers admission, abort, event replay, OAuth and budgets. Sandbox leases and compute quotas retain process-local ownership. Configure one replica for workloads requiring continuous ownership across turns.

### Database and session recovery

Stop writers, drain pending OAuth callbacks, and take a restorable database backup together with the deployment configuration and MCP OAuth encryption key. Run `alembic -c server/alembic.ini upgrade head` once using the runtime environment and its database URL. Start the new writers after the migration succeeds.

- Revision 008 backfills session keys from legacy metadata and reports conflicting session and run IDs before installing uniqueness constraints. Inspect the reported records with their owners before retry. Legacy requests lack a body digest. A retry of a legacy session key can recover the original session for the same Agent. New session requests also compare the immutable request digest.
- Revision 009 adds token buckets. On PostgreSQL, replicas debit the same table using database time. Configure the same rate, burst and bucket ceiling on every replica. Database failure stops protected requests. SQLite and memory keep process-local budgets.
- Revision 010 adds expiring OAuth handoffs. All replicas need the same encryption key, redirect URI and MCP grants. A callback consumes its state once within the initiating scope. An `exchange_uncertain` result can indicate a lost response from the token endpoint. After expiry, begin fresh authorization. Avoid retrying that exchange. Terminal handoffs retain a status projection until expiry.
- Revision 011 checks that each checkpoint thread has a unique session owner. Old checkpoint IDs remain usable under their original owner. Graph Store writes use a reserved `cognition-scope-v1` namespace. Unattributed legacy Store entries stay outside the graph view. Verify the owner before copying any required entries into its new namespace. Back up Store and checkpoint tables before cutover and halt on an ambiguous owner.
- Revision 012 adds the outbound A2A call table. Revision 013 binds new calls to a scoped session, task and request. Run `cognition db upgrade` before starting 0.18.0 against an existing PostgreSQL database, including deployments with outbound calls disabled. Standalone SQLite upgrades the table during initialization.
- Before upgrading from 012, finish outstanding calls or reconcile them with the peer. Back up the database. Legacy rows retain their original results and any provable session ownership. They have no verified task owner, so reuse of their thread and tool call ID is refused. Session cleanup removes legacy rows linked to that session. Reconcile orphaned records separately. Downgrade to 012 refuses to discard live task identities.
- The [outbound peer tool](a2a.md#delegate-a-task-to-a-peer) is disabled by default. When using a gateway, configure its bearer credential explicitly with `COGNITION_OUTBOUND_A2A_WORKLOAD_TOKEN_FILE` or `COGNITION_OUTBOUND_A2A_WORKLOAD_TOKEN`. A mounted file takes precedence and must be readable and nonempty. MCP credentials are never borrowed.
- For rollback after new writes, stop writers and restore the coordinated snapshot. A schema downgrade alone cannot reinstate consumed authorization codes, request digests or a prior representation of new Store writes. Schema migration does not reverse external provider side effects.

### Runtime authority and limits

Provision grants through protected deployment settings. `COGNITION_PROVIDER_BINDINGS` maps a provider ID to its provider, models, exact effective base URL, credential environment name, region, role and scope. An empty scope grants across scopes. Use a distinct entry for each authorized combination. A builder can select a single-model binding by provider ID. `COGNITION_MCP_BINDINGS` admits a server URL, authentication mode and credential or workload profile together. Enable MCP outbound transport and its origin separately. For MCP OAuth, list exact metadata, registration, authorization and exchange routes in `oauth_endpoints` when an origin hosts multiple services. Use `oauth_origins` only when granting every route at the origin. Keep the protected resource URL exact. Revocation takes effect when the runtime loads the new deployment settings.

Configure `COGNITION_RATE_LIMIT_PER_MINUTE`, `COGNITION_RATE_LIMIT_BURST` and `COGNITION_RATE_LIMIT_MAX_BUCKETS`. Native session creation and message submission, A2A send, provider probes and OAuth initiation/callback each debit one token from the same trusted-scope budget. An unscoped installation has one shared budget. Strip caller-supplied scope headers at ingress and inject verified values. A depleted budget returns a retry interval in seconds. A new scope at capacity must wait for an existing bucket to refill.

Native clients can read `GET /sessions/{session_id}/runs/{run_id}/events/stream` with `Last-Event-ID` or `after_sequence`. The header takes precedence. The cursor is an exclusive durable session sequence. Select `builder` or `end_user` visibility. The read returns retained records and closes when the terminal attempt is drained. Transient token frames from the sending connection have no durable cursor. After retention removes the run the read returns 404.

The process probe at `/health` reports `active_sessions: null`. Use `/ready` for storage readiness. The installed wheel provides `cognition`, `cognition-server` and `cognition-cli`. Replace the old `cognition-client` entry with `cognition-cli`. Deploy file-owned configuration through the application deployment, and restart after changing file defaults.

Run `COGNITION_DATABASE_URL=... cognition config-preflight` against an existing database with the proposed deployment grants before cutover. The command uses a read-only transaction. The base wheel supports SQLite. Install the `deploy` extra for PostgreSQL. Exit status 2 means the inspection could not run. It lists record references and incompatible fields. Exit status 1 means review is required. Register the intended binding and republish mutable definitions before resuming affected work.


The chart defaults to one replica, the Kubernetes sandbox backend and an externally supplied Secret named `cognition-db-credentials` with a PostgreSQL URI in key `uri`. Configure `config.providerBindings`, `config.asyncDelegateBindings`, `config.sandbox.bindings` and `config.mcp.bindings` through operator-controlled values. For local development with trusted shell execution, select `config.sandbox.backend=local` and `config.sandbox.allowUnsafeLocalExecution=true` together. Scope headers must originate from authenticated ingress.

New native and A2A attempts expose `metadata.dispatch_status` on the run record. A committed `pending` attempt has accepted its input and still needs an execution claim. A `claimed` attempt may have contacted its provider. If its worker exits, inspect the original attempt by its IDs, cancel or abort it, and submit fresh work with a new idempotency key after checking external side effects. Cancellation fences a delayed dispatch. Retrying the original request recovers the existing attempt.


### Upgrading clients, images and Helm values

| Existing selection | Replacement |
| --- | --- |
| Serialized middleware class or response type | A supported middleware name with typed options, a bounded inline object schema, or a schema in `COGNITION_REGISTERED_RESPONSE_FORMATS` |
| Prompt filename or MLflow reference in a builder request | A key in `COGNITION_REGISTERED_FILE_PROMPTS` or `COGNITION_REGISTERED_MLFLOW_PROMPTS`. Mount operator-owned file prompts under the server workspace's `.cognition/prompts/`. |
| API update or rollback of deployment files | Deploy the desired files and restart. Change builder defaults through exact-scoped `/config/defaults/provider` or `/config/defaults/agent`. |
| `config.agent.skills` or `config.skillSources` | Populate `.cognition/skills/<name>/SKILL.md` through the deployed workspace or chart `config.skills`. Remove retired selectors before rendering. |
| Raw scope selectors on sandbox resources | Select sandbox pods with `cognition.io/sandbox=true` and correlate the claim with `cognition.io/assignment`. Reserve the router and server pod labels for the corresponding workloads. |
| Standalone embedded runtime | Pass a trusted model object or select an admitted model. Supply owned config and artifact stores and call `await runtime.aclose()` when finished. Scoped embedded threads use a digest of scope and logical thread ID. Review ownership before moving old embedded checkpoints. |

An API-key binding without a credential source supplies a nonsecret placeholder for key-based SDKs. A real credential requires its environment name in the grant. Vertex AI uses deployment ADC, `COGNITION_VERTEX_PROJECT` and the granted region. A remote async delegate requires its exact URL, graph ID and SDK credential source in `COGNITION_ASYNC_DELEGATE_BINDINGS`. Remote executor authorization belongs to that deployment. Cognition supports local middleware inheritance for synchronous children. Give remote graphs only the capabilities their own execution policy permits.

For MicroVM graphs using inherited file tools, supply an image with Python 3, a POSIX shell,
GNU coreutils and the authenticated execution and transfer endpoints. Deep Agents
provides the file operations. Its `write_file` replaces existing files. Call
`edit_file` for a targeted change. Custom images should exercise both small
inline edits and large edits using guest scratch storage.

Blocking the named `execute` tool denies Agent-supplied shell commands. The
file tools still run framework-generated operations inside the guest. Blocking
`execute` alone makes no workspace-only confinement guarantee.

Retain `/workspace/files` for 0.17.2 callers, graphs with approval-gated shell
access, filesystem rules or custom middleware, and synchronous children whose
tool selection or independent policy requires bounded operations. Their bounded path keeps the create-only
contract. The packaged MicroVM command server and Kubernetes sandbox support
this endpoint. Package the default image with
`examples/aws-lambda-microvm-default-runtime/scripts/package-runtime.sh`.
The HTTP capture limit and provider-confirmed retirement apply to command deadlines. An unavailable provider can leave teardown pending. Keep the reservation and reconcile its observed state before replacement.

### Model gateways with scoped paths

A standalone deployment with a fixed endpoint uses the existing provider
binding with `base_url`. A multi-tenant application can configure one
OpenAI-compatible gateway and use authenticated scope values in its path.

```json
{"shared":{"scope":{},"provider":"openai_compatible","models":["assistant"],"api_key_env":"GATEWAY_API_KEY","base_url_template":"https://models.internal/tenants/{tenant_id}/agents/{agent_id}/v1"}}
```

Set this JSON in `COGNITION_PROVIDER_BINDINGS`. Configure the named keys in
`COGNITION_SCOPE_KEYS` and require scoping. The trusted ingress must discard
incoming scope headers and set their values after authorization. Include all
dimensions needed to identify the destination. Each substitution is one path
segment containing 1–128 ASCII letters, digits, underscores or hyphens. The
scheme, authority, credential reference and permitted model IDs are deployment
configuration. A builder can select the named binding or register its exact
resolved URL. Cognition checks stored and pinned selections against the
current scope before use. Template expansion performs no I/O.
