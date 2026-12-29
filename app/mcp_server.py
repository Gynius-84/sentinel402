"""MCP tools for agents: policy_status and safe_x402_fetch (stdio)."""
from __future__ import annotations

from pathlib import Path

from mcp.server.mcpserver import MCPServer

from .policy import PolicyError
from .service import SentinelService


ROOT = Path(__file__).resolve().parent.parent
server = MCPServer(
    name="sentinel402",
    title="Sentinel402 spending guard",
    description="Testnet-only policy layer between AI agents and Stellar x402 APIs",
    version="0.1.0",
    instructions="Default to dry-run. Never use mainnet or owner keys. Payment requires explicit confirm_testnet=true.",
)
service = SentinelService(ROOT)


@server.tool(
    name="policy_status",
    description="Read public Sentinel402 policy, rolling budget, queue and recent audit status.",
)
def policy_status(agent_id: str = "local") -> dict:
    return service.status(agent_id)


@server.tool(
    name="safe_x402_fetch",
    description=(
        "Fetch an allowlisted Stellar Testnet x402 URL through Sentinel402. "
        "mode=dry-run makes no payment; build-only creates no broadcast; "
        "pay requires confirm_testnet=true and is limited to Testnet."
    ),
)
def safe_x402_fetch(
    url: str,
    agent_id: str = "mcp",
    mode: str = "dry-run",
    confirm_testnet: bool = False,
) -> dict:
    if mode not in {"dry-run", "pay", "build-only"}:
        raise PolicyError("mode must be dry-run, pay or build-only")
    if mode == "pay" and not confirm_testnet:
        raise PolicyError("pay requires explicit confirm_testnet=true")
    return service.process(
        url, agent_id=agent_id, mode=mode, confirm_testnet=confirm_testnet,
    )


def main() -> None:
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
