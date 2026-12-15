# Cognition API scenarios

These tests create and change Agents, providers, sessions and artifacts.
Use a disposable server and database. From the repository root, verify that
pytest discovers every suite without starting a server or invoking a model.

~~~sh
uv sync --locked --all-extras --dev
uv run pytest --collect-only -q
~~~

## Running locally

The native streaming and session tests start their own temporary server when
`COGNITION_E2E_URL` is unset. Run these first for a self-contained check.

~~~sh
uv run pytest tests/e2e/test_agent_streaming.py tests/e2e/test_session_lifecycle.py
~~~

The scenario client in this directory expects an existing server. It defaults
to `http://localhost:8000` and skips scenarios when the server is unreachable.
Use a dedicated local instance that can create the `default` and `readonly`
Agents and the `e2e-mock` provider through the API. A deployment that requires
user scoping must accept the test user and allow the isolation tests to create
separate fixture identities. Run against both scoping modes when changing scope
handling.

~~~sh
export COGNITION_E2E_URL=http://127.0.0.1:8000
uv run pytest -rs tests/e2e/test_scenarios/p2_config_registry \
  tests/e2e/test_scenarios/p3_protocols tests/e2e/test_scenarios/p2_cleanup
~~~

## Choosing coverage

| Behavior | Where to look |
| --- | --- |
| Exact input, ordering, pagination, message and run identity | [History](p2_cleanup/test_consistent_data_storage.py) |
| Client discovery, metadata filters and independent histories | [Client scenarios](p2_gui/) and [session metadata](p2_orchestration/) |
| Provider CRUD, order and scope | [Registry](p2_config_registry/) and [model selection](../../unit/test_provider_resolution.py) |
| Agent selection, subagents and switching | [Agent bindings](p3_agents/) and [switching](p3_registry/) |
| Reconnect, caller isolation and concurrent turns | [Resilience](p2_robustness/) |
| Durable runs, context controls and tool safety | [Long-running Agents](long_running_agents/) |
| Agent definition, planning, approval and scaffolding | [Deep Agents](p3_alignment/README.md) |
| Browser policy, tool admission and workspace files | [Security](p3_security/), [MCP](p3_tools/README.md) and [file policy](../../unit/test_workspace_files.py) |
| A2A discovery, messages, streams and tasks | [JSON-RPC scenarios](p3_protocols/test_a2a.py) and the separate [official TCK workflow](../../../.github/workflows/a2a-conformance.yml) |
| Nested spans, timing and error redaction | [Telemetry tests](../../unit/test_operation_telemetry.py) |

## Deployment-specific checks

- Browser scenarios assume the default credentialed CORS policy for
  `http://localhost:3000` and reject an unlisted origin.
- The async subagent round trip requires an operator binding for the test
  graph. For a disposable, credential-free test process, set
  `COGNITION_ASYNC_DELEGATE_BINDINGS='[{"scope":{},"url":"https://agents.example.com","graph_id":"research_graph"}]'`
  on the server. The scenario checks registration and updates without
  dispatching the graph. An unbound graph must be rejected.
- Tool and planning scenarios require a capable model. Inspect skips with
  `-rs`. Use `COGNITION_STRICT_TOOL_E2E=1` to require a durable tool call.
  The [MCP guide](p3_tools/README.md) describes the opt-in remote dependency.
- A native SSE submission interrupted just after acceptance may remain active
  and reject the next turn with HTTP 409. The [disconnect regression](p2_robustness/test_resilient_streaming.py)
  marks only this outcome as an expected failure. An unexpected pass fails
  the test. Run with `--runxfail` to reproduce the failure directly. Replay
  of completed runs uses the durable event sequence and must pass normally.
