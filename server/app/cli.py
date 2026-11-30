"""Typer CLI for Cognition server.

Commands:
- serve: Start the API server
- init: Initialize configuration
- config: Show configuration
- db: Database migration commands
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from server.app.config_loader import (
    ConfigLoader,
    get_global_config_path,
    get_project_config_path,
    init_global_config,
    init_project_config,
)
from server.app.settings import get_settings

app = typer.Typer(
    name="cognition",
    help="Cognition AI coding assistant",
    no_args_is_help=True,
)

# Create db subcommand group
db_app = typer.Typer(
    name="db",
    help="Database migration commands",
)
app.add_typer(db_app)

# Create scaffold subcommand group for middleware scaffolding
create_app = typer.Typer(
    name="create",
    help="Create middleware and other extensions",
)
app.add_typer(create_app)

console = Console()

# Project root directory for alembic commands
project_root = Path(__file__).parent.parent.parent


@app.command()
def serve(
    host: str | None = typer.Option(None, "--host", "-h", help="Host to bind to"),
    port: int | None = typer.Option(None, "--port", "-p", help="Port to bind to"),
    log_level: str | None = typer.Option(None, "--log-level", "-l", help="Log level"),
    reload: bool = typer.Option(False, "--reload", help="Enable auto-reload (development)"),
    config_file: Path | None = typer.Option(None, "--config", "-c", help="Path to config file"),
) -> None:
    """Start the Cognition API server.

    Starts the REST API server with SSE streaming support.
    """
    import uvicorn

    # Load settings to get defaults
    settings = get_settings()

    # Override with CLI arguments
    host = host or settings.host
    port = port or settings.port
    log_level = log_level or settings.log_level

    console.print("[bold green]Starting Cognition server...[/bold green]")
    console.print(f"Host: {host}")
    console.print(f"Port: {port}")
    console.print(f"Log Level: {log_level}")
    console.print(f"Docs: http://{host}:{port}/docs")
    console.print()

    uvicorn.run(
        "server.app.main:app",
        host=host,
        port=port,
        log_level=log_level,
        reload=reload,
    )


@app.command()
def init(
    global_config: bool = typer.Option(False, "--global", "-g", help="Initialize global config"),
    project: bool = typer.Option(False, "--project", "-p", help="Initialize project config"),
    path: Path | None = typer.Option(None, "--path", help="Path for project config"),
) -> None:
    """Initialize configuration files.

    Creates default configuration files.
    """
    if global_config:
        config_path = init_global_config()
        console.print(f"[bold green]Created global config:[/bold green] {config_path}")

    if project or (not global_config and not project):
        # Default to project init if neither specified
        project_path = path or Path.cwd()
        config_path = init_project_config(project_path)
        console.print(f"[bold green]Created project config:[/bold green] {config_path}")


@app.command()
def config(
    show_global: bool = typer.Option(False, "--global", "-g", help="Show global config path"),
    show_project: bool = typer.Option(False, "--project", "-p", help="Show project config path"),
    show_values: bool = typer.Option(True, "--values", "-v", help="Show config values"),
) -> None:
    """Show configuration.

    Displays current configuration from all sources.
    """
    if show_global:
        path = get_global_config_path()
        console.print(f"Global config: {path}")
        if path.exists():
            console.print("[green]Exists[/green]")
        else:
            console.print("[yellow]Not created yet[/yellow]")
        return

    if show_project:
        project_path = get_project_config_path()
        if project_path:
            console.print(f"Project config: {project_path}")
            console.print("[green]Exists[/green]")
        else:
            console.print("Project config: [yellow]Not found[/yellow]")
        return

    if show_values:
        # Show merged configuration
        loader = ConfigLoader()
        config = loader.load()

        table = Table(title="Cognition Configuration")
        table.add_column("Key", style="cyan")
        table.add_column("Value", style="green")

        def add_config(prefix: str, data: dict) -> None:
            for key, value in data.items():
                full_key = f"{prefix}.{key}" if prefix else key
                if isinstance(value, dict):
                    add_config(full_key, value)
                else:
                    table.add_row(full_key, str(value))

        add_config("", config)
        console.print(table)

        # Show config sources
        console.print()
        console.print("[bold]Configuration Sources:[/bold]")

        global_path = get_global_config_path()
        if global_path.exists():
            console.print(f"  [green]✓[/green] Global: {global_path}")
        else:
            console.print(f"  [yellow]○[/yellow] Global: {global_path} (not created)")

        project_path = get_project_config_path()
        if project_path:
            console.print(f"  [green]✓[/green] Project: {project_path}")
        else:
            console.print("  [yellow]○[/yellow] Project: Not found in current directory")


@app.command()
def health(
    host: str | None = typer.Option(None, "--host", "-h", help="Server host"),
    port: int | None = typer.Option(None, "--port", "-p", help="Server port"),
) -> None:
    """Check server health.

    Makes a request to the server's health endpoint.
    """
    import httpx

    settings = get_settings()
    host = host or settings.host
    port = port or settings.port

    url = f"http://{host}:{port}/health"

    try:
        response = httpx.get(url, timeout=5.0)
        data = response.json()

        if response.status_code == 200:
            console.print("[bold green]✓ Server is healthy[/bold green]")
            console.print(f"Version: {data.get('version', 'unknown')}")
            console.print(f"Active Sessions: {data.get('active_sessions', 0)}")
        else:
            console.print("[bold red]✗ Server unhealthy[/bold red]")
            console.print(f"Status: {response.status_code}")
    except Exception as e:
        console.print("[bold red]✗ Cannot connect to server[/bold red]")
        console.print(f"Error: {e}")


@db_app.command("upgrade")
def db_upgrade(
    revision: str = typer.Option(
        "head", "--revision", "-r", help="Target revision (default: head)"
    ),
    sql: bool = typer.Option(False, "--sql", help="Print SQL instead of executing"),
) -> None:
    """Upgrade database to the specified revision.

    Applies all pending migrations to bring the database schema
    up to the specified revision (default: latest).

    Examples:
        cognition db upgrade              # Upgrade to latest
        cognition db upgrade --revision 001  # Upgrade to specific revision
    """

    # Ensure we're using the correct working directory
    alembic_ini = Path(__file__).parent.parent / "alembic.ini"

    if not alembic_ini.exists():
        console.print(f"[bold red]Error:[/bold red] alembic.ini not found at {alembic_ini}")
        raise typer.Exit(1)

    cmd = [sys.executable, "-m", "alembic", "-c", str(alembic_ini), "upgrade", revision]

    if sql:
        cmd.append("--sql")

    console.print(f"[bold blue]Upgrading database to {revision}...[/bold blue]")

    try:
        result = subprocess.run(
            cmd,
            cwd=project_root,
            capture_output=True,
            text=True,
            check=True,
        )

        if sql:
            console.print(result.stdout)
        else:
            console.print("[bold green]✓ Database upgraded successfully[/bold green]")
            if result.stdout:
                console.print(result.stdout)
    except subprocess.CalledProcessError as e:
        console.print("[bold red]✗ Database upgrade failed[/bold red]")
        console.print(f"Error: {e.stderr}")
        raise typer.Exit(1) from None


@db_app.command("downgrade")
def db_downgrade(
    revision: str = typer.Argument(..., help="Target revision (e.g., -1, base, or revision ID)"),
    sql: bool = typer.Option(False, "--sql", help="Print SQL instead of executing"),
) -> None:
    """Downgrade database to the specified revision.

    Reverts migrations to bring the database schema back
    to the specified revision.

    Examples:
        cognition db downgrade -1         # Downgrade one revision
        cognition db downgrade base       # Downgrade to base (empty)
        cognition db downgrade 001        # Downgrade to specific revision
    """
    alembic_ini = Path(__file__).parent.parent / "alembic.ini"

    if not alembic_ini.exists():
        console.print(f"[bold red]Error:[/bold red] alembic.ini not found at {alembic_ini}")
        raise typer.Exit(1)

    cmd = [sys.executable, "-m", "alembic", "-c", str(alembic_ini), "downgrade", revision]

    if sql:
        cmd.append("--sql")

    console.print(f"[bold yellow]Downgrading database to {revision}...[/bold yellow]")

    try:
        result = subprocess.run(
            cmd,
            cwd=project_root,
            capture_output=True,
            text=True,
            check=True,
        )

        if sql:
            console.print(result.stdout)
        else:
            console.print("[bold green]✓ Database downgraded successfully[/bold green]")
            if result.stdout:
                console.print(result.stdout)
    except subprocess.CalledProcessError as e:
        console.print("[bold red]✗ Database downgrade failed[/bold red]")
        console.print(f"Error: {e.stderr}")
        raise typer.Exit(1) from None


@db_app.command("migrate")
def db_migrate(
    message: str = typer.Argument(..., help="Migration message/description"),
    autogenerate: bool = typer.Option(
        False, "--autogenerate", "-a", help="Auto-generate migration from models"
    ),
) -> None:
    """Create a new database migration.

    Creates a new migration script with the given message.
    Use --autogenerate to automatically detect schema changes.

    Examples:
        cognition db migrate "add user table"
        cognition db migrate --autogenerate "auto migration"
    """
    alembic_ini = Path(__file__).parent.parent / "alembic.ini"

    if not alembic_ini.exists():
        console.print(f"[bold red]Error:[/bold red] alembic.ini not found at {alembic_ini}")
        raise typer.Exit(1)

    cmd = [sys.executable, "-m", "alembic", "-c", str(alembic_ini), "revision", "-m", message]

    if autogenerate:
        cmd.append("--autogenerate")

    console.print(f"[bold blue]Creating migration: {message}...[/bold blue]")

    try:
        result = subprocess.run(
            cmd,
            cwd=project_root,
            capture_output=True,
            text=True,
            check=True,
        )

        console.print("[bold green]✓ Migration created successfully[/bold green]")
        console.print(result.stdout)
    except subprocess.CalledProcessError as e:
        console.print("[bold red]✗ Migration creation failed[/bold red]")
        console.print(f"Error: {e.stderr}")
        raise typer.Exit(1) from None


@db_app.command("current")
def db_current(
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Show verbose output"),
) -> None:
    """Show current database revision."""
    alembic_ini = Path(__file__).parent.parent / "alembic.ini"

    if not alembic_ini.exists():
        console.print(f"[bold red]Error:[/bold red] alembic.ini not found at {alembic_ini}")
        raise typer.Exit(1)

    cmd = [sys.executable, "-m", "alembic", "-c", str(alembic_ini), "current"]

    if verbose:
        cmd.append("-v")

    try:
        result = subprocess.run(
            cmd,
            cwd=project_root,
            capture_output=True,
            text=True,
            check=True,
        )

        console.print("[bold blue]Current database revision:[/bold blue]")
        console.print(result.stdout)
    except subprocess.CalledProcessError as e:
        console.print("[bold red]✗ Failed to get current revision[/bold red]")
        console.print(f"Error: {e.stderr}")
        raise typer.Exit(1) from None


@db_app.command("history")
def db_history(
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Show verbose output"),
    indicate_current: bool = typer.Option(
        False, "--current", "-c", help="Indicate current revision"
    ),
) -> None:
    """Show migration history."""
    alembic_ini = Path(__file__).parent.parent / "alembic.ini"

    if not alembic_ini.exists():
        console.print(f"[bold red]Error:[/bold red] alembic.ini not found at {alembic_ini}")
        raise typer.Exit(1)

    cmd = [sys.executable, "-m", "alembic", "-c", str(alembic_ini), "history"]

    if verbose:
        cmd.append("-v")

    if indicate_current:
        cmd.append("--indicate-current")

    try:
        result = subprocess.run(
            cmd,
            cwd=project_root,
            capture_output=True,
            text=True,
            check=True,
        )

        console.print("[bold blue]Migration history:[/bold blue]")
        console.print(result.stdout)
    except subprocess.CalledProcessError as e:
        console.print("[bold red]✗ Failed to get migration history[/bold red]")
        console.print(f"Error: {e.stderr}")
        raise typer.Exit(1) from None


@db_app.command("init")
def db_init() -> None:
    """Initialize database (run all migrations).

    This is an alias for 'db upgrade head' that creates
    all necessary tables for a fresh installation.
    """
    alembic_ini = Path(__file__).parent.parent / "alembic.ini"

    if not alembic_ini.exists():
        console.print(f"[bold red]Error:[/bold red] alembic.ini not found at {alembic_ini}")
        raise typer.Exit(1)

    settings = get_settings()
    console.print("[bold blue]Initializing database...[/bold blue]")
    console.print(f"Backend: {settings.persistence_backend}")
    console.print(f"URI: {settings.persistence_uri}")

    cmd = [sys.executable, "-m", "alembic", "-c", str(alembic_ini), "upgrade", "head"]

    try:
        result = subprocess.run(
            cmd,
            cwd=project_root,
            capture_output=True,
            text=True,
            check=True,
        )

        console.print("[bold green]✓ Database initialized successfully[/bold green]")
        if result.stdout:
            console.print(result.stdout)
    except subprocess.CalledProcessError as e:
        console.print("[bold red]✗ Database initialization failed[/bold red]")
        console.print(f"Error: {e.stderr}")
        raise typer.Exit(1) from None


@create_app.command("middleware")
def create_middleware(
    name: str = typer.Argument(..., help="Name of the middleware to create"),
    path: Path | None = typer.Option(
        None, "--path", "-p", help="Target directory (default: .cognition/middleware/)"
    ),
    description: str | None = typer.Option(
        None, "--description", "-d", help="Middleware description"
    ),
) -> None:
    """Create a new middleware template.

    Generates a Python file with a properly structured AgentMiddleware
    class and example implementation. The middleware can be automatically
    discovered by Cognition when placed in .cognition/middleware/.

    Examples:
        cognition create middleware logging
        cognition create middleware auth --description "Authentication middleware"
        cognition create middleware custom --path ./my_middleware/
    """
    # Determine target directory
    if path is None:
        path = Path.cwd() / ".cognition" / "middleware"
    else:
        path = Path(path).resolve()

    # Ensure directory exists
    path.mkdir(parents=True, exist_ok=True)

    # Sanitize middleware name
    middleware_name = name.lower().replace("-", "_").replace(" ", "_")
    class_name = "".join(word.capitalize() for word in middleware_name.split("_")) + "Middleware"
    file_path = path / f"{middleware_name}.py"

    # Check if file already exists
    if file_path.exists():
        console.print(f"[bold red]Error:[/bold red] Middleware file already exists: {file_path}")
        raise typer.Exit(1)

    # Generate middleware template
    desc = description or f"{name.replace('_', ' ').title()} middleware"
    template = f'''"""{desc}.

This middleware was generated by Cognition CLI.
Place this file in .cognition/middleware/ to enable automatic discovery.
"""

from __future__ import annotations

from typing import Any, Optional

from langchain.agents.middleware.types import AgentMiddleware


class {class_name}(AgentMiddleware):
    """{desc}.

    This middleware intercepts agent execution at various lifecycle points.
    Implement the hooks you need and omit the rest for better performance.
    """

    def __init__(self, **kwargs: Any) -> None:
        """Initialize the middleware.

        Args:
            **kwargs: Configuration options for the middleware
        """
        super().__init__()
        # TODO: Initialize your middleware state here
        self.config = kwargs

    def on_start(self, state: dict[str, Any]) -> dict[str, Any]:
        """Called when the agent starts processing.

        Args:
            state: The current agent state

        Returns:
            Modified state (or original if no changes needed)
        """
        # TODO: Implement start hook
        return state

    def on_end(self, state: dict[str, Any]) -> dict[str, Any]:
        """Called when the agent finishes processing.

        Args:
            state: The final agent state

        Returns:
            Modified state (or original if no changes needed)
        """
        # TODO: Implement end hook
        return state

    def on_tool_start(self, tool_name: str, tool_input: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        """Called before a tool is executed.

        Args:
            tool_name: Name of the tool being called
            tool_input: Input parameters for the tool

        Returns:
            Tuple of (possibly modified tool_name, possibly modified tool_input)
        """
        # TODO: Implement tool start hook
        return tool_name, tool_input

    def on_tool_end(
        self,
        tool_name: str,
        tool_input: dict[str, Any],
        tool_output: Any,
    ) -> Any:
        """Called after a tool is executed.

        Args:
            tool_name: Name of the tool that was called
            tool_input: Input parameters that were used
            tool_output: Output from the tool execution

        Returns:
            Possibly modified tool output
        """
        # TODO: Implement tool end hook
        return tool_output

    def on_error(self, error: Exception, state: dict[str, Any]) -> dict[str, Any]:
        """Called when an error occurs during agent execution.

        Args:
            error: The exception that was raised
            state: The current agent state

        Returns:
            Modified state (or original if no changes needed)
        """
        # TODO: Implement error handling
        return state
'''

    # Write the file
    file_path.write_text(template)

    console.print(f"[bold green]✓ Created middleware:[/bold green] {file_path}")
    console.print(f"[dim]Description: {desc}[/dim]")
    console.print()
    console.print("Next steps:")
    console.print(f"  1. Edit {file_path} to implement your middleware logic")
    console.print("  2. The middleware will be auto-discovered from .cognition/middleware/")
    console.print("  3. Restart or create a new session to pick up the middleware")
    console.print()
    console.print("Note: Middleware changes apply to new sessions only (session-based reload)")


def main() -> None:
    """Entry point for CLI."""
    app()


@app.command("retention")
def retention(
    before: str | None = typer.Option(None, help="Override the configured inactivity age with a timezone-aware ISO timestamp"),
    limit: int | None = typer.Option(None, min=1, max=1000, help="Override the configured cleanup batch size"),
    cursor: str = typer.Option("", help="Resume after the preceding result's next_cursor"),
    scope_json: str | None = typer.Option(None, help="Restrict cleanup to this exact scope JSON object"),
    apply: bool = typer.Option(False, "--apply", help="Apply cleanup; default is a non-destructive preview"),
    watch: bool = typer.Option(False, "--watch", help="Repeat bounded cleanup pages at the configured interval; requires --apply"),
) -> None:
    """Run private record maintenance; --watch repeats bounded pages."""
    import asyncio
    import json
    from dataclasses import asdict
    from datetime import UTC, datetime, timedelta

    from server.app.agent.retention import RuntimeRetention, watch_retention
    from server.app.storage.factory import create_artifact_store, create_storage_backend
    from server.app.storage.retention import validate_retention_scan

    settings = get_settings()
    if watch and (not apply or before is not None):
        raise typer.BadParameter("--watch requires --apply and the configured inactivity age (omit --before)")
    before = before or (datetime.now(UTC) - timedelta(days=settings.session_retention_days)).isoformat()
    limit = limit or settings.session_retention_batch_size
    if apply and not settings.session_retention_enabled:
        raise typer.BadParameter("Enable COGNITION_SESSION_RETENTION_ENABLED before applying cleanup")

    try:
        validate_retention_scan(before, limit)
        scope = json.loads(scope_json) if scope_json is not None else None
        if scope is not None and (
            not isinstance(scope, dict) or any(not isinstance(k, str) or not isinstance(v, str)
                                               for k, v in scope.items())
        ):
            raise ValueError("Scope must be a JSON object of string values")
    except (ValueError, TypeError) as exc:
        raise typer.BadParameter(str(exc)) from exc

    async def run() -> dict:
        settings = get_settings()
        store = create_storage_backend(settings)
        artifacts = create_artifact_store(settings, include_durable_bodies=False)
        try:
            await store.initialize()
            initialize = getattr(artifacts, "initialize", None)
            if initialize is not None:
                await initialize()
            if watch:
                async for outcome in watch_retention(
                    RuntimeRetention(store, artifacts), days=settings.session_retention_days,
                    limit=limit, interval_seconds=settings.session_retention_interval_seconds,
                    scope=scope, cursor=cursor,
                ):
                    console.print_json(data=asdict(outcome))
            return asdict(await RuntimeRetention(store, artifacts).sweep(
                before, after_id=cursor, limit=limit, apply=apply, scope=scope,
            ))
        finally:
            close = getattr(artifacts, "close", None)
            if close is not None:
                await close()
            await store.close()

    result = asyncio.run(run())
    console.print_json(data=result)
    if result["failed"]:
        raise typer.Exit(code=1)


@app.command("config-preflight")
def config_preflight(database_url: str = typer.Option(..., envvar="COGNITION_DATABASE_URL", help="Existing configuration and lifecycle database")) -> None:
    """Check stored definitions, scoped defaults, sessions and pinned manifests against deployment grants."""
    import asyncio

    from sqlalchemy.exc import SQLAlchemyError

    from server.app.storage.config_preflight import inspect_configuration

    try:
        findings = asyncio.run(inspect_configuration(database_url, get_settings()))
    except (SQLAlchemyError, OSError, ValueError, ImportError):
        typer.echo("Could not inspect configuration. Check database access, schema, deployment settings and installed database driver.", err=True)
        raise typer.Exit(code=2) from None
    console.print_json(data={"incompatible": findings})
    if findings:
        raise typer.Exit(code=1)


if __name__ == "__main__":
    main()
