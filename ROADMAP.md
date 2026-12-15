# Cognition Roadmap

## Test collection and contract coverage

Layers 1–7, test infrastructure. Reproduce the collection regression on
`08364c7` with `uv run --locked --all-extras pytest --collect-only -q`.
The stale provider scenarios used unregistered markers. CI now checks
collection across the configured suites. Provider selection, admission,
durable history, workspace confinement and stream replay have direct
assertions. Early disconnect can still leave a native run active and block
the next turn. See the [scenario guide](tests/e2e/test_scenarios/README.md)
for reproduction and environment requirements.

## Outbound A2A task lifecycle

Layers 2, 4 and 6, large effort. The 0.18 candidate uses the existing task,
checkpoint and peer contracts to enforce deployment, Agent and caller policy
together. Replay belongs to one scoped task and request. The runtime separates
authorization, input, waiting and uncertain delivery. Migration 013 preserves
unbound 012 records without adopting them into new tasks. Standalone tests
cover denial without network calls, restart and multi-turn recovery. Memory,
SQLite and PostgreSQL tests cover sibling-safe task deletion and retention.
See the [builder walkthrough](docs/guides/a2a.md#delegate-a-task-to-a-peer).

## MicroVM sandbox as tool

Layer 3 execution and Layer 4 graph construction, medium effort. Reuse pinned
Deep Agents filesystem operations for MicroVM graphs, including Agents with `execute` blocked. Verify
workspace path reuse, whole-file replacement, edits and guest execution against
the same filesystem. Explicit filesystem policies keep bounded workspace operations.
Depends on the existing MicroVM execution and transfer transports.

## Scoped provider routes

Layers 1, 4 and 6, medium effort. Derive a gateway path from trusted scope keys using an
operator-configured template. Accept two scopes using the same provider ID,
fixed-endpoint standalone use, denial of foreign paths and missing scope,
and downstream RC image verification. See the deployment guide.

## Outbound authenticated agent cards

Layer 4/6 integration target: an optional transport operation returns the peer’s extended Agent Card and the digest of the transmitted request. Existing send-only transports remain compatible. Verify direct and gateway byte binding, per-run middleware isolation, and rejection of mismatched responses.

## Public discovery extensions

Layer 6 feature, small effort. Builders can declare optional data-only extensions
using the existing per-agent A2A configuration. Acceptance covers independent
card rendering, reserved URI handling, and unchanged legacy definition digests.
Depends on the existing A2A 1.0 AgentExtension type.

## Runtime dependency refresh

Cognition's Python 3.11+ workspace now resolves Deep Agents 0.7.43, LangChain 1.5.2 and LangGraph 1.2.24. The upgraded OpenAI and Anthropic providers use HTTPX2. The model resolver enforces the existing redirect policy on both synchronous and asynchronous clients.

The Kubernetes adapter uses agent-sandbox SDK 0.4.6 with the v1alpha1 SandboxTemplate API. Adopting SDK 0.5 or later requires a coordinated warm-pool and cluster API migration. See the [Kubernetes prerequisites](docs/guides/deployment.md).

## Runtime hardening implementation

The runtime hardening implementation was merged in [PR 235](https://github.com/CognicellAI/Cognition/pull/235). PostgreSQL upgrade admission and first-turn regressions were addressed in [PR 237](https://github.com/CognicellAI/Cognition/pull/237) for the 0.17.0 candidate. The [proposal sequence](docs/proposals/index.md#hardening-implementation-order) records migration plans, dependencies, and acceptance cases. Delivery estimates are relative, with M representing a bounded subsystem change and L a change spanning persistence or execution backends.

| Priority and work | Layers | Effort | Acceptance |
| --- | --- | --- | --- |
| P0 configuration authority | 1, 4–6 | L | Typed configuration at write and run, bound credentials, exact writes and preflight |
| P0 atomic run lifecycle | 2, 4, 6 | L | Native and A2A retry, contention, rollback and prior data upgrade across SQL engines |
| P1 child and sandbox isolation | 2–4 | L | Delegated restrictions, bounded execution and transfers, confirmed release and scoped state |
| P1 replica coordination | 2, 4, 6 | L | Two-process OAuth, reconnect, abort, budget and invalidation acceptance on PostgreSQL |
| P1 adapter and release cleanup | 2–7 | M | Installed wheel commands, chart, migrations and A2A TCK |

The branch adds scoped relational transactions, uniqueness preflight, request recovery, bounded budgets, durable OAuth handoffs, graph state views and a read-only event tail. See the [operator cutover](docs/guides/deployment.md#runtime-hardening-branch-cutover). SQLite and PostgreSQL passed upgrade, downgrade and re-upgrade from schema 007. Two independent workers passed the PostgreSQL coordination checks. Real Docker and Kubernetes sandboxes passed file transfer, deadline and release checks. The installed wheel passed SQLite readiness and configuration preflight without PostgreSQL drivers. The default MicroVM command server and SDK were tested locally. Live AWS allocation and warm resume remain unverified on this revision.

### A2A 1.0 release evidence

Layers 6–7, small effort. Update the official TCK from `5996b79` to
`5e6f37c` for [the corrected unsupported-media check](https://github.com/a2aproject/a2a-tck/pull/276).
Use an isolated Python 3.15 environment with the upstream lockfile. Verify
`CORE-SEND-003` passes on the existing JSON-RPC fixture in both suites.
Show manual and untested requirements separately in the evidence archive.
See the [release checklist](docs/guides/release-checklist.md#a2a-v1-conformance)
and [runtime admission decision](docs/architecture/decisions/0006-runtime-admission-and-execution-ownership.md).

## MCP transport resilience

- Category: bug fix, Layer 4 Agent runtime.
- Retry transient MCP discovery once; never automatically replay tool calls.
- Convert transport-only tool failures, including nested SDK exception groups,
  into redacted tool errors with an explicit unknown-outcome warning.
- Preserve required-server failure, authorization denial, cancellation, and
  programmer errors. No builder-specific policy or API changes.
- Validation: 63 MCP configuration, authentication, transport and resilience
  regressions pass; focused strict typing passes. Deployment admission is separate.

## Canonical digest for pinned Agent definitions

- Category: bug fix; generic Agent persistence and runtime-manifest integrity.
- Resolve a definition once, validate it, and pin the digest of the exact
  normalized representation stored in the run manifest. This keeps execution
  verification stable when older database rows contain sparse JSON or legacy
  digest metadata; it does not rewrite historical rows or relax validation.
- Compatibility: runtime manifests created after this change use the normalized
  `AgentDefinition` digest. Existing stored definitions and prior run manifests
  remain unchanged; active runs continue to verify their already pinned value.
- Acceptance: regression coverage for stale/sparse persisted digest metadata,
  pinned execution validation, migration reruns, and exact-scope isolation.
- Status: merged into `main` by PR #227; included in the v0.16.3 release
  candidate. Hosted release admission remains pending.

## POST-only MCP compatibility

- Category: compatibility fix; Agent MCP definition and transport layers.
- Add per-server `server_notification_stream`, defaulting to true, for remote
  servers requiring request/response-only operation. No product-specific policy,
  persistence changes, or migration is introduced.
- Acceptance: real SDK/adapter HTTP protocol tests cover initialization, discovery,
  tool calls, authentication, POST-response SSE, default GET behavior, concurrent
  connection isolation, cancellation, and session cleanup.
- Status: merged through PR #224; v0.16.2 release candidate validation is pending.
  The compatibility shim uses
  private adapter/SDK interfaces and must be checked during dependency upgrades.

## Sandbox session lifecycle and optimization (2026-09-17)

- Category: Feature / architectural change; priority P1; layers 2, 3, 4, 6 and 7; estimated effort 5–8 days.
- Keep logical sessions/checkpoints separate from disposable sandbox leases. Reuse running compatible leases, support typed Lambda MicroVM idle suspension/resume, refresh builder initialization on resume, and lazily replace provider-confirmed lost leases without replaying ambiguous commands.
- Surface typed regional quota rejection, bound throttled launches with jittered retries, preserve active/suspended leases, and leave eviction and capacity decisions to operators. Do not add provider-specific or KennelAMS-specific concepts to Cognition.
- Acceptance: lease-generation and scope/profile identity tests; idle-policy round trip; suspend/resume hook and credential-refresh tests; provider-not-found replacement; ambiguous-command no-replay; cancellation precedence; quota rejection/backoff; redacted lifecycle events; staging evidence for resume latency, replacement, quota and snapshot cost.
- Dependencies: existing process-local session ownership repair, Lambda MicroVM adapter, image lifecycle hooks, persisted session checkpoints, and builder initialization callback. Cross-process durable ownership and writer fencing remain follow-up hardening.
- Status: conservative lease recovery and confirmed-teardown quota repair implemented on `codex/sandbox-session-lifecycle`; release 0.16.1 admission authorized. Broader optimization, regional quota handling, and distributed accounting remain follow-up work.
## Active task cancellation repair

- Category: bug fix; generic runtime and A2A execution lifecycle.
- Reproduced: abort acknowledged during a silent graph step permits that step's
  side effect before the next event; A2A flush ticks skip persisted cancellation.
- Branch `codex/task-cancel-interruption`: cancel pending async graph advancement
  and inspect scoped durable task status on flush ticks.
- Validation: 49 A2A/runtime regressions pass, including cancellation through a
  second server instance during silent execution and foreign-scope denial. Seven
  task-runtime tests also pass. Full release validation remains pending.
- Scope: close the selected task execution stream and prevent further graph steps.
  Already-dispatched remote commands may finish within their timeout; immediate
  MicroVM command termination is explicitly deferred. No provider billing cutoff
  or rollback of completed effects is promised.
- Release admission remains pending this repair; no final merge authorized.

## Offline artifact backend migration (2026-09-09)

- Generic operator maintenance for existing PostgreSQL inline artifacts when enabling S3, preserving exact scope, version, content and run ownership.
- Reuse existing S3 upload verification and manifest activation; bounded pages, preview by default, resumable failures, stopped writers and restorable backup required. No online migration or automatic deployment cutover.
- Status: bounded migration implemented on integration branch. Six migration tests and twelve S3 store regressions pass. A real disposable PostgreSQL-to-S3-compatible-store rehearsal preserved exact scopes and bytes across one-row pages. Existing-data cutover remains operator-owned and has not run.

## Scoped publication and runtime retention (2026-09-09)

- Category: Feature / Enhancement; priority P1; layers 1, 2, 4 and 6; estimated effort 5–8 days.
- Provide optional definition-driven publication policy bounded by deployment settings, with current exact-scope enforcement for cached/resumed execution. Preserve existing behavior when omitted; no builder product concepts.
- Provide bounded runtime maintenance that discovers inactive scopes and protects active/resumable dependencies, with dry-run and truthful cleanup outcomes across runtime-owned stores.
- Acceptance: definition round trips; scope isolation; deployment ceilings; disable/limit changes during resumed execution; unavailable/deleted configuration denial; bounded inactive-scope cleanup, retries and live-dependency protection; independent runtime tests and documentation.
- Dependencies: existing config registry, publication middleware, runtime storage and lifecycle ports. Inspect storage coverage before finalizing maintenance API. Existing persistent data must not be deleted by default.
- Compatibility: additive configuration; omitted publication policy retains deployment behavior. No A2A envelope changes or product-specific schema. Document any storage/interface migration before implementation.
- Status: implemented and merged to `main` at `550c211`; the `release/v0.16.0` candidate is pending exact-commit pre-release images, full A2A TCK review, and final release approval.

## A2UI candidate release hardening (2026-09-08)

- Category: security/bug fixes and architectural correction; layers 1, 4, 5, 6, 7; effort 2 days. Integrate current main on `release/v0.15.0`; A2UI is included as optional pinned Candidate support.
- Enforce negotiated catalogs and bounded renderer input before validation, support upstream Unicode schema patterns without changing pinned assets, and reject malformed metadata. Keep internal structured envelopes private; use the same validated output policy on initial execution and approval resume, with one execution deadline across repair.
- Preserve top-down dependencies by separating transport bindings from foundation A2UI schemas and runtime output handling. No operator configuration migration, storage redesign or plugin framework.
- Acceptance: regressions through actual graph/runtime paths, exact-scope continuation/replay, initial render/action/update with a compatible renderer, relevant full tests/type/lint/docs checks, then exact-commit release candidate builds and reviewed TCK evidence. Live model credentials or renderer compatibility limitations must be reported explicitly.
- Status: runtime and validation fixes implemented; full unit suite, Ruff, mypy, strict docs and package asset checks passed locally. Live Claude Sonnet 4.6 and GPT-5.4 rendered action/update roundtrips passed with the bounded Lit test adapter. Gemini provider schema rejection and incomplete v1 renderer conformance are documented; exact-candidate CI remains the release gate.

## Release-tree cleanup (2026-09-08)

- Documentation follow-up: place the S3 Files whitepaper under builder guides, label it as an optional integration pattern, and update navigation and relative links. No runtime change.

- Category: Documentation and investigation-fixture maintenance; no production behavior change.
- Archive the complete A2A/S3 Files lab at `79982391cb17d215503f4168674ac05663f11405` (`codex/a2a-investigation-archive`). Remove lab infrastructure, probes, dashboards, bulk captures and the example-only mount test from the release tree; retain production code, regression tests and operator guides.
- Preserve local credentials, Terraform state and durable AWS artifacts. Consolidate evidence and archive reproduction instructions in `docs/architecture/a2a-deliverability-validation.md`; repair documentation references and verify the clean tracked tree.
- Status: Removed 74 lab/example-test files; clean tracked-tree export passed 1,061 unit tests (4 skipped), Ruff, mypy (268 files), strict MkDocs and wheel/sdist builds. Built packages contain no investigation files. No production code or AWS resources changed; release integration review remains separate.

## Session sandbox ownership repair (2026-09-08)

- Category: Bug fix and runtime lifecycle enhancement; layers 3/4/5. Effort: 2 days.
- Reuse session-owned backends only for the same exact trusted scope, agent and resolved sandbox configuration. Acquire/register before graph execution; never overwrite a live handle. Retain quota/ownership until teardown is confirmed, allow teardown retries and fence released MicroVM handles against reinitialization.
- Acceptance: repeated run and approval-resume reuse; scope/configuration mismatch isolation; concurrent acquisition creates one backend; pending/failed teardown blocks replacement and retains quota; failed initialization does not allocate another VM; native runtime and live investigation lifecycle checks; relevant lint/type/regression checks.
- Dependencies: pinned runtime manifests and existing sandbox quota/lifecycle events. No workspace filesystem or S3 Files changes. The internal factory hook carries ownership through agent construction; no new operator settings. Cross-process durable ownership, provider-enforced writer fencing and crash recovery remain a separate production requirement, not a guarantee of process-local reuse.
- Status: Implemented at `fa60c92` with SDK repair `e0f9f41`; 179 regression tests, Ruff and targeted mypy passed. Deterministic and live Bedrock two-task gates each reused one VM, followed by AWS-confirmed termination. Both Compose services updated and historical downloads verified. See `docs/architecture/a2a-deliverability-validation.md`; cross-process ownership and live approval/suspend-resume validation remain outside this repair.

## Operator-owned published-file retention (2026-09-08)

- Category: Enhancement and retrieval bug fix; layers 1, 2 and 6. Effort: 1 day.
- Tag newly published binary objects separately from artifact descriptors so operators can select them with S3 Lifecycle. Preserve existing object keys, publications and generic inline support; configure only the S3 Files example for URL delivery.
- Acceptance: authorized retrieval checks content availability before signing; missing published bytes produce a standard text notice under the same A2A artifact identity in terminal retrieval and streams. Scope errors, corrupt descriptors, access denial and storage outages must remain errors. Cover native publication, tag selection, URL refresh and expired-content projections with regressions; document independent history/client retention and required S3 permissions.
- Dependencies: existing S3 publication and scoped A2A projection. Compatibility: the publishing principal needs `s3:PutObjectTagging`; no existing object migration or automatic Lifecycle policy installation. Operators choose retention periods and rules.
- Status: Implemented; native publication and A2A retrieval/stream regressions pass. Verified real S3 tags, missing-object notices, scope rejection, URL refresh and byte fidelity from the read-only Compose container. No AWS Lifecycle rule installed; operators still choose retention periods.

## Reusable performance telemetry and isolated A2A benchmarks (2026-09-08)

- Category: Feature / observability and performance evaluation; layers 1, 2, 3, 4, 6, 7. Effort: 4–6 days.
- Extend curated OTLP instrumentation for real sandbox acquisition, publication, persistence and client delivery. Preserve Prometheus compatibility, exact scope and the existing single owner of model usage metrics. Lower layers use OTel directly; no upward observability imports.
- Keep synthetic workloads, AWS fixtures, builder-owned S3 Files mount diagnostics and the local Collector/Tempo/Prometheus/Grafana stack in the investigation example. No production benchmark switches, storage redesign or sandbox protocol extensions.
- Acceptance: deterministic lifecycle/load/size cohorts, real-model and WayPost verification, independent metrics export, bounded dimensions/queues, failure isolation, exporter-outage and context-propagation tests, measured telemetry overhead, redacted reproducible evidence and confirmed VM cleanup. Establish a baseline before selecting product SLOs.
- Dependencies: sandbox/S3/A2A investigation revision, configured AWS/model credentials and WayPost HTTP support. Compatibility: existing A2A and sandbox wire formats unchanged; optional SDK OTel API integration; preserve existing Prometheus names and avoid duplicate collection.
- Status: Instrumentation implemented on `codex/a2a-performance-otel`; evaluation narrowed by user request to a reasonable baseline. Completed 30 tasks each at concurrency 1/5/10, a partial publication sweep and three successful real Bedrock tasks. The original warm/resume cohorts were invalidated by the lifecycle defect, since repaired for process-local reuse. Matched overhead remains unmeasured. Later live S3 optimization results are recorded separately; no controlled causal speedup is claimed. See `docs/architecture/a2a-deliverability-validation.md` for retained results and limits.

## S3 Files builder-integration investigation (2026-09-08)

Live-model performance follow-up: 10 successful Bedrock requests each at observed
concurrency 1/5/10, with completion p50 21.7/31.9/40.2 seconds. Benchmark VMs
confirmed terminated. See `docs/architecture/a2a-deliverability-validation.md`.

- Category: Feature / example integration; layers 3 (execution), 6 (A2A demonstration).
- Implement a separate investigation image with fail-closed S3 Files startup/resume mounts. Use existing sandbox profiles and opaque run-hook payloads; no S3 Files provisioning in Cognition core.
- Builder-owned infrastructure supplies two isolated conversation directories, access points, execution roles, and a dedicated VPC connector. Keep all resources investigation-specific.
- Acceptance: live file CRUD, forced MicroVM replacement and remount fidelity, alternate-access-point denial, failed-mount rejection, live LLM A2A Parts and WayPost interaction, retained attachment downloads, read-only Cognition host, reproducible deployment and cleanup.
- Effort: 2–3 days. Dependencies: existing sandbox publication demo, AWS S3 Files and Lambda MicroVM access, WayPost HTTP compatibility branch.
- Status: Verified live, including WayPost, replacement and suspend/resume mounts, scoped isolation, post-teardown downloads, and the generic initialization-race fix. Workspace quotas and production-scale identity provisioning remain outside this bounded demonstration.

This roadmap tracks the path toward Cognition's "batteries-included AI backend" vision.

All work is categorized by type: Security Fixes, Bug Fixes, Performance Improvements, Dependency Updates, and Features (P0-P3 tiers).

---

## Work Categories

See AGENTS.md for category definitions, DoD requirements, and precedence rules.

---

## Security Fixes

| Date | Description | Severity | Layer | Status |
|------|-------------|----------|-------|--------|
| 2026-11-25 | Upgrade 17 packages in `uv.lock` to resolve the 11 Critical and 88 High Dependabot alerts in the November 25 baseline. Verify all resolved registry versions against GitHub advisories. | Critical / High | 1 | In review |
| 2026-08-03 | Resolve High-and-above dependency advisories before the v0.14.0 pre-release image: upgrade `mcp`, `GitPython`, `Pillow`, `pyasn1`, Click, and `langgraph-checkpoint` to patched versions and audit the installed release environment. | High | 1 | In Review |
| 2026-07-23 | Default per-message completion callbacks to denied and require operator-approved HTTPS origins so scoped callers cannot select arbitrary destinations from the shared Cognition runtime. | High | 1/6 | Implemented on `release/v0.13.0`; release validation pending |
| 2026-06-26 | Resolve open Dependabot alerts in `uv.lock` by upgrading `pydantic-settings`, `langsmith`, `langchain`, `langchain-anthropic`, `starlette`, `cryptography`, `aiohttp`, `python-multipart`, and `pyjwt` to patched versions | High | 1 | Completed |
| 2026-05-27 | Resolve open Dependabot alerts in `uv.lock` by upgrading `GitPython`, `Mako`, `urllib3`, `python-multipart`, `idna`, and `langchain-openai` to patched versions | High | 1 | Completed |
| 2026-05-21 | K8s sandbox shell injection in `_upload_files_via_execute` — file paths interpolated into shell command without `shlex.quote()` | High | 3 | Planned |
| 2026-05-21 | K8s sandbox thread-unsafe lazy init in `_ensure_sandbox()` — concurrent calls can create duplicate sandbox CRs | Medium | 3 | Planned |
| 2026-05-21 | Dead unreachable `execute()` return block — duplicate return statements at end of method, second block never reached | Low | 3 | Planned |
| 2026-05-21 | Hardcoded `error="is_directory"` in upload failure path — masks actual error with incorrect category | Low | 3 | Planned |

---

## Bug Fixes

- **A2A task timestamps (layer 6).** Report the persisted task status time in live JSON-RPC responses, streamed updates and subsequent reads. [Send, replay, interruption and streaming regressions](tests/unit/test_a2a_jsonrpc_runtime.py) cover the missing timestamp that previously caused the TCK to skip `DM-SERIAL-003`.
- **Outbound A2A JSON-RPC (layers 4 and 6).** Send `application/json` through both transports so peers can accept messages, task reads and extended card requests. [Round-trip tests](tests/unit/test_a2a_jsonrpc_runtime.py) and [discovery tests](tests/unit/test_outbound_a2a.py).
- **Inbound A2A versions (layer 6).** Reject unsupported major or minor versions before creating tasks, including streaming sends. Ignore numeric patches for 1.0 compatibility. [Version regressions](tests/unit/test_a2a_jsonrpc_runtime.py).

- **SQLite concurrent session startup (layer 2).** Enable checkpoint WAL during database initialization and serialize acquisition of shared LangGraph storage resources. Tested with simultaneous first-use sessions.

- **MicroVM file transport with runtime middleware (layers 3–4).** Preserve shell-backed file tools when every installed middleware explicitly declares compatibility and agent and child policies permit it. Covered by the mixed-middleware cases in `test_microvm_graph_selects_file_transport`.

- **PostgreSQL upgrades (Layer 2).** Startup checks the Alembic revision before opening the runtime pool. Revision 008 accepts both historical metadata column types. [Populated database regression](tests/integration/test_postgres_upgrade.py)
- **First-turn quick start (Layers 4 and 6).** The standalone OpenAI example grants the seeded provider an explicit model, endpoint and credential. [Documented first-turn regression](tests/integration/test_readme_quickstart.py)

- 2026-09-08: Give the S3 cancellation regression a test-owned executor and wait until all ten operations reach upload before cancelling; avoid counting earlier key-resolution calls or assuming host thread capacity. Test-only portability fix; layer 2.

- 2026-09-08: Validate publication paths against the assigned sandbox workspace root, including custom roots, instead of a hardcoded directory. Layer 4; release review reproduction with native tool execution; reject sibling prefixes and traversal.

- 2026-09-08: Repeated runs constructed fresh sandbox backends and overwrote session tracking without terminating prior MicroVMs, defeating warm reuse and permitting untracked allocations beyond a per-session quota. Layers 3/4; high severity lifecycle/resource isolation defect. Reproduced in the original performance baseline and subsequently repaired for process-local ownership at `fa60c92`. See the session sandbox ownership entry and live lifecycle gate evidence; distributed ownership remains open.

- 2026-09-08: Refresh the not-yet-serving ASGI middleware stack when FastAPI OTel instrumentation is installed during lifespan startup; preserve trusted ingress trace context. Layers 6/7. Reproduced by WayPost-to-Cognition live trace correlation; regression and live verification in progress.

| Date | Description | Issue | Layer | Status |
|------|-------------|-------|-------|--------|
| 2026-12-11 | Confirm teardown when AWS reports that the exact tracked MicroVM is missing during termination or its confirmation poll. | [Provider response regression](tests/unit/test_aws_lambda_microvm_sandbox.py) | 3 | In review |
| 2026-11-24 | Forward the trusted invocation run ID in managed MCP context so separate runs in one thread have distinct IDs. Preserve the configured fallback and omit the header when only a thread ID is available. | [Shared-thread regression](tests/unit/test_mcp_auth.py), [PR #232](https://github.com/CognicellAI/Cognition/pull/232) | 4 | In review |
| 2026-09-13 | Correct optional OpenTelemetry fallback typing so strict mypy remains valid with both minimal and full dependency sets. | v0.16.0 release validation | 1/7 | Implemented on `codex/release-mypy-cleanup`; validation pending |
| 2026-09-02 | Normalize persisted pre-v0.14 Agent definitions by removing retired inline capability fields, updating revision identity, and preserving exact-scope and historical run boundaries. | [#209](https://github.com/CognicellAI/Cognition/issues/209), [Kennel #63](https://github.com/CognicellAI/Kennel/issues/63#issuecomment-5515261183) | 2/4 | Implemented on `main`; v0.14.1 release validation pending |
| 2026-09-08 | Serialize lazy Lambda MicroVM wrapper initialization so parallel first tool calls share one SDK instance and launch lock. | S3 Files live demo; concurrent-operation regression | 3 | Verified: regression and live WayPost parallel reads launch one VM |
| 2026-09-08 | Explicit null `response_format` is silently ignored by the Agent PATCH API; use definition replacement until null clearing is supported. | S3 Files demo configuration | 6 | Reproduced; implementation pending |
| 2026-09-08 | Prevent silent tool loss in Bedrock model selection (GPT-OSS legacy adapter), and reject missing configured structured output instead of marking the task completed. | `docs/architecture/a2a-deliverability-validation.md` | 4/5 | Reproduced; implementation pending |
| 2026-09-08 | Provide accurate sandbox publication instructions and recoverable path-validation feedback while retaining fatal trusted-scope checks. | Natural-language publication probe | 3/4 | Reproduced; implementation pending |
| 2026-08-04 | Align the Agent-owned Skills backend with the installed Deep Agents `BackendProtocol` (`ls`/`als` and raw read content), and add a two-server workload-token-exchange regression proving exact-audience token isolation under concurrent use. | KennelAMS RC2 local integration evaluation | 4 | Implemented on `release/v0.14.0`; release validation pending |
| 2026-08-03 | Keep generated A2A release evidence release-independent and exclude external consumer names from public release artifacts. | v0.14.0-rc.1 evidence review | 7 | In Review |
| 2026-07-29 | Avoid duplicate CI runs for release branches by using pull-request validation for `release/**` and reserving push validation for long-lived branches. | PR #166 ran identical push and pull-request jobs | 7 | Implemented |
| 2026-07-29 | Reject inbound A2A Parts whose declared `mediaType` is not advertised by the selected Agent Card, returning `ContentTypeNotSupportedError` before durable task creation or model execution for unary and streaming sends. | Official A2A v1 TCK `CORE-SEND-003` | 6 | Implemented. Upstream corrected the expected error in TCK revision `5e6f37c` |
| 2026-07-27 | Ensure release images install Cognition's project console scripts and migration assets so documented `cognition db upgrade/current/history` commands are available inside the container with required Alembic/PostgreSQL packages; fix async SQLite migration URLs for disposable migration smoke tests. | Kennel rc1 staging upgrade blocker: image lacks documented migration executable/package path | 1/2 | Implemented on `release/v0.13.0`; release validation pending |
| 2026-07-26 | Replace text-derived token estimates with one terminal, provider-authoritative Usage Event per durable run; aggregate normalized LangChain `AIMessage.usage_metadata`, enable provider streaming-usage metadata where safely supported, report complete/partial/unavailable coverage, preserve nullable compatibility fields, and remove Cognition pricing estimates. | Cognition usage totals can disagree materially with provider-reported model-span usage and currently present estimates as authoritative values. | 2/4/6 | In Progress |
| 2026-07-23 | Bound encoded OTLP trace-export requests below an operator-configured byte ceiling, split batches before export, and measure spans that cannot fit individually. | Long agent runs can exceed common OTLP/gRPC Collector receive limits and lose telemetry | 7 | Implemented on `release/v0.13.0`; release validation pending |
| 2026-07-21 | Persist a canonical ordered representation of every inbound A2A Part plus Message metadata, extensions, and references; derive model rendering without losing `mediaType`, filename, metadata, or content type. | A2A Part/message fidelity audit | 2/4/6 | Completed |
| 2026-07-21 | Remove the A2A-specific `response_format` to DataPart projection so generic A2A output does not depend on a builder-installed Python schema. | Decision Room bring-your-own-agent interoperability | 4/6 | Completed |
| 2026-07-21 | Preserve every valid A2A `DataPart` JSON value (object, array, string, number, boolean, and null) through inbound normalization, durable artifacts, and streaming replay. | A2A Part §4.1.6 DataPart conformance | 2/4/6 | Completed |
| 2026-07-20 | Project validated Deep Agents structured responses into outbound A2A data artifacts and verify text, data, raw, and URL Parts bidirectionally on JSON-RPC and SSE wire paths. | A2A outbound Part coverage gap | 4/6 | Completed |
| 2026-07-20 | Enforce the configured per-agent execution deadline across shared native and A2A streaming so stalled provider streams terminate with a durable failure. | Kennel `0.12.0-rc5` live A2A streaming report | 4/6 | Completed |
| 2026-07-20 | Reject conflicting A2A message-id retries by comparing a canonical request fingerprint instead of silently reusing a task created for different input. | A2A idempotency conflict | 2/4/6 | Completed |
| 2026-07-19 | Prevent unit-test settings mocks from being coerced into real `MagicMock`-named workspace directories; use concrete temporary/in-memory paths and fail tests that attempt mocked filesystem writes. | Test-suite filesystem leak | 1/2 | Completed |
| 2026-07-18 | Publish validated deployment-level A2A authentication schemes and requirements in generated Agent Cards without moving authentication enforcement into Cognition. | Kennel `0.12.0-rc3` authentication-discovery blocker | 1/6 | Completed |
| 2026-07-18 | Honor a builder-configured external A2A interface URL in Agent Cards while retaining the request-derived per-agent route as a backward-compatible fallback. | Kennel `0.12.0-rc2` public Agent Card URL report | 2/6 | Completed |
| 2026-07-18 | Remove Cognition implementation branding from A2A Agent Card names so cards identify the configured agent directly. | Kennel Agent Card identity report | 6 | Completed |
| 2026-07-10 | Verify Lambda MicroVM teardown before reporting completion and emit token-free lifecycle events/logs for launch, auth token creation, healthchecks, runtime snapshots, and teardown outcomes. | v0.11 rc Lambda MicroVM operator observability follow-up | 3/6/7 | Completed |
| 2026-07-02 | Fix rc.3 scoped agent execution and Lambda MicroVM quota leaks — session validation/runtime resolution now use effective scope, runtime no longer silently falls back to `default`, completed runs return sessions to `idle`, terminal session cleanup releases sandbox quota, and health counts non-terminal sessions. | Kennel rc.3 production-pilot findings | 3/4/6/7 | Completed |
| 2026-06-27 | Fix scoped API-created agents being rejected by `POST /sessions` and `PATCH /sessions/{id}` agent validation because session routes checked primary-agent eligibility without request scope. | Kennel rc.2 Lambda MicroVM smoke report | 4/6 | Completed |
| 2026-03-06 | Fix dead code (duplicate kwargs block) in `llm/registry.py` | - | 5 | Completed |
| 2026-03-06 | Fix `StorageBackend` protocol — `create_message` missing `tool` role and `tool_call_id`; `MemoryStorageBackend` missing `status`/`agent_name` in `update_session` | - | 2 | Completed |
| 2026-03-06 | Fix `agent_definition_registry.py` — `.list()` method shadowing builtin `list` type, causing mypy `valid-type` errors; renamed to `.get_all()` | - | 4 | Completed |
| 2026-03-10 | Remove dead/unenforced settings: `ollama_model`, `ollama_base_url`, `max_sessions`, `session_timeout_seconds`, `llm_temperature`, `docker_timeout`, `protected_paths`, `prompt_source`, `prompt_fallback_to_local`, `prompts_dir`, `test_llm_mode` | - | 1 | Completed |
| 2026-03-10 | Fix missing `await` on `create_cognition_agent` in `runtime.py` and `session_manager.py` — coroutine was stored unresolved, silently breaking MCP and any path through those callers | - | 4 | Completed |
| 2026-03-10 | Harden Bedrock factory: partial key pair (only one of key/secret) now raises clear `ValueError` instead of silently producing a broken `ChatBedrock` instance | - | 5 | Completed |
| 2026-03-10 | Wire `AgentConfig.recursion_limit` into `create_agent_runtime` (per-agent override) and `SessionConfig.recursion_limit` into `DeepAgentService` / storage backends; `SessionConfig.max_tokens` override also wired through to `llm_settings` | - | 2/4 | Completed |
| 2026-03-10 | Fix `DoneEvent` fired twice: remove pass-through `elif isinstance(event, DoneEvent): yield event` in `deep_agent_service.py`; service already emits its own authoritative `DoneEvent` after `UsageEvent` | - | 6 | Completed |
| 2026-03-10 | Fix streaming content doubled: remove redundant `on_chain_stream`/`model` branch and unused `_streamed_via_model_stream` flag from `runtime.py`; `on_chat_model_stream` is the canonical token event in LangGraph v2 | - | 4 | Completed |
| 2026-03-10 | Fix `UsageEvent.model` always reporting `gpt-4o` default: use `_get_model_id(llm_settings)` (already in `provider_fallback.py`) instead of `llm_settings.llm_model` so Bedrock users see their actual `bedrock_model_id` | - | 6 | Completed |
| 2026-03-18 | Fix `asyncpg` JSONB columns returning raw strings in `PostgresConfigRegistry` and `PostgresListenDispatcher` — added `_scope_from_json()` / `_def_from_json()` safe-parse helpers | - | 2 | Completed |
| 2026-03-18 | Fix SQLAlchemy DSN format mismatch: strip `+asyncpg` driver prefix before passing to raw `asyncpg` in `factory.py` | - | 2 | Completed |
| 2026-03-18 | Fix scope header not applied to list/get endpoints in `skills.py`, `models.py`, `agents.py` routes — added optional `extract_scope` dependency to all read and write endpoints | - | 6 | Completed |
| 2026-03-19 | Fix scope not propagated from `send_message` route through `agent_event_stream` → `stream_response` → `create_cognition_agent` — `ConfigRegistrySkillsBackend` always received `scope=None`, making all user-scoped API skills invisible to the agent | - | 4/6 | Completed |
| 2026-03-18 | Fix `schema.py` `scope` columns as plain `JSON` preventing B-tree UNIQUE index on Postgres — replaced with `_JsonbOrJson` TypeDecorator (JSONB on Postgres, JSON on SQLite) | - | 2 | Completed |
| 2026-03-19 | Remove `ProviderFallbackChain` — silent fallback to mock provider masked real provider errors; replace with direct `init_chat_model` via Deep Agents' native model resolution. `provider_fallback.py` and `registry.py` deleted (~550 lines). Errors now surface immediately with the actual provider error message. | - | 5 | Completed |
| 2026-03-19 | Fix agent cache key collision — `_generate_cache_key` used only `type(model).__name__`, causing `ChatOpenAI(kimi-k2.5)` and `ChatOpenAI(gpt-4o-mini)` to share a compiled graph. Fixed by including `model_name`/`model_id` in the key via `_model_cache_key()`. | - | 4 | Completed |
| 2026-03-19 | Fix provider bootstrap from config.yaml — `llm:` section was parsed but never consumed after ConfigRegistry migration. Added `seed_providers_from_config()` in `bootstrap.py` to seed a `ProviderConfig` entry on startup using `seed_if_absent` semantics (config.yaml provides defaults, API rows always win). | #24 comment | 1/2 | Completed |
| 2026-03-30 | Fix config loading to honor workspace root and resolve env templates in YAML — `load_config()` now receives workspace-aware cwd at bootstrap/API call sites and `load_yaml_file()` resolves `${VAR}` / `${VAR:-default}` placeholders before provider bootstrap and config reads. | `COGNITION_ISSUE.md` | 1/6 | Completed |
| 2026-03-30 | Fix agent config flow gaps — wire `AgentConfig.max_tokens` into model builders, parse nested frontmatter `config:` blocks, expose full agent config through API responses/CRUD, and stop truncating `system_prompt` in agent responses. | `COGNITION_ISSUE.md` | 4/5/6 | Completed |
| 2026-03-30 | Fix runtime streaming error surfacing so graph execution failures emit `ErrorEvent` instead of ending with an empty assistant response. | `COGNITION_ISSUE.md` | 4/6 | In Progress |
| 2026-05-25 | Fix Deep Agents runtime activity not updating durable session state — assistant responses are streamed but not persisted, tool activity does not advance `updated_at`, tool logs show `session_id=None`, and overlapping turns can mark a session done while earlier runtime work continues. | AEP report: session `2488ce4e-13fa-47c4-95fb-d5120d89f097`; hotfix merged as PR #131 | 2/4/6/7 | Completed |
| 2026-05-25 | Fix K8s sandbox filesystem API compatibility and terminal run contradictions — K8s wrapper now uses Deep Agents' current `ls`/`glob`/`grep` result APIs, and runtime errors suppress later `done` events/callback success. | AEP runtime report: `RUNTIME_ERROR` with "new `ls` API" followed by `run.done` | 3/4/6/7 | Completed |
| 2026-05-28 | Align A2A protocol surface with current JSON-RPC method names and task/event wire shapes; add per-agent Agent Card discovery under `/a2a/{agent_name}/.well-known/agent-card.json`; ensure scoped dynamic agent route lookup respects request scope. | A2A interoperability report for Cognition 0.10.2 | 2/6 | Completed |
| 2026-07-08 | Fix agent graph cache collision for string model IDs — `_model_cache_key()` collapsed all plain string models to `str`, allowing a previously compiled graph for one provider/model to be reused after an agent-level model override changed the selected model. | Agent Platform report: Bedrock default reused after `global.anthropic.claude-sonnet-5` override | 4 | Completed |
| 2026-07-09 | Harden agent graph cache identity to include resolved provider/model configuration — same model IDs on different providers, base URLs, Bedrock regions/roles, or generation settings now produce distinct compiled graph cache keys without including secrets. | Follow-up to Agent Platform model override cache report | 4/5 | Completed |
| 2026-06-15 | Fix per-agent tool policy API persistence and scoped PATCH reload — `PATCH /agents/{name}` accepted unknown tool policy input with 200 but dropped it before ConfigRegistry persistence and runtime policy middleware. | Wá Salon Builder Starter dev report | 2/4/6 | Completed |
| 2026-06-15 | Add per-agent `excluded_tools` enforcement for inherited Deep Agents harness tools while keeping `blocked_tools` as separate execution-deny policy — `0.10.4-rc1` persisted Wá Salon's blocklist but model-visible built-ins such as `grep` could still be selected and executed. | Wá Salon Builder Starter `0.10.4-rc1` live validation | 4/6 | Completed |
| 2026-06-15 | Fix scoped primary agent validation in session create/update — `GET /agents` could list Wá Salon's scoped custom primary agent, but `POST /sessions` and `PATCH /sessions/{session_id}` validated `agent_name` without the request scope and rejected the same agent as unknown. | Wá Salon Builder Starter `0.10.4-rc1` live validation | 2/6 | Completed |
| 2026-06-15 | Fail explicitly when a session-bound agent is missing or unavailable at runtime instead of silently invoking the default agent; runtime lookup must use the session/request scope. | Wá Salon Builder Starter release-candidate validation | 4/6 | Completed |
| 2026-07-14 | Correct the advertised A2A 1.0 JSON-RPC surface: remove the accidental v0.3 wire translation, publish protocol versions per interface, enforce version negotiation, and preserve exact effective-scope isolation for task/session access. | Official A2A 1.0 specification and TCK audit | 2/4/6/7 | Completed |

---

## Architectural Changes

| Date | Description | Layer | Migration Plan | Status |
|------|-------------|-------|----------------|--------|
| 2026-08-16 | **v0.15.0 optional A2UI v1.0 support for A2A Agents** — add per-Agent `a2a.a2ui` capability configuration, pinned A2UI v1.0 candidate schemas and Basic catalog, Agent Card extension advertisement, request-scoped A2UI negotiation, typed Deep Agents structured output conversion to A2A data Parts, renderer input validation, bounded telemetry, persistence, replay, and scope isolation. | 1/2/4/5/6/7 | Non-breaking opt-in. Existing Agents omit `a2a.a2ui` and keep their current Agent Cards and conversational runtime path. Builders that want A2UI add `a2a.a2ui.version: "1.0"` and `catalogs: ["basic"]`, update renderers to send A2A v1 `A2A-Extensions` or `message.metadata.a2uiRendererCapabilities`, and validate against the pinned candidate asset revision until A2UI v1.0 reaches GA. | In Progress on `release/v0.15.0` |
| 2026-08-10 | **Native sandbox Skills and durable object storage boundary** — make Skills builder-mounted files under the selected sandbox workspace, use Deep Agents native discovery, remove inline Agent Skill bundles and the custom Skills/S3 filesystem backends, and retain optional S3-compatible storage only beneath database-authoritative artifact/file manifests. | 2/3/4/6 | Breaking change: Agent Skill bundle payloads and `/skills/api/` are removed. Builders mount selected bundles under `<sandbox workspace>/skills`; `COGNITION_SANDBOX_WORKSPACE_ROOT` selects the remote path and `COGNITION_LOCAL_WORKSPACE_ROOT` replaces the old host setting. Existing artifact manifest migration remains. | In Progress |
| 2026-08-03 | **v0.14.0 Agent-owned MCP configuration boundary** — move MCP server definitions from global ConfigRegistry/server CRUD into immutable Agent definitions; load tools per server from the pinned runtime Agent snapshot; remove model-visible scope injection; make optional server discovery failures non-fatal while required failures surface typed, redacted errors; reject duplicate canonical tool identities; and support `none`, `mcp_oauth`, `workload_token_exchange`, and `static_bearer` transport authentication. | 2/4/6/7 | Breaking change: remove `/mcp-servers` as a runtime management surface. Builders compile approved routes into each Agent and own endpoint/mode admission. Cognition provides standard MCP OAuth, built-in workload exchange through opaque deployment profiles, and environment-backed bearer authentication (supported but not recommended), with no raw credentials, arbitrary headers, or Python authentication callbacks in Agent configuration. | Implemented on `release/v0.14.0`; release validation pending |
| 2026-08-04 | **Remove Cognition custom tool runtime and split MCP transport admission** — remove built-in host tools, `/tools`, `.cognition/tools` discovery, API/file Python tool runtime loading, `AgentDefinition.tools`, `COGNITION_ALLOW_HOST_TOOLS`, and `COGNITION_ALLOW_API_PYTHON_TOOLS`; keep MCP tools behind explicit outbound transport enablement and exact origin allowlisting; keep `ToolSecurityMiddleware` as a generic tool-call deny-list. | 4/6/7 | Breaking change: existing persisted tool records are ignored and no compatibility layer is provided. Builders move external capability to MCP, skills, middleware, sandbox backends, or Deep Agents-native extension points. Deployments enabling MCP set `COGNITION_MCP_OUTBOUND_TRANSPORT_ENABLED=true` and `COGNITION_MCP_ALLOWED_ORIGINS` to approved origins. | Implemented on `release/v0.14.0`; release validation pending |
| 2026-07-26 | **Curated OpenTelemetry Agent tracing** — use one active `cognition.agent.run` application span per durable attempt; parent the native LangSmith OTel-only LangChain/LangGraph workflow, model, tool, and subagent tree beneath it in the same trace; retain OpenLLMetry only as the standard token/duration metrics adapter and drop its duplicate spans; treat a split semantic trace as a regression; retain only focused Cognition boundary spans and low-volume lifecycle events; filter routine framework noise without orphaning native semantic children before the byte-bounded export queue; keep request metrics/logging pure ASGI so streaming duration is measured correctly; and make canonical OTLP the only production semantic trace path. See [ADR-0002](docs/architecture/decisions/0002-curated-opentelemetry-agent-tracing.md) and the [design proposal](docs/proposals/curated-opentelemetry-tracing.md). | 4/6/7 | Treat existing native MLflow/LangSmith destination mode values as pre-release configuration: map `otlp_to_mlflow` to canonical OTLP with a warning, reject direct autolog modes with migration guidance, enable the internal LangSmith OTel-only bridge on Cognition's provider, preserve MLflow evaluation settings independently, and deliver provider-authoritative Usage Events as a companion bug-fix workstream. | Implemented on `release/v0.13.0`; release validation pending |
| 2026-07-23 | **v0.13.0 multi-tenant Agent runtime boundary** — remove platform Agents and implicit session binding; make API Agent CRUD exact-scope; add revision/digest identity; enforce scoped persistence at storage boundaries; pin resolved run manifests; bind graph caches and sandboxes to exact runtime identity; fail closed for unsupported host execution; and keep metrics/logging low-cardinality and bounded while traces remain builder-owned raw back-office telemetry. | 1/2/3/4/6/7 | Backfill canonical scope keys and Agent revision/digests, require builders to provision Agents and send `agent_name`, drain v0.12 writers before migration, and replace the worker set atomically. Mixed v0.12/v0.13 writers are unsupported. Observability cutover must preserve existing scrape/export paths while removing raw path and identity cardinality from metrics/logging. | Implemented on `release/v0.13.0`; release validation pending |
| 2026-03-19 | **Remove provider fallback chain; use Deep Agents `init_chat_model` natively** — `ProviderFallbackChain`, circuit breakers, and custom LLM factories replaced by a single `_resolve_provider_config()` + `_build_model()` using LangChain's `init_chat_model`. No fallback — if the configured provider fails, the error surfaces immediately. | 5 | Non-breaking: error path changes (errors surface instead of falling back to mock). Mock provider now test-only. `GlobalProviderDefaults.provider` default changed from `"mock"` to `"openai_compatible"`. | Completed |
| 2026-03-21 | **Replace `astream_events()` callback parser with `astream()` v2 format** — `DeepAgentRuntime.astream_events()` previously called `astream_events(version="v2")` and manually matched raw LangGraph callback strings (`on_chat_model_stream`, `on_tool_start`, `on_tool_end`). Replaced with `astream(stream_mode=["messages", "updates", "custom"], subgraphs=True, version="v2")`. Uses `isinstance(msg, AIMessageChunk)` / `isinstance(msg, ToolMessage)` and real `tool_call_id` fields — fixes broken tool call correlation. Subagent execution now visible via `chunk["ns"]`. | 4 | Non-breaking for callers: same `AgentEvent` domain types emitted. `ToolCallEvent.tool_call_id` now real ID instead of CPython `id(data)`. Requires LangGraph >= 1.1 (upgraded as part of this change). | Completed |
| 2026-03-21 | **Remove AST security theater — document real trust model** — Removed `BANNED_IMPORTS`, `BANNED_CALLS`, `BANNED_OS_CALLS`, `SecurityASTVisitor`, `scan_for_security_violations()` from `agent_registry.py` and the `tool_security` setting from `Settings`. AST scanning was a blocklist bypassable via reflection (`getattr(__builtins__, '__import__')('subprocess')`). It also created an inconsistency: file-discovered tools were scanned, API-registered source-in-DB tools were not. The consistent model: trust is established at the API authentication boundary. Real security boundaries (container isolation, `ToolSecurityMiddleware` blocklist, `COGNITION_BLOCKED_TOOLS`) are unchanged. Security trust model documented in `AGENTS.md`. | 3, 1 | `COGNITION_TOOL_SECURITY` env var is no longer read. Deployments using `tool_security=strict` will no longer block tool loading — if hard tool blocking is needed, migrate to `COGNITION_BLOCKED_TOOLS` + Gateway-layer authorization. | Completed |
| 2026-04-08 | **Use per-session sandbox roots for local execution while keeping `CognitionLocalSandboxBackend` as a thin policy wrapper** — session workspaces move under the configured workspace root (`<workspace_root>/.cognition/sandboxes/<session_id>`) so repo clones, branches, rebases, and uncommitted diffs do not leak across sessions. Shared control-plane state (`cognition.db`, ConfigRegistry, `.cognition/skills`) remains under the configured workspace root. | 4, 3 | Non-breaking API shape; runtime behavior changes from shared workspace to session-scoped worktrees. Existing sessions continue to reference their persisted `workspace_path`; new sessions derive sandbox roots automatically. | In Progress |
| 2026-04-09 | **Defer runtime-controlled repo bootstrap for strict git isolation** — current local backend now provides session-scoped sandbox roots, but successful agent runs can still choose a shared clone destination like `/workspace/Cognition-Gateway`. Future work should move repo bootstrap under runtime control or per-session Docker sandboxes so clone destination is enforced structurally instead of via prompt guidance. | 4, 3 | Follow-on change after local sandbox rollout: introduce runtime-managed clone/bootstrap into `<session.workspace_path>/<repo>` or migrate to per-session Docker sandboxes. Keep current prompt guidance as a temporary mitigation until structural enforcement exists. | Planned |
| 2026-04-12 | **Refactor `create_cognition_agent()` into `CognitionAgentParams` + `RuntimeContext`** — replace the 17-arg agent construction path with a structured parameter object, use runtime-context cache keys instead of MD5, and ensure subagent security middleware is injected into nested agent specs. | 4 | Migrate all internal callers to `CognitionAgentParams`, keep a compatibility wrapper only until callers are updated, then remove the keyword-based entry point and validate with boundary tests. | In Progress |
| 2026-05-01 | **Unify file/API skills and tools through ConfigRegistry** — introduce workspace-level `skill_sources` / `tool_sources` bootstrap config, seed file-managed skills/tools into ConfigRegistry at startup, lock file-managed records from API mutation, and make agent `skills` / `tools` attach registry names only. Runtime resolves selected names through registry-backed backends/loaders instead of direct filesystem paths from agent definitions. | 4, 2, 6 | Non-backward-compatible config cleanup: agent `skills` / `tools` now mean selected registry names only; file source directories move to workspace config. Existing path-based agent attachments must migrate to seeded names. | Completed |

### v0.15.0 optional A2UI v1.0 support for A2A Agents

**Category:** Feature and architectural change

**Layers:** 1 (Foundation), 2 (Persistence), 4 (Agent Runtime), 5 (LLM
Provider), 6 (API and Streaming), 7 (Observability)

**Estimated effort:** 2-4 engineer-weeks

**Dependencies:** A2A SDK 1.0.3, Deep Agents structured output,
`jsonschema`, durable task/artifact persistence, exact `effective_scope`,
and pinned A2UI v1.0 candidate assets from upstream revision
`44a420b67957fafc0b02d55a153fdaf72e32ffb5`.

**Acceptance criteria:**

- Agents without `a2a.a2ui` publish unchanged Agent Cards and use the existing
  conversational A2A path.
- Agents with `a2a.a2ui` advertise
  `https://a2ui.org/a2a-extension/a2ui/v1.0` with `required: false`, the
  Basic catalog ID, and `acceptsInlineCatalogs: false`.
- `application/a2ui+json` is added only to A2UI-enabled Agent input and output
  modes.
- Requests negotiate A2UI using standard A2A v1 extension activation and/or
  `Message.metadata.a2uiRendererCapabilities`; incompatible catalogs, inline
  catalogs, invalid metadata, and invalid renderer-to-agent Parts fail before
  model execution.
- Deep Agents typed structured output produces an internal envelope with
  conversational text and A2UI message arrays; Cognition never parses
  JSON-looking assistant text as A2UI.
- Validated A2UI output emits canonical A2A v1 `Part.data` arrays with
  `mediaType: application/a2ui+json`, no legacy `kind`, stable artifact IDs,
  append semantics, persistence, replay, and extension attribution.
- Renderer actions and data-model snapshots are validated and persisted as
  scoped canonical input while existing MCP, tool policy, human approval, and
  authorization boundaries remain authoritative.
- Byte, depth, message-count, artifact, and output limits apply without
  logging renderer state, component content, action context, or raw scope
  values.
- Unit, integration, streaming, replay, cross-scope, Basic renderer
  interoperability, live-model E2E, Ruff, strict mypy, full pytest, and
  available A2A TCK checks pass before release tagging.

**Migration plan:**

1. Ship A2UI disabled by default and require builders to opt in per Agent.
2. Pin the candidate schemas and Basic catalog in the release artifact; record
   upstream revision and content digests in docs and runtime manifests.
3. Update A2UI-capable clients to discover the Agent Card extension and send
   renderer capabilities on each A2UI turn.
4. Keep A2A v1 wire shape canonical; accept any legacy activation alias only
   inbound and never emit it as Cognition's standard response.
5. When A2UI v1.0 reaches GA, compare final schemas and conformance tests
   against the pinned candidate assets before changing the advertised support
   claim.

### v0.13.0 multi-tenant Agent runtime boundary

**Category:** Architectural change, feature enhancement, performance improvement,
security fix, and bug fix

**Layers:** 1 (Foundation), 2 (Persistence), 3 (Execution), 4 (Agent Runtime),
6 (API and Streaming), 7 (Observability)

**Estimated effort:** 5–7 engineer-weeks

**Dependencies:** Existing ConfigRegistry, durable run/event/task storage,
production sandbox backends, and trusted `effective_scope`

**Acceptance criteria:**

- Cognition supplies no default Agents and every new session binds an explicitly
  builder-provisioned Agent.
- API Agent CRUD uses exact scope while explicitly shared file Agents remain
  available as read-only fallbacks.
- Agent responses expose revision/digest identity and support optional HTTP
  conditional writes without breaking unconditional callers.
- Canonical scope keys and composite indexes back exact Agent/config, session,
  run, event, task, and artifact access; stored scope dictionaries remain the
  collision-checking source of truth.
- Storage-level runtime access rejects wrong-scope identifiers as not found.
- Every run pins a redacted dependency manifest, and graph/sandbox reuse cannot
  cross manifest, session, or scope boundaries.
- Production sandbox execution fails closed; unsafe local or host execution
  requires explicit development configuration and is observable.
- Shared graph/session caches are size/TTL bounded and clean up terminal state.
- OTLP trace requests never exceed the configured encoded-byte ceiling.
- HTTP metrics use route templates instead of concrete URL paths, and hot-path
  Prometheus labels use only reviewed bounded vocabularies.
- Metrics can start independently from trace export.
- Production structured logging honors `COGNITION_LOG_FORMAT=json|console`.
- Logs, metrics, and traces do not expose raw effective scope values or the
  database `scope_key`.
- HTTP logs include a safe request id, sorted scope key names, active trace/span
  ids when available, and central redaction for credentials and raw scope fields.
- Durable run/event projection binds safe session/run/task correlation,
  Agent revision, manifest digest, and scope key names for background runtime
  evidence.
- Telemetry exporter metrics expose bounded success, failure, split, drop,
  encoded-byte, and last-success signals without tenant identifiers.
- v0.13 isolation boundaries emit bounded operational evidence for scope
  denials, manifest pinning, cache decisions, strict-execution rejection,
  sandbox lifecycle, and telemetry export health.
- MLflow support is Collector-owned: Cognition emits canonical OTLP, while the
  Collector config selects the MLflow endpoint, experiment id, retention, and
  downstream policy.
- Canonical OTLP is the semantic trace path; direct native MLflow and LangSmith
  autolog destination modes are not Cognition runtime settings.
- Completion callbacks are denied unless their HTTPS origin is approved by the
  operator.
- Memory, SQLite, PostgreSQL, A2A, migration, and CI-scale query validation pass
  together with Ruff, strict mypy, and the release image workflow.

**Migration plan:**

1. Provision replacement Agents and update clients to send `agent_name`.
2. Drain active runs, back up persistence, and pause v0.12 writes.
3. Apply the scope-key/revision/digest migration and verify backfill counts.
4. Replace the complete worker set with v0.13 workers.
5. Run cross-scope, sandbox, callback, and OTLP smoke tests before restoring
   writes. Roll back before new writes by restoring v0.12; after new writes,
   roll forward or restore the backup.

---

## Explicit Error Policy

Cognition does not use silent fallback logic. The following invariants are enforced:

1. **Provider resolution fails loudly** — no silent fall-through to mock or default providers
2. **Missing provider configuration** → `LLMProviderConfigError` with actionable message
3. **Registry unavailable** → logged and surfaced to caller, never silently swallowed
4. **Unscoped providers act as globals** — providers with empty scope (`{}`) are visible to all scopes. No separate "GlobalProviderDefaults" object in the LLM resolution path.

### Known Fallback Sites (Backlog — to be removed)

The following fallback patterns exist and are tracked for removal. They produce incorrect silent behavior in production:

| ID | File | Line(s) | Pattern | Impact |
|----|------|---------|---------|--------|
| F-01 | `llm/deep_agent_service.py` | 306 | `except Exception: pass` on tool loading | Agent silently runs without custom tools |
| F-02 | `llm/deep_agent_service.py` | 320 | Agent name not found → falls back to `"default"` | Wrong agent, no warning |
| F-03 | `llm/deep_agent_service.py` | 463 | `model or "gpt-4o"` when session sets provider but not model | Wrong model, no error |
| F-05 | `agent/definition.py` | 363 | `except Exception: continue` on tool file load | Broken tools silently skipped |
| F-06 | `llm/deep_agent_service.py` | 592 | `except RuntimeError: return []` on MCP config | MCP servers silently unavailable |
| F-08 | `agent/cognition_agent.py` | 323 | `reg = None` → hardcoded memory/skills/subagent defaults | Configured values silently lost |
| F-09 | `agent/cognition_agent.py` | 404 | `except (FileNotFoundError, RuntimeError):` on prompt file | Custom prompt silently replaced with default |
| F-10 | `api/routes/tools.py` | 18, 44 | `except RuntimeError: return []` | `GET /tools` returns empty instead of 503 |
| F-11 | `api/routes/models.py` | 92 | `except RuntimeError: return empty` | `GET /models/providers` returns empty instead of 503 |
| F-21 | `agent/runtime.py` | 337+ | `thread_id or "default"` | All threads share one slot → cross-session state bleed |
| F-22 | `agent/runtime.py` | 484 | `except Exception: return None` on state retrieval | DB errors indistinguishable from "no state" |
| F-23 | `rate_limiter.py` | 137 | `except Exception: pass` with no logging | Rate limiter cleanup errors invisible |
| F-24 | `execution/backend.py` | 94 | `except Exception: pass` on Docker container check | Docker daemon errors masked |

---

## Performance Improvements

| Description | Target Metric | Before | After | Layer | Status |
|-------------|---------------|--------|-------|-------|--------|
| Offload synchronous S3 artifact manifest I/O from the async event loop and reuse store clients | Concurrency 5/10 task latency and event-loop responsiveness | Live completion p50 21.7/31.9/40.2 s at concurrency 1/5/10; blocking artifact I/O and repeated client construction verified | 21.3/26.3/27.1 s in a 30-task live repeat, 0 errors; 106 regressions passed; scoped post-restart retrieval verified. Sequential comparison, not guaranteed causal speedups. See docs/architecture/a2a-deliverability-validation.md | 2 | Implemented and verified on `codex/a2a-performance-otel` |
| Curate the standard Agent trace profile | At most 40 spans for the reference short run, while retaining run, LangGraph, model, tool, subagent, sandbox, and failure structure with valid parentage | 209 spans and 742,119 attribute bytes in the measured MLflow reference trace | 20 spans, one root, no orphaned children, and exact model-token totals in local Compose trace `tr-f0174459e7d636b60018689dfe78b4aa`; 378,050 raw attribute/event bytes are retained by builder policy, so attribute volume is tracked rather than capped | 4/6/7 | Implemented on `release/v0.13.0`; release validation pending |
| Exact-scope indexed Agent/config and runtime lookup for v0.13.0 | PostgreSQL query plans use composite scope indexes; no application-side tenant scan; list work scales with the requested page | Agent/config and session lists can load broad result sets and filter scope in Python | CI-sized proof with 10,000 config rows, 1,000 scopes, and 50,000 sessions; median/p95 recorded without a wall-clock gate | 1/2/4/6 | Implemented on `release/v0.13.0`; release validation pending |
| Bound shared runtime caches for v0.13.0 | Agent graph and session-service caches have configured size/TTL limits and observable eviction | Process-lifetime dictionaries can grow with tenant/session cardinality | Deterministic LRU/TTL bounds and terminal cleanup | 4/7 | Implemented on `release/v0.13.0`; release validation pending |
| v0.13.0 observability cardinality and MLflow hardening | Metric series stay bounded while varying session IDs, Agent names, tool names, model IDs, concrete resource URLs, and scope values; route-template labels replace raw paths; MLflow routing is Collector-owned rather than a Cognition startup concern; v0.13 isolation boundaries emit bounded evidence | HTTP metrics use concrete paths; some hot-path labels include builder-controlled tool/provider/model strings; logging setup and metrics/tracing switches are incomplete; pre-release MLflow startup wiring blurred Cognition runtime settings with downstream trace routing; strict execution and cache decisions lack safe aggregate metrics | Route-template metrics, bounded label vocabulary, structured logging configuration, metrics/tracing decoupling, Collector-owned MLflow routing, OTLP byte/queue/timeout/sample knobs, isolation-boundary metrics, and cardinality tests | 1/6/7 | Implemented on `release/v0.13.0`; release validation pending |
| Coalesce durable A2A token output and add bounded request/output handling | Durable writes per streamed response | One write per model token | Bounded by configured byte/time chunk thresholds | 2/4/6/7 | Completed |
| Strict mypy type checking for all production code (`server/`, `client/`) | Production mypy errors | ~341 errors | 0 errors | 1–6 | Completed |
| Ruff lint cleanup for `feature/config-registry` — unused imports, unsorted import blocks, unused `type: ignore` comments (12 auto-fixed; 10 mypy suppressions removed as stubs are now available) | Lint/mypy errors | 12 ruff + 10 mypy | 0 | 1–6 | Completed |

---

## Dependency Updates

| Package | From | To | Breaking Changes | Status |
|---------|------|-----|------------------|--------|
| Security dependency refresh | See the previous lockfile | Patched versions recorded in `uv.lock`, including `cryptography` 50.0.0, `mlflow` 3.17.2, `mcp` 1.30.0, `Pillow` 13.0.0 and `virtualenv` 21.14.13 | Raises the minimum versions of the direct `cryptography` and optional `mlflow` dependencies. | In review |
| `click` | 8.3.2 | 8.4.2 | None intentional; fixes command injection in `click.edit()` before the v0.14.0 pre-release image. | In Review |
| `langgraph-checkpoint` | 4.1.0 | 4.1.1 | None intentional; narrows unsafe checkpoint JSON object revival before the v0.14.0 pre-release image. | In Review |
| `mcp` | 1.27.0 | 1.29.0 | None intentional; security patch refresh for High Dependabot alerts before v0.14.0 pre-release image. | In Review |
| `GitPython` | 3.1.50 | 3.1.57 | None intentional; security patch refresh for High Dependabot alerts before v0.14.0 pre-release image. | In Review |
| `Pillow` | 12.2.0 | 12.3.0 | None intentional; security patch refresh for High Dependabot alerts before v0.14.0 pre-release image. | In Review |
| `pyasn1` | 0.6.3 | 0.6.4 | None intentional; security patch refresh for High Dependabot alerts before v0.14.0 pre-release image. | In Review |
| CI/CD Docker Images | N/A | N/A | None | Completed |
| `psycopg2-binary` → `psycopg[binary,pool]` | psycopg2-binary (any) | psycopg 3.x | API surface change (psycopg3 vs psycopg2); only affects import paths, not used directly | Completed |
| `langgraph` + `langchain` | langgraph 1.0.8, langchain 1.2.9 | langgraph 1.1.3, langchain 1.2.13 | `astream()` now supports `version="v2"` unified StreamPart format; required for streaming rewrite (#34) | Completed |
| `deepagents` + `anthropic` + `langchain-anthropic` | deepagents 0.3.12, anthropic 0.79.0, langchain-anthropic 1.3.2 | deepagents 0.4.12, anthropic 0.86.0, langchain-anthropic 1.4.0 | `execute()` in `SandboxBackendProtocol` gained `timeout: int \| None = None` kwarg — updated `CognitionLocalSandboxBackend` and `CognitionDockerSandboxBackend` to match. Also fixed latent `self._timeout` bug (attribute didn't exist; now uses `self._default_timeout` from parent). | Completed |
| Core runtime and framework refresh | deepagents 0.4.12, fastapi 0.128.6, starlette 0.52.1, langgraph 1.1.3, langchain 1.2.13, langsmith 0.6.9, openai 2.17.0, typer 0.23.0, rich 14.3.2, uvicorn 0.40.0, websockets 15.0.1 | deepagents 0.5.2, fastapi 0.135.3, starlette 1.0.0, langgraph 1.1.6, langchain 1.2.15, langsmith 0.7.30, openai 2.31.0, typer 0.24.1, rich 15.0.0, uvicorn 0.44.0, websockets 16.0 | `deepagents` composite backend now expects routed backends to implement `ls()` in addition to legacy `ls_info()`; test shim updated. Verified with full unit suite after lock refresh. | Completed |
| v0.11.0 RC2 runtime/security refresh | deepagents 0.6.3, fastapi 0.135.3, starlette 1.0.0, langchain 1.3.1, langgraph 1.2.0, langsmith 0.8.5, openai 2.31.0, opentelemetry 1.41.0, cryptography 46.0.7 | deepagents 0.6.12, fastapi 0.138.1, starlette 1.3.1, langchain 1.3.11, langgraph 1.2.6, langsmith 0.9.3, openai 2.44.0, opentelemetry 1.43.0, cryptography 48.0.1 | No intentional API changes; conservative resolver refresh to close Dependabot alerts and keep the v0.11 runtime family current. | Completed |
| deepagents → 0.6.2 + LangChain family upgrade | deepagents 0.5.2, langchain-core >=0.3.0,<1.3.0 | deepagents 0.6.2, langchain-core >=1.4.0, langchain >=1.3.0 | deepagents 0.6.2 requires langchain-core>=1.4.0; removes current `<1.3.0` cap. Async subagents, v3 event streaming, ContextHubBackend, interpreter middleware. Blocked by: none → unblocks all v0.10.0 features. | Planned |
| SQL schema and migration runtime dependencies | transitive/optional only | `sqlalchemy>=2.0.0`, `alembic>=1.14.0` direct | None; makes existing schema initialization and Alembic migration APIs available in the base server install. | Completed |

### Post-RFC Cleanup Train

**Release batch**: PRs #86-#91 complete the post-RFC cleanup train started after the architecture-deepening RFC landed.

**Merged cleanup PRs**:
- `#86` Unify scoping API across all routes
- `#87` Remove dead `ConfigRegistry` globals
- `#88` Collapse `AgentDefinitionRegistry` into `DefaultConfigStore`
- `#89` Remove `AgentRegistry` runtime
- `#90` Simplify runtime resolution and remove streaming shims
- `#91` Deduplicate shared storage backend logic

### CI/CD Docker Image Builds

**Description**: Automated Docker image builds on GitHub releases

**Changes**:
- Build `ghcr.io/cognicellai/cognition` and `ghcr.io/cognicellai/cognition-sandbox` images
- Multi-arch support: linux/amd64 + linux/arm64
- Tagged with: semver (v1.2.3), major.minor (v1.2), major (v1), and latest
- OCI labels for version, build date, and commit SHA
- GitHub Container Registry (ghcr.io) integration

**Files Modified**:
- `.github/workflows/ci.yml` - Added build-images job
- `Dockerfile` - Added OCI labels and build args
- `Dockerfile.sandbox` - Added OCI labels and build args

---

# Features (P0-P3 Tiers)

## Priority Definitions

- **P0 (Table Stakes)**: Must-have for basic functionality. Blocks other feature work.
- **P1 (Production-Ready)**: Required for safe, reliable production use.
- **P2 (Robustness)**: Edge cases, resilience, scalability improvements.
- **P3 (Full Vision)**: Advanced features and complete architectural vision.

---

## P0: Table Stakes (Blocking)

### Sandbox → S3 → A2A publication investigation

- **Category:** Feature / architectural integration; layers 2, 3, 4, 6, 7.
- **Status:** Implemented and investigation verified on `codex/sandbox-s3-a2a-parts`; see `docs/architecture/a2a-deliverability-validation.md` for the two-turn Claude demonstration and pinned TCK limitation.
- **Acceptance:** Real agent structured results and explicitly published sandbox files produce all four A2A Parts; S3 snapshots survive sandbox teardown; exact scope, bounded reads, no host artifact staging, and lossless task reconstruction are verified with regression tests and an isolated Compose/AWS demonstration.
- **Effort:** 4–6 days. **Dependencies:** existing ArtifactStore/S3 manifests, Lambda MicroVM backend, Deep Agents structured output, A2A adapter.
- **Migration:** Additive binary publication and result projection; existing text artifacts and virtual paths retain their behavior. No deployment storage fallback.


| Task | Layer | Status | Acceptance Criteria | Effort | Dependencies |
|------|-------|--------|---------------------|--------|--------------|
| **v0.10.0 P0 blocker: Canonical `effective_scope` propagation** | Layer 1/2/3/4/6/7 | Completed | Builder-defined `effective_scope: dict[str, str]` is extracted from trusted ingress and propagated through API, persistence, Deep Agents runtime context, tools, memory, artifacts, MCP, sandboxes, callbacks, events, logs, metrics, and traces; session/run scope is immutable; mismatched-scope runtime access is rejected; config inheritance is separated from exact-scope runtime resource access; tool-safety and external policy hooks receive scope plus action/resource descriptors; scoped isolation tests cover every touched v0.10.0 runtime boundary. Cognition carries builder-authorized scope and enforces returned decisions, but does not own authorization logic. Merged into release branch as Wave 2A gate. | 3–5 days | None |
| **v0.10.0 P0 blocker: Runtime durability + observability foundation** | Layer 2/4/6/7 | Completed | Cognition models long-running work as durable `session_runs` plus append-only `session_events`; Deep Agents/LangGraph checkpoint state is the authoritative conversation source; `/messages` becomes a checkpoint-derived projection; every runtime action advances durable run/session activity and emits builder-usable events with `session_id`, `run_id`, `thread_id`, scope-safe fields, and trace correlation; active runs prevent premature session `done`; builders can poll `/runs` and `/events` instead of scraping logs or inferring progress from `message_count`; OTel/log/callback/SSE signals share the same correlation spine. Full design: `localdocs/v0.10.0-runtime-durability-refactor.md`. | 7–10 days | PR #131 hotfix; canonical scope propagation; Deep Agents runtime/checkpoint primitives |
| Message persistence (SQLite/Postgres) | Layer 2 | In Progress | Messages survive server restart; SQLite works; Postgres works | 2 days | None |
| Session lifecycle management | Layer 2 | In Progress | Sessions can be created, listed, retrieved, deleted | 1 day | None |
| Basic tool execution security | Layer 3 | In Progress | No shell=True; no arbitrary code execution | 1 day | None |

---

## P1: Production-Ready

| Task | Layer | Status | Acceptance Criteria | Effort | Dependencies |
|------|-------|--------|---------------------|--------|--------------|
| **Release-bound A2A v1 compatibility evidence** | Layer 6/7 | Implemented | The unchanged official A2A TCK is pinned once and run against Cognition's deterministic scenario fixture; MUST/SHOULD/MAY outcomes are disclosed without blocking v0.13.1 releases; failure to produce valid evidence still fails CI; every release permanently attaches the original reports, redacted fixture log, machine-readable manifest, checksum, and a Cognition-authored explanation tied to the exact release commit and TCK revision; the release checklist requires pre-tag review and post-release asset verification. | 1–2 days | A2A 1.x compatibility; release workflows |
| **Builder-configurable A2A discovery contract** | Layer 2/4/6 | Completed | All A2A-only agent configuration lives under a typed `a2a` object; builders can configure exposure, the public interface URL, default input/output MIME modes, and public Agent Card skills without exposing Cognition runtime skills; absent public skills retain a safe synthesized `primary` skill; create/update/read, YAML/frontmatter, persistence, generated cards, validation, OpenAPI, and public builder documentation use the same nested contract; focused tests, full unit tests, strict documentation build, and the official A2A TCK pass. | 1–2 days | A2A strict conformance; inbound Part normalization; ConfigRegistry persistence |
| **Optional public agent display name** | Layer 4/6 | Completed | `AgentDefinition`, agent CRUD, and persisted definitions support an optional `display_name`; A2A cards use it for `AgentCard.name` and the synthesized public skill without changing runtime lookup, routing, session binding, or deletion; the public skill uses `id="primary"` when a display name is configured; definitions without it retain existing behavior; focused definition, CRUD, and A2A tests pass. | 0.5 day | Existing per-agent A2A adapter and ConfigRegistry persistence |
| **A2A 1.0 inbound Part normalization** | Layer 2/4/6/7 | Completed | `text`, `data`, `raw`, and `url` input Parts are normalized without silent loss; mixed-Part order is preserved; data enters model context as delimited JSON; raw bytes and URL references become opaque, task-linked artifacts under the request's exact immutable `effective_scope`; URL receipt performs no implicit fetch; retries reuse the idempotent task; Agent Cards advertise only MIME modes Cognition can process generically; invalid Parts fail before model execution; unit, persistence, cross-scope, streaming, restart, and official A2A TCK tests pass. | 2–3 days | A2A strict conformance; canonical scope propagation; artifact store and virtual artifact backend |
| **Configurable agent recursion_limit and max_tokens** | Layer 4 | Completed | `agent_recursion_limit` configurable via env/Settings/YAML (default: 1000); `llm_max_tokens` wired to model factories (default: 20000) | 0.5 days | None |
| **MCP server wiring** | Layer 4/5 | Completed | `COGNITION_MCP_SERVERS` env var / YAML key configures remote MCP servers; each entry validated (HTTP/HTTPS only) at startup; tools from MCP servers available to agent in all execution paths | 0.5 days | None |
| **Bedrock IAM role support** | Layer 5 | Completed | Ambient credentials (instance profile, ECS task role, Lambda, IRSA) work without any key configuration; `COGNITION_BEDROCK_ROLE_ARN` enables cross-account role assumption; `AWS_SESSION_TOKEN` supported for STS temp credentials; partial key pair raises clear error | 0.5 days | None |
| **Wire rate_limit_per_minute / rate_limit_burst to RateLimiter** | Layer 6 | Completed | `COGNITION_RATE_LIMIT_PER_MINUTE` and `COGNITION_RATE_LIMIT_BURST` are actually enforced by the rate limiter (previously reported in `/config` but ignored) | 0.25 days | None |
| **K8s sandbox backend** | Layer 3/4 | Completed | `langchain-k8s-sandbox` workspace package; `CognitionKubernetesSandboxBackend`; Helm RBAC + values; SandboxTemplate example; 35 unit tests + 13 e2e tests; live-verified on Talos cluster | 5 days | agent-sandbox controller installed separately |
| **AWS Lambda MicroVM sandbox backend** | Layer 2/3/4/6/7 | Completed | `aws_lambda_microvm` backend key; `SandboxProfile` registry CRUD and file bootstrap; agents select `sandbox_profile` and trusted `sandbox_execution_role_arn`; `executionRoleArn` resolves from agent/profile config only; workspace package `packages/langchain-aws-lambda-microvms` launches Lambda MicroVMs, creates in-memory proxy auth tokens, maps execute/upload/download/terminate to the runtime command server, and exposes token-free runtime metadata; Cognition wrapper maps profile networking, idle policy, image ARN/version, and role fingerprint; sandbox lifecycle snapshots stream and persist MicroVM id, endpoint, profile, image, status, and role fingerprint without auth tokens; profile/role selectors participate in cache keys; capabilities API advertises support; unit tests and live AWS smoke passed. | 3-5 days | Prebuilt Lambda MicroVM image ARNs; boto3/botocore with Lambda MicroVM service model |
| Multi-user session isolation | Layer 2 | Pending | Users can only see/access their own sessions | 2 days | P0: Session lifecycle |
| Graceful abort/cancellation | Layer 4 | Pending | Abort button immediately stops execution; no zombie processes | 1 day | P0: Session lifecycle |
| Proper error propagation | Layer 5/6 | Completed | All 14 fallback sites resolved: provider errors surface with `LLMProviderConfigError`, registry-missing returns 503, silent `except Exception: pass` replaced with logged warnings throughout | 2 days | None |
| Rate limiting | Layer 6 | Pending | Per-user and global rate limits enforced | 1 day | None |
| **v0.10.0: Durable run lifecycle + unified observability spine** | Layer 2/4/6/7 | Folded into P0 | Superseded by the P0 runtime durability + observability foundation after the AEP persistence incident. The v0.10.0 implementation must land the core session/run/event/checkpoint projection model first; replay/fork and richer retry policy surfaces can remain follow-on work if they are not required for the P0 contract. | 7–10 days | P0 runtime durability foundation |
| **v0.10.0: Persistent artifacts + structured handoffs** | Layer 2/4/6/7 | Planned | Typed artifact routes (`/scratch/`, `/artifacts/`, `/contracts/`, `/evals/`, `/memories/`, `/skills/`, `/policies/`); artifact API (CRUD, diff, version history, link to run/checkpoint); built-in schemas (feature_list.json, progress.json, contract.json, eval_report.json); structured handoff events; scope-aware artifact visibility. | 3–5 days | Track A |
| **A2A 1.x strict JSON-RPC conformance** | Layer 2/4/6/7 | Completed | A protocol-neutral durable `RuntimeTask` aggregate owns task identity and state while `SessionRun` remains an execution attempt; native REST/SSE and the Layer 6 A2A facade share the lifecycle service; every exposed agent publishes a schema-valid Agent Card with `protocolVersion: "1.0"`; JSON-RPC uses normative 1.x operations, ProtoJSON, stream envelopes, cursor pagination, and structured errors; exact builder-supplied scope is enforced for Send/Get/List/Cancel/Subscribe; restart, replica, idempotency, continuation, cancellation-race, and official TCK MUST-level checks pass. Migration replaces `taskId → run_id` and `InMemoryTaskStore` without requiring a public endpoint split. | 5–8 days | `a2a-sdk>=1.0.3`; canonical effective-scope propagation; durable run/event foundation; graceful abort lifecycle |
| **v0.10.0: Trusted runtime context + tool arg repair + permissions/HITL** | Layer 1/3/4/6/7 | Completed | Merged into release branch as Wave 2B via PR #121 and stabilized by PR #123. Adds trusted runtime context via `CognitionContext` and Deep Agents `ToolRuntime`; spoof-resistant reserved arg injection; schema-aware tool argument validation with repair feedback; v0.10-native HITL policy objects; Deep Agents filesystem permissions across agent/default/subagent config; `tool_safety` SSE events for context injection, validation failure, and blocked tools; `hitl_decision` SSE events for approve/edit/reject; structured logs, OTel spans, and Prometheus metrics for tool safety and HITL decisions; redaction tests for raw scope values, edited values, and rejection message bodies. Validated on dev K8s image `0.10.0-w2b` with 46 passed / 2 skipped e2e tests, then stabilized against local Docker Compose with 58 passed / 1 skipped focused e2e tests. No secret-reference, secret-resolution, or secret-injection surface ships in v0.10.0; builders own credential handling in their own tools/infrastructure. | 5–7 days | P1: runner-lifecycle |

### P1-1: Configurable Agent Parameters

**Layer**: Layer 4 (Agent Runtime)

**Problem**: The agent has hardcoded limits that cannot be configured:
- `recursion_limit`: Not exposed to users (deepagents hardcodes 1000)
- `max_tokens`: Setting exists but is not wired to LLM model instantiation

**Solution**: Wire both settings through the entire stack:
1. Add `agent_recursion_limit` to Settings (default: 1000)
2. Set `llm_max_tokens` default to 20000 and wire to registry factories
3. Pass `recursion_limit` to DeepAgentRuntime for LangGraph config

**Acceptance Criteria**:
- [x] `COGNITION_AGENT_RECURSION_LIMIT` env var sets recursion_limit (default: 1000)
- [x] `COGNITION_LLM_MAX_TOKENS` env var sets max_tokens (default: 20000)
- [x] `agent.recursion_limit` works in `.cognition/config.yaml`
- [x] `llm.max_tokens` works in `.cognition/config.yaml`
- [x] `recursion_limit` appears in LangGraph config dict passed to astream_events/ainvoke
- [x] `max_tokens` is passed to ChatOpenAI, ChatBedrock, etc. constructors
- [x] Per-agent `AgentDefinition.config.recursion_limit` overrides global setting (wired in `create_agent_runtime`)
- [x] Per-session `SessionConfig.max_tokens` and `SessionConfig.recursion_limit` override global setting (wired in `DeepAgentService`); both survive storage round-trip

**Files Modified**:
- `server/app/settings.py`
- `server/app/config_loader.py`
- `server/app/llm/registry.py`
- `server/app/agent/runtime.py`
- `server/app/llm/deep_agent_service.py`
- `server/app/agent/definition.py`
- `config.example.yaml`

---

## P2: Robustness

| Task | Layer | Status | Acceptance Criteria | Effort | Dependencies |
|------|-------|--------|---------------------|--------|--------------|
| **Deep Agents HITL end-to-end (`interrupt` SSE + `POST /sessions/{id}/resume`)** | Layers 4/6 | In Progress | Native `interrupt_on` pauses are surfaced as SSE events; sessions can be resumed via LangGraph `Command(resume=...)`; interrupted sessions expose `waiting_for_approval` status | 1–2 days | P2: astream v2 rewrite |
| **Emit planning and `step_complete` SSE events from native todo state** | Layer 4/6 | In Progress | `write_todos` state deltas from Deep Agents are translated to `planning` and `step_complete` SSE events without custom planner logic | 1 day | P2: astream v2 rewrite |
| **Expose and operationalize Deep Agents context controls (`tool_token_limit_before_evict`, summarization tool middleware)** | Layer 4 | In Progress | Agent config can set `tool_token_limit_before_evict`; declarative middleware supports `summarization_tool` via Deep Agents factory; effective config is externally observable; deterministic verification exists for context offloading/summarization behavior | 1–2 days | deepagents >= 0.4.8 |
| **Expose structured output via Deep Agents `response_format`** | Layers 4/5 | In Progress | AgentDefinition and SessionConfig accept `response_format`; dotted path resolves to Pydantic model class; forwarded directly to `create_deep_agent(response_format=...)` | 1 day | None |
| **Enforce ProviderConfig `max_retries` and `timeout` in `init_chat_model()`** | Layer 5 | In Progress | Provider registry values are passed directly to LangChain model init; no Cognition-level retry wrapper introduced | 0.5 day | None |
| **Expose ConfigRegistry global defaults over REST** | Layer 6 | In Progress | `GET/PATCH /config/defaults/provider` and `GET/PATCH /config/defaults/agent` expose existing global default models with partial update semantics and API validation | 0.5 day | P2: Dynamic ConfigRegistry |
| **Dynamic ConfigRegistry (hot-reloadable agent config)** | Layers 1–6 | Completed | Agent/model/provider config changeable via API without restart; scoped per user/project; DB-backed with file bootstrap | 5–7 days | P0: Persistence, P1: Scoping |
| ~~LLM provider fallback~~ | Layer 5 | Cancelled | Superseded — explicit errors replace silent fallback. See Architectural Changes. | - | - |
| **Remove `GlobalProviderDefaults` from LLM resolution path** | Layer 5 | Completed | `_resolve_provider_config()` no longer calls `get_global_provider_defaults()` as step 3; unscoped `ProviderConfig` entries (scope=`{}`) serve as globals; `LLMProviderConfigError` raised when no providers configured | 0.5 days | None |
| **`POST /models/providers/{id}/test` endpoint** | Layer 6 | Completed | Calls `_build_model()` + lightweight `model.ainvoke()` to verify credentials; returns success/error with actual provider message; usable from GUI settings | 0.5 days | None |
| **Eliminate known fallback sites (F-01 through F-24)** | Layers 4–6 | Completed | All `except Exception: pass` patterns replaced with logged warnings; `GET /tools` and `GET /models/providers` return 503 when registry unavailable; `model or "gpt-4o"` removed; thread_id/state retrieval warnings added; see Explicit Error Policy section | 2 days | None |
| **Model catalog integration (models.dev)** | Layer 5/6 | Completed | `ModelCatalog` service fetches models.dev catalog; `GET /models` returns enriched model metadata (context window, tool call support, pricing, modalities); `GET /models/providers/{id}/models` lists catalog models for a provider config; `SessionConfig.provider_id` enables per-session provider selection by config ID; tool call validation warning on model resolution; `DiscoveryEngine` deprecated | 2 days | P2: ConfigRegistry |
| Connection pooling | Layer 2 | Pending | Database connections pooled; no connection leaks | 1 day | None |
| Health check endpoint | Layer 6 | Pending | `/health` returns 200 when all deps ready | 0.5 days | None |
| Metrics and telemetry | Layer 7 | Pending | Prometheus metrics; OpenTelemetry traces | 2 days | None |
| **v0.10.0: Experimental async subagents as remote workstreams** | Layer 2/4/6/7 | Completed | Merged into release branch via PR #126. Adds `async_subagents` to agent definitions/global defaults, validates header-free remote Agent Protocol specs, and wires them into Deep Agents async task tools (`start_async_task`, `check_async_task`, `update_async_task`, `cancel_async_task`, `list_async_tasks`). This is an experimental remote Agent Protocol delegation surface, not Cognition's simple in-process supervisor/subagent pattern. Production follow-ups remain out of scope until concrete remote deployment requirements are defined: external lifecycle API/SSE wrappers, parent/worker trace correlation, and durable task registry semantics. | 3–5 days | P1: runner-lifecycle |
| **v0.10.0: Context compression + offloading + token controls** | Layer 2/4/6/7 | Completed | Merged into release branch via PR #124. First slice adds declarative `ContextPolicy`, Deep Agents `SummarizationToolMiddleware` alignment, Deep Agents summarization-state translation into `context` SSE events, Prometheus/OTel context signals, scoped redacted context debug metadata, and Deep Agents-aligned approximate token counting. Future follow-up: deterministic verification for large-tool-output offload and richer summarization/offload artifact IDs as upstream/runtime signals become available. | 2–3 days | P1: artifacts-handoffs, P1: runner-lifecycle |
| **v0.10.0: Model-aware harness profiles** | Layer 4/5/6/7 | Deferred | Profile definitions in ConfigRegistry scoped by org/project/user/agent; profile selection by provider+model; fields: subagent config, evaluator cadence, context policy, tool visibility, middleware stack, model kwargs, cost/latency budgets; effective-profile introspection on each run; deterministic scope-aware selection. Deferred to v0.11.0. | 2–3 days | P1: runner-lifecycle |
| **v0.11.0: Eval orchestration adapters + optional agent harness** | Layer 2/4/6/7 | Deferred to v0.11.0 | See `localdocs/v0.10.0-eval-orchestration-shaping.md` for full design. Definition-driven `EvalDefinition` records; `EvalJob`/`EvalEvidence`/`EvalReport` models; `agent` and `webhook` adapters first, then LangSmith/Braintrust/Promptfoo/custom; lifecycle policy (blocking/non-blocking/advisory); planner/generator/evaluator as optional harness preset. Explicit non-goals: datasets, dashboards, leaderboards, hardcoded rubrics. | 8–12 days | P1: runner-lifecycle, P1: artifacts-handoffs |
| **v0.11.0: Scoped memory + background consolidation** | Layer 2/4/6/7 | Deferred to v0.11.0 | Memory scopes (user/assistant/project/organization policy); read-only/write policies per route; background consolidation jobs with cadence/source threads/output artifact; episodic search over prior threads scoped by user/org/project; memory update events and audit logs; namespaces derived from Cognition scope; org memory read-only to agents by default. | 3–4 days | P1: artifacts-handoffs |
| **v0.11.0: Code interpreter middleware (QuickJS)** | Layer 3/4/6/7 | Deferred to v0.11.0 | Declarative `code_interpreter` middleware config; allowlisted callable tools and execution limits; interpreter state visibility (eval count, logs, errors, result size, linked tool calls); policy controls per agent/subagent; disabled by default; no host filesystem/network/shell access except through explicit bridges. | 2–3 days | Track A |
| **v0.10.0: Sandbox lifecycle + resource scheduling + K8s hardening** | Layer 2/3/4/6/7 | Planned | Resource-aware sandbox scheduling (capacity check, queued state, pending reason, estimated retry, capacity endpoint); sandbox lifecycle events (provision/queue/pending/ready/verified/env-verified/warm-pool/command/file-transfer/ttl/cleanup/teardown); cleanup status for abort/delete (pod/claim/worktree/volume); SandboxTemplate runtime verification (env vars, workspace root, required CLIs, writable dirs); sandbox resource metrics; built-in Git/GitHub execution evidence without Cognition-managed credentials. Includes K8s security hardening (shell injection fix, thread-safe lazy init, dead code removal, accurate error codes). | 4–6 days | Track A, P1: runner-lifecycle |
| **v0.10.0: MCP alignment (auth/capability/progress)** | Layer 3/4/5/6/7 | Planned | MCP server capability discovery; tool interceptors and policy hooks; MCP auth/readiness status as builder-owned server metadata without Cognition credential refs; MCP progress notifications as Cognition events; connection lifecycle metrics and logs; resource and prompt surfacing in agent definitions. | 2–3 days | Track A |
| **v0.10.0: Capability registry + compatibility surface** | Layer 1/4/5/6/7 | Planned | `GET /capabilities` with version info (Cognition, Deep Agents, LangGraph, LangChain), stream protocol versions, enabled middleware types, sandbox backends, async subagent support, interpreter support, MCP support, checkpoint/time-travel, evaluation support; startup compatibility checks; schema discovery for agent definition fields. | 1–2 days | Track A |

---

## P2-1: Dynamic ConfigRegistry (Hot-Reloadable Agent Configuration)

**Layer**: Layers 1–6 (Foundation → API)

**Problem**: All agent, model, and provider configuration is locked into `Settings` (environment variables / YAML at startup). There is no way to change agent definitions, LLM providers, skills, tools, or system prompts without a server restart. Multi-tenant deployments have no way to scope config per user or project.

**Solution**: Replace the agent/model/provider fields in `Settings` with a `ConfigRegistry` — a DB-backed, hot-reloadable, scoped configuration store. File-based bootstrapping (`.cognition/config.yaml`, agent YAML/MD files) seeds the registry on first startup with merge semantics (DB wins on restart). Built-in agents (`default`, `readonly`) are always overwritten by built-ins at startup. A `ConfigChangeDispatcher` invalidates in-process caches on every write — zero latency on SQLite (same process), near-real-time on Postgres via `LISTEN/NOTIFY`.

**Settings Split**:
- Keep in `config.yaml` / `Settings`: server, persistence, sandbox, cors, scoping, observability, rate_limit, security, workspace_root
- Move to `ConfigRegistry`: llm_provider, llm_model, llm_max_tokens, openai_*, bedrock_*, mcp_servers, agent_memory, agent_skills, agent_subagents, agent_interrupt_on, agent_recursion_limit, system_prompt

**New DB Tables**:
- `config_entities`: `(id, entity_type, name, scope JSON, definition JSON, source "file"|"api", created_at, updated_at)` — indexed on `(entity_type, name, scope)`
- `config_changes`: `(id, entity_type, name, scope JSON, operation "upsert"|"delete", changed_at)` — drives invalidation

**Hot-Reload Strategy**:
- SQLite (single instance): `InProcessDispatcher` — pub/sub in same process, change is live before API response returns
- Postgres (multi-instance): `PostgresListenDispatcher` with persistent `LISTEN cognition_config_changes` connection — no external broker needed

**API Surface Added**:
```
POST/PUT/PATCH/DELETE /agents/{name}
POST/DELETE           /tools/{name}
GET/POST/PUT/DELETE   /skills, /skills/{name}
POST/PATCH/DELETE     /models/providers, /models/providers/{id}
```
All write endpoints respect `X-Cognition-Scope-{key}` headers for multi-tenant scoping.

**Acceptance Criteria**:
- [x] Agent definition, LLM provider, skills, MCP servers, and system prompt can be changed via API without server restart
- [x] Changes are reflected in the next request (< 100ms propagation on SQLite, < 1s on Postgres)
- [x] Scope resolution: scope-level config → global defaults (walk up hierarchy)
- [x] File bootstrap: `.cognition/config.yaml` + agent YAML/MD files seed registry on first startup; DB wins on subsequent restarts
- [x] Built-in agents (`default`, `readonly`) are always re-seeded from code on startup
- [x] Credentials (`OPENAI_API_KEY`, `AWS_*`) remain env vars only — never stored in DB or config.yaml
- [x] `PATCH /config` restricted to infrastructure fields only (server, persistence, sandbox, cors, etc.)
- [x] All existing tests pass; new tests cover CRUD, scope resolution, hot-reload invalidation, and dispatcher
- [x] `Settings` fields being removed (`llm_*`, `openai_*`, `bedrock_*`, `mcp_servers`, `agent_*`, `system_prompt`) are deleted (not deprecated)
- [x] ROADMAP.md updated as part of PR

**Effort**: 5–7 days

**Dependencies**: P0: Message persistence, P1: Multi-user session isolation (scope infrastructure)

**Files**:
- New: `server/app/storage/config_models.py`, `config_registry.py`, `config_dispatcher.py`
- Modified: `server/app/storage/schema.py`, `factory.py`, `migrations.py`
- Modified: `server/app/agent/agent_definition_registry.py`, `cognition_agent.py`
- Modified: `server/app/llm/deep_agent_service.py`, `provider_fallback.py`
- Modified: `server/app/api/routes/agents.py`, `tools.py`, `config.py`, `models.py`
- New: `server/app/api/routes/skills.py`
- Modified: `server/app/settings.py`, `config_loader.py`, `main.py`
- New: `tests/unit/test_config_registry.py`, `test_config_dispatcher.py`
- New: `tests/unit/api/test_agents_crud.py`, `test_tools_crud.py`, `test_skills_crud.py`, `test_providers_crud.py`

---

## P2-2: Model Catalog Integration (models.dev)

**Layer**: Layer 5 (LLM Provider) / Layer 6 (API)

**Problem**: Cognition had no way for users to browse available models for their configured providers. The `DiscoveryEngine` used stale hardcoded model lists (e.g., `o1-preview` which is outdated; missing Claude 3.5+, GPT-4o variants). `ModelInfo.context_window` and `ModelInfo.capabilities` were always `None`/`[]`. There was no per-session provider selection by config ID. Tool call validation was absent — users could configure non-tool-capable models with no warning.

**Solution**: Replace `DiscoveryEngine` with a `ModelCatalog` service backed by models.dev (configurable URL). The catalog is **enrichment only** — it never blocks model execution. If unreachable, endpoints degrade gracefully.

**Key Design Decisions**:
- **Only models.dev**: No multi-catalog abstraction. URL configurable for mirrors/self-hosted.
- **Static provider mapping**: `PROVIDER_TYPE_TO_CATALOG_SLUGS` maps Cognition provider types to models.dev slugs. `openai_compatible` returns empty (backing provider depends on base_url).
- **In-memory cache with TTL**: Default 1-hour cache. Stale data served on refresh failure.
- **Enrichment, not validation**: Any model ID accepted — catalog data only enriches API responses and powers warnings.
- **`SessionConfig.provider_id`**: References a `ProviderConfig.id` from ConfigRegistry. Takes priority over `provider`/`model` overrides.

**New API Surface**:
- `GET /models` — enhanced with query parameters (`provider`, `tool_call`, `q`) and enriched `ModelInfo` fields (context_window, capabilities, pricing, modalities)
- `GET /models/providers/{id}/models` — list catalog models available for a specific provider config

**Acceptance Criteria**:
- [x] `ModelCatalog` fetches and caches models.dev catalog with configurable TTL
- [x] `GET /models` returns enriched model metadata from catalog
- [x] `GET /models/providers/{id}/models` returns models filtered by provider config type
- [x] `SessionConfig.provider_id` enables per-session provider selection by config ID
- [x] Provider_id resolution takes priority over provider/model overrides in `_resolve_provider_config`
- [x] Tool call validation warning logged when resolving a model without tool call support
- [x] `DiscoveryEngine` deprecated (kept for backward compatibility)
- [x] `GET /config` uses `ModelCatalog` instead of `DiscoveryEngine`
- [x] `COGNITION_MODEL_CATALOG_URL` and `COGNITION_MODEL_CATALOG_TTL_SECONDS` settings added
- [x] 36 new model catalog tests + 5 new provider_id resolution tests (all pass)
- [x] 533 total unit tests pass, ruff clean, mypy clean

**Effort**: 2 days

**Dependencies**: P2: Dynamic ConfigRegistry

**Files**:
- New: `server/app/llm/model_catalog.py` — ModelCatalog service with caching, provider mapping, search
- Modified: `server/app/settings.py` — Added `model_catalog_url`, `model_catalog_ttl_seconds`
- Modified: `server/app/models.py` — Added `provider_id` to `SessionConfig`, updated serialization
- Modified: `server/app/llm/deep_agent_service.py` — `provider_id` resolution, tool call warning
- Modified: `server/app/api/routes/models.py` — Rewritten: catalog-backed endpoints, new `/providers/{id}/models`
- Modified: `server/app/api/models.py` — Enriched `ModelInfo` with new fields
- Modified: `server/app/api/routes/config.py` — Switched from `DiscoveryEngine` to `ModelCatalog`
- Modified: `server/app/llm/discovery.py` — Deprecated
- Modified: `server/app/llm/__init__.py` — Added `ModelCatalog` exports
- New: `tests/unit/test_model_catalog.py` — 36 tests
- Modified: `tests/unit/test_provider_resolution.py` — 5 new `provider_id` tests

---

## P3: Full Vision

| Task | Layer | Status | Acceptance Criteria | Effort | Dependencies |
|------|-------|--------|---------------------|--------|--------------|
| Multi-agent orchestration | Layer 4 | Pending | Primary agent can delegate to subagents seamlessly | 3 days | P1: Configurable agent params |
| Skills progressive disclosure | Layer 4 | Pending | Skills loaded on-demand based on context | 2 days | None |
| GraphQL API | Layer 6 | Pending | Alternative to REST for complex queries | 3 days | P1: Production-Ready |
| Evaluation framework | Layer 7 | Pending | Automated benchmark runs on agent performance | 5 days | P1: Production-Ready |
| Builder boundary documentation | Layer 6 | Completed | A builder-facing guide clearly defines Cognition Core vs app-layer responsibilities, gives decision rules, and links from the main docs index and root README | 0.25 days | None |
| Material for MkDocs documentation site | Layer 6 | Completed | Existing Markdown docs build as a navigable Material for MkDocs site with strict build validation, homepage, concepts/guides/blueprints navigation, and configuration ready for `https://cognition.cognicellai.com/docs/` | 0.5 day | None |
| `app = Cognition(agent); app.run()` | All | Pending | Single-line instantiation provides all features | 5 days | All above |
| **v0.10.0: A2A server adapter** | Layer 4/6/7 | Superseded | Initial adapter delivered per-agent cards and dynamic JSON-RPC dispatch. Its process-local task store, v0.3 wire compatibility, and `taskId → run_id` mapping are replaced by the P1 strict A2A 1.x conformance work above. | 2–3 days | P1: runner-lifecycle |

### Explicitly Deferred

- `#45` LangGraph Store memory tools — deferred until memory UX/design is specified (tool vs middleware, namespace, retrieval strategy).
- `#53` ACP transport layer — deferred until core Deep Agents runtime capabilities are surfaced over existing REST/SSE transport.
- `harness-eval` — deferred to v0.11.0 as headline feature. Full design in `localdocs/v0.10.0-eval-orchestration-shaping.md`.
- `scoped-memory` — deferred to v0.11.0.
- `code-interpreter` — deferred to v0.11.0. Depends on deepagents 0.6.x upgrade.
- `model-profiles` — deferred to v0.11.0.

---

## v0.10.0 Release Tracking

This section tracks the v0.10.0 long-running agents release. See `localdocs/v0.10.0-plan.md` for the full branching strategy, wave schedule, and K8s cluster context.

### Release Branch

- **Branch**: `release/v0.10.0` (cut from `main` after Track A + Track 0 land)
- **Strategy**: Feature branches PR into release branch; tested per-wave with pre-release images; one final merge to `main`

### Wave Schedule

| Wave | Branches | Pre-Release Tag | Gate |
|------|----------|-----------------|------|
| 1 | `runner-lifecycle`, `artifacts-handoffs`, `sandbox-hardening` | `0.10.0-w1` | Complete -- 27/28 API tests + 13/13 scenario tests pass on dev K8s |
| 2A | `scope-alignment` | `0.10.0-w2a` | Complete -- P0 scope propagation merged into release branch; Wave 2B unblocked |
| 2B | `tool-safety`, `context-controls`, `async-subagents`, `model-profiles` | `0.10.0-w2b` | Complete -- `tool-safety` merged (PR #121, stabilized PR #123); `context-controls` merged (PR #124); `async-subagents` merged (PR #126); `model-profiles` deferred to v0.11.0 |
| 2C | `runtime-durability-refactor` | `0.10.0-w2c` | Complete -- merged as PR #132; durable `session_runs`/`session_events`, run/event read APIs, scoped access tests, SSE/run/event correlation, OTel metrics/spans, checkpoint projection safety, K8s filesystem API compatibility fix, terminal error handling fix, and long-running e2e acceptance scenarios are included in `release/v0.10.0`; local non-Bedrock unit pass: 717 passed / 4 skipped / 15 deselected; Docker Compose strict runtime/tool durability e2e passes with DeepSeek (`COGNITION_STRICT_TOOL_E2E=1`) |
| 3 | `mcp-alignment`, `capability-registry`, `protocol-adapters` | `0.10.0-w3` | Complete -- `mcp-alignment` merged (PR #128); `capability-registry` merged (PR #129); `protocol-adapters` A2A adapter merged (PR #130) |
| *Deferred* | `harness-eval`, `scoped-memory`, `code-interpreter`, `model-profiles` | N/A | Deferred to v0.11.0. Full eval orchestration design in `localdocs/v0.10.0-eval-orchestration-shaping.md`. |

### Release Gates And Phase 0 Blockers

| Task | Target | Status |
|------|--------|--------|
| `feat/runtime-upgrade` → `main` | deepagents 0.6.3 + langchain-core >=1.4.0 | Merged (PR #115) |
| `feat/k8s-security` → `main` | Shell injection, thread safety, dead code, error accuracy | Merged (PR #116) |
| Canonical scope propagation | P0 feature entry + dedicated Wave 2A implementation gate | Complete |
| Runtime durability + observability foundation | P0 feature entry + dedicated Wave 2C implementation gate | Complete -- merged as PR #132 with core implementation, scoped API contract tests, SSE durable correlation fix, K8s filesystem API compatibility fix, terminal error handling fix, and Docker Compose strict runtime/tool durability scenario pass locally |
| ROADMAP.md populated | All feature entries | Complete |
| `server/version.py` → `"0.10.0"` | Version bump on release branch | Complete |
| `localdocs/v0.10.0-plan.md` | Agent reference document | Complete |
| CHANGELOG.md updated | Waves 1-3 documented | Complete |
| Pre-release image gate | `0.10.0-rc1` validated | Complete -- app/sandbox amd64, app/sandbox arm64, and both multi-arch manifests passed in pre-release workflow |

### Done Criteria

See `localdocs/v0.10.0-long-running-agents-priorities.md` §v0.10.0 Definition Of Done for the full release-level acceptance criteria.

---

## Roadmap Governance

Per AGENTS.md requirements:

1. **ROADMAP.md Structure**: Organized by work category (Security, Bug, Performance, Dependency, Features).
2. **Work Categories**: All six categories tracked here with appropriate detail levels.
3. **Precedence**: Security fixes override all. Bug fixes > Features. Performance/Dependency can proceed alongside Features. Feature tiers: P0 > P1 > P2 > P3.
4. **When to Update**:
   - Features/Architectural: Before starting work
   - Security/Bug/Performance/Dependency: As part of PR

**Last Updated**: 2026-05-25 (v0.10.0 final release validation complete — `0.10.0-rc1` app and sandbox image gate passed)


## Integration branch: configurable session record retention

Status: implemented and regression-tested on the isolated integration branch; deployment acceptance pending.
Layers: foundation settings, persistence, runtime maintenance and private CLI.

Provide deployment-wide enablement (default off), inactivity age, batch size and interval through a private maintenance worker. Claim eligible inactive contexts before deleting their messages, tasks, runs, checkpoint thread and exact observed artifact records. Preserve active/resumable dependencies and retry identity on failure. S3 Lifecycle independently expires published bytes; maintenance neither reads nor deletes S3 bodies. Legacy opportunistic task TTL and session retention are mutually exclusive. No product-specific schema or Agent override is introduced.

Validation: 118 runtime/session/scope/artifact/publication tests passed, one existing skip, including disposable PostgreSQL and configured CLI preview/apply; source lint and ten-file type checks pass. Remaining admission: synthetic local deployment, provider storage lifecycle coverage for non-published S3 bodies, and review of complete lifecycle guarantees. No production scheduling or deletion policy is enabled by this branch.

## Integration branch: explicit publication opt-in

Category: feature enhancement; layers 1 and 4. Shared deployments may require explicit Agent publication policy using `COGNITION_ARTIFACT_PUBLICATION_REQUIRE_AGENT_POLICY`. Default false preserves v0.15 inheritance. With the setting enabled, omitted or removed policy denies publication, while explicit policy remains bounded by deployment enablement and limits. No builder-specific scope or product policy is introduced.

Acceptance: omitted policy is denied, explicit opt-in cannot widen deployment limits, and current-policy removal revokes subsequent publication. Publication/policy/settings regressions: 97 passed, two existing skips. Source lint and type checks pass. All 13 capability reporting checks pass. Local deployment remains pending; no release admission is implied.


## Local development publication reads

Feature enhancement, execution layer: add bounded regular-file reads to the local development sandbox so the existing publication middleware can be exercised without a remote provider. Reject traversal, out-of-workspace paths, symlinks at every path component, nonregular files and oversized bodies. The local shell remains unisolated; this is not production sandbox admission. Implemented with documentation; 32 bounded-read/publication-policy/local-sandbox tests pass, targeted Ruff and source mypy pass. Local integration and remote-provider acceptance remain separate.

### Explicit sandbox release observations (integration branch)

- Category: Enhancement; layers 4 (runtime lifecycle) and 3 (execution).
- General use case: embedding applications need to distinguish completed backend teardown from a pending attempt or a sandbox not tracked by this process, without deleting session history.
- Contract: the existing internal release method returns `complete`, `pending`, or `untracked`. Only a tracked backend removed after confirmed teardown returns `complete`; concurrent teardown returns `pending`; absent process-local ownership returns `untracked`.
- Compatibility: existing callers may ignore the additive return value. No public API, persistent receipt, distributed ownership, storage deletion or new authorization boundary is introduced.
- Acceptance: completed, pending/retry, concurrent and untracked releases are independently tested; lifecycle events and quota retention remain intact.
- Effort: small. Dependencies: existing SessionAgentManager ownership tracking and backend teardown metadata.
- Status: internal result implemented; 24 ownership/quota tests and Ruff pass. A scoped public release/cutover contract remains separate work.

- Runtime lifecycle bug fix: reject new runtime registration while a session sandbox is releasing or has unconfirmed teardown. The ownership lock makes registration and the teardown marker mutually exclusive. Regression reproduces registration against a pending backend before the fix. This does not provide distributed admission or revoke future runs after teardown completes.

### S3 artifact lifecycle classification

- Enhancement; layer 2 (persistence); small; depends on existing S3 object tagging.
- General use case: distinguish run-associated artifact bodies and publication descriptors from long-lived artifacts for operator-managed lifecycle rules.
- Acceptance: new run bodies use `run-artifact`, publication descriptors use `publication-descriptor`, and artifacts without either association remain untagged; publication bytes retain `published-file`. Classification does not enable deletion, change record retention, or retag historical objects.
- Compatibility: publishing these tagged objects requires S3 PutObjectTagging permission. Operators must review tag-based rules before adoption. Existing untagged objects retain their current policy.
- Status: classification implemented; 72 storage/publication tests and Ruff pass. Mypy reports an unused-ignore in unchanged checkpoint telemetry. Expired descriptor/text retrieval behavior and final lifecycle policy admission remain separate requirements.

- Persistence bug fix: missing S3 descriptor/body reads propagate ArtifactContentNotFoundError only after bucket accessibility is confirmed. A2A publication projection can retain completed task/artifact identity for an expired descriptor, while authorization and provider failures remain errors. Tests cover binary/descriptor expiry and restoration plus GET error classification. Text-only legacy task fallback remains a separate integration check.

- A2A projection bug fix: expired legacy response artifact bodies preserve completed task state and stable response identity with an unavailable-content notice. Existing task-scoped message history is unchanged; earlier assistant progress is not substituted for the expired final response. Twenty-five retention tests and Ruff pass. Storage outages still propagate as errors.

- Bug fix (Layer 3, Kubernetes sandbox): propagate SDK termination failures and preserve handles for retry instead of reporting successful cleanup. Regression test covers failure followed by retry; provider Pod deletion confirmation remains separate.

- Bug fix (Layer 3): Kubernetes teardown now retains pending handles until claim, Sandbox and known Pod absence are observed. Backend unit tests cover pending Pod, retry, unknown identity and observation errors. Live Kubernetes acceptance remains pending.

## Integration branch: live sandbox-profile admission

Category: Security fix / runtime hardening. Layer4 Agent Runtime → Layer3 Execution. Status: in progress. General use case: an administrative profile deletion or change must not be bypassed by a pinned run manifest. Before constructing or reusing a Lambda sandbox, resolve the profile under current trusted scope and reject missing or changed pinned configuration. Preserve session history and active execution; this is not provider teardown or distributed fencing. Acceptance: unchanged scoped pins work; missing, foreign-scope and changed profiles fail before backend acquisition; existing ownership tests pass. Dependencies: existing ConfigStore profile resolution and pinned manifests. Compatibility: resuming a run whose sandbox profile was deleted or changed now fails admission rather than reviving historical infrastructure configuration. Effort: small factory/verification slice; scoped release API remains separate work.

## Bug fix: clear Agent sandbox overrides through PATCH

Layer 6 API: explicit null for sandbox_profile or sandbox_execution_role_arn clears that override; omission preserves it. Generic use case: return an Agent to deployment defaults without replacing unrelated configuration. Existing non-null updates and ETag conditions are unchanged. Explicit null previously acted as no-op, so clients relying on that bug must omit the field instead. Independent parameterized CRUD regression reproduces both failures and checks persistence and omission semantics. This changes configuration only, not existing sandbox teardown.

## Generic idle-only sandbox release admission

Layer 5 orchestration; small enhancement using existing manager ownership lock. Add opt-in only_if_idle release behavior for operators reclaiming idle compute while preserving active work and history. Acceptance: active runtime returns busy without teardown; idle release uses existing confirmed/pending/untracked evidence and prevents concurrent local registration. Existing callers retain default release behavior. Dependencies: existing sandbox ownership registration guard. Process-local guarantee only; no distributed fencing or provider recovery claim. Scoped HTTP exposure remains a separate incomplete integration step.

## Scoped non-destructive sandbox release endpoint

Layer 6 API enhancement, small effort. POST /sessions/{session_id}/sandbox/release uses exact session scope, protects persisted active/resumable work and invokes idle-only manager release. Acceptance: foreign scope404, active/approval sessions busy, manager observations preserved, history unchanged. Depends on idle-only release admission. Existing APIs unchanged; process-local observations are not distributed fencing or proof of absence after restart.

## Optional transient MicroVM initialization

Layer 3 execution enhancement; small effort; depends on existing authenticated command-server transport. General use case: embedding applications initialize custom runtime images after allocation with short-lived launch material that must not be stored in AWS launch metadata or Agent profiles. Add an optional SDK callback receiving the provider VM identity and returning a JSON object for direct /run initialization before healthcheck/commands. Builder retains authorization and payload ownership. Acceptance: callback executes once per allocation, no payload in provider request/metadata/logging, initialization failure prevents commands and requests teardown, ordinary launches unchanged. Additive constructor contract; no migration, credential resolver, product vocabulary or HTTP configuration surface. Server-level trusted-scope wiring remains separate work.

Status: SDK callback implemented;22 MicroVM adapter tests and targeted Ruff pass. Tests cover pre-command ordering, one-time initialization across readiness retries, unchanged ordinary launches, rejected oversized material, callback/transport failures, teardown retry and secret-safe error reporting even when teardown fails. External provider smoke using a custom image also passed; this does not establish declarative server integration or credential policy.

## Scoped runtime initialization callback transport

Enhancement; layers1 settings,3 execution and4 Agent construction; medium effort. Deployment-owned HTTPS callback URL and bearer token, per-profile required-initialization flag defaultfalse. Bind trusted effective scope and resolved profile/image/lifetime before lazy allocation; send VM identity only after allocation. Enforce bounded request/response, no redirects/proxy inheritance, redacted failures and SDK pre-command failure closure. General use case: externally authorized transient initialization for custom images. No credential policy, secret registry, Agent-controlled callback URL or persistent payload. Additive settings/profile fields, existing launches unchanged. Acceptance: scoped request propagation, missing config fails before allocation, foreign profile admission unchanged, network failures/oversize rejected, bearer/payload redaction, wrapper-to-SDK wiring. Dependencies:4623b3b SDK callback.

Status: callback transport, current-scope Agent factory and SDK wrapper wiring implemented. Profile create/get/patch exposes the additive default-off flag and preserves omission.47 focused tests plus51 ownership/quota/settings regressions pass (2settings skips); targeted Ruff and transport mypy pass. No deployment or live credential-authority integration yet.
