# Deep Agents checks

Use the [scenario setup](../README.md) for a disposable server.
CLI scaffolding can run independently.

~~~sh
uv run pytest tests/e2e/test_scenarios/p3_alignment/test_cli_scaffolding.py
uv run pytest -rs tests/e2e/test_scenarios/p3_alignment/
~~~

The suite checks system prompts, rejection of removed inline Agent fields,
structured output schemas, planning, interrupt and resume decisions, middleware
discovery, streamed JSON and tool event ordering. Set the relevant client flags
to require the corresponding model behavior during validation.

| Flag set to 1 | Required observation |
| --- | --- |
| `COGNITION_STRICT_LLM_E2E` | Assistant tokens for the prompt checks |
| `COGNITION_STRICT_TOKEN_STREAMING_E2E` | Nonempty token events |
| `COGNITION_STRICT_DEEP_AGENTS_E2E` | Native planning events |

For interactive approval checks, provision an Agent with `interrupt_on` for
`write_file`. The [manual check](../../../../scripts/manual_hitl_check.py)
streams a request, checks the waiting state and resumes with the chosen decision.

~~~sh
uv run python scripts/manual_hitl_check.py --base-url http://localhost:8000 \
  --agent-name hitl_test --decision approve
~~~

For workspace confinement and file I/O, use the [file policy tests](../../../unit/test_workspace_files.py)
and [sandbox service tests](../../../unit/test_sandbox_http_workspace.py).
The [live sandbox workflow](../../test_sandbox_workflow.py) exercises actual tool execution.
