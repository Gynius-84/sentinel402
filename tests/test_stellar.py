from __future__ import annotations

import subprocess

import pytest

from app.policy import PaymentRequirement
from app.stellar import PreflightError, StellarPreflight
from tests.test_policy import ASSET, PAYER, PAY_TO, requirement


class FakePreflight(StellarPreflight):
    def __init__(self, allowance=0, require_allowance=False):
        super().__init__("unused", require_allowance=require_allowance)
        self.allowance_value = allowance

    def decimals(self, contract, source):
        return 7

    def allowance(self, contract, source, from_address, spender):
        return self.allowance_value


def test_direct_transfer_reports_allowance_without_requiring_it():
    result = FakePreflight(allowance=0).check(requirement(), payer=PAYER, spender=PAY_TO)
    assert result["ok"] is True
    assert result["decimals"] == 7
    assert result["allowance_atomic"] == "0"
    assert result["allowance_sufficient"] is False


def test_allowance_can_be_enforced():
    result = FakePreflight(allowance=0, require_allowance=True).check(requirement(), payer=PAYER, spender=PAY_TO)
    assert result["ok"] is False
    result = FakePreflight(allowance=100000, require_allowance=True).check(requirement(), payer=PAYER, spender=PAY_TO)
    assert result["ok"] is True


def test_scalar_accepts_cli_json_scalars():
    assert StellarPreflight._scalar("7\n") == 7
    assert StellarPreflight._scalar('"0"\n') == "0"
    with pytest.raises(PreflightError):
        StellarPreflight._scalar("not-json")


def test_invoke_is_read_only_and_sets_public_testnet_passphrase(monkeypatch, tmp_path):
    seen = {}

    def fake_run(command, **kwargs):
        seen["command"] = command
        seen["kwargs"] = kwargs
        return subprocess.CompletedProcess(command, 0, stdout="7\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    preflight = StellarPreflight(tmp_path / "stellar", rpc_url="https://soroban-testnet.stellar.org")
    assert preflight._invoke(ASSET, PAYER, "decimals", []) == "7"
    command = seen["command"]
    assert "--send=no" in command
    assert "decimals" in command
    assert seen["kwargs"]["env"]["STELLAR_NETWORK_PASSPHRASE"] == "Test SDF Network ; September 2015"
    assert seen["kwargs"]["env"]["STELLAR_RPC_URL"] == "https://soroban-testnet.stellar.org"


def test_invalid_addresses_are_rejected_before_subprocess(tmp_path):
    preflight = StellarPreflight(tmp_path / "stellar")
    with pytest.raises(PreflightError):
        preflight._invoke(ASSET, "not-an-address", "decimals", [])
