"""Application service joining HTTP 402 handling, policy, ledger and signer."""
from __future__ import annotations

import json
import os
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import httpx

from .ledger import Ledger
from .policy import (
    PaymentRequirement, PolicyEngine, PolicyError, canonical_json,
    decode_payment_required, load_policy, validate_url,
)
from .sidecar import SidecarRunner
from .stellar import StellarPreflight


@dataclass
class FetchResult:
    status: int
    headers: dict[str, str]
    body: str


class SentinelService:
    def __init__(
        self, project_root: str | Path, *, policy_file: str | Path | None = None,
        db_path: str | Path | None = None, usage_file: str | Path | None = None,
        cli_path: str | Path | None = None, payer_public_key: str | None = None,
        fetcher: Callable[[str], Any] | None = None, sidecar: Any | None = None,
        preflight: Any | None = None,
    ):
        self.root = Path(project_root)
        self.policy_file = Path(policy_file or os.environ.get("SENTINEL_POLICY_FILE") or self.root / "policies" / "default.json")
        self.config = load_policy(self.policy_file)
        self.ledger = Ledger(db_path or os.environ.get("SENTINEL_DB_PATH") or self.root / "evidence" / "sentinel402.db")
        self.usage_file = Path(usage_file or os.environ.get("SENTINEL_USAGE_FILE") or self.root / "secrets" / "usage.json")
        self.payer_public_key = payer_public_key or os.environ.get("STELLAR_PUBLIC_KEY") or self._local_public_key()
        self.fetcher = fetcher or self._http_fetch
        self.sidecar = sidecar or SidecarRunner(self.root)
        self.preflight = preflight
        if self.preflight is None and self.config.get("require_sep41_preflight"):
            self.preflight = StellarPreflight(
                cli_path or os.environ.get("STELLAR_CLI", self.root / "tools" / "stellar.exe"),
                rpc_url=os.environ.get("STELLAR_RPC_URL", "https://soroban-testnet.stellar.org"),
                require_allowance=bool(self.config.get("require_allowance")),
            )
        self.policy = PolicyEngine(self.config, self.ledger, self.preflight)

    def _local_public_key(self) -> str | None:
        candidate = self.root / "evidence" / "testnet_public_key.txt"
        try:
            return candidate.read_text(encoding="utf-8").strip() or None
        except OSError:
            return None

    @staticmethod
    def _http_fetch(url: str) -> FetchResult:
        # Redirects are deliberately not followed: a allowed URL cannot bounce to an unapproved host.
        with httpx.Client(follow_redirects=False, timeout=20.0) as client:
            response = client.get(url, headers={"accept": "application/json"})
            return FetchResult(response.status_code, dict(response.headers), response.text)

    @staticmethod
    def _coerce_fetch(value: Any) -> FetchResult:
        if isinstance(value, FetchResult):
            return value
        if isinstance(value, tuple):
            return FetchResult(int(value[0]), dict(value[1]), str(value[2]))
        return FetchResult(
            int(value.status_code), dict(value.headers), str(value.text)
        )

    @staticmethod
    def _header(headers: dict[str, str], name: str) -> str:
        wanted = name.lower()
        for key, value in headers.items():
            if key.lower() == wanted:
                return value
        return ""

    def _prepare(self, url: str, agent_id: str, approved: bool = False) -> dict[str, Any]:
        validate_url(url, self.config)
        initial = self._coerce_fetch(self.fetcher(url))
        if initial.status != 402:
            return {
                "kind": "http", "status": initial.status, "body": initial.body,
                "message": "endpoint did not return 402; no payment attempted",
            }
        required = decode_payment_required(self._header(initial.headers, "payment-required"))
        candidates = []
        for raw in required["accepts"]:
            requirement = PaymentRequirement.from_dict(raw)
            decision = self.policy.evaluate(
                requirement, agent_id=agent_id, url=url,
                payer=self.payer_public_key, approved=approved,
            )
            candidates.append((requirement, decision))
        selected = next((item for item in candidates if item[1].allowed), None)
        if selected is None:
            selected = next((item for item in candidates if item[1].queue), None)
        if selected is None and candidates:
            selected = candidates[0]
        if selected is None:
            raise PolicyError("no payment requirement")
        requirement, decision = selected
        return {
            "kind": "payment", "required": required,
            "requirement": requirement, "decision": decision,
            "initial_status": initial.status,
        }

    def _record_decision(self, agent_id: str, url: str, requirement: PaymentRequirement, decision: Any, kind: str = "policy_decision") -> None:
        self.ledger.add_event(
            agent_id, kind, url=url, pay_to=requirement.pay_to,
            asset=requirement.asset, amount_atomic=requirement.amount,
            decision=decision.to_dict(),
        )

    def process(
        self, url: str, *, agent_id: str = "local", mode: str = "dry-run",
        confirm_testnet: bool = False, approved: bool = False,
    ) -> dict[str, Any]:
        if mode not in {"dry-run", "pay", "build-only"}:
            raise PolicyError("unsupported mode")
        prepared = self._prepare(url, agent_id, approved)
        if prepared["kind"] == "http":
            return {**prepared, "mode": "dry-run", "broadcast": False}
        requirement: PaymentRequirement = prepared["requirement"]
        decision = prepared["decision"]
        self._record_decision(agent_id, url, requirement, decision)
        result: dict[str, Any] = {
            "kind": "payment", "mode": mode, "url": url, "agent_id": agent_id,
            "requirement": requirement.to_dict(), "decision": decision.to_dict(),
            "broadcast": False,
        }
        if decision.hard_denied or (not decision.allowed and not decision.queue):
            result["status"] = "denied"
            return result
        if decision.queue and not approved:
            queue_id = self.ledger.enqueue(agent_id, url, requirement.to_dict(), decision.to_dict())
            self.ledger.add_event(
                agent_id, "queued", url=url, pay_to=requirement.pay_to,
                asset=requirement.asset, amount_atomic=requirement.amount,
                decision={"queue_id": queue_id, "build_only": True, "broadcast": False},
            )
            result.update({
                "status": "pending_approval", "queue_id": queue_id,
                "build_only": True,
                "command": "node signer/pay.mjs --build-only (after human approval)",
            })
            return result
        if mode == "dry-run":
            result["status"] = "allowed_dry_run"
            return result
        if mode == "build-only":
            return self._build_only(result, requirement, agent_id, url, approved)
        if not self.config.get("allow_testnet_payments") or not confirm_testnet:
            raise PolicyError("explicit Testnet confirmation is required")
        return self._pay(result, requirement, agent_id, url)

    def _build_only(self, result: dict[str, Any], requirement: PaymentRequirement, agent_id: str, url: str, approved: bool) -> dict[str, Any]:
        output = self.root / "secrets" / f"build-{uuid.uuid4().hex}.json"
        completed = self.sidecar.run(
            url=url, mode="build-only", policy_file=self.policy_file,
            usage_file=self.usage_file, output_file=output,
            agent_id=agent_id, approved=approved, confirm_testnet=False,
        )
        sidecar_result = completed["result"]
        result.update({
            "status": "built_pending_approval", "build_only": True,
            "broadcast": False, "payload_path": str(output),
            "sidecar": self._public_sidecar(sidecar_result),
        })
        self.ledger.add_event(
            agent_id, "build_only_created", url=url, pay_to=requirement.pay_to,
            asset=requirement.asset, amount_atomic=requirement.amount,
            decision={"payload_path": str(output), "broadcast": False},
        )
        return result

    def _pay(self, result: dict[str, Any], requirement: PaymentRequirement, agent_id: str, url: str) -> dict[str, Any]:
        output = self.root / "evidence" / f"api-payment-{uuid.uuid4().hex}.json"
        completed = self.sidecar.run(
            url=url, mode="pay", policy_file=self.policy_file,
            usage_file=self.usage_file, output_file=output,
            agent_id=agent_id, confirm_testnet=True,
        )
        sidecar_result = completed["result"]
        tx_hash = sidecar_result.get("transactionHash")
        confirmed = bool(sidecar_result.get("confirmed") and tx_hash)
        result.update({
            "status": "paid" if confirmed else "unconfirmed",
            "broadcast": True, "transaction_hash": tx_hash,
            "horizon_transaction_url": sidecar_result.get("horizonTransactionUrl"),
            "sidecar": self._public_sidecar(sidecar_result),
            "evidence_file": str(output),
        })
        self.ledger.add_event(
            agent_id, "payment_confirmed" if confirmed else "payment_unconfirmed",
            url=url, pay_to=requirement.pay_to, asset=requirement.asset,
            amount_atomic=requirement.amount, tx_hash=tx_hash,
            decision={"confirmed": confirmed, "evidence_file": str(output)},
        )
        return result

    @staticmethod
    def _public_sidecar(value: dict[str, Any]) -> dict[str, Any]:
        # Keep API responses small; the complete public response is in the evidence file.
        keys = (
            "mode", "confirmed", "status", "transactionHash", "horizonTransactionUrl",
            "broadcast", "paymentSubmitted", "outputPath", "usageRecorded", "body",
        )
        result = {key: value[key] for key in keys if key in value}
        if isinstance(result.get("body"), str) and len(result["body"]) > 1000:
            result["body"] = result["body"][:1000] + "…[truncated; full body in evidence file]"
        return result

    def approve_queue(self, queue_id: str, *, confirm_human: bool = False) -> dict[str, Any]:
        if not confirm_human:
            raise PolicyError("human approval confirmation is required")
        queued = self.ledger.get_queue(queue_id)
        if not queued:
            raise PolicyError("queue item not found")
        if queued["status"] != "pending_approval":
            return {"status": queued["status"], "queue_id": queue_id, "broadcast": False}
        requirement = PaymentRequirement.from_dict(json.loads(queued["requirement_json"]))
        result = self.process(
            queued["url"], agent_id=queued["agent_id"], mode="build-only", approved=True,
        )
        result["queue_id"] = queue_id
        result["broadcast"] = False
        if result.get("status") == "denied":
            # Policy may have changed since enqueue: never label a denied item as built.
            self.ledger.update_queue(
                queue_id, status="denied",
                decision_json=json.dumps(result.get("decision", {}), sort_keys=True),
            )
            return result
        if result.get("status") != "built_pending_approval":
            raise PolicyError("approval did not produce a build-only draft")
        if canonical_json(result.get("requirement")) != canonical_json(requirement.to_dict()):
            self.ledger.update_queue(
                queue_id, status="requirement_changed",
                decision_json=json.dumps(result.get("decision", {}), sort_keys=True),
            )
            raise PolicyError("payment requirements changed before approval")
        self.ledger.update_queue(
            queue_id, status="built_pending_approval",
            payload_path=result.get("payload_path"),
            decision_json=json.dumps(result.get("decision", {}), sort_keys=True),
        )
        return result

    def revoke(self, agent_id: str) -> dict[str, Any]:
        self.ledger.revoke(agent_id)
        self.ledger.add_event(agent_id, "revoked", decision={"revoked": True})
        return {"agent_id": agent_id, "revoked": True}

    def unrevoke(self, agent_id: str) -> dict[str, Any]:
        self.ledger.unrevoke(agent_id)
        self.ledger.add_event(agent_id, "unrevoked", decision={"revoked": False})
        return {"agent_id": agent_id, "revoked": False}

    def status(self, agent_id: str = "local") -> dict[str, Any]:
        asset = self.config.get("allowed_assets", [""])[0]
        return {
            "service": "Sentinel402", "network": self.config["network"],
            "policy": self.policy.status(agent_id, asset),
            "queue": self.ledger.list_queue(20),
            "recent_events": self.ledger.recent_events(20),
        }
