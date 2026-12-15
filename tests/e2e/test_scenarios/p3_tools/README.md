# MCP tool scenarios

[Local discovery tests](test_mcp.py) validate Agent-owned server configuration,
reject stdio registration and check how required and optional discovery failures
are handled. They use test doubles and need no remote server.

~~~sh
uv run pytest tests/e2e/test_scenarios/p3_tools/test_mcp.py
~~~

[CoinGecko scenarios](test_mcp_coingecko_scenario.py) require the
[scenario server](../README.md), an approved deployment binding for
`https://mcp.api.coingecko.com/mcp`, outbound MCP transport and a model
that can choose tools. Run them only in a test deployment authorized to
contact the external service. Set `COGNITION_STRICT_MCP_TOOL_CHOICE_E2E=1`
to require the model to choose a CoinGecko tool.

~~~sh
uv run pytest -rs tests/e2e/test_scenarios/p3_tools/test_mcp_coingecko_scenario.py
~~~
