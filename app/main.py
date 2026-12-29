"""FastAPI proxy and minimal local dashboard for Sentinel402."""
from __future__ import annotations

import hmac
import os
import re
from pathlib import Path
from typing import Literal

import httpx
from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from .policy import PolicyError
from .service import SentinelService
from .sidecar import SidecarError


ROOT = Path(__file__).resolve().parent.parent
TX_HASH = re.compile(r"^[0-9a-fA-F]{64}$")


class FetchRequest(BaseModel):
    url: str = Field(min_length=8, max_length=2048)
    agent_id: str = Field(default="local", min_length=1, max_length=128)
    mode: Literal["dry-run", "pay", "build-only"] = "dry-run"
    confirm_testnet: bool = False


class ApprovalRequest(BaseModel):
    confirm_human: bool = False


class AgentRequest(BaseModel):
    agent_id: str = Field(min_length=1, max_length=128)
    confirm: bool = False


def create_app(service: SentinelService | None = None) -> FastAPI:
    app = FastAPI(
        title="Sentinel402",
        version="0.1.0",
        description="Policy-enforced x402 spending guard for Stellar Testnet",
    )
    app.state.service = service or SentinelService(ROOT)

    def svc() -> SentinelService:
        return app.state.service

    def approval_allowed(token: str | None) -> None:
        expected = os.environ.get("SENTINEL_APPROVAL_TOKEN", "")
        if expected and (token is None or not hmac.compare_digest(token, expected)):
            raise HTTPException(status_code=401, detail="invalid approval token")

    def errors(fn):
        try:
            return fn()
        except PolicyError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except SidecarError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=500, detail=type(exc).__name__) from exc

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return """<!doctype html><html><head><title>Sentinel402</title></head><body>
        <h1>Sentinel402</h1><p>Policy-enforced spending guard — Stellar Testnet only.</p>
        <pre>agent --&gt; policy engine --&gt; allow / queue / deny
                         |             |
                         |             +-- build-only draft in secrets/
                         +-- confirmed Testnet payment --&gt; SQLite audit + Horizon tx</pre>
        <ul><li><a href="/docs">OpenAPI docs</a></li>
        <li><a href="/api/v1/policy/status">Policy status</a></li>
        <li><a href="/api/v1/queue">Approval queue</a></li>
        <li><a href="/api/v1/audit">Audit trail</a></li></ul>
        <p>Default mode is dry-run. Payment requires explicit Testnet confirmation.</p>
        </body></html>"""

    @app.get("/health")
    def health() -> dict:
        return {"ok": True, "service": "Sentinel402", "network": "stellar:testnet"}

    @app.get("/api/v1/policy/status")
    def policy_status(agent_id: str = Query(default="local", max_length=128)) -> dict:
        return errors(lambda: svc().status(agent_id))

    @app.get("/api/v1/policy/config")
    def policy_config() -> dict:
        public = dict(svc().config)
        return public

    @app.post("/api/v1/fetch")
    def fetch(request: FetchRequest) -> dict:
        return errors(lambda: svc().process(
            request.url, agent_id=request.agent_id, mode=request.mode,
            confirm_testnet=request.confirm_testnet,
        ))

    @app.get("/api/v1/audit")
    def audit(limit: int = Query(default=50, ge=1, le=500)) -> dict:
        return {"events": svc().ledger.recent_events(limit)}

    @app.get("/api/v1/queue")
    def queue(limit: int = Query(default=50, ge=1, le=500)) -> dict:
        return {"items": svc().ledger.list_queue(limit)}

    @app.get("/api/v1/queue/{queue_id}")
    def queue_item(queue_id: str) -> dict:
        item = svc().ledger.get_queue(queue_id)
        if item is None:
            raise HTTPException(status_code=404, detail="queue item not found")
        return item

    @app.post("/api/v1/queue/{queue_id}/approve")
    def approve(queue_id: str, request: ApprovalRequest, x_approval_token: str | None = Header(default=None)) -> dict:
        approval_allowed(x_approval_token)
        return errors(lambda: svc().approve_queue(queue_id, confirm_human=request.confirm_human))

    @app.post("/api/v1/policy/revoke")
    def revoke(request: AgentRequest, x_approval_token: str | None = Header(default=None)) -> dict:
        approval_allowed(x_approval_token)
        if not request.confirm:
            raise HTTPException(status_code=400, detail="confirmation required")
        return errors(lambda: svc().revoke(request.agent_id))

    @app.post("/api/v1/policy/unrevoke")
    def unrevoke(request: AgentRequest, x_approval_token: str | None = Header(default=None)) -> dict:
        approval_allowed(x_approval_token)
        if not request.confirm:
            raise HTTPException(status_code=400, detail="confirmation required")
        return errors(lambda: svc().unrevoke(request.agent_id))

    @app.get("/api/v1/verify/{tx_hash}")
    def verify(tx_hash: str) -> dict:
        if not TX_HASH.fullmatch(tx_hash):
            raise HTTPException(status_code=400, detail="invalid transaction hash")
        url = f"https://horizon-testnet.stellar.org/transactions/{tx_hash.lower()}"
        try:
            with httpx.Client(follow_redirects=False, timeout=20.0) as client:
                response = client.get(url)
            if response.status_code != 200:
                raise HTTPException(status_code=502, detail="Horizon verification failed")
            return {"url": url, "transaction": response.json()}
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=502, detail=type(exc).__name__) from exc

    return app


app = create_app()
