# Changelog

All notable changes to Cognition are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.0.0/).
Versioning follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [Unreleased]

## [0.18.0] — 2026-12-14

### Added

- Agents can [delegate work to a peer](docs/guides/a2a.md#delegate-a-task-to-a-peer) when the operator enables `COGNITION_OUTBOUND_A2A_ENABLED` and the Agent, caller and tool permissions allow it. Outbound invocation is disabled by default.
- Cognition distinguishes peer approval, requests for input, ongoing work and uncertain delivery. A continuation uses the original task and peer. Replaying the same operation recovers its result. Changed requests are rejected. Task and session cleanup remove owned peer records.
- A deployment can install middleware to discover a bound peer’s authenticated extended Agent Card. Existing send-only transports remain compatible. See the [outbound peer discovery guide](docs/guides/a2a.md#authenticated-outbound-peer-discovery).

### Fixed

- A2A sends and streaming status updates now include the same UTC status timestamp returned by `GetTask` for that transition.
- Direct and gateway A2A clients now send JSON-RPC requests as `application/json`, so Cognition peers can accept them.
- A2A 1.0 endpoints reject unsupported major or minor versions before starting a task. Numeric patch versions such as `1.0.1` remain compatible.
- The [official A2A TCK](https://github.com/a2aproject/a2a-tck/pull/276) now recognizes the required unsupported-media error. Release reports list manual and untested requirements separately. The updated automated score includes untested requirements, so scores from older releases use a different denominator.
- Cognition finishes writing the checkpoint before announcing an approval interrupt, so clients can resume as soon as they receive it.
- Concurrent first-use SQLite sessions now share the checkpoint and Store connections safely.
- Lambda MicroVM teardown now completes when AWS explicitly identifies the tracked VM as missing. A permission error or a response naming a different VM still records a failed teardown.
- Lambda MicroVMs can keep the native shell-backed file tools when all installed middleware declares compatibility and Agent and child policies permit them.

### Upgrade notes

- Before starting 0.18.0 against an existing PostgreSQL database, run `cognition db upgrade` with the target version. Revision 013 is required even when outbound A2A is disabled. Standalone SQLite upgrades on initialization. Reconcile pending revision 012 calls before upgrading because their task owners cannot be inferred. See the [deployment guide](docs/guides/deployment.md).
- Embedded peer calls require stable task and session IDs. Gateway users must configure A2A credentials explicitly. A caller-supplied flag cannot authorize a resend.

## [0.17.3] — 2026-11-30

### Fixed

- Lambda MicroVM Agents can use the native Deep Agents file tools when the named `execute` tool is blocked. Cognition denies direct Agent shell commands while allowing the framework to read and edit files inside the assigned guest.
- Inherited `write_file` creates or replaces a file. Use `edit_file` for a targeted change. Images for callers on 0.17.2 or graphs requiring bounded filesystem operations still need `/workspace/files`. See the [MicroVM deployment guidance](docs/guides/deployment.md).

## [0.17.2] — 2026-11-30

### Fixed

- AWS Lambda MicroVM downloads preserve bounded error responses. A missing optional workspace file such as `AGENTS.md` no longer aborts an Agent turn as an invalid path. Permission failures remain distinct. The workspace file protocol and database schema 011 are unchanged.

## [0.17.1] — 2026-11-30

### Added

- Operators can configure an OpenAI-compatible model gateway with a fixed origin and path segments derived from authenticated scope keys. One provider ID can serve multiple scoped endpoints. Provider registration, probes and pinned run admission check the resolved destination against the deployment binding. See [scoped gateway configuration](docs/guides/deployment.md#model-gateways-with-scoped-paths).

### Upgrade notes

- Existing fixed endpoint bindings continue to work. When switching an existing gateway path to a template, reconcile the stored provider URLs and review pinned run findings from `cognition config-preflight` before resuming affected work. Cognition 0.17.1 uses schema 011.

## [0.17.0] — 2026-11-30

### Added

- Builders can publish optional, data-only A2A discovery extensions on individual Agent Cards. Existing cards and stored definition digests retain their previous shape when extensions are omitted.

### Changed

- Updated the runtime to Deep Agents 0.7.43, LangChain 1.5.2 and LangGraph 1.2.24. The OpenAI and Anthropic transports enforce the deployment redirect policy on the updated SDKs.

### Fixed

- PostgreSQL startup checks the Alembic revision before accepting traffic. Revision 008 preserves valid legacy idempotency keys in JSON and JSONB metadata columns and reports conflicting records before changing the schema.
- The standalone quick start authorizes its seeded OpenAI provider and streams the first reply with the documented deployment settings.
- Managed MCP calls propagate the durable invocation run ID. Transient transport failures are contained without replaying tool calls.

### Upgrade notes

- Agent middleware names and registered or inline output schemas replace serialized Python imports. Register file and MLflow prompts through deployment settings. Protected provider, sandbox, MCP and remote delegation bindings govern saved configuration and execution, including probes. Unadmitted definitions remain available for operator inventory through `cognition config-preflight`.
- Scoped mutations require an exact, API-owned record. Deployment file mutation and rollback endpoints have been removed. Ship infrastructure settings through the deployment. A read of inherited configuration continues to resolve a unique most-specific match.
- Schema 011 covers scoped session and run admission, shared budgets, encrypted single-use OAuth handoffs and checkpoint ownership. Native SSE clients can reconnect to a retained run using its durable sequence. Stop writers and review the [cutover and recovery procedure](docs/guides/deployment.md#runtime-hardening-branch-cutover) before upgrading.
- Chart installs default to one replica and a Kubernetes sandbox. Set a database Secret and install the sandbox controller, router and template. File operations require the updated sandbox runtime. The router admits only server pods and the command port admits only the router. Use the assignment digest label for correlation.
- Use `cognition-cli` for the packaged client. The broken `cognition-client` entry point, unused graph-cache helpers and unconsumed workspace watcher have been removed. Read server liveness at `/health` and dependency readiness at `/ready`.

## [0.16.3] — 2026-10-09

### Fixed

- Pin the digest of the validated Agent definition stored in each new run
  manifest. Older scoped Agent records with sparse definition JSON no longer
  fail pinned runtime verification when validation supplies default fields.
  Existing definitions and run manifests remain unchanged.

## [0.16.2] — 2026-09-30

### Fixed

- Allow Agent-owned Streamable HTTP MCP servers to disable the optional standalone
  GET notification stream with `server_notification_stream: false`. Preserve the
  existing default, authentication, POST-response SSE, and session cleanup.

## [0.16.1] — 2026-09-23

### Fixed

- Recover a lost Lambda MicroVM lease on subsequent use only after the provider
  confirms termination or absence. Preserve the logical session and trusted
  profile/scope while acquiring replacement compute through existing initialization.
- Refresh generic runtime initialization on resume and retain ownership when
  provider state or command dispatch is ambiguous. Commands that may have begun
  are not automatically replayed.
- Release process-local sandbox quota reservations after confirmed teardown.
  Add typed provider quota failures and bounded launch throttling retries.
- Preserve Python 3.11/3.12 telemetry typing compatibility.

### Limitations

- Sandbox ownership and quota accounting remain process-local and scope-specific.
  This release does not provide distributed quotas, automatic eviction, or
  exclusive workspace writers. Previously dispatched remote commands may finish
  after cancellation; completed side effects are not rolled back.

## [0.16.0] — 2026-09-13

### Added

- Optional definition-driven publication policy that enforces the current exact
  scope and bounded deployment limits before a sandbox file can become an A2A
  deliverable.
- Generic deployment-owned HTTPS sandbox initialization with bounded transient
  material, including Lambda MicroVM support.
- Optional, scope-aware inactive runtime-record maintenance with preview,
  cursor, retry, and active-dependency protection.
- Idle-only, non-destructive sandbox release observations that preserve session
  history and distinguish confirmed, pending, and untracked provider teardown.
- File-body and descriptor classification for operator-managed S3 Lifecycle
  policies, plus unavailable-content behavior when expired bytes are retrieved.

### Fixed

- Task cancellation interrupts silent async graph steps and closes the selected
  A2A execution stream, including when another replica receives cancellation.
  Already-dispatched remote commands may finish within their timeout.
- Sandbox registration no longer races pending teardown, and Kubernetes
  termination failures retain handles for observation and retry.
- Resumed Lambda executions revalidate their current sandbox profile before
  acquisition, and explicit null Agent sandbox overrides are honored.
- Legacy task response identity and history remain intact when the stored final
  response body has expired.

## [0.15.0] — 2026-09-08

### Added

- Optional per-Agent A2UI v1.0 Candidate support: discovery, negotiation,
  validated structured UI batches and renderer input over A2A data Parts.
  Bundled schemas and the Basic catalog are pinned for offline validation.

- Explicit sandbox-file publication as scoped A2A `raw` or `url` Parts, plus
  validated structured agent results as `data` Parts. Publication verifies S3
  bytes before activation and preserves durable references for URL refresh.
- Reusable OTel latency measurements for runtime, checkpoint, sandbox,
  publication and retrieval operations; optional caller-owned MicroVM SDK tracing.
- Operator guidance for builder-owned S3 Files workspaces and published-file
  retention, with a concise historical validation record.

### Fixed

- Blocking artifact S3 I/O now runs off the event loop using a reusable,
  bounded client transport.
- Repeated runs reuse the exact-scope session sandbox; pending teardown retains
  ownership and quota, and released MicroVM handles cannot relaunch. Ownership
  remains process-local; distributed recovery is not provided.
- Published-file paths respect the assigned sandbox workspace root, including
  custom roots, while rejecting traversal and sibling-directory access.
- Authorized retrieval reports missing published content without changing
  artifact identity. Operators can select new published bodies using S3 object
  tags and configure URL-only publication; existing inline history is retained.


## [0.14.1] — 2026-09-02

### Fixed

- Added an idempotent database migration for Agent definitions persisted before
  the final v0.14 schema. The migration removes retired inline `skills` and
  `tools` fields, preserves public `a2a.skills`, and refreshes Agent revision
  identity so upgraded definitions remain readable under strict validation.

## [0.14.0] — 2026-08-14

### Changed

- Replaced Cognition-owned inline Skill bundles and the custom Skills backend
  with Deep Agents native discovery from the builder-mounted sandbox workspace
  `skills/` directory.
- Added the explicit remote sandbox workspace-root contract and limited
  S3-compatible storage to durable artifact/file bodies behind authoritative
  database manifests.

## [0.14.0-rc.3] — 2026-08-04

### Fixed

- Aligned the Agent-owned Skills backend with the current Deep Agents backend
  protocol so embedded Skill bundles are discovered and loaded through the
  pinned Agent revision.
- Added concurrent two-server workload token-exchange coverage to verify that
  one deployment profile obtains and uses distinct exact-audience tokens for
  each canonical MCP server.

## [0.14.0-rc.2] — 2026-08-03

### Highlights

- Updated Cognition to Deep Agents 0.7 and aligned Agent Skills, MCP tools,
  sandbox binding, and backend composition with Deep Agents-native extension
  points.
- Made Skills and MCP server declarations part of immutable, scope-owned Agent
  revisions so every run executes against one pinned capability snapshot.
- Added four standards-oriented MCP authentication modes: anonymous transport,
  standard MCP OAuth, workload token exchange, and static bearer credentials.
- Added S3-compatible durable storage for file and artifact bodies while keeping
  authoritative metadata and runtime state in the configured database.

### Breaking Changes

- Removed the global MCP server registry and its API. MCP servers are now
  declared on Agent definitions, with no compatibility layer.
- Removed the standalone Skill registry and API. Skill bundles are now stored
  in complete Agent revisions, with no compatibility layer.
- Production deployments no longer implicitly fall back to host-local durable
  storage. Builders must configure durable database and S3-compatible storage;
  SQLite, in-memory storage, and local filesystems remain supported deployment
  choices when explicitly selected.
- Raw MCP authorization headers and provider credentials are not part of Agent
  configuration. Authentication behavior is selected by typed server auth
  configuration and deployment-owned profiles.

### Added

- Added direct MCP OAuth discovery and authorization handoff, encrypted and
  scope-partitioned OAuth token persistence, refresh handling, and canonical
  server-resource isolation.
- Added workload token exchange using ambient workload identity, exact
  audience-bound tokens, trusted model-invisible runtime context, and
  builder-controlled live gateway authorization.
- Added static bearer authentication as a supported but not recommended MCP
  transport option for deployments that require it.
- Added per-server MCP discovery, canonical tool identities, required and
  optional server failure semantics, and durable scope-aware readiness
  observations with freshness state.
- Added digest-addressed S3 object publication, read-after-write verification,
  persisted SHA-256 and size metadata, and checksum verification on every read.
- Added startup and readiness verification for the selected S3-compatible
  backend, including Garage-backed integration coverage.

### Security

- Updated vulnerable transitive and direct dependencies, including MCP,
  GitPython, Pillow, pyasn1, Click, and langgraph-checkpoint, and verified the
  resolved project environment with `pip-audit`.
- Kept MCP credentials, tokens, authorization headers, scopes, tool arguments,
  and results out of persisted Agent configuration and bounded their exposure
  in telemetry and readiness projections.

## [0.13.1] — 2026-07-29

### Added

- Added release-bound A2A v1 compatibility evidence: one pinned, unchanged
  official TCK workflow records applicable `MUST`, `SHOULD`, and `MAY` findings
  without blocking v0.13.1, and attaches versioned reports plus Cognition's
  interpretation to every GitHub release.

### Fixed

- Avoid duplicate CI runs when a release branch has both a push and an open
  pull request.

- Reject inbound A2A Parts whose explicit `mediaType` is not advertised by the
  selected Agent Card before model execution, returning the protocol content
  type error consistently for unary and streaming sends.

## [0.13.0] — 2026-07-27

### Highlights

- Reworked Cognition into a stricter multi-tenant Agent CRUD runtime: deployments start without built-in platform Agents, builders explicitly provision every Agent, and runtime data access is enforced at exact effective-scope boundaries.
- Added v0.13 runtime identity primitives for safer shared deployments, including canonical `scope_key` values, Agent revisions, definition digests, pinned run manifests, scope-aware graph-cache keys, and bounded runtime caches.
- Rebuilt Agent observability around canonical OpenTelemetry: one durable `cognition.agent.run` trace per run attempt, native LangGraph/model/tool/subagent spans under the same trace, byte-bounded OTLP export, and MLflow routing through the Collector instead of Cognition-owned autologging.
- Replaced Cognition's estimated token accounting with provider-authoritative Usage Events sourced only from LangChain `AIMessage.usage_metadata`; Cognition no longer tokenizes text, fabricates zeroes, or calculates costs.
- Preserved Cognition's backend mission by keeping tenant IAM, billing, trace retention, redaction, MLflow experiment ownership, and publishing UX as builder/operator responsibilities.

### Breaking Changes

- Removed implicit default Agent provisioning. New projects must create Agents before starting sessions, and `POST /sessions` now requires an explicit `agent_name`.
- Removed the reserved-name behavior for formerly built-in Agents. Names such as `default` are now ordinary builder-owned Agent names when explicitly provisioned.
- Removed the Cognition token counter and all character/text-derived token estimates from billable usage. Legacy usage fields remain for compatibility but are nullable when provider metadata is unavailable.
- Removed the Cognition MLflow startup shim and `COGNITION_MLFLOW_*` tracing configuration. MLflow is now configured as an OpenTelemetry Collector destination.
- Removed the pre-release `COGNITION_NATIVE_AGENT_TRACING` destination switch. Direct MLflow or LangSmith destination modes are no longer Cognition runtime settings.
- Mixed v0.12/v0.13 writers are unsupported during migration. Operators should drain writes before applying the scope-key, Agent-revision, and runtime-manifest migration path.

### Added

- Added exact-scope API Agent CRUD identity using canonical `scope_key`, monotonically increasing Agent `revision`, and stable `definition_digest` values.
- Added `revision` and `definition_digest` to Agent responses, plus ETag/conditional mutation support for stale-write detection.
- Added persistent run-manifest resolution so each run pins the Agent revision and dependency digests once at creation; later Agent or dependency updates affect only future runs.
- Added scope-aware runtime isolation for sessions, runs, events, tasks, messages, checkpoints, artifacts, cleanup, mutation, and deletion paths across memory, SQLite, and PostgreSQL storage.
- Added composite scope indexes and storage-side pagination for scoped Agent/config and runtime lookups, with CI-sized PostgreSQL validation coverage for 10,000 config rows, 1,000 scopes, and 50,000 sessions.
- Added bounded LRU/TTL caches for compiled Agent graphs and per-session services, including eviction metrics and deterministic terminal cleanup.
- Added strict production execution settings that fail closed for unsupported host/local execution, attached Python tools, unsafe callbacks, and sandbox fallback paths unless explicit development flags are enabled.
- Added operator-controlled callback origin allow-listing; per-message callbacks are denied unless their HTTPS origin is explicitly approved.
- Added provider-authoritative `usage.recorded` events with `complete`, `partial`, and `unavailable` statuses, per-model aggregation, streaming deduplication, cache-token fields, and subagent/mixed-model support.
- Added OpenTelemetry `MeterProvider` wiring for auto-instrumented GenAI token and operation-duration metrics, exported through the Collector to Prometheus.
- Added byte-bounded OTLP trace export with configurable maximum encoded request size, queue size, export timeout, batch splitting, oversize-span accounting, and telemetry health metrics.
- Added curated OpenTelemetry Agent tracing docs, ADR-0002, and a detailed tracing/usage proposal covering builder responsibilities, Collector fan-out, MLflow behavior, and validation expectations.

### Changed

- Agent runtime resolution now separates exact-scope API-created Agents from explicitly shared file-based fallback definitions; broader API-Agent inheritance is not used for runtime execution.
- Graph cache identity now includes scope fingerprint, Agent revision, manifest digest, sandbox backend identity, model identity, and relevant runtime settings; cached graphs resolve the current run's sandbox dynamically.
- Runtime metrics and logs now avoid high-cardinality tenant/session/run/tool/model/path labels and expose bounded operational evidence for scope denials, manifest pinning, cache decisions, sandbox lifecycle, strict-execution rejection, and telemetry export health.
- Request logging and metrics middleware now use pure ASGI timing so streaming durations cover the full response body.
- LangSmith's OpenTelemetry-only bridge is used as the LangGraph/LangChain span adapter on Cognition's global tracer provider; it does not create a direct LangSmith export path.
- OpenLLMetry LangChain instrumentation is retained only for standard GenAI metrics. Duplicate metric-adapter spans are filtered before OTLP export.
- MLflow local Compose support now routes through the Collector's `otlphttp/mlflow` exporter with gzip compression and an operator-provided `MLFLOW_EXPERIMENT_ID`.
- CLI usage display now reports exact, partial, or unavailable provider usage instead of estimated values or fabricated zeroes.
- The architecture documentation set now treats the code-derived architecture docs and ADR index as the official future-tracking surface.

### Fixed

- Fixed cross-scope runtime access so wrong-scope identifiers return not-found for sessions, runs, events, tasks, messages, checkpoints, artifacts, cleanup, mutation, and deletion paths.
- Fixed API-created Agent lookup so same-name Agents in sibling, partial, empty, and exact scopes cannot bleed into one another at runtime.
- Fixed stale graph reuse by binding cache identity to pinned runtime manifests and exact runtime identity instead of mutable process-level service objects.
- Fixed long-run telemetry drops caused by OTLP requests exceeding common Collector payload limits.
- Fixed trace splitting where Cognition and LangGraph spans could appear as separate semantic traces for the same run attempt.
- Fixed duplicated trace noise from framework hook wrappers, ASGI send/receive spans, probe endpoints, and duplicate GenAI instrumentation.
- Fixed incorrect usage projection where Cognition text estimates could disagree with provider-reported token metadata.
- Fixed misleading final-message token attribution by no longer writing run totals into the assistant message's `token_count`.
- Fixed `/context` fallback usage estimation so `estimated_tokens` remains `null` unless authoritative persisted usage exists.
- Fixed MLflow configuration ownership by removing Cognition startup experiment creation and placing endpoint/experiment routing in the Collector.
- Fixed release image packaging so the documented `cognition db upgrade`, `cognition db current`, and related Alembic migration commands are installed in the container alongside the required migration dependencies.
- Fixed SQLite Alembic migration URLs to use SQLAlchemy's async SQLite driver so documented migration commands can run against disposable and development SQLite databases.

### Security

- Hardened multi-tenant runtime storage boundaries with fail-closed exact-scope checks for every persisted runtime resource touched by v0.13 work.
- Restricted model-directed execution so production deployments do not silently fall back to host-local paths when sandbox execution is unavailable.
- Prevented builder-controlled callback URLs from being used unless their HTTPS origin is operator-approved.
- Kept trace redaction, trace retention, trace access control, MLflow experiment ownership, credentials, tenant authorization, and billing policy outside Cognition and under builder/operator control.

### Validation

- Added regression coverage for same-name Agent isolation, storage-level scope failures, runtime manifest pinning, graph-cache invalidation, strict execution rejection, callback origin denial, bounded OTLP batching, provider usage aggregation, auto-instrumented GenAI metrics, and curated trace shape.
- Validated the branch with full unit tests, Ruff, strict mypy, strict MkDocs, Collector configuration validation, local Compose observability smoke testing, and `git diff --check`.

## [0.12.0] — 2026-07-22

### Highlights

- Replaced Cognition's preview A2A adapter with an A2A 1.0 JSON-RPC runtime backed by the same durable, scope-aware execution lifecycle as the native API.
- Added bidirectional `text`, `data`, `raw`, and `url` Part handling, durable coalesced artifact streaming, reconnect-safe replay, and bounded resource consumption for production A2A integrations.
- Expanded Agent Card configuration so builders can publish human-readable names, externally routed interface URLs, authentication discovery metadata, skills, and supported MIME modes without exposing private runtime identifiers.

### Breaking Changes

- Removed the preview A2A v0.3 translation layer. A2A clients must use the A2A 1.0 JSON-RPC methods, wire representations, and streaming envelopes.
- Replaced process-local A2A task state with durable runtime tasks. Task state created by older preview releases is not migrated into the v0.12.0 lifecycle.
- Consolidated A2A agent configuration under the typed `a2a` object. The pre-release flat `a2a_exposed` and `a2a_public_interface_url` fields are no longer supported.

### Added

- Added durable `RuntimeTask` persistence for memory, SQLite, and PostgreSQL backends, including A2A send, streaming send, get, list, cancel, and subscribe operations.
- Added message-id idempotency with request-fingerprint conflict detection, interrupted-task continuation, cancellation-race handling, and deterministic terminal task projection.
- Added durable, coalesced artifact-update events with ordered replay, multiple-subscriber isolation, slow-consumer protection, and terminal-state recovery after reconnects or restarts.
- Added configurable inbound and generated-output limits, terminal-task retention cleanup, A2A Prometheus metrics, OpenTelemetry spans, and structured correlation fields.
- Added ordered inbound normalization for A2A 1.0 `text`, `data`, `raw`, and `url` Parts. Inline content and URL references are persisted as inert, task-linked artifacts under the exact effective scope; Cognition does not fetch URL Parts implicitly.
- Added builder-configurable Agent Card display names, public interface URLs, authentication schemes and requirements, public skills, and default or per-skill MIME modes.
- Added official A2A 1.0 JSON-RPC TCK coverage to CI and the pre-release image validation workflow.

### Fixed

- Preserved every DataPart JSON value and all inbound Part and Message context through task persistence, model rendering, and durable artifact replay.
- Enforced exact effective-scope isolation for public A2A route resolution and persisted task, message, event, and artifact access.
- Enforced each agent's configured execution timeout across native and A2A streaming, producing a durable `EXECUTION_TIMEOUT` failure when a provider stalls.
- Ensured replayed subscriptions terminate with the persisted terminal task state after all artifact updates have been delivered.
- Removed the A2A-specific `response_format` projection so generic A2A response typing is not coupled to a deployed Pydantic model.

### Security

- Added fail-closed scope checks, bounded Part and output sizes, and non-fetching URL Part semantics to prevent cross-scope fallback and unbounded or implicit external input processing.

### Changed

- Native REST/SSE and A2A execution now share `AgentTaskRuntime`, persistence, timeout, and observability primitives instead of maintaining separate task truth.
- Synthesized Agent Card skills use a public `primary` identifier and display metadata rather than Cognition's private runtime lookup name.

## [0.12.0-rc.7] — 2026-07-22

### Fixed

- Removed the A2A-specific `response_format` projection: a deployed Pydantic model no longer determines whether a generic A2A response becomes a DataPart.
- Preserved every A2A DataPart JSON value and all inbound Part and Message context through canonical task persistence, model rendering, and durable artifact replay.

## [0.12.0-rc.6] — 2026-07-21

### Added

- Added durable, coalesced A2A artifact streaming with replay-safe subscriptions, request fingerprint conflict detection, inbound and generated-output limits, scope-aware terminal-task retention cleanup, and A2A runtime telemetry.

### Fixed

- Projected validated Deep Agents `structured_response` state as an outbound A2A data artifact and added bidirectional wire coverage for text, data, raw, and URL Parts.
- Enforced `agent.config.timeout_seconds` as a shared execution deadline. Stalled provider streams are aborted and native or A2A callers now receive a terminal `EXECUTION_TIMEOUT` failure instead of an indefinitely open response.
- Ensured replayed A2A task subscriptions end with the durable terminal task state after artifact-update events.

## [0.12.0-rc.5] — 2026-07-19

### Added

- Added ordered inbound A2A 1.0 `text`, `data`, `raw`, and `url` Part normalization. Inline bytes and URL references become inert, task-linked artifacts under the request's exact scope; URL Parts are never fetched implicitly.
- Added `COGNITION_A2A_MAX_RAW_PART_BYTES` to reject oversized inline inputs before model execution, and advertised generic `application/json` input support in generated Agent Cards.
- Added builder-configurable public A2A skills and default/per-skill MIME modes for Agent Card discovery.

### Changed

- Consolidated all A2A-only agent configuration under the typed `a2a` object: `exposed`, `public_interface_url`, `default_input_modes`, `default_output_modes`, and `skills`. The pre-release flat `a2a_exposed` and `a2a_public_interface_url` fields are replaced by this nested contract.

## [0.12.0-rc.4] — 2026-07-18

### Added

- Added deployment-level `COGNITION_A2A_SECURITY_SCHEMES` and `COGNITION_A2A_SECURITY_REQUIREMENTS` configuration for canonical A2A authentication discovery metadata.

### Fixed

- Generated Agent Cards now publish validated security schemes and requirements for gateway-protected A2A endpoints, fail startup on invalid metadata or undeclared scheme references, and retain unauthenticated defaults when the settings are omitted.
- Updated the reported Cognition version to `0.12.0-rc.4` for the new release candidate.

## [0.12.0-rc.3] — 2026-07-18

### Added

- Added optional `display_name` agent configuration for human-readable A2A Agent Card and synthesized skill presentation without changing the stable runtime lookup name.
- Added optional `a2a_public_interface_url` agent configuration for builder-routed public A2A endpoints.

### Fixed

- Agent Cards now advertise the configured public A2A interface URL exactly when supplied, while preserving the request-derived `/a2a/{agent_name}` fallback for existing definitions.
- Updated the reported Cognition version to `0.12.0-rc.3` so card and health metadata match the published release candidate.

## [0.12.0-rc.1] — 2026-07-15

### Highlights

- Replaced Cognition's preview A2A adapter internals with a strict A2A 1.0 JSON-RPC server backed by the same durable execution lifecycle used by native APIs.
- Added a protocol-neutral `RuntimeTask` aggregate so task identity and state remain durable while each `SessionRun` represents one execution attempt.
- Preserved exact builder-authorized `effective_scope` isolation across A2A agents, tasks, contexts, messages, events, artifacts, cancellation, and subscription.

### Breaking Changes

- Removed the previous A2A v0.3 compatibility translation and the internal `server.app.protocols.a2a.wire` module. A2A clients must use the A2A 1.0 JSON-RPC contract, version negotiation, ProtoJSON field representations, and stream envelopes.
- Replaced the process-local A2A task store and `taskId`-to-`run_id` mapping with durable runtime tasks. Preview task state created by older processes is not carried into the new task model.
- Terminal A2A tasks now reject continuation and subscription according to the strict lifecycle contract instead of accepting ambiguous follow-up work.

### Added

- Durable runtime-task storage for memory, SQLite, and PostgreSQL backends, with Alembic migration `004_add_runtime_tasks`.
- Strict A2A operations for send, streaming send, get, list, cancel, and subscribe, including cursor pagination and structured protocol errors.
- Message-id idempotency, interrupted-task continuation, cancellation-race handling, durable artifact projection, and reconnect-safe task subscription.
- A2A 1.0 Agent Cards and response version headers for every explicitly exposed agent.
- A TCK system-under-test harness and CI coverage for the strict JSON-RPC surface.

### Changed

- Native REST/SSE and A2A execution now share `AgentTaskRuntime` lifecycle and persistence primitives instead of maintaining independent task truth.
- Added direct SQLAlchemy and Alembic runtime dependencies required by Cognition's existing schema and migration surfaces.
- Generated MkDocs output under `site/` is ignored so local documentation builds do not dirty release worktrees.

---

## [0.11.0] — 2026-07-10

### Highlights

- Introduced the AWS Lambda MicroVM sandbox backend as a production-oriented isolation option for Cognition agents, alongside the existing local, Docker, and Kubernetes sandbox backends.
- Added scoped sandbox profiles and per-agent Lambda MicroVM execution roles so builder platforms can run tenant/project/user-scoped agents with least-privilege AWS access.
- Added a builder-owned default Lambda MicroVM runtime image path, including commented runtime source, packaging script, Terraform image creation template, and Cognition-ready sandbox profile output.
- Hardened Lambda MicroVM lifecycle behavior with quota release, verified teardown, token-free lifecycle metadata, and operator-grade lifecycle events/logs.

### Added

- `aws_lambda_microvm` sandbox backend support with a dedicated `packages/langchain-aws-lambda-microvms` runtime adapter and Cognition integration wrapper.
- Lambda MicroVM `SandboxProfile` configuration for image ARN/version, region, memory, storage, duration, idle policy, egress mode, network connector ARNs, logging, quotas, and default execution role.
- Agent-level `sandbox_profile` and `sandbox_execution_role_arn` fields, with execution roles resolved from trusted config/API data instead of model or tool arguments.
- Runtime command-server contract for Lambda MicroVM images: `/healthz`, `/execute`, `/upload`, `/download`, and safe lifecycle hook endpoints.
- Public Lambda MicroVM documentation under `docs/concepts/sandboxes/aws-lambda-microvm/`, plus reusable Terraform examples for sandbox prerequisites and default runtime image creation.

### Fixed

- Fixed scoped API-created agents so `POST /sessions`, session agent updates, and runtime execution resolve primary agents using the effective request/session scope.
- Removed unsafe runtime fallback to the `default` agent when a session references a missing scoped agent; missing runtime definitions now fail explicitly.
- Fixed Lambda MicroVM quota accounting so terminal runs/sessions release concurrent-session quota without requiring session deletion, while preserving start-rate history.
- Fixed `/health.active_sessions` to count only non-terminal sessions.
- Verified Lambda MicroVM teardown before reporting completion, with bounded AWS `GetMicrovm` polling and explicit `teardown_complete`, `teardown_pending`, and `teardown_failed` phases.
- Fixed agent graph cache identity for string model IDs and provider/model configuration so agent-level model overrides do not reuse stale compiled graphs.
- Aligned sandbox backend file/glob behavior with the upgraded Deep Agents backend protocol.

### Security

- Refreshed locked runtime dependencies to resolve Dependabot alerts for `pydantic-settings`, `langsmith`, `langchain`, `langchain-anthropic`, `starlette`, `cryptography`, `aiohttp`, `python-multipart`, and `pyjwt`.
- Kept Lambda MicroVM proxy auth tokens and raw role credentials out of persisted lifecycle metadata, logs, and SSE events.

### Changed

- Refreshed the v0.11 runtime dependency family, including Deep Agents, LangChain, LangGraph, FastAPI/Starlette, OpenTelemetry, provider adapters, OpenAI, and MLflow deploy dependencies.
- Reorganized public sandbox documentation under `docs/concepts/sandboxes/` with backend-specific pages for local, Docker, Kubernetes, and AWS Lambda MicroVM sandboxes.

---

## [0.10.4] — 2026-06-15

### Fixed

- Fixed per-agent tool policy persistence for `POST /agents` and `PATCH /agents/{name}` so API-provided `blocked_tools` and `excluded_tools` are stored in ConfigRegistry, returned by `GET /agents/{name}`, and forwarded into runtime policy middleware.
- Fixed inherited Deep Agents harness tool visibility for per-agent `excluded_tools` so tools such as `grep` can be removed from the model-visible tool list before the model can select them.
- Fixed scoped `PATCH /agents/{name}` responses to reload the same scoped agent row that was updated.
- Fixed scoped custom primary agent validation for `POST /sessions` and `PATCH /sessions/{session_id}` so agents visible through scoped `GET /agents` can be bound to new or updated sessions.
- Fixed runtime agent resolution so sessions bound to missing, hidden, or non-primary agents fail explicitly instead of silently falling back to the default agent.

### Documentation

- Clarified that `excluded_tools` hides tools from an agent's model-visible schema, while `blocked_tools` denies execution and is merged with deployment-wide `COGNITION_BLOCKED_TOOLS`.

---

## [0.10.3] — 2026-05-28

### Fixed

- Updated the A2A protocol surface to expose current JSON-RPC method names (`message/send`, `message/stream`), per-agent Agent Card discovery at `/a2a/{agent_name}/.well-known/agent-card.json`, current task/event response shapes, and default handling for omitted `A2A-Version` headers.
- Fixed scoped dynamic agent lookup for A2A route resolution so same-named agents in different request scopes resolve to the correct scoped definition.

---

## [0.10.2] — 2026-05-27

### Security

- Resolved open Dependabot alerts by refreshing locked versions for `GitPython`, `Mako`, `urllib3`, `python-multipart`, `idna`, and `langchain-openai`.

---

## [0.10.1] — 2026-05-25

### Fixed

- Preserved explicit empty agent `interrupt_on={}` policies so builder agents can opt out of HITL approvals instead of inheriting global defaults for runtime-injected sandbox tools such as `execute`.

---

## [0.10.0] — 2026-05-25

### Highlights

- **11-state session lifecycle**: queued → starting → active → idle → stalled → aborting → aborted → failed → done → expired + waiting_for_approval. Pause, cancel, and abort APIs with validated state transitions.
- **Persistent artifacts**: blob-store semantics over SQL with pluggable `ArtifactStore` (Sqlite/Postgres/Memory), 6 typed categories, version history, scope-aware visibility.
- **SSE event surface**: heartbeat, run_state, callback, sandbox_lifecycle, delegation, and status events for full run observability.
- **Durable runtime projection**: long-running Deep Agents turns are modeled as `session_runs` and append-only `session_events`, giving builders pollable progress, replayable evidence, and stable SSE/log/trace correlation.
- **Session idempotency**: `idempotency_key` on `POST /sessions` prevents duplicate creation.
- **A2A server adapter**: Cognition agents discoverable and invokable via the Agent-to-Agent protocol. Per-agent Agent Cards, scope-aware discovery, catch-all dynamic dispatch.
- **MCP alignment**: Custom MCP layer replaced with `langchain-mcp-adapters`. MCP tools now participate in Deep Agents middleware stack (tool safety, HITL, permissions). Remote-only policy preserved.
- **Capability registry**: `GET /capabilities` exposes runtime versions, features, middleware, stream protocols, and sandbox backends for client discovery.

### Added

- A2A (Agent-to-Agent) protocol adapter: `POST /a2a/{agent_name}` JSON-RPC endpoint for `SendMessage` and `SendStreamingMessage`. Per-agent Agent Cards at `GET /.well-known/agent-card.json?assistant_id={name}`. Scope-aware card discovery — callers see only agents visible to their `X-Cognition-Scope-*` headers. `a2a_exposed` field on `AgentDefinition` controls A2A exposure (default `false`). Catch-all dynamic dispatch — agents created at runtime are immediately available without server restart. `contextId` maps to `session_id`; `taskId` maps to `run_id`. HITL pauses surface as `INPUT_REQUIRED` task state.
- `GET /capabilities` endpoint returning runtime package versions (Cognition, Deep Agents, LangGraph, LangChain), stream protocols, sandbox backends, feature flags, middleware types, scope keys, and deployment config.
- MCP alignment: custom `McpSseClient`/`McpManager`/`McpAdapterTool` replaced with `langchain-mcp-adapters` `MultiServerMCPClient`. MCP tools now participate in Deep Agents middleware stack (tool safety, HITL, permissions, context injection). Scope injection interceptor adds effective scope to MCP tool call args. Progress and logging callbacks from MCP servers forwarded to Cognition structured logs. `tool_name_prefix=True` prevents MCP tool names from colliding with native tools (e.g., `coingecko_execute` instead of `execute`). `transport` field on `McpServerConfig`/`McpServerRegistration` for future StreamableHTTP support. MCP server headers redacted from API responses.
- `POST/GET/PATCH/DELETE /mcp-servers` CRUD endpoints for remote MCP server registration, scope-aware, with `McpServerCreate`/`McpServerUpdate`/`McpServerResponse`/`McpServerList` API models.
- `McpServerRegistration.transport` field (`"sse"` or `"streamable_http"`, default `"sse"`).
- Runtime durability foundation: `SessionRun` and `SessionEvent` models, `session_runs`/`session_events` storage tables, memory/SQLite/Postgres implementations, and `RuntimeProjectionService` for run lifecycle transitions, append-only runtime events, checkpoint-derived message projection, and OpenTelemetry/Prometheus correlation.
- Run and event inspection APIs: `GET /sessions/{id}/runs`, `GET /sessions/{id}/runs/{run_id}`, and `GET /sessions/{id}/events` with `run_id`, `after_sequence`, `limit`, `visibility`, and `event_type` filters.
- Session summaries now expose durable progress fields including `active_run_id`, `latest_run_id`, `last_activity_at`, and `latest_event_type`.
- Experimental async subagent configuration MVP: agents and global defaults can declare remote Agent Protocol async subagents (`name`, `description`, `graph_id`, optional `url`) that are wired into Deep Agents async task tools without adding a header/secret injection surface. This is remote Agent Protocol delegation, not Cognition's simple in-process supervisor/subagent pattern.
- Context controls MVP: `ContextPolicy` on agent config/global defaults, `context` SSE events, `GET /sessions/{id}/context` redacted debug metadata, Deep Agents summarization-tool middleware alignment, and `cognition_context_events_total` Prometheus metric.
- Canonical builder-defined `effective_scope: dict[str, str]` propagation across API, persistence, runtime context, memory/artifacts, MCP, sandbox labels, callbacks, logs, metrics, and SSE events.
- Scope-aware SSE metadata via `scope_keys` on terminal/state/interrupt events, redacting raw builder scope values.
- Tool-safety middleware stack: trusted runtime context injection, schema-aware tool argument validation/repair feedback, and enhanced per-tool blocklist auditing.
- `ToolSafetyEvent` and `HitlDecisionEvent` domain events plus matching SSE builders.
- Agent definition support for rich `interrupt_on` HITL policy objects, filesystem `permissions`, and subagent permissions.
- Prometheus counters for tool-safety and HITL decision events.
- `SessionStatus` enum with 11 states, `can_transition()`, and `is_terminal()` validators (`server/app/models.py`).
- `POST /sessions/{id}/pause` — transitions active → idle.
- `POST /sessions/{id}/cancel` — transitions → aborting → aborted (terminal).
- `POST /sessions/{id}/abort` — cancels in-progress agent operation.
- `POST /sessions/{id}/resume` — resumes `waiting_for_approval` sessions.
- `idempotency_key` field on `SessionCreate` — repeated requests return existing session.
- `HeartbeatEvent` + background heartbeat task feeding bounded queue, drained non-blocking in event loop (`server/app/agent/runtime.py`, `server/app/llm/deep_agent_service.py`).
- `RunStateEvent` for state transition streaming; stall detection after stream ends naturally.
- `CallbackEvent` for detached callback/webhook delivery.
- `SandboxLifecycleEvent` with phases: provisioned, teardown_started, teardown_complete.
- `EventBuilder.heartbeat()`, `.run_state()`, `.callback()`, `.sandbox_lifecycle()` (`server/app/api/sse.py`).
- Sandbox event queue + lifecycle methods on `SessionAgentManager` (`server/app/llm/deep_agent_service.py`).
- Artifact REST API (`server/app/api/routes/artifacts.py`):
  - `GET /artifacts` — list with type/run filters
  - `GET /artifacts/{id}` — latest version
  - `POST /artifacts` — create
  - `PUT /artifacts/{id}` — update (auto version bump)
  - `DELETE /artifacts/{id}` — delete all versions
  - `GET /artifacts/{id}/versions` — version history
  - `GET /artifacts/{id}/versions/{v}` — specific version
- `ArtifactStore` protocol + Sqlite/Postgres/Memory implementations (`server/app/storage/artifact_store.py`).
- `ArtifactBackend` implementing `BackendProtocol` with 6 typed composite routes (`server/app/agent/artifacts_backend.py`).
- `artifacts` table in storage schema (`server/app/storage/schema.py`).
- `create_artifact_store()` factory in storage factory (`server/app/storage/factory.py`).
- Sandbox runtime verification: workspace, writable paths, env vars, GitHub auth (`server/app/agent/sandbox_backend.py`).
- `COGNITION_BLOCKED_TOOLS` environment variable for per-name tool blocklisting.
- `COGNITION_A2A_ENABLED` environment variable to enable/disable the A2A protocol adapter (default `true`). When false, `/.well-known/agent-card.json` and `/a2a/{agent_name}` endpoints are not mounted.
- `settings.run_heartbeat_interval_seconds` and `settings.run_stall_timeout_seconds`.

### Changed

- Context/token debug accounting now uses Deep Agents' `count_tokens_approximately()` wrapper instead of Cognition's previous word-count heuristic. `ContextPolicy.max_input_tokens`, `tool_token_limit_before_evict`, `summarizer_model`, `offload_large_tool_outputs`, and `retention` are surfaced for policy visibility/future enforcement; only summarization middleware attachment is enforced in this slice.
- Session/run scope mismatch now returns `403 Forbidden` with explicit scope mismatch detail instead of hiding the resource as `404 Not Found`.
- `CognitionContext` now uses canonical `effective_scope` instead of fixed `user_id`/`org_id`/`project_id` fields.
- Deep Agents filesystem permissions are passed only when configured, avoiding upstream `FilesystemMiddleware` incompatibility with execution-capable sandbox backends for default agents.
- `DoneEvent` transitions to `DONE` (was `ACTIVE`). `ErrorEvent` transitions to `FAILED` (was `ERROR`). `ErrorEvent(code=ABORTED)` → `ABORTED`.
- Session creation with `idempotency_key` returns HTTP 200/201 for existing session.
- Docker Compose now defaults the OpenRouter-backed local provider model to `deepseek/deepseek-v4-pro` for stronger tool-call validation during v0.10.0 runtime durability testing.

### Fixed

- Runtime activity now updates durable session progress: assistant responses are projected into session messages, tool calls/results are persisted as message projection entries, runtime activity advances `updated_at`, tool logs include trusted `session_id`/`run_id`, and overlapping runtime turns no longer mark the session `done` while another turn is still active.
- SSE correlation fields now treat Cognition's durable runtime event as authoritative, so context and run-state events cannot leak stale upstream `session_id`/`run_id` values from Deep Agents/LangGraph internals.
- Reused message idempotency keys are rejected instead of reusing a terminal run for new work, and empty checkpoint rebuilds no longer wipe existing projected messages after early runtime failures.
- K8s sandbox filesystem compatibility now calls Deep Agents' current `ls`/`glob`/`grep` result APIs instead of deprecated `*_info`/`*_raw` compatibility paths, avoiding the "new `ls` API" runtime failure.
- Runtime errors are terminal for the stream wrapper: once a run emits `error`, later `done` events are suppressed and callbacks report `failed`/`aborted` instead of success.
- Postgres `ArtifactStore.delete_artifact`: `cur.rowcount` accessed after execute instead of treating `AsyncCursor` as int.
- Shell injection prevention via `shlex.quote` in K8s sandbox commands.
- Thread-safe lazy initialization with double-check locking in sandbox backend.

### Testing

- `tests/unit/api/test_message_runtime_persistence.py` — regression coverage for assistant `done` persistence data, tool-call/tool-result message projection, durable `updated_at` movement, and overlapping runtime turns staying active.
- `tests/e2e/test_scenarios/long_running_agents/test_runtime_durability.py` — Docker Compose scenario coverage for stream → session summary → runs → events → messages traceability and strict tool-call durability with `COGNITION_STRICT_TOOL_E2E=1`.
- Wave 2C local validation: focused runtime durability suite `77 passed`; strict Docker Compose runtime/tool durability scenario `2 passed` against `deepseek/deepseek-v4-pro`.
- `tests/unit/test_a2a_adapter.py` — 35 unit tests: A2A exposed field, per-agent card generation, scope extraction, event mapping, executor agent name, filtering logic.
- `tests/e2e/test_scenarios/p3_protocols/test_a2a.py` — 9 e2e tests: card discovery, per-agent card, 404 for unknown agents, SendMessage/SendStreamingMessage, artifact verification, capabilities.
- `tests/unit/test_capability_registry.py` — 10 unit tests: version resolution, feature flags, middleware, scope keys, deployment info.
- `tests/e2e/test_scenarios/p3_tools/test_mcp_coingecko_scenario.py` — 2 e2e tests: CoinGecko MCP server registration and agent tool call via `coingecko_search_docs`/`coingecko_execute`.
- `tests/e2e/test_scenarios/p3_tools/test_mcp.py` — 21 unit tests: security stance, config-to-connection mapping, client factory, callbacks, interceptors, configuration.
- `tests/e2e/test_scenarios/long_running_agents/test_async_subagents_config.py` — scenario coverage for experimental async subagent API round-trip and header-free config surface.
- `tests/e2e/test_scenarios/long_running_agents/test_context_controls.py` — scenario coverage for context policy API round-trip, `context` SSE events, and redacted session context debug metadata.
- `tests/e2e/test_scenarios/long_running_agents/test_tool_safety_config.py` — 7 scenario tests covering HITL config, filesystem permissions, subagent permissions, and agent-cache invalidation.
- Wave 2B pre-release image `0.10.0-w2b` validated on dev K8s with `46 passed, 2 skipped` across long-running agent scenarios and API-level lifecycle/artifact/streaming e2e tests.
- `tests/e2e/test_session_lifecycle.py` — 9 tests: idempotency, 11-state enum, pause/cancel/abort, SSE heartbeat/status events.
- `tests/e2e/test_artifacts.py` — 10 tests: CRUD across 6 types, version history, type validation, scope isolation.
- `tests/e2e/test_agent_streaming.py` — 9 tests: done, token, heartbeat, run_state, sandbox_lifecycle, error events.
- `tests/e2e/test_scenarios/long_running_agents/` — 13 scenario tests covering artifact production, session state transitions, and stream event exhaustiveness.
- `tests/e2e/conftest.py` — `scope_headers` fixture for dynamic scoping detection.
- All API-level e2e tests (`test_p0_features.py`, `test_workflow.py`) updated to use `scope_headers` fixture.

---

## [0.9.0] — 2026-05-01

### Highlights

- Unified file-based and API-based skills and tools through a single `ConfigRegistry`, replacing the old ad-hoc path/module attachment model.

### Breaking Changes

- **`agent.skills` and `agent.tools` are now registry names only.** Filesystem paths (e.g. `.cognition/skills/`) and module paths (e.g. `server.app.tools.some_tool`) are no longer accepted in agent definitions. Use the name of a skill or tool as it appears in the registry.
- **File-managed skills and tools cannot be modified via the API.** Skills and tools seeded from `skill_sources`/`tool_sources` at startup are marked `source: "file"` and return `409 Conflict` on `PATCH` or `DELETE`.
- **`skill_sources` and `tool_sources` replace direct path attachment.** To make file-based skills/tools available, configure source directories in `.cognition/config.yaml` under `skill_sources` and `tool_sources`. These directories are scanned at startup and seeded into the `ConfigRegistry`.

### Added

- `skill_sources` config key: list of workspace-relative or absolute directories to scan for `SKILL.md` files at startup.
- `tool_sources` config key: list of workspace-relative or absolute directories to scan for Python tool modules at startup.
- `seed_skills_from_sources()` and `seed_tools_from_sources()` bootstrap functions in `server/app/bootstrap.py`.
- `ConfigRegistrySkillsBackend` accepts `allowed_skill_names` to filter skills to those attached to the agent.
- `RuntimeResolver.build_tools()` accepts `allowed_tool_names` to filter tools to those attached to the agent.
- Helm ConfigMap now renders `skill_sources` and `tool_sources`.
- Helm init container copies `config.yaml` from ConfigMap into the workspace.
- Helm `config.skills` values key for embedding skill SKILL.md content into the ConfigMap and copying it into the workspace.
- Startup log: `Bootstrapped file sources skills=N tools=M`.
- Debug log: `Loaded YAML config` showing config keys found.

### Changed

- `AgentDefinition.tools` validated as registry names only — module paths and file paths are rejected.
- `AgentDefinition.skills` validated as registry names only — directory and file paths are rejected.
- `DeepAgentStreamingService` passes `allowed_tool_names=agent_def.tools` to `RuntimeResolver.build_tools()`.
- `CognitionAgent` passes `allowed_skill_names=agent_def.skills` to `ConfigRegistrySkillsBackend`.
- `create_default_agent_definition()` defaults `skills=[]` instead of `[".cognition/skills/"]`.
- Built-in agent definitions default `skills=[]` and `tools=[]`.
- `POST /skills` and `PUT /skills/{name}` return `409 Conflict` when attempting to create/overwrite a `source: "file"` skill.
- `PATCH /skills/{name}` and `DELETE /skills/{name}` return `409 Conflict` for `source: "file"` skills.
- `POST /tools` and `PUT /tools/{name}` return `409 Conflict` when attempting to create/overwrite a `source: "file"` tool.
- `PATCH /tools/{name}` and `DELETE /tools/{name}` return `409 Conflict` for `source: "file"` tools.
- `server/app/main.py` loads config with `cwd=settings.workspace_path` (was `workspace_root`).
- `server/app/api/routes/config.py` loads config with `cwd=settings.workspace_path`.
- `Deployment.yaml` Helm template: init container copies `config.yaml` from ConfigMap into workspace.

### Removed

- `AgentDefinition._resolve_tools()` is no longer called during streaming. Tool resolution is handled by `RuntimeResolver.build_tools()` with registry lookups.

### Fixed

- Startup config loading in deployed environments now correctly resolves `.cognition/config.yaml` relative to `workspace_path` instead of `workspace_root`.
- Tests updated to use registry names instead of module/file paths in agent definitions.
- Streaming reliability: replaced `asyncio.wait_for` in SSE heartbeat with non-cancelling `asyncio.wait()` to prevent heartbeat timeouts from closing the event stream during long tool/subagent gaps. This fixes missing terminal SSE events and assistant message persistence after successful model/tool turns in sandboxed environments.
- Streaming reliability: restructured `stream_response` so `UsageEvent`/`DoneEvent` are yielded inside the `try` block before runtime cleanup, ensuring terminal events are always emitted on normal completion.
- Streaming reliability: added explicit `asyncio.CancelledError` re-raise to prevent accidental swallowing during generator teardown.

---

## [0.8.3] — 2026-04-17

### Highlights

- Hardened the release pipeline so multi-arch app and sandbox images are validated and published independently for the 0.8.x line.

### Release and Container Fixes

- Fixed the sandbox image to install the correct `gh` CLI binary for the target architecture, unblocking `linux/arm64` sandbox builds.
- Split release image builds into independent app and sandbox jobs for `linux/amd64` and `linux/arm64` so one image family no longer cancels the other.
- Split multi-arch manifest publication into independent app and sandbox jobs so partial release image failures are isolated correctly.

### Bug Fixes

- Fixed agent and subagent tool resolution so workspace-relative `.cognition/tools/...` paths load from the workspace root instead of the per-session sandbox path.
- Added a warning when configured tool files are missing and allowed suffixless tool references to fall back to `.py` during resolution.

### Validation and Release Process

- Restored strict release validation after the build-isolation changes by fixing the related `mypy` regressions in runtime resolver and session config normalization.
- Added a dedicated release checklist document and updated agent guidance so future releases validate the exact release commit before tagging.

### Merged PRs

- `#110` fix release image build isolation
- `#113` Fix #112: resolve AgentDefinition tools against workspace root

## [0.8.2] — 2026-04-16

### Highlights

- Stabilized provider/model resolution, PostgreSQL startup, and delegated OpenAI-compatible model wiring for the 0.8.x line.

### Bug Fixes

- Fixed PostgreSQL-backed agent startup and streaming initialization so production deployments no longer fail during checkpointer and store setup.
- Fixed async SQLAlchemy/PostgreSQL DSN normalization so Cognition uses the correct driver format for SQLAlchemy and `asyncpg`.
- Fixed provider bootstrap from workspace config and OpenTelemetry startup so startup wiring matches configured deployment behavior.
- Fixed provider and session model configuration flow so unambiguous model-only session updates resolve correctly and invalid configurations fail explicitly.
- Fixed OpenAI-compatible subagent model conversion so delegated agents inherit compatible model settings correctly.

### Documentation and Tests

- Updated API and configuration documentation to reflect the corrected provider resolution and session configuration behavior.
- Added and expanded unit and API coverage for provider CRUD validation, session config normalization, REST health endpoints, and PostgreSQL DSN handling.

### Merged PRs

- `#101` fix postgres-backed agent startup and streaming
- `#102` fix provider bootstrap and otel startup
- `#106` fix: normalize postgres DSNs for async SQLAlchemy
- `#107` fix provider and model configuration flow
- `fix/openai-compatible-subagent-model` fix openai-compatible subagent model conversion

## [0.8.1] — 2026-04-13

### Highlights

- Captured the post-RFC cleanup train in release metadata and documentation after the architecture-deepening work landed.

### Documentation

- Updated release metadata and roadmap references to match the completed post-RFC cleanup train.
- Published the follow-up architectural cleanup record covering scoping, config store simplification, runtime cleanup, and storage deduplication.

### Merged PRs

- `#98` chore: update release metadata for v0.8.0
- `#99` chore: centralize version source
- `#100` docs: update roadmap for post-rfc cleanup train

## [0.8.0] — 2026-04-13

### Highlights

- Completed the architecture-deepening cleanup train, substantially simplifying Cognition's configuration, runtime, and storage architecture.

### Architecture and Runtime

- Completed the architecture-deepening RFC and follow-up cleanup train.
- Unified scoping across API routes.
- Removed dead `ConfigRegistry` globals.
- Collapsed agent definition management into `DefaultConfigStore`.
- Removed the `AgentRegistry` runtime.
- Simplified runtime resolution and removed deprecated streaming shims.
- Deduplicated shared storage backend logic across memory, SQLite, and PostgreSQL backends.

### Dependencies

- Refreshed core runtime and framework dependencies, including Deep Agents, FastAPI, Starlette, LangGraph, LangChain, OpenAI, Typer, Rich, Uvicorn, and WebSockets.
- Updated the lockfile and aligned runtime/test seams with the refreshed dependency set.

### Documentation and Examples

- Added a new `examples/` directory.
- Added an exhaustive `.cognition` reference example.
- Added focused examples for minimal, Bedrock, and scoped multi-tenant setups.
- Added sample API payloads for API-managed configuration entities.

### Merged PRs

- `#85` Complete architecture-deepening RFC and refresh core dependencies
- `#86` refactor: unify scoping API across all routes
- `#87` refactor: remove dead config registry globals
- `#88` refactor: collapse agent definition registry into config store
- `#89` refactor: remove agent registry runtime
- `#90` refactor: simplify runtime resolution and remove streaming shims
- `#91` refactor: deduplicate shared storage backend logic and add config examples
- `#97` docs: add exhaustive configuration examples

### Deferred Follow-up RFCs

Remaining optional architectural follow-ups were captured as issues:

- `#92` extract message send/resume workflow from API routes
- `#93` extract runtime execution plan from `DeepAgentStreamingService`
- `#94` separate unit and e2e fixture wiring
- `#95` remove legacy provider tuple compatibility from `RuntimeResolver`
- `#96` replace `api.dependencies` globals with a single DI strategy

## [0.7.0] — 2026-04-11

### Features

- **Kubernetes sandbox backend**: Cognition can now run agent commands in K8s-native sandboxes using the [agent-sandbox](https://github.com/kubernetes-sigs/agent-sandbox) CRD and controller. This is the third sandbox backend (alongside `local` and `docker`) and the only one that works when Cognition itself is deployed on Kubernetes with security hardening (`readOnlyRootFilesystem`, `capabilities.drop: ["ALL"]`, `runAsNonRoot`).

  The implementation follows the `langchain-<provider>` convention with a standalone `langchain-k8s-sandbox` workspace package that has zero Cognition imports. Cognition wraps it in `CognitionKubernetesSandboxBackend` which adds domain policy (protected paths, scoping labels, session lifecycle).

  Key capabilities:
  - Lazy sandbox creation on first `execute()` (no pod until agent invokes a shell tool)
  - `sh -c` command wrapping for heredoc/pipe support required by BaseSandbox file operations
  - TTL-based auto-cleanup via `spec.shutdownTime` patch on Sandbox CR
  - Scoping labels (`cognition.io/user`, `cognition.io/session`) on SandboxClaim CRs
  - Session deletion triggers `terminate()` via `SessionAgentManager.unregister_session()`
  - Startup validation checks CRD existence (fatal) and router health (warning)
  - Helm chart RBAC (namespace-scoped Role + cluster-scoped ClusterRole for CRD reads)
  - Optional NetworkPolicy to deny sandbox egress (`config.sandbox.k8s.denyEgress`)
  - SandboxTemplate example with `/tmp` and `/workspace` emptyDir volumes
  - 35 unit tests + 13 e2e tests (skip unless `COGNITION_K8S_E2E=1`)

### Bug Fixes

- Fix agent cache returning raw `CompiledStateGraph` instead of `CognitionAgentResult` on cache hit, causing `AttributeError: 'CompiledStateGraph' object has no attribute 'sandbox_backend'` in streaming service.

---

## [0.6.0] — 2026-03-23

### Features

- **Human-in-the-loop (HITL) tool approval end-to-end**: Cognition now surfaces native Deep Agents `interrupt_on` behavior through the API and SSE layers. Protected tool calls emit an `interrupt` event containing the tool name, arguments, action requests, and review config. Sessions move to `waiting_for_approval`, and `POST /sessions/{id}/resume` resumes execution using LangGraph `Command(resume=...)`. Approve, edit, and reject flows are covered with docker-compose E2E scenarios and a manual verification script.

- **Rich resume streaming for paused runs**: Resumed HITL sessions now stream live continuation events instead of returning a one-shot final result. After approval, resumed runs emit the same runtime event types as normal execution, including status, token, tool, planning, usage, and `done`.

- **Planning and `step_complete` SSE events from native Deep Agents todo state**: Cognition now translates Deep Agents/LangGraph `write_todos` state updates into first-class `planning` and `step_complete` SSE events. Clients can show plan creation and multi-step progress without parsing model text.

- **Structured output via Deep Agents `response_format`**: `AgentDefinition` and `SessionConfig` now support `response_format`, including dotted-path resolution to Pydantic model classes. Structured-output schemas are forwarded directly to `create_deep_agent(...)` instead of applying custom post-hoc validation in Cognition.

- **Deep Agents context controls exposed**: Cognition now wires through `tool_token_limit_before_evict` and declarative `summarization_tool` middleware support so builders can use upstream Deep Agents context/offloading controls from Cognition config.

- **Async message completion callbacks**: `POST /sessions/{id}/messages` now accepts `callback_url`. When a run finishes, Cognition sends a best-effort async `POST` containing session ID, message ID, status, final output, token usage, model used, and completion timestamp. This lets orchestration backends receive completion notifications without holding the SSE connection open.

- **Session metadata and filtering for orchestration APIs**: Sessions now support arbitrary builder-defined key-value metadata. `GET /sessions` supports filtering by metadata using query params such as `metadata.repository=myorg/myrepo` and `metadata.pr_number=42`, enabling external workflow reconciliation and lookup.

- **Message projection rebuild path from checkpoint state**: Cognition now formalizes the persistence contract that LangGraph checkpoint state is authoritative while the `messages` table is a read-optimized API projection. Storage backends can rebuild that projection from checkpoint messages, improving recovery after interrupted writes or projection drift.

### Enhancements

- **Agent and tool interrupt metadata exposed through API surfaces**: Agent responses now expose `interrupt_on` configuration, and tool CRUD supports `interrupt_on` metadata so builders can inspect or annotate HITL-related configuration more directly.

- **Message persistence contract documented**: Session/message documentation now explicitly explains the distinction between authoritative checkpoint state and the read-optimized message projection, including rebuild semantics.

- **Manual HITL verification workflow**: Added `scripts/manual_hitl_check.py` to verify interrupt -> `waiting_for_approval` -> resume -> completion behavior against a live server or docker-compose environment.

### Bug Fixes

- **Provider retry/timeout config now enforced**: `ProviderConfig.max_retries` and `ProviderConfig.timeout` are now forwarded into `init_chat_model(...)` and related provider construction paths, eliminating previously vestigial provider settings.

- **Stateless resume no longer depends on an in-memory runtime surviving across HTTP requests**: Resume now rebuilds the agent from persisted session/checkpoint state, matching LangGraph's interrupt/resume model and avoiding `409` failures caused by runtime cleanup after the original stream ended.

- **Interrupt extraction fixed for real Deep Agents runtime behavior**: HITL pauses are now detected from the `__interrupt__` update channel used in live Deep Agents execution, rather than relying only on exception-style interrupt handling.

- **Removed vestigial `store` parameter from `create_cognition_agent`**: The old `store` parameter was accepted, used in cache identity, and passed around by callers, but not meaningfully wired in the current agent creation path. It has now been removed to eliminate dead configuration and misleading call sites.

### Testing

- Added docker-compose E2E coverage for:
  - HITL approve flow
  - HITL edit flow
  - HITL reject flow
  - session metadata create/get/filter flows

- Added unit coverage for:
  - structured output wiring
  - context control wiring
  - resume command payloads
  - callback URL acceptance and dispatch
  - provider resolution tuple changes
  - message projection rebuild behavior
  - tool CRUD `interrupt_on` metadata
  - built-in agent registry expectations after adding `hitl_test`

### Documentation

- Updated session/message docs with:
  - session metadata examples
  - metadata filtering examples
  - callback URL behavior and payload shape
  - explicit projection-vs-checkpoint persistence model

### Deferred / Not Included

- **Per-session sandbox environment variables (#55)**: Investigated and partially prototyped, but intentionally not shipped. The write-only/in-memory API model worked, but the full Deep Agents execute-tool runtime path did not reliably receive injected env vars end-to-end. The issue remains open and documented for future work.
- **Context compaction observability (#52)**: Core Deep Agents wiring is present, but stronger external observability and deterministic verification remain open as follow-up work.

## [0.5.0] — 2026-03-22

### Features

- **Source-in-DB tools** (`POST /tools` with `code` field): Register custom Python tools via the REST API without filesystem access. Tool source is stored in the ConfigRegistry and executed at runtime. Enables builder applications running in separate containers to extend agent capabilities dynamically — no server restart, no container rebuild, no SSH required. `GET /tools` now returns tools from both file discovery and ConfigRegistry with a `source_type` discriminator (`file`, `api_code`, `api_path`).

- **LangGraph Store for cross-session agent memory**: All storage backends (`SqliteStorageBackend`, `PostgresStorageBackend`, `MemoryStorageBackend`) now expose `get_store()` returning a LangGraph `BaseStore` instance. `create_deep_agent()` receives `store=` and `context_schema=CognitionContext`, making `runtime.store` available inside agent nodes and middleware. `CognitionContext` scopes Store namespaces per user — user A cannot read user B's stored data. Built-in memory tools are planned (#45).

- **Full `AgentDefinition` field wiring**: `stream_response()` previously consumed only 3 of 12+ `AgentDefinition` fields. Now wires `memory`, `interrupt_on`, `middleware` (resolved from declarative names), `tools` (merged with registry tools), and `config.model`/`config.provider`/`config.temperature`/`config.recursion_limit` as a new agent-level override tier. Resolution hierarchy: session → agent definition → ConfigRegistry → global default.

### Dependency Upgrades

- **deepagents 0.3.12 → 0.4.12**: Includes security fix for `CompositeBackend` path boundary enforcement (0.4.6), bug fix for full routed path in write/edit results (0.4.7), and `create_summarization_tool_middleware()` factory (0.4.8).
- **langgraph 1.0.8 → 1.1.3**, **langchain 1.2.9 → 1.2.13**: Enables `astream()` with `version="v2"` unified StreamPart format.
- **anthropic 0.79.0 → 0.86.0**, **langchain-anthropic 1.3.2 → 1.4.0**.

### Bug Fixes

- **Streaming: broken tool call ID correlation**: `DeepAgentRuntime` was using `id(data)` — a CPython memory address — as `tool_call_id`, making it impossible for clients to correlate `tool_call` and `tool_result` events. Fixed by migrating from `astream_events()` to `astream(stream_mode=["messages", "updates", "custom"], subgraphs=True, version="v2")`. Tool IDs now come from real LangGraph-assigned identifiers.

- **Streaming: no subagent visibility**: `astream_events()` did not surface subgraph execution. Subagent activity is now emitted as `DelegationEvent` via `chunk["ns"]` namespace detection.

- **`AsyncPostgresStore` initialization error**: `from_conn_string()` is an `@asynccontextmanager`, not a coroutine. Calling it directly produced `'_AsyncGeneratorContextManager' object has no attribute 'setup'`, causing every streaming response to fail in Postgres deployments. Fixed by creating a `psycopg.AsyncConnection` directly (same pattern as `AsyncPostgresSaver`). Discovered via E2E testing against docker-compose.

- **`execute()` signature mismatch**: deepagents 0.4.3 added `timeout: int | None = None` to `SandboxBackendProtocol.execute()`. Updated `CognitionLocalSandboxBackend` and `CognitionDockerSandboxBackend` to match. Also fixed a latent `AttributeError`: `self._timeout` did not exist; now uses `self._default_timeout` from the parent class.

### Removed

- **`ContextManager` / `context.py`**: Removed `ContextManager`, `FileRelevanceScorer`, and `ProjectIndex` (~305 lines). `ContextManager` shelled out to `find`/`stat` at session init time (N+1 subprocess calls), producing a stale static snapshot. Agents now discover project structure dynamically via their built-in `ls`/`glob`/`grep` filesystem tools.

- **AST security scanning**: Removed `BANNED_IMPORTS`, `BANNED_CALLS`, `BANNED_OS_CALLS`, `SecurityASTVisitor`, and `scan_for_security_violations()` from `agent_registry.py`. AST scanning was bypassable via reflection and inconsistent with API-registered source-in-DB tools (which could not be scanned). `COGNITION_TOOL_SECURITY` (`warn`/`strict`) is also removed. The consistent security model is: trust is established at the API authentication boundary; `COGNITION_BLOCKED_TOOLS` enforces per-name tool blocking at the middleware layer. See `AGENTS.md` for the full trust model.

- **Dead code**: Removed `_planning_mode`, `_plan_todos`, `_current_step_index`, `_completed_steps` tracking variables from `stream_response()` (assigned but never read). Removed duplicate `write_todos` prompt injections from `SYSTEM_PROMPT` and `_build_messages()` — Deep Agents' `TodoListMiddleware` handles this natively.

### Migration Notes

| Change | Migration |
|---|---|
| `COGNITION_TOOL_SECURITY` removed | Remove from your `.env`. Use `COGNITION_BLOCKED_TOOLS` for tool name blocking; enforce authorization on `POST /tools` at the Gateway layer. |
| `ToolRegistration.path` is now optional | Existing DB entries with a `path` value continue to work. New entries require exactly one of `path` or `code`. |
| `POST /tools` now requires `code` XOR `path` | Pass `"code": "..."` for inline source or `"path": "module.path"` for a module path — not both, not neither. |
| Streaming `tool_call_id` format changed | Old: `"{tool_name}_{cpython_id}"`. New: real LangGraph-assigned ID (e.g. `"tool_ls_abc123"`). Update any client code that parsed the old format. |

---

## [0.4.0] — 2026-03-19

### Features

- **MCP server wiring**: `COGNITION_MCP_SERVERS` env var / `mcp_servers` YAML key
  configures remote MCP servers. Entries are validated (HTTP/HTTPS only) at startup.
  Tools from MCP servers are now available to the agent in all execution paths.
- **Bedrock IAM role support**: Ambient credentials (instance profile, ECS task role,
  Lambda, IRSA) work without any key configuration. `COGNITION_BEDROCK_ROLE_ARN`
  enables cross-account role assumption. `AWS_SESSION_TOKEN` supported for STS
  temporary credentials.
- **Configurable `recursion_limit` and `max_tokens` fully wired**: Both settings are
  now enforced end-to-end — globally via `COGNITION_AGENT_RECURSION_LIMIT` /
  `COGNITION_LLM_MAX_TOKENS`, per-agent via `AgentDefinition.config`, and
  per-session via `SessionConfig` (including storage round-trip in all backends).
- **`agent.recursion_limit`** added to `config.example.yaml`.

### Bug Fixes

- **Dead settings removed**: 11 unenforced fields (`ollama_model`, `ollama_base_url`,
  `max_sessions`, `session_timeout_seconds`, `llm_temperature`, `docker_timeout`,
  `protected_paths`, `prompt_source`, `prompt_fallback_to_local`, `prompts_dir`,
  `test_llm_mode`) removed from `Settings` to eliminate silent no-ops.
- **`.env` stale variables removed**: `LLM_PROVIDER`, `BEDROCK_MODEL_ID`,
  `USE_BEDROCK_IAM_ROLE`, `AGENT_BACKEND_ROUTES` were silently ignored due to wrong
  prefixes/names; removed from `.env.example`.
- **Missing `await` on `create_cognition_agent`**: Fixed in `runtime.py` and
  `session_manager.py` — coroutine was stored unresolved, silently breaking MCP and
  any execution path through those callers.
- **Rate limiter now enforced**: `COGNITION_RATE_LIMIT_PER_MINUTE` and
  `COGNITION_RATE_LIMIT_BURST` were reported in `/config` but ignored by the
  `RateLimiter`; now wired correctly in `main.py`.
- **Streaming content normalisation**: `DeepAgent streaming error: can only
  concatenate str (not "list") to str` — root cause was Bedrock Converse streaming
  deltas returning `list[dict]` without a `"type"` key. Fixed with a custom
  `_content_to_str()` in `runtime.py` that handles all three content formats (str,
  typed list, typeless Bedrock delta). `TokenEvent.__post_init__` added as a
  last-resort coercion barrier so the bug cannot recur from any future call site.
- **Bedrock partial-key validation**: Supplying only one of `AWS_ACCESS_KEY_ID` /
  `AWS_SECRET_ACCESS_KEY` now raises a clear `ValueError` at startup instead of
  silently producing a broken `ChatBedrock` instance.
- **`SessionConfig.recursion_limit` missing from storage backends**: All three
  backends (SQLite, Postgres, Memory) now serialize, merge, and deserialize
  `recursion_limit` correctly.

---

## [0.1.1] — 2026-03-06

### Performance

- Replaced QEMU-based multi-arch Docker builds with native parallel runners:
  `build-amd64` (`ubuntu-latest`) and `build-arm64` (`ubuntu-24.04-arm`) run
  simultaneously, then are merged into a single multi-arch manifest. Reduces
  release image build time from ~13 minutes to ~3–4 minutes.
- Switched Dockerfile builder stage from `pip install` to `uv sync --frozen`
  for deterministic, lockfile-driven dependency installation.
- Removed `test` extras (`pytest`, `pytest-cov`) from the production image.
- Added `warm-cache` CI job that pre-warms the GHA layer cache on every push
  to `main` so release builds always hit a warm cache.

---

## [0.1.0] — 2026-03-06

Initial public release of Cognition — a batteries-included AI backend built on
[DeepAgents](https://github.com/anomalyco/deepagents) and LangGraph.

### Features

**Agent Runtime**
- Multi-step ReAct loop via DeepAgents/LangGraph with automatic tool orchestration
- Configurable `recursion_limit` and `max_tokens` per agent
- Agent definitions via YAML or Markdown files in `.cognition/agents/`
- Built-in `default` and `readonly` agents; user definitions override built-ins by name
- Agent switching per session
- Subagent delegation support

**API & Streaming**
- FastAPI WebSocket + SSE streaming API
- REST endpoints: sessions, messages, agents, models, config
- `POST /sessions/{id}/messages` — stream agent responses as SSE events
- `DELETE /sessions/{id}/messages` (abort) — cancel in-flight agent runs
- `PATCH /config` / `POST /config/rollback` — live config management
- Multi-user scoping via namespace headers

**Tools**
- Built-in tools: file read/write/edit, bash execution, glob, grep
- Remote-only MCP (Model Context Protocol) support
- Tool registry with hot-reload via CLI (`cognition tools add/remove/reload`)
- Path traversal protection and workspace-root sandboxing

**LLM Providers**
- OpenAI (GPT-4o and compatible models)
- AWS Bedrock (Claude, Titan, etc.)
- OpenAI-compatible APIs (Ollama, vLLM, LiteLLM)
- Mock provider for testing

**Persistence**
- SQLite backend (default, zero-config)
- PostgreSQL backend (optional, for production multi-user deployments)
- LangGraph checkpoint integration for conversation history

**Observability**
- OpenTelemetry tracing (OTLP exporter)
- Prometheus metrics endpoint
- MLflow tracing integration (optional)
- Structured logging via structlog

**Execution & Sandboxing**
- Docker sandbox backend for isolated code execution
- Circuit breaker pattern for execution resilience
- Rate limiting per namespace

**CLI**
- `cognition` server CLI: `start`, `stop`, `status`, `tools`, `middleware`, `agents`
- `cognition-cli` TUI client for interactive sessions
- Session management: create, list, resume

**Configuration**
- `.cognition/config.yaml` — declarative agent/tool/middleware config
- Environment variable overrides via `.env`
- System prompt from inline text, file, or MLflow model registry

### CI/CD

- Strict `mypy` type checking across all production code (`server/`, `client/`)
- `ruff` linting with framework-aware rule suppression (FastAPI `Depends`, Typer `Option`)
- Automated Docker image builds on release:
  - `ghcr.io/cognicellai/cognition` — server image
  - `ghcr.io/cognicellai/cognition-sandbox` — sandbox execution image
  - Multi-arch: `linux/amd64` + `linux/arm64`
- PyPI publish on release (trusted publishing)

### Bug Fixes (pre-release)

- Fixed dead code (duplicate kwargs block) in `llm/registry.py`
- Fixed `StorageBackend` protocol — `create_message` missing `tool` role and `tool_call_id`
- Fixed `AgentDefinitionRegistry.list()` shadowing built-in `list` type; renamed to `get_all()`
- Fixed tool paths not resolving to `BaseTool` instances in `to_subagent()`
- Fixed SSE event parsing in e2e tests
- Fixed `DiscoveredModel` attribute access in models route
- Fixed stale `# type: ignore` comments after adding `types-PyYAML` stubs

[0.6.0]: https://github.com/CognicellAI/Cognition/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/CognicellAI/Cognition/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/CognicellAI/Cognition/releases/tag/v0.4.0
[0.1.1]: https://github.com/CognicellAI/Cognition/releases/tag/v0.1.1
[0.1.0]: https://github.com/CognicellAI/Cognition/releases/tag/v0.1.0
