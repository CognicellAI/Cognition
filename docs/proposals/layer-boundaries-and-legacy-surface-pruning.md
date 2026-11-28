# Layer Boundaries and Legacy Surface Pruning

**Draft · 28 November 2026 · Audited source `f5a3901`**

A maintainer fixing a lifecycle transition should be able to verify its semantics once and check each adapter's wire behavior separately. An operator upgrading Cognition should be able to rely on the commands, chart profiles, and migration paths advertised by that release.

## Evidence

Runtime construction reaches back into FastAPI dependencies when a store is missing. The native message route mixes transport formatting and execution coordination. Compiled graphs are built per turn, while unused graph-cache lookup and population helpers remain. The server starts a workspace watcher without production callback registrations. The packaged `cognition-client` script points at an absent TUI. [Graph construction](https://github.com/CognicellAI/Cognition/blob/f5a3901/server/app/agent/cognition_agent.py) · [Message routes](https://github.com/CognicellAI/Cognition/blob/f5a3901/server/app/api/routes/messages.py) · [Server startup](https://github.com/CognicellAI/Cognition/blob/f5a3901/server/app/main.py) · [Package scripts](https://github.com/CognicellAI/Cognition/blob/f5a3901/pyproject.toml)

`PromptConfig` is live. Agent construction resolves provider-default prompts through it, including an optional MLflow loader. Prompt loading and telemetry export have different consumers. Inventory usage and migrate unsafe server-file selection under the [configuration trust proposal](runtime-config-trust-and-egress-hardening.md). [Prompt call site](https://github.com/CognicellAI/Cognition/blob/f5a3901/server/app/agent/cognition_agent.py#L819) · [Prompt loader](https://github.com/CognicellAI/Cognition/blob/f5a3901/server/app/models.py#L141)

## Proposed contract

| Boundary | Responsibility |
| --- | --- |
| REST/SSE and A2A adapters | Decode requests, obtain trusted scope from the configured ingress boundary, invoke a runtime operation, and encode its result using that protocol's status, event, and error semantics. |
| Runtime operations | Own admission, state transitions, cancellation and ordered event access. Receive scoped dependencies at composition time. A runtime consumer can call these operations without constructing a FastAPI request. |
| Storage and execution adapters | Implement the atomicity, exact scope, deadlines and ownership guarantees declared by the runtime under the selected backend. |
| Release artifacts | Every advertised console script imports from the installed wheel. Every advertised deployment profile renders, documents its prerequisites, and starts in a matching test environment. |

Keep the existing architecture rules in force. Move behavior when implementing one of these contracts reveals a specific dependency problem. A change to the formal layer model requires its own architecture decision.

## Implementation order and compatibility

1. Add characterization tests for the wire responses and stream behavior touched by the [lifecycle](unified-persistence-and-transactional-lifecycle.md) and [replica](multi-replica-coordination-and-rate-limiting.md) changes. Pass config and artifact stores from composition roots, including embedded entry points. Extract shared lifecycle behavior alongside the operation it serves. Leave SSE and A2A formatting in their adapters.
2. Inventory production calls, extension imports, packaging entries, and dashboard series before removing the unused graph-cache helpers or watcher. Preserve metrics used by other caches. Remove the broken TUI script from the wheel and document supported CLI commands. Retire a dependency only after checking optional features, tests, and operator tooling. Record the replacement or removal in release notes.
3. Verify release artifacts. Render each supported Helm profile, validate it against its prerequisites, and run readiness and sandbox smoke checks. A Kubernetes sandbox requires installed CRDs, controller, router, and permissions. Make profile selection explicit and align replica defaults with the topology actually verified. Preflight obsolete Helm keys with a migration map. Verify the supported database upgrade path against real prior data.

## Acceptance tests

- Call the shared transition through native REST and A2A. Assert equivalent durable results for success, duplicate request, conflicting state, and wrong scope. Assert protocol-specific errors and event framing separately. Run the official A2A TCK for changed wire paths.
- Construct the runtime directly with explicit dependencies. Run a turn, load an admitted prompt, and publish a scoped artifact against controlled adapters. Check imports at the extracted runtime boundary and exercise existing embedded callers.
- Build and install the wheel in a clean environment. Invoke each documented console entry point with its help option. Start with a read-only application filesystem and verify removal of watcher startup and its directory writes. Exercise the supported prompt modes independently of telemetry export.
- Lint and render the documented charts. Start representative installs with their declared dependencies, verify readiness, execute and release a sandbox, and verify a useful diagnostic for a missing prerequisite. Run fresh-install and prior-release data upgrade tests on SQLite and PostgreSQL. Record image, chart, and schema revisions together.

See the [implementation sequence](index.md#hardening-implementation-order) and [architecture change workflow](../architecture/09-governance-and-evolution.md).
