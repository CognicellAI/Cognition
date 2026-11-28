# ADR-0006 Runtime admission and execution ownership

**Status** Proposed for upstream review. Implemented on the hardening branch.

**Date** 2026-11-28

## Context and decision

An authenticated builder can configure an Agent inside an effective scope. The operator owns host extensions, infrastructure destinations and credential sources. Persisted configuration and pinned manifests cross that trust boundary again when a worker opens a connection or starts execution.

1. Validate declarative inputs at write time and check the selected capability against current deployment grants before using it. Require exact scope and source ownership for mutation. A unique inherited read grants visibility only. Propagate the effective scope and the intersection of delegated tool permissions into local children. Remote graphs require an explicit operator binding and enforce their own authorization.
2. Admit the session operation, task, attempt, input message and initial lifecycle projections in the owning store. Commit state transitions with their event. A retried request with the same scope, identity and payload recovers its result. A changed payload conflicts. Record an execution claim before external work. A worker loss after the claim leaves the external outcome uncertain.
3. Use PostgreSQL to coordinate admission, durable event cursors, cancellation, rate budgets and encrypted single-use OAuth handoffs across replicas. The executing worker owns its live graph and sandbox handle. Keep its reservation while backend teardown is pending. Operators who require continuity of those handles select one replica.
4. An embedded caller supplies trusted runtime dependencies. Bind Store operations to the effective scope and checkpoint access to the owning thread. Separate sandbox resources use opaque assignment identifiers. The router and command service each admit only their authorized peers.

## Alternatives and consequences

Process-local coordination loses committed outcomes across restarts. Retrying an already claimed provider operation can duplicate an external effect. Using one relational transaction for Cognition-owned records and an explicit dispatch claim gives callers a recoverable identity and an observable ambiguity boundary. The operator must provision grants and handle interrupted claimed attempts. A distributed sandbox scheduler would require durable leases and provider reconciliation beyond the supported topology.

## Migration and qualification

Stop writers, back up the database, review preflight findings, install schema 011 and start matching server and sandbox artifacts. The guide covers conflicts, rollback and operator action after worker loss. [Operator cutover](../../guides/deployment.md#runtime-hardening-branch-cutover)

The acceptance suites race independent stores, inject failures, restart PostgreSQL-backed workers and reopen scoped graph state. The branch also exercises real Docker and Kubernetes backends. Hosted MicroVM allocation remains a separate qualification step. `tests/integration/test_lifecycle_admission.py` · `tests/integration/test_process_coordination.py` · `tests/integration/test_scoped_graph_state.py`
