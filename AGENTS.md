# AGENTS.md — Sentinel402 operator instructions

## Purpose and hard boundary

Sentinel402 is a **local Stellar Testnet** policy layer for x402 payments. An
agent must treat it as a guardrail, not as permission to spend autonomously.

- Never use mainnet, a real-value asset, an owner key, or a key belonging to
  somebody else.
- Never print, commit, upload, or include a secret in logs/evidence.
- The default and safest operation is `dry-run`: it performs policy/preflight
  checks but sets `broadcast:false` and does not call the signer.
- An actual payment requires a funded Testnet wallet and an explicit human
  request containing `confirm_testnet:true` (API/MCP) or `--confirm-testnet`
  (CLI). Do not infer confirmation from a user asking for a demo.
- Do not push, create a public repository, register an account, submit to
  DoraHacks, or start KYC from an agent session.

## Policy semantics

`policies/default.json` is fail-closed and Testnet-only. It allowlists the
Stellar demo URL prefix, recipient, and USDC SEP-41 contract. It enforces:

1. positive integer atomic amount and per-transaction maximum;
2. rolling 3,600-second and 86,400-second budgets;
3. global per-asset budget accounting across all local `agent_id` labels;
4. recipient, asset, URL, network, and scheme allowlists;
5. global policy revocation, per-agent revocation, and recipient revocation;
6. SEP-41 `decimals`/`allowance` simulation with `--send=no` when configured.

`agent_id` is an audit/revocation label, not an authentication identity. The
budget caps are global so changing that label cannot reset spending. Per-agent
counters are informational. Local files and the signer secret are trusted
local boundaries; this reference implementation is not a multi-tenant security
boundary.

The automatic threshold is `100000` atomic units (0.01 USDC at 7 decimals).
Exactly at the threshold is automatic; above it, the request enters the human
approval queue. The hard per-transaction cap and rolling budgets still apply
during approval.

## HTTP workflow

Start from the project root:

```bash
.venv/Scripts/python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Safe request:

```bash
curl -X POST http://127.0.0.1:8000/api/v1/fetch \
  -H 'Content-Type: application/json' \
  -d '{"url":"https://stellar.org/x402-demo/api/protected/testnet","agent_id":"my-agent","mode":"dry-run"}'
```

Expected safe result fields include `status:"allowed_dry_run"` and
`broadcast:false`. A policy denial returns `status:"denied"`; do not retry by
changing the recipient, asset, URL, network, or agent label to evade it.

For an above-threshold request the service returns `pending_approval` and a
`queue_id`. The agent must stop and ask a human. A human may approve through
`POST /api/v1/queue/{queue_id}/approve` with `{"confirm_human":true}` and, when
configured, the `X-Approval-Token` header. Approval re-checks current policy and
creates only a build-only draft in ignored `secrets/`; it does not broadcast or
mark a payment as submitted. A denied or changed requirement must not be
treated as approved.

Revocation uses `POST /api/v1/policy/revoke` with
`{"agent_id":"...","confirm":true}`. `unrevoke` is also a human administrative
action. Set `SENTINEL_APPROVAL_TOKEN` before exposing these write endpoints
outside a trusted loopback session.

## MCP workflow

Run `.venv/Scripts/python.exe -m app.mcp_server` and connect over stdio.
Available tools:

- `policy_status(agent_id="local")` — read policy, global/per-agent rolling
  counters, queue, and recent events.
- `safe_x402_fetch(url, agent_id="mcp", mode="dry-run", confirm_testnet=false)`
  — guarded fetch. Use the default dry-run unless a human explicitly authorized
  a Testnet payment.

The MCP tool listing was checked locally. Do not add tools that expose the
secret, arbitrary RPC URLs, mainnet, or unsigned arbitrary transaction broadcast.

## Node sidecar

The sidecar is `signer/pay.mjs`; `scripts/run-pay.mjs` is a convenience wrapper
that reads ignored `secrets/testnet_secret.key` into the environment without
printing it.

```bash
# Safe draft only; no HTTP payment retry and no broadcast:
node signer/pay.mjs --build-only --url https://stellar.org/x402-demo/api/protected/testnet

# Actual Testnet payment only after explicit human authorization:
node scripts/run-pay.mjs --confirm-testnet --url https://stellar.org/x402-demo/api/protected/testnet
```

`--build-only` output must remain inside `secrets/`; the sidecar rejects other
output paths. `--approved` is an internal queue handoff, not a substitute for
human authorization. Never paste a secret into the command line.

## Verification and evidence

For every claimed payment, record the full 64-character hash and independently
check Horizon plus operations/effects and CLI result/events. Do not treat an
HTTP 200 alone as proof of settlement.

```bash
curl https://horizon-testnet.stellar.org/transactions/<TX_HASH>
STELLAR_RPC_URL=https://soroban-testnet.stellar.org \
STELLAR_NETWORK_PASSPHRASE='Test SDF Network ; September 2015' \
  tools/stellar.exe tx fetch result --hash <TX_HASH> --network testnet
STELLAR_RPC_URL=https://soroban-testnet.stellar.org \
STELLAR_NETWORK_PASSPHRASE='Test SDF Network ; September 2015' \
  tools/stellar.exe tx fetch events --hash <TX_HASH> --network testnet
```

The completed demo evidence is in `EVIDENCE.md` and `evidence/`. Failed attempts
must remain labeled as failed; never count them as successful payments.

## Tests before changing behavior

```bash
.venv/Scripts/python.exe -m py_compile app/*.py tests/*.py
.venv/Scripts/python.exe -m pytest -q
npm test
node --check signer/pay.mjs
node --check signer/policy.mjs
node --check scripts/run-pay.mjs
```

Current baseline: 23 pytest tests and 8 Node tests passing. Add regression
tests for any policy change, especially budget identity, queue approval after
revocation, and fail-closed behavior when preflight or decoding fails.
