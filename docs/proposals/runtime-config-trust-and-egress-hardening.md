# Runtime Config Trust and Egress Hardening

**Draft · 28 November 2026 · Audited source `f5a3901`**

A deployment operator should be able to give a builder access to a model or tool without giving that builder the runtime's credentials or control of their destination. A builder should be able to configure middleware and structured output and learn about invalid settings when saving the Agent.

## Evidence and affected callers

This finding concerns callers who can write Agent, Session, provider, sandbox-profile, or default configuration. Ingress authenticates them and supplies the authorized scope. Public A2A invocation alone does not establish configuration authority.

- The middleware resolver imports a caller-selected object and invokes it with configuration arguments inside the server process. The structured-output resolver imports a module and retrieves a class. They require different validation, even though both resolve host code. [Middleware resolver](https://github.com/CognicellAI/Cognition/blob/f5a3901/server/app/agent/runtime.py#L1425) · [Structured-output resolver](https://github.com/CognicellAI/Cognition/blob/f5a3901/server/app/agent/cognition_agent.py#L994)
- Provider tests resolve a process environment reference and use the configured model destination. MCP static bearer configuration also selects a process environment reference. Provider and sandbox configurations can select execution roles subject to the deployment's IAM permissions. MCP OAuth initiation and remote async delegation need explicit outbound admission. [Provider routes](https://github.com/CognicellAI/Cognition/blob/f5a3901/server/app/api/routes/models.py#L320) · [MCP connections](https://github.com/CognicellAI/Cognition/blob/f5a3901/server/app/agent/mcp_client.py#L205) · [OAuth coordinator](https://github.com/CognicellAI/Cognition/blob/f5a3901/server/app/agent/mcp_oauth_flow.py) · [Async subagents](https://github.com/CognicellAI/Cognition/blob/f5a3901/server/app/agent/cognition_agent.py#L294)
- Provider and sandbox-profile updates can resolve an inherited record and write to its owning scope. The config router also exposes global defaults and deployment-file mutations. Agent and provider routes expose some exception strings. Provider defaults can select a server-side prompt file or MLflow prompt. [Sandbox profile updates](https://github.com/CognicellAI/Cognition/blob/f5a3901/server/app/api/routes/sandbox_profiles.py#L113) · [Config router](https://github.com/CognicellAI/Cognition/blob/f5a3901/server/app/api/routes/config.py) · [Prompt loader](https://github.com/CognicellAI/Cognition/blob/f5a3901/server/app/models.py#L141)

## Proposed contract

| Authority | Permitted configuration | Enforcement |
| --- | --- | --- |
| Deployment operator | Bind a named capability to a provider or transport, permitted destination including any route restriction, credential source or role, and authorized scopes. Set deployment defaults and infrastructure settings. | Load bindings through protected deployment configuration. A builder cannot create, shadow, or widen an operator binding. Cognition consumes the trusted scope from ingress. |
| Scoped builder | Select an admitted binding and supply its typed parameters. Configure named declarative middleware, a bounded inline output schema or registered schema name, and inline or registered prompts. | Validate writes, persisted definitions, pinned manifests, and effective settings before execution. Resolve the entire binding together, including SDK defaults and session overrides. Unknown or revoked bindings fail closed. |
| Agent runtime | Test and use admitted capabilities on behalf of the scoped Agent. | Apply the same policy to connectivity tests and execution. A credential is usable only with its bound destination and operation. Safe failures carry a category and correlation ID. |

Hosted private gateways may be explicitly admitted, including an operator-approved internal HTTP endpoint. Local shell permission is independent. At a shared gateway, a permitted origin can host several privileged routes. Restrict the route or audience wherever the gateway relies on that distinction. An operator may grant builder-managed remote MCP registration with a specific destination policy and credential policy. Check the initial endpoint, redirects and discovered OAuth endpoints before contact and before attaching credentials. A disabled transport performs no outbound work. Apply equivalent admission to async subagents.

Inherited configuration remains readable where documented. Create, replace, patch, delete, and scoped-default writes use exact trusted scope and enforce source ownership in the write itself. A body cannot assert a different scope. Deployment-file updates and rollback move out of the builder API. Trusted embedded Python callers may continue to supply in-memory objects. Serialized definitions use declarative values.

## Implementation order and compatibility

1. Close dynamic imports, confine file-backed prompts to operator-registered sources, enforce exact-scope mutations, retire API disk writes, and redact failures. Validate at load and execution as well as at write. Return field-specific errors for invalid declarations.
2. Introduce operator bindings for model providers, MCP authentication and destinations, remote delegation, and sandbox profiles. For MicroVMs, bind the role together with the admitted image and network settings. Route every applicable constructor, probe, and OAuth exchange through the same decision.
3. Ship a read-only preflight for saved definitions, defaults, session overrides, and pinned manifests. Report affected record references and fields without secret values. Document how to register equivalents and republish definitions. Existing immutable history keeps its original meaning. An incompatible revision remains inspectable and cannot execute. Explain API removals and rollback prerequisites before the breaking release.

## Acceptance tests

- Save and run a valid declarative definition. Reject an unknown middleware name, serialized import path, unregistered prompt, or unsupported schema at each applicable input surface. Load an old incompatible row directly and assert a categorized failure before host resolution or execution.
- With two scopes, two destinations, and synthetic credentials, exercise both provider tests and actual model construction. Each allowed combination uses its own binding. Crossed credentials, roles, routes, inherited overrides, and ambient SDK defaults cannot widen it.
- Use a recording transport for MCP discovery, registration, exchange, and remote delegation. Assert zero requests to unadmitted destinations and zero traffic when disabled. An explicitly admitted private gateway works with local shell disabled.
- Across memory, SQLite, and PostgreSQL, exercise create/replace/patch/delete on exact, sibling, parent, global, and file-owned records. Only an authorized exact-scope mutation changes a row. Check stored ownership after a competing write.
- Exercise error and probe responses with synthetic markers in upstream errors. Verify that responses and logs omit credentials and raw exception bodies. Scoped default updates leave deployment files and other scopes intact.

See the [implementation sequence](index.md#hardening-implementation-order) and [MCP authentication decision](../architecture/decisions/0004-mcp-transport-authentication-and-builder-authorization.md).
