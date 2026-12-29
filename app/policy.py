"""Fail-closed policy engine for x402 v2 Stellar Testnet payments."""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .ledger import Ledger, isoformat, utc_now


class PolicyError(ValueError):
    """Invalid payment input or policy configuration."""


DEFAULTS: dict[str, Any] = {
    "network": "stellar:testnet",
    "scheme": "exact",
    "allowed_url_prefixes": ["https://stellar.org/x402-demo/"],
    "allowed_pay_to": [],
    "allowed_assets": [],
    "max_per_transaction_atomic": "1000000",
    "auto_approve_max_atomic": "100000",
    "max_hourly_atomic": "1000000",
    "max_daily_atomic": "5000000",
    "require_sep41_preflight": True,
    "require_allowance": False,
    "allow_testnet_payments": True,
    "revoked": False,
    "revoked_pay_to": [],
    "revoked_agents": [],
}


def load_policy(path: str | Path) -> dict[str, Any]:
    with Path(path).open("r", encoding="utf-8") as handle:
        supplied = json.load(handle)
    if not isinstance(supplied, dict):
        raise PolicyError("policy root must be an object")
    config = {**DEFAULTS, **supplied}
    for key in (
        "max_per_transaction_atomic", "auto_approve_max_atomic",
        "max_hourly_atomic", "max_daily_atomic",
    ):
        parse_atomic(config[key], key)
    if config["network"] != "stellar:testnet":
        raise PolicyError("Sentinel402 is Testnet-only")
    return config


def parse_atomic(value: Any, field: str = "amount") -> int:
    if isinstance(value, bool) or value is None:
        raise PolicyError(f"{field} must be an unsigned atomic integer")
    text = str(value)
    if not text or not text.isdigit():
        raise PolicyError(f"{field} must be an unsigned atomic integer")
    return int(text)


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def policy_digest(config: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_json(config).encode("utf-8")).hexdigest()


def validate_url(url: str, config: dict[str, Any]) -> None:
    try:
        parsed = urlsplit(url)
    except Exception as exc:
        raise PolicyError("invalid URL") from exc
    if parsed.scheme != "https" or not parsed.hostname:
        raise PolicyError("only HTTPS URLs are allowed")
    if parsed.username or parsed.password:
        raise PolicyError("URL userinfo is not allowed")
    prefixes = config.get("allowed_url_prefixes", [])
    if not any(url.startswith(prefix) for prefix in prefixes):
        raise PolicyError("URL origin/path is not allowlisted")


def decode_payment_required(header: str) -> dict[str, Any]:
    """Decode and validate the base64 JSON carried by payment-required."""
    if not header or len(header) > 65536:
        raise PolicyError("invalid payment-required header")
    text = header.strip()
    try:
        padded = text + "=" * (-len(text) % 4)
        raw = base64.b64decode(padded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise PolicyError("payment-required is not valid base64") from exc
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PolicyError("payment-required is not valid JSON") from exc
    if not isinstance(value, dict) or value.get("x402Version") != 2:
        raise PolicyError("only x402 v2 payment-required is supported")
    accepts = value.get("accepts")
    if not isinstance(accepts, list) or not accepts:
        raise PolicyError("payment-required has no accepts")
    return value


@dataclass(frozen=True)
class PaymentRequirement:
    scheme: str
    network: str
    amount: str
    asset: str
    pay_to: str
    max_timeout_seconds: int
    extra: dict[str, Any]

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "PaymentRequirement":
        if not isinstance(value, dict):
            raise PolicyError("payment requirement must be an object")
        amount = value.get("amount", value.get("maxAmountRequired"))
        parse_atomic(amount, "amount")
        timeout = value.get("maxTimeoutSeconds", 300)
        if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout <= 0:
            raise PolicyError("maxTimeoutSeconds must be a positive integer")
        extra = value.get("extra") or {}
        if not isinstance(extra, dict):
            raise PolicyError("extra must be an object")
        return cls(
            scheme=str(value.get("scheme", "")),
            network=str(value.get("network", "")),
            amount=str(amount),
            asset=str(value.get("asset", "")),
            pay_to=str(value.get("payTo", value.get("pay_to", ""))),
            max_timeout_seconds=timeout,
            extra=extra,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "scheme": self.scheme,
            "network": self.network,
            "amount": self.amount,
            "asset": self.asset,
            "payTo": self.pay_to,
            "maxTimeoutSeconds": self.max_timeout_seconds,
            "extra": self.extra,
        }


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    requires_approval: bool
    hard_denied: bool
    reasons: tuple[str, ...]
    amount_atomic: int
    evaluated_at: str
    policy_sha256: str
    preflight: dict[str, Any] | None = None

    @property
    def queue(self) -> bool:
        return self.requires_approval and not self.hard_denied

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "requires_approval": self.requires_approval,
            "hard_denied": self.hard_denied,
            "queue": self.queue,
            "reasons": list(self.reasons),
            "amount_atomic": str(self.amount_atomic),
            "evaluated_at": self.evaluated_at,
            "policy_sha256": self.policy_sha256,
            "preflight": self.preflight,
        }


class PolicyEngine:
    def __init__(
        self, config: dict[str, Any], ledger: Ledger,
        preflight: Any | None = None, clock: Any = utc_now,
    ):
        self.config = config
        self.ledger = ledger
        self.preflight = preflight
        self.clock = clock
        self.digest = policy_digest(config)

    def evaluate(
        self, requirement: PaymentRequirement, *, agent_id: str,
        url: str, payer: str | None = None, approved: bool = False,
        now: datetime | None = None,
    ) -> PolicyDecision:
        now = now or self.clock()
        reasons: list[str] = []
        hard = False
        requires = False
        amount = parse_atomic(requirement.amount, "amount")
        cfg = self.config

        def deny(reason: str) -> None:
            nonlocal hard
            hard = True
            reasons.append(reason)

        try:
            validate_url(url, cfg)
        except PolicyError as exc:
            deny(str(exc))
        if cfg.get("revoked") or self.ledger.is_revoked(agent_id) or agent_id in cfg.get("revoked_agents", []):
            deny("agent_or_policy_revoked")
        if requirement.pay_to in cfg.get("revoked_pay_to", []):
            deny("destination_revoked")
        if requirement.network != cfg["network"]:
            deny("network_not_allowed")
        if requirement.scheme != cfg["scheme"]:
            deny("scheme_not_allowed")
        if requirement.pay_to not in cfg.get("allowed_pay_to", []):
            deny("destination_not_allowlisted")
        if requirement.asset not in cfg.get("allowed_assets", []):
            deny("asset_not_allowlisted")
        if amount <= 0:
            deny("amount_must_be_positive")
        if amount > parse_atomic(cfg["max_per_transaction_atomic"]):
            deny("per_transaction_cap_exceeded")

        # Caps are global per asset: changing the audit label cannot reset a budget.
        hourly = self.ledger.rolling_spend(None, requirement.asset, now=now, window_seconds=3600)
        daily = self.ledger.rolling_spend(None, requirement.asset, now=now, window_seconds=86400)
        if hourly + amount > parse_atomic(cfg["max_hourly_atomic"]):
            deny("hourly_budget_exceeded")
        if daily + amount > parse_atomic(cfg["max_daily_atomic"]):
            deny("daily_budget_exceeded")

        preflight_result: dict[str, Any] | None = None
        if cfg.get("require_sep41_preflight"):
            if self.preflight is None:
                deny("sep41_preflight_unavailable")
            elif not payer:
                deny("payer_public_key_required")
            else:
                try:
                    preflight_result = self.preflight.check(
                        requirement, payer=payer, spender=requirement.pay_to
                    )
                    if not preflight_result.get("ok", False):
                        deny("sep41_preflight_failed")
                    if cfg.get("require_allowance") and int(preflight_result.get("allowance_atomic", 0)) < amount:
                        deny("allowance_insufficient")
                except Exception as exc:
                    # Keep the audit useful without exposing environment secrets.
                    deny("sep41_preflight_error:" + type(exc).__name__)

        if amount > parse_atomic(cfg["auto_approve_max_atomic"]) and not approved:
            requires = True
            reasons.append("above_auto_approve_threshold")
        allowed = not hard and not requires
        return PolicyDecision(
            allowed=allowed,
            requires_approval=requires,
            hard_denied=hard,
            reasons=tuple(reasons),
            amount_atomic=amount,
            evaluated_at=isoformat(now),
            policy_sha256=self.digest,
            preflight=preflight_result,
        )

    def status(self, agent_id: str, asset: str, now: datetime | None = None) -> dict[str, Any]:
        now = now or self.clock()
        return {
            "network": self.config["network"],
            "policy_sha256": self.digest,
            "revoked": bool(self.config.get("revoked") or self.ledger.is_revoked(agent_id) or agent_id in self.config.get("revoked_agents", [])),
            "budget_scope": "global_per_asset",
            "hourly_spent_atomic": str(self.ledger.rolling_spend(None, asset, now=now, window_seconds=3600)),
            "daily_spent_atomic": str(self.ledger.rolling_spend(None, asset, now=now, window_seconds=86400)),
            "agent_hourly_spent_atomic": str(self.ledger.rolling_spend(agent_id, asset, now=now, window_seconds=3600)),
            "agent_daily_spent_atomic": str(self.ledger.rolling_spend(agent_id, asset, now=now, window_seconds=86400)),
            "max_per_transaction_atomic": self.config["max_per_transaction_atomic"],
            "auto_approve_max_atomic": self.config["auto_approve_max_atomic"],
            "max_hourly_atomic": self.config["max_hourly_atomic"],
            "max_daily_atomic": self.config["max_daily_atomic"],
        }
