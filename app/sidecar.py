"""Safe subprocess boundary for the Node x402 signer sidecar."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any


class SidecarError(RuntimeError):
    pass


class SidecarRunner:
    def __init__(
        self, project_root: str | Path, *, node_binary: str = "node",
        secret_file: str | Path | None = None, timeout_seconds: float = 180,
    ):
        self.root = Path(project_root)
        self.node_binary = node_binary
        self.secret_file = Path(secret_file) if secret_file else self.root / "secrets" / "testnet_secret.key"
        self.timeout_seconds = timeout_seconds

    def _secret(self) -> str:
        value = os.environ.get("STELLAR_SECRET_KEY", "")
        if value:
            return value.strip()
        try:
            return self.secret_file.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise SidecarError("STELLAR_SECRET_KEY or local Testnet secret file is required") from exc

    def run(
        self, *, url: str, mode: str, policy_file: str | Path,
        usage_file: str | Path, output_file: str | Path,
        agent_id: str | None = None, approved: bool = False,
        confirm_testnet: bool = False,
    ) -> dict[str, Any]:
        if mode not in {"pay", "build-only"}:
            raise SidecarError("unsupported sidecar mode")
        if mode == "pay" and not confirm_testnet:
            raise SidecarError("explicit Testnet confirmation is required")
        secret = self._secret()
        command = [
            self.node_binary, str(self.root / "signer" / "pay.mjs"),
            "--url", url,
            "--policy", str(policy_file),
            "--usage-file", str(usage_file),
            "--output", str(output_file),
        ]
        if mode == "build-only":
            command.append("--build-only")
        else:
            command.append("--confirm-testnet")
        if approved:
            command.append("--approved")
        if agent_id:
            command.extend(["--agent-id", agent_id])
        env = os.environ.copy()
        env["STELLAR_SECRET_KEY"] = secret
        env.setdefault("STELLAR_NETWORK_PASSPHRASE", "Test SDF Network ; September 2015")
        env.setdefault("STELLAR_RPC_URL", "https://soroban-testnet.stellar.org")
        try:
            completed = subprocess.run(
                command, capture_output=True, text=True,
                timeout=self.timeout_seconds, env=env, check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise SidecarError(type(exc).__name__) from exc
        stderr = (completed.stderr or "").replace(secret, "[redacted]")
        stdout = (completed.stdout or "").replace(secret, "[redacted]")
        if completed.returncode != 0:
            raise SidecarError(stderr[-1500:] or f"sidecar exited {completed.returncode}")
        try:
            result = json.loads(stdout)
        except json.JSONDecodeError as exc:
            raise SidecarError("sidecar returned non-JSON output") from exc
        return {"result": result, "stdout": stdout, "stderr": stderr, "returncode": completed.returncode}
