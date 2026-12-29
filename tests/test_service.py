from __future__ import annotations

import base64
import json

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.policy import PolicyError
from app.service import FetchResult, SentinelService
from tests.test_policy import ASSET, PAYER, PAY_TO, URL, config, requirement


def header_for(req):
    raw = {
        "x402Version": 2,
        "resource": {"url": URL, "description": "test", "mimeType": ""},
        "accepts": [req.to_dict()],
    }
    return base64.b64encode(json.dumps(raw).encode()).decode()


class FakeSidecar:
    def __init__(self):
        self.calls = []

    def run(self, **kwargs):
        self.calls.append(kwargs)
        if kwargs["mode"] == "build-only":
            return {"result": {
                "mode": "build-only", "broadcast": False, "paymentSubmitted": False,
                "outputPath": str(kwargs["output_file"]), "accepted": {},
            }}
        tx = "a" * 64
        return {"result": {
            "mode": "pay", "confirmed": True, "status": 200, "body": "ok",
            "transactionHash": tx,
            "horizonTransactionUrl": f"https://horizon-testnet.stellar.org/transactions/{tx}",
            "usageRecorded": True,
        }}


def make_service(tmp_path, req=None, cfg=None):
    req = req or requirement()
    cfg = cfg or config()
    policy_path = tmp_path / "policy.json"
    policy_path.write_text(json.dumps(cfg), encoding="utf-8")
    sidecar = FakeSidecar()
    service = SentinelService(
        tmp_path, policy_file=policy_path, db_path=tmp_path / "ledger.db",
        usage_file=tmp_path / "usage.json", payer_public_key=PAYER,
        fetcher=lambda url: FetchResult(402, {"payment-required": header_for(req)}, ""),
        sidecar=sidecar,
    )
    return service, sidecar


def test_dry_run_never_calls_signer(tmp_path):
    service, sidecar = make_service(tmp_path)
    result = service.process(URL, agent_id="a", mode="dry-run")
    assert result["status"] == "allowed_dry_run"
    assert result["broadcast"] is False
    assert sidecar.calls == []


def test_above_threshold_queues_and_approval_is_build_only(tmp_path):
    service, sidecar = make_service(tmp_path, requirement("100001"))
    result = service.process(URL, agent_id="a", mode="pay", confirm_testnet=True)
    assert result["status"] == "pending_approval"
    assert result["build_only"] is True
    assert result["broadcast"] is False
    assert sidecar.calls == []
    queue_id = result["queue_id"]
    approved = service.approve_queue(queue_id, confirm_human=True)
    assert approved["status"] == "built_pending_approval"
    assert approved["broadcast"] is False
    assert sidecar.calls[0]["mode"] == "build-only"
    assert service.ledger.get_queue(queue_id)["status"] == "built_pending_approval"


def test_payment_requires_confirmation_and_records_confirmed_spend(tmp_path):
    service, sidecar = make_service(tmp_path)
    with pytest.raises(PolicyError):
        service.process(URL, agent_id="a", mode="pay", confirm_testnet=False)
    assert sidecar.calls == []
    result = service.process(URL, agent_id="a", mode="pay", confirm_testnet=True)
    assert result["status"] == "paid"
    assert result["broadcast"] is True
    assert result["transaction_hash"] == "a" * 64
    assert sidecar.calls[0]["confirm_testnet"] is True
    assert service.ledger.rolling_spend("a", ASSET, window_seconds=86400) == 100000


def test_hard_denial_and_non_402_do_not_call_signer(tmp_path):
    bad = requirement(payTo="GAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA")
    service, sidecar = make_service(tmp_path, bad)
    result = service.process(URL, agent_id="a", mode="pay", confirm_testnet=True)
    assert result["status"] == "denied"
    assert sidecar.calls == []

    service.fetcher = lambda url: FetchResult(200, {}, "public")
    result = service.process(URL, agent_id="a", mode="pay", confirm_testnet=True)
    assert result["kind"] == "http"
    assert result["broadcast"] is False
    assert sidecar.calls == []


def test_revocation_is_enforced_by_service(tmp_path):
    service, sidecar = make_service(tmp_path)
    service.revoke("a")
    result = service.process(URL, agent_id="a", mode="dry-run")
    assert result["status"] == "denied"
    assert sidecar.calls == []


def test_approval_rechecks_policy_and_never_marks_denied_item_built(tmp_path):
    service, sidecar = make_service(tmp_path, requirement("100001"))
    queued = service.process(URL, agent_id="a", mode="pay", confirm_testnet=True)
    queue_id = queued["queue_id"]
    service.revoke("a")
    approved = service.approve_queue(queue_id, confirm_human=True)
    assert approved["status"] == "denied"
    assert approved["broadcast"] is False
    assert service.ledger.get_queue(queue_id)["status"] == "denied"
    assert sidecar.calls == []


def test_fastapi_health_and_dry_run_endpoint(tmp_path):
    service, _ = make_service(tmp_path)
    client = TestClient(create_app(service))
    assert client.get("/health").json()["network"] == "stellar:testnet"
    response = client.post("/api/v1/fetch", json={"url": URL, "agent_id": "a", "mode": "dry-run"})
    assert response.status_code == 200
    assert response.json()["status"] == "allowed_dry_run"
    assert client.get("/api/v1/audit").status_code == 200
