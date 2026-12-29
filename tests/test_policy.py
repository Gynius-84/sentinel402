from __future__ import annotations

import base64
import json
from datetime import datetime, timezone

import pytest

from app.ledger import Ledger
from app.policy import (
    PaymentRequirement, PolicyEngine, PolicyError, decode_payment_required,
    load_policy, validate_url,
)


PAY_TO = "GCHEI4PQEFJOA27MNZRPQNLGURS6KASW76X5UZCUZIXCOJLKXYCXOR2W"
ASSET = "CBIELTK6YBZJU5UP2WWQEUCYKLPU6AUNZ2BQ4WWFEIE3USCIHMXQDAMA"
URL = "https://stellar.org/x402-demo/api/protected/testnet"
PAYER = "GC2GSDKSDQDV24PAFMQAJ6QAQMXURNAD2S4XBM2ZPVX7TXHVH5WPPECD"


def config(**overrides):
    value = {
        "network": "stellar:testnet",
        "scheme": "exact",
        "allowed_url_prefixes": ["https://stellar.org/x402-demo/"],
        "allowed_pay_to": [PAY_TO],
        "allowed_assets": [ASSET],
        "max_per_transaction_atomic": "1000000",
        "auto_approve_max_atomic": "100000",
        "max_hourly_atomic": "1000000",
        "max_daily_atomic": "5000000",
        "require_sep41_preflight": False,
        "require_allowance": False,
        "allow_testnet_payments": True,
        "revoked": False,
        "revoked_pay_to": [],
    }
    value.update(overrides)
    return value


def requirement(amount="100000", **overrides):
    value = {
        "scheme": "exact", "network": "stellar:testnet", "amount": amount,
        "asset": ASSET, "payTo": PAY_TO, "maxTimeoutSeconds": 300, "extra": {},
    }
    value.update(overrides)
    return PaymentRequirement.from_dict(value)


def engine(tmp_path, cfg=None, preflight=None):
    return PolicyEngine(cfg or config(), Ledger(tmp_path / "test.db"), preflight)


def test_exact_threshold_is_allowed_without_approval(tmp_path):
    decision = engine(tmp_path).evaluate(requirement(), agent_id="a", url=URL, payer=PAYER)
    assert decision.allowed is True
    assert decision.queue is False
    assert decision.hard_denied is False
    assert decision.amount_atomic == 100000


def test_above_threshold_is_queue_not_hard_denial(tmp_path):
    decision = engine(tmp_path).evaluate(requirement("100001"), agent_id="a", url=URL, payer=PAYER)
    assert decision.allowed is False
    assert decision.queue is True
    assert decision.hard_denied is False
    assert "above_auto_approve_threshold" in decision.reasons


def test_hard_cap_and_allowlists_fail_closed(tmp_path):
    eng = engine(tmp_path)
    assert eng.evaluate(requirement("1000001"), agent_id="a", url=URL, payer=PAYER).hard_denied
    assert eng.evaluate(requirement(payTo="GAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"), agent_id="a", url=URL, payer=PAYER).hard_denied
    assert eng.evaluate(requirement(asset="CAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"), agent_id="a", url=URL, payer=PAYER).hard_denied
    assert eng.evaluate(requirement(network="stellar:pubnet"), agent_id="a", url=URL, payer=PAYER).hard_denied
    assert eng.evaluate(requirement(scheme="upto"), agent_id="a", url=URL, payer=PAYER).hard_denied


def test_rolling_budget_uses_confirmed_atomic_spend(tmp_path):
    cfg = config(max_hourly_atomic="100000", max_daily_atomic="100000")
    eng = engine(tmp_path, cfg)
    eng.ledger.add_event("a", "payment_confirmed", asset=ASSET, amount_atomic="90000")
    decision = eng.evaluate(requirement("20000"), agent_id="a", url=URL, payer=PAYER)
    assert decision.hard_denied is True
    assert "hourly_budget_exceeded" in decision.reasons
    assert "daily_budget_exceeded" in decision.reasons


def test_rolling_budget_is_global_across_agent_labels(tmp_path):
    cfg = config(max_hourly_atomic="100000", max_daily_atomic="100000")
    eng = engine(tmp_path, cfg)
    eng.ledger.add_event("agent-a", "payment_confirmed", asset=ASSET, amount_atomic="90000")
    decision = eng.evaluate(requirement("20000"), agent_id="agent-b", url=URL, payer=PAYER)
    assert decision.hard_denied is True
    assert "hourly_budget_exceeded" in decision.reasons
    assert "daily_budget_exceeded" in decision.reasons


def test_revocation_blocks_and_unrevocation_restores(tmp_path):
    eng = engine(tmp_path)
    eng.ledger.revoke("a")
    assert eng.evaluate(requirement(), agent_id="a", url=URL, payer=PAYER).hard_denied
    eng.ledger.unrevoke("a")
    assert eng.evaluate(requirement(), agent_id="a", url=URL, payer=PAYER).allowed


def test_url_validation_rejects_userinfo_and_unlisted_origin(tmp_path):
    cfg = config()
    with pytest.raises(PolicyError):
        validate_url("https://user@stellar.org/x402-demo/api/protected/testnet", cfg)
    with pytest.raises(PolicyError):
        validate_url("https://example.com/x402-demo/api/protected/testnet", cfg)
    with pytest.raises(PolicyError):
        validate_url("http://stellar.org/x402-demo/api/protected/testnet", cfg)


def test_payment_required_decoding_and_validation():
    raw = {"x402Version": 2, "accepts": [{"scheme": "exact"}]}
    header = base64.b64encode(json.dumps(raw).encode()).decode()
    assert decode_payment_required(header)["x402Version"] == 2
    with pytest.raises(PolicyError):
        decode_payment_required("not-base64!")
    with pytest.raises(PolicyError):
        decode_payment_required(base64.b64encode(b'{"x402Version":1,"accepts":[]}').decode())


def test_invalid_atomic_amounts_are_rejected():
    for amount in ("-1", "1.5", "abc", "", None, True):
        with pytest.raises(PolicyError):
            requirement(amount)


class FakePreflight:
    def __init__(self, result=None, error=None):
        self.result = result or {"ok": True, "decimals": 7, "allowance_atomic": "0"}
        self.error = error

    def check(self, requirement, *, payer, spender):
        if self.error:
            raise self.error
        return self.result


def test_preflight_is_fail_closed_and_allowance_can_be_required(tmp_path):
    cfg = config(require_sep41_preflight=True)
    eng = engine(tmp_path, cfg, FakePreflight(error=RuntimeError("offline")))
    decision = eng.evaluate(requirement(), agent_id="a", url=URL, payer=PAYER)
    assert decision.hard_denied is True
    assert any(reason.startswith("sep41_preflight_error") for reason in decision.reasons)

    cfg = config(require_sep41_preflight=True, require_allowance=True)
    eng = engine(tmp_path, cfg, FakePreflight({"ok": True, "allowance_atomic": "0"}))
    decision = eng.evaluate(requirement(), agent_id="a", url=URL, payer=PAYER)
    assert decision.hard_denied is True
    assert "allowance_insufficient" in decision.reasons


def test_default_policy_file_loads_testnet_only(tmp_path):
    path = tmp_path / "policy.json"
    path.write_text(json.dumps(config()), encoding="utf-8")
    assert load_policy(path)["network"] == "stellar:testnet"
    path.write_text(json.dumps(config(network="stellar:pubnet")), encoding="utf-8")
    with pytest.raises(PolicyError):
        load_policy(path)
