# Cognition Documentation

Cognition runs Agents behind a REST and Server-Sent Events API or an
A2A 1.0 JSON-RPC interface. Your application authenticates callers and
supplies trusted scope. Cognition runs the Agent, persists its state and
streams results.

## Choose a starting point

| Goal | Guide |
| --- | --- |
| Run a local Agent and read the stream | [Getting Started](guides/getting-started.md) |
| Authorize a model endpoint | [Provider bindings](guides/configuration.md#provider-bindings) |
| Follow a run after a disconnect | [Runs and events](guides/api-reference.md#runs-and-events) |
| Verify an Agent Card and invoke a task | [A2A builder guide](guides/a2a.md) |
| Upgrade an existing installation | [Deployment and database upgrades](guides/deployment.md#upgrading) |

## Design an application

- [Core vs App Layer](guides/core-vs-app-layer.md): understand what Cognition
  owns versus what your product owns.
- [Architecture](architecture/index.md): explore code-derived C4 diagrams,
  component boundaries, runtime flows, deployment topology, and decisions.
- [Extending Agents](guides/extending-agents.md): add memory, skills, tools,
  subagents, middleware, MCP servers, and custom providers.
- [AWS Lambda MicroVM Sandbox Setup](concepts/sandboxes/aws-lambda-microvm/setup.md):
  configure AWS-native MicroVM sandbox isolation for agent commands.

## Concepts

| Document | Description |
|---|---|
| [Architecture](architecture/index.md) | Code-derived C4 views, runtime flows, deployment topology, risks, and decisions |
| [Sessions & Messages](concepts/sessions-and-messages.md) | Session lifecycle, message persistence, SSE streaming, and reconnection |
| [Agent Runtime](concepts/agent-runtime.md) | Agent runtime protocol, definitions, A2A exposure, and multi-agent registry |
| [A2A in Cognition](concepts/a2a/index.md) | Agent Cards, message Parts, tasks, streaming, artifacts, security, and scoping |
| [Storage & Execution](concepts/storage-and-execution.md) | Storage and execution backend protocols and implementations |
| [Sandboxes](concepts/sandboxes/index.md) | Local, Docker, Kubernetes, and AWS Lambda MicroVM execution backends |
| [Kubernetes Sandbox](concepts/sandboxes/kubernetes/index.md) | K8s-native sandbox isolation using the agent-sandbox CRD and controller |
| [AWS Lambda MicroVM Sandbox](concepts/sandboxes/aws-lambda-microvm/index.md) | AWS-native MicroVM sandbox isolation, profiles, IAM roles, networking, and runtime protocol |
| [Observability](concepts/observability.md) | OpenTelemetry traces, Prometheus metrics, and MLflow experiment tracking |
| [Security](concepts/security.md) | Scoping, sandbox isolation, tool security, MCP policy, A2A boundaries, rate limiting, and CORS |

## Guides

| Document | Description |
|---|---|
| [Getting Started](guides/getting-started.md) | Install, configure, and send your first message |
| [Core vs App Layer](guides/core-vs-app-layer.md) | Builder responsibilities: what belongs in Cognition versus your product |
| [Configuration](guides/configuration.md) | YAML keys and environment variables |
| [Extending Agents](guides/extending-agents.md) | Add memory, skills, tools, subagents, middleware, MCP servers, A2A exposure, and custom providers |
| [A2A Builder Guide](guides/a2a.md) | Configure Agent Cards, public skills, media modes, message Parts, authentication discovery, and scope isolation |
| [Deployment](guides/deployment.md) | Docker Compose, PostgreSQL, migrations, and production hardening |
| [API Reference](guides/api-reference.md) | REST endpoints, SSE events, artifacts, A2A protocol, capabilities, and scoping headers |
| [Release Checklist](guides/release-checklist.md) | Release process for Cognition versions |

## Blueprints

| Blueprint | Domain |
|---|---|
| [Cognition CLI](blueprints/cognition-cli.md) | Terminal assistant over the Cognition API |
| [BreachLens](blueprints/cyber-investigation.md) | Cybersecurity SOC investigation and triage |
| [GeneSmith](blueprints/genesmith.md) | Secure biological foundry for protein design |
| [DataLens](blueprints/data-analyst.md) | Headless data science on sensitive datasets |
| [StarKeep](blueprints/starkeep.md) | SpaceOps administrator for satellite repair |
