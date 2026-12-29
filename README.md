# Sentinel402

Sentinel402 is a local, Testnet-only spending guard between an AI agent and an
[x402](https://www.x402.org/) API on Stellar. It decodes the HTTP 402 payment
requirement, applies a fail-closed policy, and only then invokes the Node x402
signer. It was built for **Stellar Hacks: Full Orbit** (DoraHacks #2507).

> **Scope:** `stellar:testnet` only. The default policy allows only the public
> Stellar x402 demo, one demo recipient, and one testnet USDC SEP-41 contract.
> This is not a mainnet wallet, a custodial service, or a submitted hackathon
> entry. The public repository is https://github.com/Gynius-84/sentinel402;
> no DoraHacks submission or KYC has been performed.

## What is implemented

- Python policy engine: per-transaction cap, rolling hourly/daily budgets,
  recipient/asset/URL allowlists, agent and destination revocation.
- Budgets are **global per asset in the local ledger**. Changing the `agent_id`
  audit label cannot reset the hourly or daily cap; per-agent counters are still
  exposed for observability.
- FastAPI proxy with a local HTML dashboard, JSON API, SQLite audit events,
  revocation endpoints, and an approval queue for above-threshold payments.
- Above-threshold requests become `pending_approval`; human approval creates a
  signed **build-only** draft under ignored `secrets/` and never broadcasts it.
- Node sidecar `signer/pay.mjs` using `@x402/stellar` and `@x402/fetch`.
- Read-only SEP-41 preflight (`decimals` and `allowance`) through Stellar CLI
  `contract invoke --send=no`.
- MCP stdio tools `policy_status` and `safe_x402_fetch`.
- Pytest and Node test suites, MIT license, and real Testnet evidence.

## Architecture

```text
AI agent / MCP client
        |
        v
FastAPI proxy (app/main.py) ----> SQLite audit + approval queue (app/ledger.py)
        |
        v
HTTP 402 decode + policy engine (app/policy.py)
        |
        +-- dry-run: stop here, broadcast=false
        +-- above threshold: queue -> human -> build-only draft in secrets/
        +-- allowed payment: explicit --confirm-testnet
                            |
                            v
                 Node signer sidecar (signer/pay.mjs)
                 @x402/stellar + @x402/fetch
                            |
                            v
                 Stellar Testnet / x402 demo
                            |
                            v
                 Horizon transaction + effects + CLI events evidence
```

The Python service and the Node sidecar each enforce policy before signing.
The sidecar is a subprocess boundary: the secret is passed through the
environment, redacted from captured output, and never written to source files.

## Requirements

- Windows with Git Bash or PowerShell, or Linux/macOS (the commands below show
  Windows paths; on POSIX use `.venv/bin/python` and `tools/stellar`).
- Python 3.14 (tested with 3.14.11), Node 24.21.0, npm 11.19.0.
- Stellar CLI 30.0.1 at `tools/stellar.exe`.
- A **new Testnet-only** wallet with a small USDC balance for an actual payment.
  The demo and all tests default to dry-run and do not require a secret.

## Setup

From the project root:

Create the virtualenv first with `py -3.14 -m venv .venv` on Windows Git Bash
(or `python3 -m venv .venv` on POSIX), then from the root of your clone run:

```bash
.venv/Scripts/python.exe -m pip install -r requirements.txt
npm ci
``` `requirements.txt` pins the tested Python packages and
`package-lock.json` pins the npm dependency tree.

The CLI used for the evidence was downloaded from the official release:

```text
https://github.com/stellar/stellar-cli/releases/download/v30.0.1/stellar-cli-30.0.1-x86_64-pc-windows-msvc.tar.gz
SHA-256: 5511d1c40f733b936bb6cd61d9296c318581b2fffc534402d0be0aea3a2427e3
```

Extract it so that `tools/stellar.exe` exists, then check it with
`tools/stellar.exe --version` (or `tools/stellar --version` on POSIX). `tools/`, `.venv/`,
`node_modules/`, `secrets/`, `.env`, and local SQLite files are ignored by git.

## Configuration

`.env.example` lists variable names only; it contains no private key. The
application reads process environment variables (it does not require a dotenv
loader). Run from the project root so relative paths resolve correctly.

Important variables:

| Variable | Purpose |
|---|---|
| `STELLAR_SECRET_KEY` | Testnet secret for the signer; never commit or print it |
| `STELLAR_PUBLIC_KEY` | Public payer address used by preflight |
| `STELLAR_NETWORK_PASSPHRASE` | Public Testnet passphrase |
| `STELLAR_RPC_URL` | Soroban Testnet RPC |
| `STELLAR_HORIZON_URL` | Horizon Testnet URL |
| `STELLAR_CLI` | Path to Stellar CLI |
| `SENTINEL_POLICY_FILE` | Policy JSON, default `policies/default.json` |
| `SENTINEL_DB_PATH` | SQLite audit database |
| `SENTINEL_USAGE_FILE` | Node sidecar rolling-usage JSON under `secrets/` |
| `SENTINEL_APPROVAL_TOKEN` | Optional token for queue/revocation writes; set it before exposing the service |

The checked-in default policy is deliberately narrow:

```text
network                 stellar:testnet
URL prefix              https://stellar.org/x402-demo/
recipient               GCHEI4PQEFJOA27MNZRPQNLGURS6KASW76X5UZCUZIXCOJLKXYCXOR2W
asset                   CBIELTK6YBZJU5UP2WWQEUCYKLPU6AUNZ2BQ4WWFEIE3USCIHMXQDAMA
per-transaction cap     1,000,000 atomic units
automatic threshold     100,000 atomic units (0.01 USDC at 7 decimals)
hourly / daily cap      1,000,000 / 5,000,000 atomic units
```

Amounts are integer atomic units, not floating-point token amounts. The demo
requires `100000` atomic units = `0.0100000` USDC. Direct Exact transfers use
payer authorization; allowance is reported by preflight and enforced when
`require_allowance` is enabled.

## Run the local API

```bash
.venv/Scripts/python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open <http://127.0.0.1:8000/> for the ASCII dashboard, or
<http://127.0.0.1:8000/docs> for OpenAPI. Keep the service on loopback. If it
is exposed beyond the local machine, configure authentication/TLS and an
approval token; the default development service is not an internet-facing
authorization system.

Example read-only requests:

```bash
curl http://127.0.0.1:8000/health
curl http://127.0.0.1:8000/api/v1/policy/status
curl -X POST http://127.0.0.1:8000/api/v1/fetch \
  -H 'Content-Type: application/json' \
  -d '{"url":"https://stellar.org/x402-demo/api/protected/testnet","agent_id":"demo","mode":"dry-run"}'
curl http://127.0.0.1:8000/api/v1/audit?limit=20
curl http://127.0.0.1:8000/api/v1/queue?limit=20
```

`mode` is `dry-run` by default. `pay` additionally requires
`confirm_testnet:true`; `build-only` never broadcasts. Queue approval is a
separate human action and re-evaluates the current policy before creating a
draft.

## One-command demo (no payment)

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/demo.ps1
```

The script starts a temporary loopback uvicorn server, calls `/health` and a
`dry-run` fetch, prints the JSON result, and stops the server in `finally`.
It does not call `pay`, does not broadcast, and does not need the private key.

## Real Testnet payment (optional, spends testnet USDC)

The required real payment has already been executed and verified; see
[EVIDENCE.md](EVIDENCE.md). To repeat it with a funded **Testnet** wallet,
place its secret only in ignored `secrets/testnet_secret.key` or set
`STELLAR_SECRET_KEY`, then run explicitly:

```bash
node scripts/run-pay.mjs \
  --url https://stellar.org/x402-demo/api/protected/testnet \
  --confirm-testnet \
  --output evidence/my-payment.json
```

Do not use an owner/mainnet key. A payment is irreversible even on Testnet;
the default automatic threshold is exactly the demo amount. Amounts above the
threshold are queued rather than automatically paid.

Verify any resulting hash independently:

```bash
curl https://horizon-testnet.stellar.org/transactions/<TX_HASH>
STELLAR_RPC_URL=https://soroban-testnet.stellar.org \
STELLAR_NETWORK_PASSPHRASE='Test SDF Network ; September 2015' \
  tools/stellar.exe tx fetch events --hash <TX_HASH> --network testnet
```

## MCP server

```bash
.venv/Scripts/python.exe -m app.mcp_server
```

The stdio server exposes:

- `policy_status(agent_id="local")`: public policy, global and per-agent
  rolling counters, queue, and recent audit events.
- `safe_x402_fetch(url, agent_id="mcp", mode="dry-run", confirm_testnet=false)`:
  the same guarded flow as the HTTP API. `pay` refuses to run without explicit
  Testnet confirmation.

## Tests

```bash
.venv/Scripts/python.exe -m py_compile app/*.py tests/*.py
.venv/Scripts/python.exe -m pytest -q
npm test
node --check signer/pay.mjs
node --check signer/policy.mjs
node --check scripts/run-pay.mjs
```

Last local run: **23 pytest passed**, **8 Node tests passed**. Tests cover
allowlists, network/scheme restrictions, atomic amounts, exact threshold,
queueing, human build-only approval, revocation, fail-closed preflight,
rolling budgets across different agent labels, and the FastAPI dry-run path.

## Evidence and limitations

- Real payment: `f9af215e98af1f848cd75ba34be35e8f162a238e1ab76dd131e6cec5b6e4f3ae`.
- Horizon: <https://horizon-testnet.stellar.org/transactions/f9af215e98af1f848cd75ba34be35e8f162a238e1ab76dd131e6cec5b6e4f3ae>.
- The payment was `0.0100000` USDC on Testnet at `2026-12-29T22:07:36Z`;
  Horizon reports `successful:true` and the CLI event reports `transfer` with
  `i128:"100000"`.
- The first payment attempt failed before broadcast because the CLI RPC
  passphrase was missing; it is retained as a failed-attempt record, not
  counted as a payment.
- This is a local reference implementation, not a hardened multi-tenant
  service. The SQLite/JSON ledgers are local trust boundaries; anyone with
  write access to those files or the signer secret can bypass local controls.
- No mainnet transaction or real-value payment was performed. The public
  repository is https://github.com/Gynius-84/sentinel402; no DoraHacks
  registration/submission or KYC has been performed.

## License

MIT; see [LICENSE](LICENSE).
