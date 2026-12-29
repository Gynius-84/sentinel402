# Sentinel402 — Testnet evidence

Evidence checkpoint: **2026-12-29T22:13:36.648Z** (UTC). All value-bearing
activity below is on **Stellar Testnet**. No mainnet transaction, real-value
payment, push, public repository creation, DoraHacks submission, account
registration, or KYC was performed.

The private Testnet key is stored only in ignored `secrets/testnet_secret.key`
and is intentionally not reproduced here. `secrets/`, `tools/`, `.venv/`,
`node_modules/`, `.env`, and local SQLite database files are excluded by
`.gitignore`.

## 1. Public identities and demo requirement

| Item | Value |
|---|---|
| Testnet payer | `GC2GSDKSDQDV24PAFMQAJ6QAQMXURNAD2S4XBM2ZPVX7TXHVH5WPPECD` |
| Demo payTo | `GCHEI4PQEFJOA27MNZRPQNLGURS6KASW76X5UZCUZIXCOJLKXYCXOR2W` |
| Testnet USDC issuer | `GBBD47IF6LWK7P7MDEVSCWR7DPUWV3NY3DTQEVFL4NAT4AQH3ZLLFLA5` |
| USDC SEP-41 contract | `CBIELTK6YBZJU5UP2WWQEUCYKLPU6AUNZ2BQ4WWFEIE3USCIHMXQDAMA` |
| Demo URL | `https://stellar.org/x402-demo/api/protected/testnet` |
| Network / scheme | `stellar:testnet` / `exact` |
| Required amount | `100000` atomic units = `0.0100000` USDC (7 decimals) |
| Timeout | `300` seconds |
| Fees | `extra.areFeesSponsored:true` |

The initial unauthenticated request returned HTTP 402. Its decoded
`payment-required` value is preserved in
`evidence/demo_initial_payment_required.json`; the original response headers
and body are in `evidence/demo_initial.headers` and
`evidence/demo_initial.body`.

Read-only SEP-41 simulations were run with `--send=no` and returned:

```text
decimals: 7
allowance: "0"
```

Files: `evidence/sep41_decimals_simulation.txt` and
`evidence/sep41_allowance_simulation.txt`. Direct Exact transfers use payer
authorization; the default policy reports allowance but does not require an
allowance (`require_allowance:false`).

## 2. Wallet funding and trustline

Friendbot funded the newly generated Testnet account with
`10000.0000000` native XLM; the initial Horizon record is
`evidence/testnet_account_initial.json` (sequence `27967250778554368`).

| Action | Transaction hash | Created (UTC) | Result |
|---|---|---|---|
| USDC trustline | `96cffc8b9b5e3fda840ab1cbd94c4f71af6ae9a24d138d20532a117037b35735` | `2026-12-29T22:04:06Z` | authorized USDC trustline; fee `100` |
| USDC funding path-payment | `ba4f2e1ef76fedbce3167a88014dd2d5ecac4e7edb2a98502b58b3f4ac9bc504` | `2026-12-29T22:04:26Z` | `successful:true`; fee `100` |

Horizon verification URLs:

- <https://horizon-testnet.stellar.org/transactions/96cffc8b9b5e3fda840ab1cbd94c4f71af6ae9a24d138d20532a117037b35735>
- <https://horizon-testnet.stellar.org/transactions/ba4f2e1ef76fedbce3167a88014dd2d5ecac4e7edb2a98502b58b3f4ac9bc504>

After funding, Horizon showed USDC `0.5000000` and native `9999.6555767`;
see `evidence/testnet_account_after_fund.json`,
`evidence/usdc_fund_transaction.json`, and the independently refetched
`evidence/trustline_horizon_transaction.json` /
`evidence/usdc_fund_horizon_transaction.json` (both HTTP 200, `successful:true`).

## 3. Required real demo payment — SUCCESS

**Full transaction hash:**

```text
f9af215e98af1f848cd75ba34be35e8f162a238e1ab76dd131e6cec5b6e4f3ae
```

**Horizon verification URL:**

<https://horizon-testnet.stellar.org/transactions/f9af215e98af1f848cd75ba34be35e8f162a238e1ab76dd131e6cec5b6e4f3ae>

| Check | Observed value |
|---|---|
| Horizon `created_at` | `2026-12-29T22:07:36Z` |
| Horizon `successful` | `true` |
| Horizon `fee_charged` | `11718` stroops (outer fee-bump transaction) |
| Operation | one `invoke_host_function` |
| Payer effect | `account_debited`, `0.0100000` USDC |
| Recipient effect | `account_credited`, `0.0100000` USDC to the demo payTo |
| Post-payment payer USDC | `0.4900000` |
| Post-payment payer native | `9999.6555767` |
| x402 response | HTTP 200, `paymentResponse.success:true`, `usageRecorded:true` |
| CLI inner transaction | `1de6aadb06cb246de7fa652978e43fa805c325d839f8a21a425c07777348fdcf` |
| CLI inner fee | `0` |
| Contract event | topic `transfer`; payer → demo payTo; asset `USDC:GBBD47IF6LWK7P7MDEVSCWR7DPUWV3NY3DTQEVFL4NAT4AQH3ZLLFLA5`; data `{"i128":"100000"}` |

Primary evidence files:

- `evidence/demo_payment_attempt2.json` — successful sidecar result;
- `evidence/demo_payment_horizon_transaction.json` — Horizon transaction;
- `evidence/demo_payment_horizon_operations.json` — Horizon operation;
- `evidence/demo_payment_horizon_effects.json` — debit/credit effects;
- `evidence/demo_payment_cli_result.txt` — CLI result and inner fee;
- `evidence/demo_payment_cli_events.txt` — CLI transfer event;
- `evidence/testnet_account_after_demo.json` — post-payment balances.

Independent reproduction commands (read-only):

```bash
curl https://horizon-testnet.stellar.org/transactions/f9af215e98af1f848cd75ba34be35e8f162a238e1ab76dd131e6cec5b6e4f3ae
curl https://horizon-testnet.stellar.org/transactions/f9af215e98af1f848cd75ba34be35e8f162a238e1ab76dd131e6cec5b6e4f3ae/operations
curl https://horizon-testnet.stellar.org/transactions/f9af215e98af1f848cd75ba34be35e8f162a238e1ab76dd131e6cec5b6e4f3ae/effects
STELLAR_RPC_URL=https://soroban-testnet.stellar.org \
STELLAR_NETWORK_PASSPHRASE='Test SDF Network ; September 2015' \
  tools/stellar.exe tx fetch result --hash f9af215e98af1f848cd75ba34be35e8f162a238e1ab76dd131e6cec5b6e4f3ae --network testnet
STELLAR_RPC_URL=https://soroban-testnet.stellar.org \
STELLAR_NETWORK_PASSPHRASE='Test SDF Network ; September 2015' \
  tools/stellar.exe tx fetch events --hash f9af215e98af1f848cd75ba34be35e8f162a238e1ab76dd131e6cec5b6e4f3ae --network testnet
```

## 4. Approval queue and build-only proof

A temporary policy copy (`evidence/queue-policy.json`) lowered
`auto_approve_max_atomic` to `1`, forcing the demo amount into the queue. The
real local service returned:

```text
QUEUE_ID=a5e9c86284d4460694f2eb7da0d6836c
QUEUED status=pending_approval build_only=true broadcast=false
APPROVED status=built_pending_approval build_only=true broadcast=false
sidecar.paymentSubmitted=false
```

The signed draft was written only to ignored local storage:
`secrets/build-14c8957751b04820833b163af77a6795.json` (3,879 bytes; payload
contents are not printed). Before and after the queue/approval flow, Horizon
showed identical balances: USDC `0.4900000`, native `9999.6555767`.

Files: `evidence/queue_test.stdout`, `evidence/queue_test.stderr`,
`evidence/queue_account_before.json`, `evidence/queue_account_after.json`, and
`evidence/queue-test.db` (local SQLite audit; ignored as a binary database).
No queue approval broadcast a transaction.

## 5. Live HTTP and automated checks

A managed uvicorn process was started on `127.0.0.1:8000`, exercised, and
stopped. The following all returned HTTP 200:

- `GET /health` → `{"ok":true,"service":"Sentinel402","network":"stellar:testnet"}`;
- `GET /api/v1/policy/status`;
- `POST /api/v1/fetch` with `mode:"dry-run"` → `status:"allowed_dry_run"`,
  `broadcast:false`, amount `100000`, decimals `7`;
- `GET /api/v1/verify/f9af215e98af1f848cd75ba34be35e8f162a238e1ab76dd131e6cec5b6e4f3ae`;
- `GET /api/v1/audit?limit=10` and `GET /api/v1/queue?limit=10`.

Responses and headers are preserved as `evidence/http_*.json` and
`evidence/http_*.headers`. No HTTP request used `mode:"pay"`.

Automated baseline after the final policy regressions were added:

```text
Python: 23 passed
Node:   8 tests, 8 passed, 0 failed
```

The tests include exact-threshold behavior, hard caps, allowlists, malformed
amounts, fail-closed preflight, revocation, queue approval after revocation,
and rolling budgets across different agent labels. `py_compile` and
`node --check` also passed.

Final QA addendum (**2026-12-29T22:18:15.115Z**): the live HTTP checks were
rerun after the global-budget and queue fixes. Their responses are in
`evidence/final_http_*.json` / `.headers`, with the server log in
`evidence/final_uvicorn.log`; all six requests returned HTTP 200 and the
server was stopped. The one-command PowerShell demo also completed with RC 0
(`evidence/demo_ps1.stdout`, `.stderr`, `.rc`). `evidence/final_evidence_qa.json`
records 11/11 passing evidence assertions. `evidence/final_secret_scan.txt`
records 112 public files scanned, zero exact-secret hits, zero Stellar secret
pattern hits, and an empty `.env.example` secret field.

## 6. Failed attempts and honest limits

- The first payment attempt failed **before payment/broadcast** because the
  CLI had an RPC URL but no network passphrase. Its error is retained in
  `evidence/demo_payment_attempt1.stderr`; it is not counted as a payment.
- The first CLI result/events fetch likewise lacked an RPC URL/passphrase
  combination. Setting both public Testnet values made the read-only commands
  succeed; the successful outputs are the files listed above.
- The demo's external HTML, facilitator, Stellar CLI, and Testnet services are
  third-party dependencies. Their availability is not guaranteed by this
  repository.
- The implementation is a local reference guard, not a hardened multi-tenant
  service. Local ledger files and the Testnet signer secret are trusted local
  boundaries. Loopback binding and an approval token are required before any
  broader deployment.

## 7. Tooling integrity

Stellar CLI `30.0.1` was obtained from the official GitHub release:

```text
URL:    https://github.com/stellar/stellar-cli/releases/download/v30.0.1/stellar-cli-30.0.1-x86_64-pc-windows-msvc.tar.gz
SHA256: 5511d1c40f733b936bb6cd61d9296c318581b2fffc534402d0be0aea3a2427e3
Version output: stellar 30.0.1 (f2a7b74175c34585f3b30a1abf42a2d41cbcc390)
```

Python packages were installed from PyPI and npm packages from npm; the
resulting versions are pinned in `requirements.txt` and `package-lock.json`.
