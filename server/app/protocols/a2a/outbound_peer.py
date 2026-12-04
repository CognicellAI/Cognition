"""A2A 1.0 outbound-peer extension negotiation and validation."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import AnyHttpUrl, BaseModel, ConfigDict, ValidationError, field_validator

from server.app.agent.definition import A2AConfig

OUTBOUND_PEER_EXTENSION_URI = "https://cognicellai.com/extensions/outbound-peer/v1"


class OutboundPeerValidationError(ValueError):
    """Raised when an inbound A2A outbound-peer extension payload or caller is invalid."""


class OutboundPeerDeclaration(BaseModel):
    """Closed schema for the per-task outbound peer extension."""

    model_config = ConfigDict(extra="forbid")

    url: AnyHttpUrl
    did: str | None = None
    idempotent_message_id: bool = False

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: AnyHttpUrl) -> AnyHttpUrl:
        if value.username or value.password or value.fragment:
            raise ValueError("Outbound peer URL must not contain credentials or fragments")
        return value

    @field_validator("did")
    @classmethod
    def validate_did(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped or len(stripped) > 256 or any(ch.isspace() for ch in stripped):
            raise ValueError("Invalid outbound peer DID")
        return stripped


def extract_outbound_peer_extension(
    *,
    config: A2AConfig,
    message_metadata: dict[str, Any],
    effective_scope: Mapping[str, str],
) -> dict[str, Any] | None:
    """Extract, authorize, validate, and strip the outbound-peer extension from metadata.

    Popping from ``message_metadata`` before part normalization ensures the LLM
    prompt never observes the bound peer URL or DID.
    """
    raw = message_metadata.pop(OUTBOUND_PEER_EXTENSION_URI, None)
    if raw is None:
        return None

    peer_cfg = config.outbound_peer
    if peer_cfg is None or not peer_cfg.enabled:
        raise OutboundPeerValidationError("Outbound peer extension is not enabled for this agent")

    if peer_cfg.allowed_api_clients is not None:
        caller_client = effective_scope.get("api_client_id")
        if not caller_client or caller_client not in peer_cfg.allowed_api_clients:
            raise OutboundPeerValidationError("Caller is not authorized to select an outbound peer")

    if not isinstance(raw, Mapping):
        raise OutboundPeerValidationError("Outbound peer extension payload must be an object")

    try:
        parsed = OutboundPeerDeclaration.model_validate(raw)
    except ValidationError as exc:
        raise OutboundPeerValidationError("Invalid outbound peer extension payload") from exc

    out: dict[str, Any] = {"url": str(parsed.url)}
    if parsed.did is not None:
        out["did"] = parsed.did
    if parsed.idempotent_message_id:
        out["idempotent_message_id"] = True
    return out
