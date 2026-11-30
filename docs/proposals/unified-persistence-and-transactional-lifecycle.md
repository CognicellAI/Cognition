# Unified Persistence and Transactional Lifecycle

**Draft · 28 November 2026 · Audited source `f5a3901`**

A client that loses the response to a start request should recover the original run on retry. An operator reading a session after a database failure should see one consistent answer about whether the run started or finished.

## Evidence

`RuntimeProjectionService.begin_run` looks up an idempotency key, checks for an active run, inserts a run, links the task, updates the session, and appends an event through separate calls. A competing writer can pass the same admission check. A failure between commits can expose a partial transition. The task runtime also creates or recovers state around this operation, so the transaction boundary must cover its normal entry points. [Lifecycle projection](https://github.com/CognicellAI/Cognition/blob/f5a3901/server/app/runtime_projection.py#L40) · [Task admission](https://github.com/CognicellAI/Cognition/blob/f5a3901/server/app/agent/task_runtime.py#L179)

SQLite already acquires an immediate write lock before allocating an event sequence, and the schema enforces uniqueness on session and sequence. Preserve that guarantee while moving event append into the lifecycle transaction. Session idempotency currently scans metadata within the caller's exact scope. The health handler loads sessions in the empty scope, which makes its count misleading on scoped deployments. The config registry and artifact store expose close methods that runtime shutdown should call. [SQLite event allocation](https://github.com/CognicellAI/Cognition/blob/f5a3901/server/app/storage/sqlite.py#L1191) · [Schema constraint](https://github.com/CognicellAI/Cognition/blob/f5a3901/server/app/storage/schema.py#L318) · [Session lookup](https://github.com/CognicellAI/Cognition/blob/f5a3901/server/app/api/routes/sessions.py#L1109) · [Shutdown and probes](https://github.com/CognicellAI/Cognition/blob/f5a3901/server/app/main.py#L289)

## Proposed contract

| Operation | Commit boundary | Concurrent or repeated request |
| --- | --- | --- |
| Admit a foreground run | Verify exact session/Agent scope, claim the request identity, create or link the task and attempt, update the session, and append the start event in one commit. Include any new session/task records represented to the caller as successfully created by this command. Start execution after commit. | Same scoped identity and equivalent request recover the committed result without starting another execution. Conflicting reuse is rejected. A different request competing for the same foreground slot receives an active-run conflict. |
| Transition a run | Check scope, attempt identity, and expected prior state. Update the run, task linkage/status and session projection, then append the associated lifecycle event in the same transaction. Return the committed result. | A stale writer cannot undo cancellation or overwrite a winner. Repeating an acknowledged transition creates no second event. Readers see all changes or the prior committed state. |

Preserve the distinct idempotency namespaces for session creation, run admission within a session, and A2A task creation within Agent and scope. Derive database admission and lookup from the same foreground states: `queued`, `starting`, `active`, `waiting_for_approval`, `stalled`, and `aborting`. An `interrupted` attempt may end while the task awaits input and can start a subsequent attempt. Cross-check these cases against the [runtime status model](https://github.com/CognicellAI/Cognition/blob/f5a3901/server/app/models.py#L74) and [foreground lookup](https://github.com/CognicellAI/Cognition/blob/f5a3901/server/app/storage/postgres.py#L1144).

Checkpoint ownership, rebuildable message projections, and immutable object bodies retain their existing semantics. The transaction covers relational lifecycle facts. Provider calls and remote side effects have separate failure semantics. Operators need a visible recovery outcome for a committed start whose worker exits before dispatch.

## Implementation order and compatibility

1. Specify outcomes on the existing storage interface. Implement transactional admission and compare-and-set transitions on SQLite and PostgreSQL, and model the same outcomes in memory. Exercise both native REST and A2A adapters. Preserve protocol-specific conflict and retry behavior.
2. Add database uniqueness for the foreground slot and scoped idempotency keys. Before enabling constraints, inventory duplicate active runs and duplicate legacy keys, including keys in session metadata. Report conflicts for explicit operator resolution. Backfill unambiguous rows, verify counts, then install constraints with coordinated writer cutover. Document the restore point and supported rollback for each schema change.
3. Give liveness a constant-work process probe and readiness a bounded dependency check. Document changes to health response fields or preserve them via a separate metrics query. Close each owned resource on shutdown and partial initialization failure. For equally specific inherited provider/profile settings, define a portable rule: exact wins, then the unique most-specific match. Reject ambiguous ties and identify affected records during preflight.
4. Use versioned migrations for Cognition-owned relational changes. Verify upgrades from an actual supported prior database on both engines. Revisit pool consolidation only if measurements or ownership problems justify it. LangGraph adapters and S3-backed storage retain their own supported interfaces. [Durable state decision](../architecture/decisions/0005-durable-state-placement-and-backend-composition.md)

## Acceptance tests

- Run concurrent same-key starts through independent clients and connections. After a simulated lost response, every successful retry returns the original IDs, with one start event and one execution dispatch. A sibling scope using the same key remains independent.
- Race different keys on one session. Exactly one foreground attempt wins. Exercise every occupied-slot status and an interrupted attempt followed by resume. Race completion against cancellation and verify a single legal outcome across every projection.
- Inject failure between each logical write and immediately before commit. Reopen the database from a separate connection and check session, task, run, and event together. Crash after commit and before dispatch, then verify the documented recovery outcome.
- Upgrade fixtures with existing sequences, old idempotency metadata, terminal history, and deliberately conflicting rows. An ambiguous upgrade reports the affected records and preserves their history. Parallel event appends remain ordered and unique.
- Verify indexed scoped idempotency lookup, bounded probe queries, deterministic inheritance, and clean resource shutdown. Run the storage contract on both SQL engines, keep memory behavior consistent, and run the official A2A TCK for adapter-visible changes.

See the [implementation sequence](index.md#hardening-implementation-order).
