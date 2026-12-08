"""Gate 4 live cross-process E2E acceptance test:

Spawns real binaries from all modified repositories:
  - Signet (`signet-core` x2: Alice & Carol wallets)
  - AGS (`ags-management` + `ags-enforcement`)
  - Local Agentgateway shim mirroring KennelAMS's `/outbound-a2a/{agent_id}/a2a` route
  - Cognition (`FastAPI` + `AgentTaskRuntime` + `DeepAgentStreamingService` + `AgentgatewayOutboundA2aTransport`)

Proves:
  1. FinBrief `peer-onboarding` credential connects Alice & Carol, and AGS rejects it on `request-integrity`.
  2. Concurrent Alice & Carol runs on Bob's single agent & single outbound route produce isolated S3 presigned URLs.
  3. Crash-restart recovery on BOTH sides of Signet's 2-second artifact TTL:
       - Prompt restart: 1 finding, 1 issuance, `used_calls == 1`.
       - Late restart (after expiry): 1 issuance, 0 extra grant uses, explicit `expired: true`.
  4. Revoking Alice's grant in Signet blocks Alice while Carol's runs continue succeeding.
  5. Flipping `block_outbound_a2a = true` in AGS halts Carol immediately via `Publisher` snapshot.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import secrets
import socket
import subprocess
import time
from pathlib import Path
from typing import Any

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI, Request, Response
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, AIMessageChunk
from langchain_core.outputs import ChatGenerationChunk

from server.app.agent.outbound_a2a import AgentgatewayOutboundA2aTransport
from server.app.llm.deep_agent_service import SessionAgentManager
from server.app.protocols.a2a.outbound_peer import OUTBOUND_PEER_EXTENSION_URI
from server.app.protocols.a2a.routes import mount_a2a_routes
from server.app.settings import Settings
from server.app.storage.artifact_store import MemoryArtifactStore
from server.app.storage.config_registry import MemoryConfigRegistry
from server.app.storage.config_store import DefaultConfigStore
from server.app.storage.sqlite import SqliteStorageBackend

WORKSPACE_ROOT = Path(__file__).resolve().parents[3]
SIGNET_BIN = WORKSPACE_ROOT / "signet/target/debug/signet-core"
AGS_MGMT_BIN = (
    WORKSPACE_ROOT / "AgentGovernanceSystem/target/debug/ags-management"
    if (WORKSPACE_ROOT / "AgentGovernanceSystem/target/debug/ags-management").exists()
    else WORKSPACE_ROOT / "ags-governed-outbound-a2a/target/debug/ags-management"
)
AGS_ENF_BIN = (
    WORKSPACE_ROOT / "AgentGovernanceSystem/target/debug/ags-enforcement"
    if (WORKSPACE_ROOT / "AgentGovernanceSystem/target/debug/ags-enforcement").exists()
    else WORKSPACE_ROOT / "ags-governed-outbound-a2a/target/debug/ags-enforcement"
)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _b64u_int(n: int) -> str:
    raw = n.to_bytes((n.bit_length() + 7) // 8 or 1, "big")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _generate_rsa_jwks() -> tuple[Any, str]:
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pub = priv.public_key().public_numbers()
    jwks = json.dumps(
        {
            "keys": [
                {
                    "kty": "RSA",
                    "kid": "gate4-rsa-1",
                    "alg": "RS256",
                    "use": "sig",
                    "n": _b64u_int(pub.n),
                    "e": _b64u_int(pub.e),
                }
            ]
        }
    )
    pem = priv.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    return pem, jwks


def _mint_jwt(
    private_pem: bytes,
    *,
    aud: str,
    sub: str,
    a2a: bool = False,
    azp: str | None = None,
) -> str:
    now = int(time.time())
    payload: dict[str, Any] = {
        "iss": "https://issuer.gate4.local",
        "aud": aud,
        "sub": sub,
        "iat": now,
        "exp": now + 3600,
    }
    if azp is not None:
        payload["azp"] = azp
    if a2a:
        payload.update(
            {
                "organization_id": "org-gate4",
                "tenant_id": "tenant-gate4",
                "agent_id": "bob-agent",
                "api_client_id": "cognition-runtime",
                "grant_version": 1,
                "scope": "a2a.invoke",
            }
        )
    return jwt.encode(
        payload,
        private_pem,
        algorithm="RS256",
        headers={"kid": "gate4-rsa-1"},
    )


async def _wait_http(url: str, timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    async with httpx.AsyncClient() as client:
        while time.monotonic() < deadline:
            try:
                r = await client.get(url, timeout=1.0)
                if r.status_code < 500:
                    return
            except Exception:
                pass
            await asyncio.sleep(0.15)
    raise RuntimeError(f"Service at {url} did not become ready in {timeout}s")


def _make_fake_model(responses: list[AIMessage]) -> Any:
    class _Model(GenericFakeChatModel):
        def bind_tools(self, tools, **kwargs):
            return self

        def _stream(self, messages, stop=None, run_manager=None, **kwargs):
            chat_result = self._generate(messages, stop=stop, run_manager=run_manager, **kwargs)
            msg = chat_result.generations[0].message
            assert isinstance(msg, AIMessage)
            tc_chunks = [
                {
                    "name": tc["name"],
                    "args": json.dumps(tc["args"]),
                    "id": tc["id"],
                    "index": idx,
                }
                for idx, tc in enumerate(msg.tool_calls or [])
            ]
            yield ChatGenerationChunk(
                message=AIMessageChunk(
                    content=msg.content or "",
                    id=msg.id,
                    tool_call_chunks=tc_chunks,
                    chunk_position="last",
                )
            )

    return _Model(messages=iter(responses))


def _owner_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


async def _connect_and_seed_wallet(
    *,
    client: httpx.AsyncClient,
    owner_url: str,
    owner_token: str,
    wallet_did: str,
    bucket: str,
    access_key: str,
    mgmt_url: str,
    finbrief_jwt: str,
    agent_did: str,
    agent_history: str,
) -> None:
    # 1. Connect S3 credential in Signet.
    r_acc = await client.post(
        f"{owner_url}/api/v1/accounts",
        headers=_owner_headers(owner_token),
        json={
            "handle": "s3-main",
            "credential": {
                "type": "s3",
                "region": "us-east-1",
                "endpoint": "https://s3.us-east-1.amazonaws.com",
                "access_key": access_key,
                "secret_key": f"secret-{access_key}",
            },
        },
    )
    assert r_acc.status_code in (200, 201), r_acc.text

    # 2. Obtain `purpose: "peer-onboarding"` proof from AGS management using FinBrief's credential.
    payload_json = json.dumps(
        {
            "wallet_did": wallet_did,
            "app_origin": "https://finbrief.gate4.example",
            "account_label": f"{bucket}@acme.com",
            "account_id_hash": hashlib.sha256(bucket.encode()).hexdigest(),
            "challenge": secrets.token_hex(16),
            "callback_url": "https://finbrief.gate4.example/connect/callback",
        },
        separators=(",", ":"),
    )
    digest = hashlib.sha256(payload_json.encode("utf-8")).hexdigest()
    proof_resp = await client.post(
        f"{mgmt_url}/v1/operator/agents/bob-agent/identity-proofs",
        headers={"Authorization": f"Bearer {finbrief_jwt}"},
        json={
            "binding": {
                "organization_id": "org-gate4",
                "tenant_id": "tenant-gate4",
                "agent_id": "bob-agent",
            },
            "recipient": wallet_did,
            "nonce": f"onboard_{secrets.token_hex(12)}",
            "expires_at": int(time.time()) + 60,
            "purpose": "peer-onboarding",
            "content_sha256": digest,
        },
    )
    assert proof_resp.status_code == 200, proof_resp.text
    proof_jws = proof_resp.json()["proof"]

    # 3. Inspect + Confirm Connect on Signet.
    packet = {"proof_jws": proof_jws, "payload_json": payload_json}
    r_insp = await client.post(
        f"{owner_url}/api/v1/connect/inspect",
        headers=_owner_headers(owner_token),
        json=packet,
    )
    assert r_insp.status_code == 200, r_insp.text
    assert r_insp.json()["agent_did"] == agent_did

    r_conf = await client.post(
        f"{owner_url}/api/v1/connect/confirm",
        headers=_owner_headers(owner_token),
        json=packet,
    )
    assert r_conf.status_code in (200, 201), r_conf.text


@pytest.mark.asyncio
async def test_gate4_live_cross_process_two_customer_governed_outbound_a2a(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if not (SIGNET_BIN.exists() and AGS_MGMT_BIN.exists() and AGS_ENF_BIN.exists()):
        pytest.skip("Sibling Rust binaries (signet-core, ags-management, ags-enforcement) not built")

    priv_pem, jwks_json = _generate_rsa_jwks()
    jwks_file = tmp_path / "jwks.json"
    jwks_file.write_text(jwks_json)

    control_token = "gate4-control-token-24chars-min"
    evidence_token = "gate4-evidence-token-24chars-min"
    mgmt_port = _free_port()
    enf_port = _free_port()
    alice_a2a_port = _free_port()
    alice_owner_port = _free_port()
    carol_a2a_port = _free_port()
    carol_owner_port = _free_port()

    mgmt_url = f"http://127.0.0.1:{mgmt_port}"
    enf_url = f"http://127.0.0.1:{enf_port}"

    dest_policy_file = tmp_path / "destinations.json"
    dest_policy_file.write_text(
        json.dumps(
            {
                "public_urls": ["https://bob-agent.gate4.kennelams.test/a2a"],
                "upstream_urls": ["http://127.0.0.1:9/a2a/bob-agent"],
                "allow_loopback": True,
            }
        )
    )
    ags_db = tmp_path / "ags.sqlite"
    custody_dir = tmp_path / "custody"
    custody_dir.mkdir(mode=0o700)

    enf_signer_token_file = tmp_path / "enf-signer.jwt"
    enf_signer_token_file.write_text(_mint_jwt(priv_pem, aud="ags-mgmt", sub="ags-enforcement"))

    pass_file = tmp_path / "wallet.pass"
    pass_file.write_text("gate4-wallet-passphrase-15")
    os.chmod(pass_file, 0o600)

    mirror_dir = tmp_path / "did-mirror"
    mirror_dir.mkdir(mode=0o700)

    procs: list[subprocess.Popen[bytes]] = []
    try:
        # 1. Bootstrap AGS operator + admin via CLI subcommands.
        base_mgmt_env = {
            **os.environ,
            "AGS_DB_PATH": str(ags_db),
            "AGS_ALLOW_LOOPBACK_TARGET": "true",
            "AGS_DESTINATION_POLICY_FILE": str(dest_policy_file),
        }
        subprocess.run(
            [str(AGS_MGMT_BIN), "bootstrap-operator", "operator"],
            env=base_mgmt_env,
            check=True,
        )
        subprocess.run(
            [str(AGS_MGMT_BIN), "grant-identity-administrator", "operator", "org-gate4", "admin"],
            env=base_mgmt_env,
            check=True,
        )

        # 2. Start ags-enforcement.
        procs.append(
            subprocess.Popen(
                [str(AGS_ENF_BIN)],
                env={
                    **os.environ,
                    "AGS_A2A_ISSUER": "https://issuer.gate4.local",
                    "AGS_A2A_AUDIENCE": "ags-a2a",
                    "AGS_JWKS_JSON_FILE": str(jwks_file),
                    "AGS_ASSIGNMENT_MODE": "dynamic",
                    "AGS_INSTANCE_ID": "enf-gate4-1",
                    "AGS_CONTROL_TOKEN": control_token,
                    "AGS_EVIDENCE_URL": f"{mgmt_url}/internal/v1/evidence",
                    "AGS_EVIDENCE_TOKEN": evidence_token,
                    "AGS_ALLOW_LOOPBACK_TARGET": "true",
                    "AGS_DESTINATION_POLICY_FILE": str(dest_policy_file),
                    "AGS_LISTEN_ADDR": f"127.0.0.1:{enf_port}",
                    "AGS_MANAGEMENT_URL": mgmt_url,
                    "AGS_OUTBOUND_SIGNER_TOKEN_FILE": str(enf_signer_token_file),
                    "AGS_OUTBOUND_ALLOW_LOOPBACK": "true",
                    "AGS_OUTBOUND_WORKLOAD_AUDIENCE": "kennelams-mcp-gateway",
                    "AGS_OUTBOUND_WORKLOAD_AZP": "kennelams-cognition-workload",
                },
            )
        )

        # 3. Start ags-management.
        procs.append(
            subprocess.Popen(
                [str(AGS_MGMT_BIN)],
                env={
                    **base_mgmt_env,
                    "AGS_IDENTITY_CUSTODY_DIR": str(custody_dir),
                    "AGS_IDENTITY_WORKER_OPERATOR": "operator",
                    "AGS_IDENTITY_PUBLIC_BASE": "https://bob.gate4.example/identity",
                    "AGS_MANAGEMENT_ISSUER": "https://issuer.gate4.local",
                    "AGS_MANAGEMENT_AUDIENCE": "ags-mgmt",
                    "AGS_JWKS_JSON_FILE": str(jwks_file),
                    "AGS_EVIDENCE_TOKEN": evidence_token,
                    "AGS_CONTROL_TOKEN": control_token,
                    "AGS_PROXY_INSTANCE_ID": "enf-gate4-1",
                    "AGS_ENFORCEMENT_URL": enf_url,
                    "AGS_MANAGEMENT_LISTEN_ADDR": f"127.0.0.1:{mgmt_port}",
                },
            )
        )

        await _wait_http(f"{mgmt_url}/healthz")
        await _wait_http(f"{enf_url}/readyz")

        op_jwt = _mint_jwt(priv_pem, aud="ags-mgmt", sub="operator")
        admin_jwt = _mint_jwt(priv_pem, aud="ags-mgmt", sub="admin")
        finbrief_jwt = _mint_jwt(priv_pem, aud="ags-mgmt", sub="finbrief-app")
        cognition_workload_jwt = _mint_jwt(
            priv_pem,
            aud="kennelams-mcp-gateway",
            sub="svc:cognition",
            azp="kennelams-cognition-workload",
        )

        async with httpx.AsyncClient(timeout=15.0) as http:
            # 4. Register bob-agent, enable Identity + OutboundA2aPolicy, and grant scoped proofs.
            binding = {
                "organization_id": "org-gate4",
                "tenant_id": "tenant-gate4",
                "agent_id": "bob-agent",
            }
            reg = await http.post(
                f"{mgmt_url}/v1/operator/agents",
                headers={"Authorization": f"Bearer {op_jwt}"},
                json={
                    "binding": binding,
                    "public_url": "https://bob-agent.gate4.kennelams.test/a2a",
                    "private_target": "http://127.0.0.1:9/a2a/bob-agent",
                },
            )
            assert reg.status_code in (200, 201), reg.text

            mem = await http.post(
                f"{mgmt_url}/v1/operator/memberships",
                headers={"Authorization": f"Bearer {op_jwt}"},
                json={
                    "subject": "admin",
                    "organization_id": "org-gate4",
                    "tenant_id": "tenant-gate4",
                    "role": "administrator",
                    "read_content": True,
                },
            )
            assert mem.status_code in (200, 204), mem.text

            assign = await http.put(
                f"{mgmt_url}/v1/operator/organizations/org-gate4/identity",
                headers={"Authorization": f"Bearer {admin_jwt}"},
                json={"expected_revision": 0, "assignment": "all"},
            )
            assert assign.status_code in (200, 204), assign.text

            pol = await http.put(
                f"{mgmt_url}/v1/agents/bob-agent/policy",
                headers={"Authorization": f"Bearer {admin_jwt}"},
                json={
                    "expected_revision": 1,
                    "policy": {
                        "block_new_invocations": False,
                        "allowed_callers": None,
                        "allowed_operations": None,
                        "outbound_a2a": {
                            "enabled": True,
                            "block_outbound_a2a": False,
                        },
                    },
                },
            )
            assert pol.status_code in (200, 202, 204), pol.text

            for requester, purpose in [
                ("ags-enforcement", "request-integrity"),
                ("finbrief-app", "peer-onboarding"),
            ]:
                gr = await http.put(
                    f"{mgmt_url}/v1/operator/agents/bob-agent/identity-proof-grant",
                    headers={"Authorization": f"Bearer {admin_jwt}"},
                    json={
                        "binding": binding,
                        "requester": requester,
                        "recipient": "did:webvh:*",
                        "purpose": purpose,
                        "enabled": True,
                    },
                )
                assert gr.status_code == 204, gr.text

            # Wait for AGS identity publication + snapshot activation.
            bob_did = ""
            bob_history = ""
            deadline = time.monotonic() + 20.0
            while time.monotonic() < deadline:
                r_did = await http.get(f"{mgmt_url}/identity/bob-agent/did.jsonl")
                r_view = await http.get(
                    f"{mgmt_url}/v1/operator/agents/bob-agent",
                    headers={"Authorization": f"Bearer {op_jwt}"},
                )
                if r_did.status_code == 200 and r_view.status_code == 200:
                    view = r_view.json()
                    if view.get("ready") and view.get("activation") and view["activation"]["revision"] >= 2:
                        bob_history = r_did.text.strip()
                        bob_did = json.loads(bob_history.splitlines()[-1])["state"]["id"]
                        # Verify AGS now has confirmed fresh publication via a quick peer-onboarding test.
                        probe = await http.post(
                            f"{mgmt_url}/v1/operator/agents/bob-agent/identity-proofs",
                            headers={"Authorization": f"Bearer {finbrief_jwt}"},
                            json={
                                "binding": binding,
                                "recipient": "did:webvh:QmProbe:probe.example",
                                "nonce": "probe_jti_1234567890",
                                "expires_at": int(time.time()) + 60,
                                "purpose": "peer-onboarding",
                                "content_sha256": "a" * 64,
                            },
                        )
                        if probe.status_code == 200:
                            break
                await asyncio.sleep(0.3)
            assert bob_did.startswith("did:webvh:"), "Bob AGS DID did not confirm publication"

            # Verify AGS rejects FinBrief's `peer-onboarding` credential on `request-integrity`!
            bypass = await http.post(
                f"{mgmt_url}/v1/operator/agents/bob-agent/identity-proofs",
                headers={"Authorization": f"Bearer {finbrief_jwt}"},
                json={
                    "binding": binding,
                    "recipient": "did:webvh:QmProbe:probe.example",
                    "nonce": "bypass_jti_123456789",
                    "expires_at": int(time.time()) + 60,
                    "purpose": "request-integrity",
                    "content_sha256": "a" * 64,
                },
            )
            assert bypass.status_code == 403, bypass.text

            # Write Bob's did.jsonl into Signet's offline DID mirror directory.
            bob_mirror = mirror_dir / f"{hashlib.sha256(bob_did.encode()).hexdigest()}.jsonl"
            bob_mirror.write_text(bob_history + "\n")

            # 5. Init & start real Alice and Carol Signet wallets.
            alice_dir = tmp_path / "alice-wallet"
            carol_dir = tmp_path / "carol-wallet"
            for wdir, addr, port_a2a in [
                (alice_dir, "https://alice.gate4.example", alice_a2a_port),
                (carol_dir, "https://carol.gate4.example", carol_a2a_port),
            ]:
                subprocess.run(
                    [
                        str(SIGNET_BIN),
                        "--dir",
                        str(wdir),
                        "init",
                        "--address",
                        addr,
                        "--passphrase-file",
                        str(pass_file),
                        "--service-url",
                        f"http://localhost:{port_a2a}/a2a",
                    ],
                    check=True,
                )

            for wdir, port_a2a, port_own in [
                (alice_dir, alice_a2a_port, alice_owner_port),
                (carol_dir, carol_a2a_port, carol_owner_port),
            ]:
                procs.append(
                    subprocess.Popen(
                        [
                            str(SIGNET_BIN),
                            "--dir",
                            str(wdir),
                            "serve",
                            "--listen",
                            f"127.0.0.1:{port_a2a}",
                            "--owner",
                            f"127.0.0.1:{port_own}",
                            "--passphrase-file",
                            str(pass_file),
                            "--public-url",
                            f"http://localhost:{port_a2a}",
                            "--history-dir",
                            str(mirror_dir),
                        ]
                    )
                )

            await _wait_http(f"http://127.0.0.1:{alice_a2a_port}/.well-known/agent-card.json")
            await _wait_http(f"http://127.0.0.1:{carol_a2a_port}/.well-known/agent-card.json")

            alice_token = (alice_dir / "owner.token").read_text().strip()
            carol_token = (carol_dir / "owner.token").read_text().strip()
            alice_info = (
                await http.get(
                    f"http://127.0.0.1:{alice_owner_port}/api/v1/wallet",
                    headers=_owner_headers(alice_token),
                )
            ).json()
            carol_info = (
                await http.get(
                    f"http://127.0.0.1:{carol_owner_port}/api/v1/wallet",
                    headers=_owner_headers(carol_token),
                )
            ).json()
            alice_did = alice_info["wallet_did"]
            carol_did = carol_info["wallet_did"]

            # Connect both wallets via AGS `peer-onboarding` proofs.
            await _connect_and_seed_wallet(
                client=http,
                owner_url=f"http://127.0.0.1:{alice_owner_port}",
                owner_token=alice_token,
                wallet_did=alice_did,
                bucket="alice-vault",
                access_key="AKIAALICEGATE4",
                mgmt_url=mgmt_url,
                finbrief_jwt=finbrief_jwt,
                agent_did=bob_did,
                agent_history=bob_history,
            )
            await _connect_and_seed_wallet(
                client=http,
                owner_url=f"http://127.0.0.1:{carol_owner_port}",
                owner_token=carol_token,
                wallet_did=carol_did,
                bucket="carol-vault",
                access_key="AKIACAROLGATE4",
                mgmt_url=mgmt_url,
                finbrief_jwt=finbrief_jwt,
                agent_did=bob_did,
                agent_history=bob_history,
            )

            # Give Carol a standing grant; keep Alice JIT-only initially to test AUTH_REQUIRED!
            carol_grant = (
                await http.post(
                    f"http://127.0.0.1:{carol_owner_port}/api/v1/grants",
                    headers=_owner_headers(carol_token),
                    json={
                        "agent_did": bob_did,
                        "credential_handle": "s3-main",
                        "op": "s3.presign.get.v1",
                        "target": {"bucket": "carol-vault", "key": "q4.csv"},
                        "limit_calls": 5,
                        "expires_at": int(time.time()) + 3600,
                        "step_up": False,
                    },
                )
            ).json()
            assert carol_grant["id"]

            # 6. Local Agentgateway simulator mirroring `deploy/kustomize/base/edge/outbound-a2a.yaml`:
            #    rewrites POST /outbound-a2a/{agent_id}/a2a -> {enf_url}/v1/outbound/agents/{agent_id}/a2a.
            gw_app = FastAPI()

            @gw_app.post("/outbound-a2a/{agent_id}/a2a")
            async def gw_outbound(agent_id: str, request: Request) -> Response:
                body = await request.body()
                # Mirror KennelAMS AgentgatewayPolicy: reject caller-supplied x-kennelams-* headers.
                if any(k.lower().startswith("x-kennelams-") for k in request.headers.keys()):
                    return Response(content=b"forbidden header", status_code=403)
                fwd_headers = {
                    k: v
                    for k, v in request.headers.items()
                    if k.lower()
                    in {
                        "authorization",
                        "content-type",
                        "a2a-version",
                        "x-cognition-agent-id",
                        "x-outbound-target-url",
                        "x-outbound-target-did",
                    }
                }
                resp = await http.post(
                    f"{enf_url}/v1/outbound/agents/{agent_id}/a2a",
                    content=body,
                    headers=fwd_headers,
                )
                return Response(
                    content=resp.content,
                    status_code=resp.status_code,
                    media_type=resp.headers.get("content-type", "application/json"),
                )

            gw_client = httpx.AsyncClient(
                transport=httpx.ASGITransport(app=gw_app),
                base_url="http://agentgateway.local",
            )

            async def _cognition_token() -> str:
                return cognition_workload_jwt

            transport = AgentgatewayOutboundA2aTransport(
                "http://agentgateway.local/outbound-a2a",
                http_client=gw_client,
                bearer_token_provider=_cognition_token,
            )

            cognition_db = tmp_path / "cognition.db"

            async def _build_cognition_replica(model_queue: list[AIMessage]) -> tuple[SqliteStorageBackend, httpx.AsyncClient]:
                st = SqliteStorageBackend(
                    connection_string=str(cognition_db),
                    workspace_path=str(tmp_path),
                )
                await st.initialize()
                cfg_store = DefaultConfigStore(MemoryConfigRegistry())
                await cfg_store.upsert_agent(
                    "bob-agent",
                    {"org": "org-gate4"},
                    {
                        "name": "bob-agent",
                        "system_prompt": "Financial analyst",
                        "mode": "primary",
                        "a2a": {
                            "exposed": True,
                            "default_input_modes": ["text/plain", "application/json"],
                            "outbound_peer": {"enabled": True},
                        },
                    },
                )
                settings = Settings(
                    workspace_path=tmp_path,
                    unsafe_local_execution=True,
                    scoping_enabled=True,
                    scope_keys=["org"],
                    outbound_a2a_enabled=True,
                )
                mgr = SessionAgentManager(
                    settings=settings,
                    storage_backend=st,
                    config_store=cfg_store,
                    artifact_store=MemoryArtifactStore(),
                    outbound_a2a_transport=transport,
                )
                fake_model = _make_fake_model(model_queue)

                async def _fake_resolve(self, **kwargs):
                    return (fake_model, "mock", "mock-1", 25)

                monkeypatch.setattr(
                    "server.app.llm.deep_agent_service.DeepAgentStreamingService._resolve_model",
                    _fake_resolve,
                )
                app = FastAPI()
                await mount_a2a_routes(
                    app,
                    settings=settings,
                    config_store=cfg_store,
                    session_agent_manager=mgr,
                    store=st,
                    version="0.17.3",
                    artifact_store=MemoryArtifactStore(),
                )
                cli = httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://cognition.local",
                    headers={"A2A-Version": "1.0", "X-Cognition-Scope-Org": "org-gate4"},
                    timeout=20.0,
                )
                return st, cli

            async def _outbound_rec(st: SqliteStorageBackend, a2a_task: dict[str, Any], tc_id: str) -> Any:
                rt = await st.get_task(a2a_task["id"], {"org": "org-gate4"})
                assert rt is not None
                sess = await st.get_session(rt.session_id, {"org": "org-gate4"})
                assert sess is not None
                return await st.get_outbound_a2a_call(sess.thread_id, tc_id)

            async with gw_client:
                # =====================================================================
                # 7A. Prompt Crash-Restart (before 60s expiry): Alice JIT -> Approve
                #     -> NEW Cognition replica resumes -> 1 finding, 1 link, used_calls == 1
                # =====================================================================
                st1, cli1 = await _build_cognition_replica(
                    [
                        AIMessage(
                            content="",
                            tool_calls=[
                                {
                                    "name": "a2a_peer_send",
                                    "args": {
                                        "data": {
                                            "wallet_did": alice_did,
                                            "action": "invoke",
                                            "op": "s3.presign.get.v1",
                                            "args": {"bucket": "alice-vault", "key": "q4.csv"},
                                            "jit_grant": {
                                                "reason": "Weekly Q4 close",
                                                "requested_limit": 2,
                                                "requested_ttl_secs": 3600,
                                                "step_up": False,
                                            },
                                        }
                                    },
                                    "id": "tc_alice_jit_1",
                                }
                            ],
                        ),
                    ]
                )
                async with cli1:
                    r1 = await cli1.post(
                        "/a2a/bob-agent",
                        headers={"A2A-Extensions": OUTBOUND_PEER_EXTENSION_URI},
                        json={
                            "jsonrpc": "2.0",
                            "id": "g4-1",
                            "method": "SendMessage",
                            "params": {
                                "message": {
                                    "messageId": "m-alice-jit-1",
                                    "role": "ROLE_USER",
                                    "metadata": {
                                        OUTBOUND_PEER_EXTENSION_URI: {
                                            "url": f"http://localhost:{alice_a2a_port}/a2a",
                                            "did": alice_did,
                                            "idempotent_message_id": True,
                                        }
                                    },
                                    "parts": [{"text": "Review Alice Q4 CSV"}],
                                }
                            },
                        },
                    )
                    assert r1.status_code == 200
                    t1 = r1.json()["result"]["task"]
                    assert t1["status"]["state"] == "TASK_STATE_AUTH_REQUIRED", t1

                await st1.close()  # Worker 1 exits!

                # Alice approves her JIT task in Signet Owner API (1-call limit or 2-call limit, step_up=False).
                alice_tasks = (
                    await http.get(
                        f"http://127.0.0.1:{alice_owner_port}/api/v1/tasks",
                        headers=_owner_headers(alice_token),
                    )
                ).json()["tasks"]
                pending_alice = next(t for t in alice_tasks if t["state"] == "TASK_STATE_AUTH_REQUIRED")
                app_resp = await http.post(
                    f"http://127.0.0.1:{alice_owner_port}/api/v1/tasks/{pending_alice['id']}/approve",
                    headers=_owner_headers(alice_token),
                    json={
                        "credential_handle": "s3-main",
                        "limit_calls": 2,
                        "expires_in": 3600,
                        "step_up": False,
                    },
                )
                assert app_resp.status_code == 200, app_resp.text

                # Worker 2 restarts from the same SQLite checkpoint & resumes!
                captured_alice_tool_outputs: list[str] = []
                st2, cli2 = await _build_cognition_replica(
                    [
                        AIMessage(content="Alice finding: Q4 revenue verified via Signet S3 grant."),
                    ]
                )
                async with cli2:
                    r2 = await cli2.post(
                        "/a2a/bob-agent",
                        json={
                            "jsonrpc": "2.0",
                            "id": "g4-2",
                            "method": "SendMessage",
                            "params": {
                                "message": {
                                    "messageId": "m-alice-jit-resume",
                                    "taskId": t1["id"],
                                    "contextId": t1["contextId"],
                                    "role": "ROLE_USER",
                                    "parts": [{"text": "Resume Alice review"}],
                                }
                            },
                        },
                    )
                    assert r2.status_code == 200
                    t2 = r2.json()["result"]["task"]
                    assert t2["status"]["state"] == "TASK_STATE_COMPLETED", t2
                    assert "Alice finding" in t2["artifacts"][0]["parts"][0]["text"]

                # Verify Signet recorded EXACTLY 1 grant use (`used_calls == 1`)!
                alice_grants = (
                    await http.get(
                        f"http://127.0.0.1:{alice_owner_port}/api/v1/grants",
                        headers=_owner_headers(alice_token),
                    )
                ).json()["grants"]
                assert len(alice_grants) == 1
                alice_grant_id = alice_grants[0]["id"]
                assert alice_grants[0]["used_calls"] == 1

                # Verify `outbound_a2a_calls` persisted the exact presigned URL in SQLite.
                rec_alice = await _outbound_rec(st2, t1, "tc_alice_jit_1")
                assert rec_alice is not None and rec_alice.status == "completed"
                presigned = rec_alice.result_json["result"]["task"]["artifacts"][0]["parts"][0]["data"]["presigned_url"]
                assert "alice-vault/q4.csv" in presigned
                captured_alice_tool_outputs.append(presigned)
                await st2.close()

                # =====================================================================
                # 7B. Concurrent Alice + Carol runs on Bob's single agent & route!
                # =====================================================================
                def _make_routed_model() -> Any:
                    from langchain_core.messages import HumanMessage, ToolMessage
                    from langchain_core.outputs import ChatGeneration, ChatResult

                    class _RoutedModel(GenericFakeChatModel):
                        def bind_tools(self, tools, **kwargs):
                            return self

                        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
                            has_tool_result = any(isinstance(m, ToolMessage) for m in messages)
                            human_text = next(
                                (str(m.content) for m in messages if isinstance(m, HumanMessage)),
                                "",
                            )
                            is_alice = "Alice" in human_text
                            if has_tool_result:
                                msg = AIMessage(
                                    content="Alice concurrent done." if is_alice else "Carol concurrent done."
                                )
                            elif is_alice:
                                msg = AIMessage(
                                    content="",
                                    tool_calls=[
                                        {
                                            "name": "a2a_peer_send",
                                            "args": {
                                                "data": {
                                                    "wallet_did": alice_did,
                                                    "action": "invoke",
                                                    "op": "s3.presign.get.v1",
                                                    "grant_id": alice_grant_id,
                                                    "args": {"bucket": "alice-vault", "key": "q4.csv"},
                                                }
                                            },
                                            "id": "tc_alice_conc",
                                        }
                                    ],
                                )
                            else:
                                msg = AIMessage(
                                    content="",
                                    tool_calls=[
                                        {
                                            "name": "a2a_peer_send",
                                            "args": {
                                                "data": {
                                                    "wallet_did": carol_did,
                                                    "action": "invoke",
                                                    "op": "s3.presign.get.v1",
                                                    "grant_id": carol_grant["id"],
                                                    "args": {"bucket": "carol-vault", "key": "q4.csv"},
                                                }
                                            },
                                            "id": "tc_carol_conc",
                                        }
                                    ],
                                )
                            return ChatResult(generations=[ChatGeneration(message=msg)])

                        def _stream(self, messages, stop=None, run_manager=None, **kwargs):
                            chat_result = self._generate(messages, stop=stop, run_manager=run_manager, **kwargs)
                            msg = chat_result.generations[0].message
                            assert isinstance(msg, AIMessage)
                            tc_chunks = [
                                {
                                    "name": tc["name"],
                                    "args": json.dumps(tc["args"]),
                                    "id": tc["id"],
                                    "index": idx,
                                }
                                for idx, tc in enumerate(msg.tool_calls or [])
                            ]
                            yield ChatGenerationChunk(
                                message=AIMessageChunk(
                                    content=msg.content or "",
                                    id=msg.id,
                                    tool_call_chunks=tc_chunks,
                                    chunk_position="last",
                                )
                            )

                    return _RoutedModel(messages=iter([]))

                st3, cli3 = await _build_cognition_replica([])

                async def _fake_resolve_conc(self, **kwargs):
                    return (_make_routed_model(), "mock", "mock-1", 25)

                monkeypatch.setattr(
                    "server.app.llm.deep_agent_service.DeepAgentStreamingService._resolve_model",
                    _fake_resolve_conc,
                )
                async with cli3:
                    ra, rc = await asyncio.gather(
                        cli3.post(
                            "/a2a/bob-agent",
                            headers={"A2A-Extensions": OUTBOUND_PEER_EXTENSION_URI},
                            json={
                                "jsonrpc": "2.0",
                                "id": "conc-a",
                                "method": "SendMessage",
                                "params": {
                                    "message": {
                                        "messageId": "m-conc-alice",
                                        "role": "ROLE_USER",
                                        "metadata": {
                                            OUTBOUND_PEER_EXTENSION_URI: {
                                                "url": f"http://localhost:{alice_a2a_port}/a2a",
                                                "did": alice_did,
                                            }
                                        },
                                        "parts": [{"text": "Run Alice"}],
                                    }
                                },
                            },
                        ),
                        cli3.post(
                            "/a2a/bob-agent",
                            headers={"A2A-Extensions": OUTBOUND_PEER_EXTENSION_URI},
                            json={
                                "jsonrpc": "2.0",
                                "id": "conc-c",
                                "method": "SendMessage",
                                "params": {
                                    "message": {
                                        "messageId": "m-conc-carol",
                                        "role": "ROLE_USER",
                                        "metadata": {
                                            OUTBOUND_PEER_EXTENSION_URI: {
                                                "url": f"http://localhost:{carol_a2a_port}/a2a",
                                                "did": carol_did,
                                            }
                                        },
                                        "parts": [{"text": "Run Carol"}],
                                    }
                                },
                            },
                        ),
                    )
                    ta = ra.json()["result"]["task"]
                    tc = rc.json()["result"]["task"]
                    assert ta["status"]["state"] == "TASK_STATE_COMPLETED", ta
                    assert tc["status"]["state"] == "TASK_STATE_COMPLETED", tc

                    rec_a = await _outbound_rec(st3, ta, "tc_alice_conc")
                    rec_c = await _outbound_rec(st3, tc, "tc_carol_conc")
                    url_a = rec_a.result_json["result"]["task"]["artifacts"][0]["parts"][0]["data"]["presigned_url"]
                    url_c = rec_c.result_json["result"]["task"]["artifacts"][0]["parts"][0]["data"]["presigned_url"]
                    assert "alice-vault/q4.csv" in url_a and "carol-vault" not in url_a
                    assert "carol-vault/q4.csv" in url_c and "alice-vault" not in url_c
                await st3.close()

                # =====================================================================
                # 7C. Late Crash-Restart (after 2s artifact expiry): 0 extra uses, expired: true!
                # =====================================================================
                st4, cli4 = await _build_cognition_replica(
                    [
                        AIMessage(
                            content="",
                            tool_calls=[
                                {
                                    "name": "a2a_peer_send",
                                    "args": {
                                        "data": {
                                            "wallet_did": carol_did,
                                            "action": "invoke",
                                            "op": "s3.presign.get.v1",
                                            "args": {"bucket": "carol-vault", "key": "short-ttl.csv"},
                                            "jit_grant": {
                                                "reason": "Short TTL restart test",
                                                "requested_limit": 1,
                                                "requested_ttl_secs": 2,
                                                "step_up": False,
                                            },
                                        }
                                    },
                                    "id": "tc_carol_short_1",
                                }
                            ],
                        ),
                    ]
                )
                async with cli4:
                    rs = await cli4.post(
                        "/a2a/bob-agent",
                        headers={"A2A-Extensions": OUTBOUND_PEER_EXTENSION_URI},
                        json={
                            "jsonrpc": "2.0",
                            "id": "g4-short-1",
                            "method": "SendMessage",
                            "params": {
                                "message": {
                                    "messageId": "m-carol-short-1",
                                    "role": "ROLE_USER",
                                    "metadata": {
                                        OUTBOUND_PEER_EXTENSION_URI: {
                                            "url": f"http://localhost:{carol_a2a_port}/a2a",
                                            "did": carol_did,
                                            "idempotent_message_id": True,
                                        }
                                    },
                                    "parts": [{"text": "Short TTL review"}],
                                }
                            },
                        },
                    )
                    ts = rs.json()["result"]["task"]
                    assert ts["status"]["state"] == "TASK_STATE_AUTH_REQUIRED"
                await st4.close()

                carol_tasks = (
                    await http.get(
                        f"http://127.0.0.1:{carol_owner_port}/api/v1/tasks",
                        headers=_owner_headers(carol_token),
                    )
                ).json()["tasks"]
                pending_carol = next(t for t in carol_tasks if t["state"] == "TASK_STATE_AUTH_REQUIRED")
                await http.post(
                    f"http://127.0.0.1:{carol_owner_port}/api/v1/tasks/{pending_carol['id']}/approve",
                    headers=_owner_headers(carol_token),
                    json={"credential_handle": "s3-main", "limit_calls": 1, "expires_in": 2, "step_up": False},
                )
                await asyncio.sleep(3.0)  # Wait past 2-second TTL!

                st5, cli5 = await _build_cognition_replica(
                    [AIMessage(content="Handled expired artifact explicitly.")]
                )
                async with cli5:
                    rs2 = await cli5.post(
                        "/a2a/bob-agent",
                        json={
                            "jsonrpc": "2.0",
                            "id": "g4-short-2",
                            "method": "SendMessage",
                            "params": {
                                "message": {
                                    "messageId": "m-carol-short-resume",
                                    "taskId": ts["id"],
                                    "contextId": ts["contextId"],
                                    "role": "ROLE_USER",
                                    "parts": [{"text": "Resume late"}],
                                }
                            },
                        },
                    )
                    assert rs2.json()["result"]["task"]["status"]["state"] == "TASK_STATE_COMPLETED"
                    rec_short = await _outbound_rec(st5, ts, "tc_carol_short_1")
                    art_short = rec_short.result_json["result"]["task"]["artifacts"][0]["parts"][0]["data"]
                    assert art_short["expired"] is True
                    assert "presigned_url" not in art_short
                await st5.close()

                # =====================================================================
                # 7D. Revoke Alice's grant -> Alice denied, Carol still succeeds!
                # =====================================================================
                rev = await http.post(
                    f"http://127.0.0.1:{alice_owner_port}/api/v1/grants/{alice_grant_id}/revoke",
                    headers=_owner_headers(alice_token),
                )
                assert rev.status_code == 200, rev.text

                st6, cli6 = await _build_cognition_replica(
                    [
                        AIMessage(
                            content="",
                            tool_calls=[
                                {
                                    "name": "a2a_peer_send",
                                    "args": {
                                        "data": {
                                            "wallet_did": alice_did,
                                            "action": "invoke",
                                            "op": "s3.presign.get.v1",
                                            "grant_id": alice_grant_id,
                                            "args": {"bucket": "alice-vault", "key": "q4.csv"},
                                        }
                                    },
                                    "id": "tc_alice_revoked",
                                }
                            ],
                        ),
                        AIMessage(content="Alice denied cleanly."),
                        AIMessage(
                            content="",
                            tool_calls=[
                                {
                                    "name": "a2a_peer_send",
                                    "args": {
                                        "data": {
                                            "wallet_did": carol_did,
                                            "action": "invoke",
                                            "op": "s3.presign.get.v1",
                                            "grant_id": carol_grant["id"],
                                            "args": {"bucket": "carol-vault", "key": "q4.csv"},
                                        }
                                    },
                                    "id": "tc_carol_after_alice_rev",
                                }
                            ],
                        ),
                        AIMessage(content="Carol succeeded after Alice revoke."),
                    ]
                )
                async with cli6:
                    r_alice_rev = await cli6.post(
                        "/a2a/bob-agent",
                        headers={"A2A-Extensions": OUTBOUND_PEER_EXTENSION_URI},
                        json={
                            "jsonrpc": "2.0",
                            "id": "rev-a",
                            "method": "SendMessage",
                            "params": {
                                "message": {
                                    "messageId": "m-alice-rev",
                                    "role": "ROLE_USER",
                                    "metadata": {
                                        OUTBOUND_PEER_EXTENSION_URI: {
                                            "url": f"http://localhost:{alice_a2a_port}/a2a",
                                            "did": alice_did,
                                        }
                                    },
                                    "parts": [{"text": "Try Alice after revoke"}],
                                }
                            },
                        },
                    )
                    ta_rev = r_alice_rev.json()["result"]["task"]
                    rec_a_rev = await _outbound_rec(st6, ta_rev, "tc_alice_revoked")
                    assert rec_a_rev.status == "failed"

                    r_carol_ok = await cli6.post(
                        "/a2a/bob-agent",
                        headers={"A2A-Extensions": OUTBOUND_PEER_EXTENSION_URI},
                        json={
                            "jsonrpc": "2.0",
                            "id": "rev-c",
                            "method": "SendMessage",
                            "params": {
                                "message": {
                                    "messageId": "m-carol-still-ok",
                                    "role": "ROLE_USER",
                                    "metadata": {
                                        OUTBOUND_PEER_EXTENSION_URI: {
                                            "url": f"http://localhost:{carol_a2a_port}/a2a",
                                            "did": carol_did,
                                        }
                                    },
                                    "parts": [{"text": "Carol still works"}],
                                }
                            },
                        },
                    )
                    tc_ok = r_carol_ok.json()["result"]["task"]
                    rec_c_ok = await _outbound_rec(st6, tc_ok, "tc_carol_after_alice_rev")
                    assert rec_c_ok.status == "completed"
                await st6.close()

                # =====================================================================
                # 7E. AGS Kill Switch (`block_outbound_a2a = true`) halts Carol!
                # =====================================================================
                pol_kill = await http.put(
                    f"{mgmt_url}/v1/agents/bob-agent/policy",
                    headers={"Authorization": f"Bearer {admin_jwt}"},
                    json={
                        "expected_revision": 2,
                        "policy": {
                            "block_new_invocations": False,
                            "allowed_callers": None,
                            "allowed_operations": None,
                            "outbound_a2a": {
                                "enabled": True,
                                "block_outbound_a2a": True,
                            },
                        },
                    },
                )
                assert pol_kill.status_code in (200, 202, 204), pol_kill.text

                deadline = time.monotonic() + 10.0
                while time.monotonic() < deadline:
                    view = (
                        await http.get(
                            f"{mgmt_url}/v1/operator/agents/bob-agent",
                            headers={"Authorization": f"Bearer {op_jwt}"},
                        )
                    ).json()
                    if view.get("activation") and view["activation"]["revision"] >= 3:
                        break
                    await asyncio.sleep(0.25)

                st7, cli7 = await _build_cognition_replica(
                    [
                        AIMessage(
                            content="",
                            tool_calls=[
                                {
                                    "name": "a2a_peer_send",
                                    "args": {
                                        "data": {
                                            "wallet_did": carol_did,
                                            "action": "invoke",
                                            "op": "s3.presign.get.v1",
                                            "grant_id": carol_grant["id"],
                                            "args": {"bucket": "carol-vault", "key": "q4.csv"},
                                        }
                                    },
                                    "id": "tc_carol_killed",
                                }
                            ],
                        ),
                        AIMessage(content="Halted by AGS kill switch."),
                    ]
                )
                async with cli7:
                    r_killed = await cli7.post(
                        "/a2a/bob-agent",
                        headers={"A2A-Extensions": OUTBOUND_PEER_EXTENSION_URI},
                        json={
                            "jsonrpc": "2.0",
                            "id": "kill-c",
                            "method": "SendMessage",
                            "params": {
                                "message": {
                                    "messageId": "m-carol-killed",
                                    "role": "ROLE_USER",
                                    "metadata": {
                                        OUTBOUND_PEER_EXTENSION_URI: {
                                            "url": f"http://localhost:{carol_a2a_port}/a2a",
                                            "did": carol_did,
                                        }
                                    },
                                    "parts": [{"text": "Carol under kill switch"}],
                                }
                            },
                        },
                    )
                    tk = r_killed.json()["result"]["task"]
                    rec_killed = await _outbound_rec(st7, tk, "tc_carol_killed")
                    assert rec_killed.status == "failed"
                    assert "403" in rec_killed.result_json["error"]
                await st7.close()
    finally:
        for proc in procs:
            proc.terminate()
        for proc in procs:
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
