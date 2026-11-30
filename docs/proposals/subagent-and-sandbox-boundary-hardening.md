# Subagent and Sandbox Boundary Hardening

**Draft · 28 November 2026 · Audited source `f5a3901`**

A builder should be able to delegate research to a child Agent while retaining the supervisor's tool restrictions. A sandbox operator should be able to distinguish a command that stopped from one whose caller merely stopped waiting.

## Evidence and scope

Synchronous child specifications receive tool-blocking and observability middleware. Their composition omits the parent's visibility filter, trusted-context injection, and argument validation. The resolver already selects explicitly declared inline subagents. Keep that existing regression in the suite. Remote async subagents run under a separate executor and need an explicit delegation boundary. [Child composition](https://github.com/CognicellAI/Cognition/blob/f5a3901/server/app/agent/cognition_agent.py#L602) · [Explicit delegation test](https://github.com/CognicellAI/Cognition/blob/f5a3901/tests/unit/test_agent_def_field_wiring.py#L769)

The Kubernetes sandbox command handler blocks its event loop, and its file handlers need bounded transfers and workspace confinement. Kubernetes labels currently include raw scope values. Docker accepts a command timeout that the underlying execution call does not enforce. Docker already has a teardown method wired to lifecycle management. Preserve that path and verify its observed result. [Sandbox runtime](https://github.com/CognicellAI/Cognition/blob/f5a3901/deploy/sandbox/runtime_server.py) · [Label construction](https://github.com/CognicellAI/Cognition/blob/f5a3901/server/app/agent/cognition_agent.py#L646) · [Docker execution](https://github.com/CognicellAI/Cognition/blob/f5a3901/server/app/execution/backend.py#L126) · [Docker teardown](https://github.com/CognicellAI/Cognition/blob/f5a3901/server/app/agent/sandbox_backend.py#L531)

## Proposed contract

**Delegation.** A synchronous child receives the effective parent policy. A child may narrow its tools and permissions. Tool visibility governs what the model sees, invocation policy governs what can run, and reserved scope/session/run values come from trusted runtime context. Validate arguments after installing trusted values. Missing required trusted context fails closed. Apply this to nested and framework-created children wherever enabled. A remote delegate requires an admitted destination and explicit permitted capabilities. A deployment may advertise policy parity only for a remote executor that can enforce it.

**Sandbox execution.** An isolated backend reports a deadline as enforced only after it has stopped the workload or obtained equivalent isolation by retiring the sandbox. Uncertain teardown remains pending or failed and retains the corresponding resource reservation. Structured file tools resolve relative to their documented roots, including during symlink changes. Bound upload, download, and captured command output. Only authorized runtime/router workloads can reach the command service. Expose opaque bounded correlation labels. Document local shell as trusted development execution and confine its structured file tools to their declared roots.

**Durable state.** Store and checkpoint access must preserve the exact scope established at admission. Today the graph is given a Store and checkpointer. This is a defense-in-depth requirement. Verify normal and lower-level access before changing persisted formats. If an adapter needs a scope-bound view, cover sync, async, batch, namespace enumeration, checkpoint history, writes and deletion. Tie checkpoint access to the trusted thread owner. [Graph construction](https://github.com/CognicellAI/Cognition/blob/f5a3901/server/app/agent/cognition_agent.py#L954)

## Implementation order and compatibility

1. With the [configuration authority changes](runtime-config-trust-and-egress-hardening.md), compose and test the same effective policy for every supported in-process child. Apply the operator's egress binding before contacting a remote delegate. Preserve current explicitly declared child definitions.
2. Establish a common backend contract for deadlines, file operations, health, and release. Fix Docker deadline enforcement and the shipped Kubernetes runtime first. Isolate sandbox ingress independently of outbound policy, restrict sensitive runtime environment exposure, and replace raw labels. Publish replacement selectors and correlation guidance before rollout. Run the suite against each isolated backend advertised, including Lambda MicroVM.
3. Audit Store and checkpoint call paths against the exact-scope contract. If persistence keys must change, preflight old entries, migrate only records with verified ownership, test upgrade and rollback, and keep ambiguous records inaccessible pending operator resolution.

## Acceptance tests

- At graph construction and during execution, check parent, child, and nested child behavior. Hidden tools are absent from the model schema. Blocked calls never reach a recording tool. Invalid arguments fail validation. Supplied reserved values cannot change the trusted context. An unrelated visible Agent never becomes a child.
- A remote destination without an admitted delegation binding receives no request. An admitted remote delegate receives only its documented scope and credentials. Its advertised policy has an independent integration test.
- On isolated backends, run a bounded fixture workload with a child process. Verify that a deadline stops both, health remains responsive, and repeated release is safe. Simulate unconfirmed cleanup and observe the pending/failed status and retained quota. Run container and MicroVM integration tests separately from fake-manager tests.
- Exercise nested workspace files, disallowed locations, symlinks, and oversized transfers in both directions. Reject an oversized upload without publishing a partial file. Verify a peer sandbox cannot reach the command port with egress enabled. Generated labels accept arbitrary scope strings without disclosing them.
- Use two exact scopes with identical relative store namespaces and overlapping requested thread identifiers. Verify isolation for reads, lists, batches, writes, historical checkpoints and deletions, including after restart and upgrade. Keep compatibility fixtures for legitimate same-scope resume.

See the [implementation sequence](index.md#hardening-implementation-order).
