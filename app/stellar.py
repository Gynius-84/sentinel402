"""Read-only SEP-41 preflight using Stellar CLI simulation (--send=no)."""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
from pathlib import Path
from typing import Any

from .policy import PaymentRequirement, PolicyError, parse_atomic


_ADDRESS = re.compile(r"^[GC][A-Z0-9]{55}$")


class PreflightError(RuntimeError):
    pass


class StellarPreflight:
    def __init__(
        self, cli_path: str | Path, *, network: str = "testnet",
        rpc_url: str | None = None, timeout_seconds: float = 45,
        require_allowance: bool = False, expected_decimals: int | None = None,
    ):
        self.cli_path = Path(cli_path)
        self.network = network
        self.rpc_url = rpc_url
        self.timeout_seconds = timeout_seconds
        self.require_allowance = require_allowance
        self.expected_decimals = expected_decimals
        self._decimals_cache: dict[str, int] = {}
        self._lock = threading.RLock()

    @staticmethod
    def _address(value: str, label: str) -> str:
        if not _ADDRESS.fullmatch(value or ""):
            raise PreflightError(f"invalid {label} address")
        return value

    def _invoke(self, contract: str, source: str, function: str, args: list[str]) -> str:
        contract = self._address(contract, "contract")
        source = self._address(source, "source")
        if not re.fullmatch(r"[a-z_]+", function):
            raise PreflightError("invalid contract function")
        command = [
            str(self.cli_path), "contract", "invoke",
            "--contract-id", contract,
            "--source-account", source,
            "--network", self.network,
            "--send=no", "--", function, *args,
        ]
        env = os.environ.copy()
        if self.rpc_url:
            env["STELLAR_RPC_URL"] = self.rpc_url
        env.setdefault("STELLAR_NETWORK_PASSPHRASE", "Test SDF Network ; September 2015")
        secret = env.get("STELLAR_SECRET_KEY", "")
        try:
            result = subprocess.run(
                command, capture_output=True, text=True,
                timeout=self.timeout_seconds, env=env, check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise PreflightError(type(exc).__name__) from exc
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "contract invocation failed")[-500:]
            if secret:
                detail = detail.replace(secret, "[redacted]")
            raise PreflightError(detail)
        return result.stdout.strip()

    @staticmethod
    def _scalar(output: str) -> Any:
        lines = [line.strip() for line in output.splitlines() if line.strip()]
        if not lines:
            raise PreflightError("empty simulation result")
        try:
            return json.loads(lines[-1])
        except json.JSONDecodeError as exc:
            raise PreflightError("non-JSON simulation result") from exc

    def decimals(self, contract: str, source: str) -> int:
        with self._lock:
            if contract in self._decimals_cache:
                return self._decimals_cache[contract]
            value = self._scalar(self._invoke(contract, source, "decimals", []))
            if isinstance(value, bool):
                raise PreflightError("invalid decimals result")
            try:
                decimals = int(value)
            except (TypeError, ValueError) as exc:
                raise PreflightError("invalid decimals result") from exc
            if decimals < 0 or decimals > 38:
                raise PreflightError("decimals outside supported range")
            if self.expected_decimals is not None and decimals != self.expected_decimals:
                raise PreflightError("unexpected token decimals")
            self._decimals_cache[contract] = decimals
            return decimals

    def allowance(self, contract: str, source: str, from_address: str, spender: str) -> int:
        from_address = self._address(from_address, "from")
        spender = self._address(spender, "spender")
        value = self._scalar(
            self._invoke(
                contract, source, "allowance",
                ["--from", from_address, "--spender", spender],
            )
        )
        try:
            return parse_atomic(value, "allowance")
        except PolicyError as exc:
            raise PreflightError("invalid allowance result") from exc

    def check(
        self, requirement: PaymentRequirement, *, payer: str, spender: str,
    ) -> dict[str, Any]:
        payer = self._address(payer, "payer")
        spender = self._address(spender, "spender")
        amount = parse_atomic(requirement.amount, "amount")
        decimals = self.decimals(requirement.asset, payer)
        allowance = self.allowance(requirement.asset, payer, payer, spender)
        sufficient = allowance >= amount
        ok = sufficient or not self.require_allowance
        return {
            "ok": ok,
            "simulation": "stellar contract invoke --send=no",
            "asset": requirement.asset,
            "payer": payer,
            "spender": spender,
            "decimals": decimals,
            "amount_atomic": str(amount),
            "allowance_atomic": str(allowance),
            "allowance_sufficient": sufficient,
            "allowance_required": self.require_allowance,
            "note": "direct Exact transfer uses payer authorization; allowance is enforced only when configured",
        }
