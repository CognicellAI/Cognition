"""Bounded shared runtime cache behavior for v0.13."""

from __future__ import annotations

from pathlib import Path

import pytest

from server.app.llm.deep_agent_service import SessionAgentManager
from server.app.settings import Settings


class _Metric:
    def __init__(self) -> None:
        self.labels_seen: list[dict[str, str]] = []
        self.incremented = 0

    def labels(self, **labels: str) -> _Metric:
        self.labels_seen.append(labels)
        return self

    def inc(self, amount: float = 1) -> None:
        self.incremented += int(amount)

    def set(self, value: int) -> None:
        del value


def test_session_service_cache_evicts_lru_idle_session(tmp_path: Path) -> None:
    settings = Settings()
    settings.workspace_root = tmp_path
    settings.session_service_cache_max_entries = 2
    settings.session_service_cache_ttl_seconds = 60.0
    manager = SessionAgentManager(settings)

    manager.register_session("first", str(tmp_path / "first"))
    manager.register_session("second", str(tmp_path / "second"))
    assert manager.get_service("first") is not None
    manager.register_session("third", str(tmp_path / "third"))

    assert manager.get_service("first") is not None
    assert manager.get_service("second") is None
    assert manager.get_service("third") is not None
    assert manager.get_service_cache_stats() == {"size": 2, "evictions": 1}


def test_session_service_cache_ttl_skips_active_runtime(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    current_time = 200.0
    monkeypatch.setattr(
        "server.app.llm.deep_agent_service.time.monotonic",
        lambda: current_time,
    )
    settings = Settings()
    settings.workspace_root = tmp_path
    settings.session_service_cache_max_entries = 10
    settings.session_service_cache_ttl_seconds = 5.0
    manager = SessionAgentManager(settings)
    manager.register_session("active", str(tmp_path / "active"))
    manager.register_runtime("active", object())

    current_time = 206.0
    assert manager.get_service("active") is not None
    assert manager.get_service_cache_stats() == {"size": 1, "evictions": 0}
