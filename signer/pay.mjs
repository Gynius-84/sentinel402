#!/usr/bin/env node
import fs from "node:fs";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { createEd25519Signer, ExactStellarScheme } from "@x402/stellar";
import { wrapFetchWithPayment, x402Client, decodePaymentResponseHeader } from "@x402/fetch";
import {
  PolicyDeniedError, loadPolicy, loadUsage, normalizeRequirement,
  decodePaymentRequired, evaluateRequirement, recordUsage, assertAutomatic,
} from "./policy.mjs";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const DEFAULT_URL = "https://stellar.org/x402-demo/api/protected/testnet";
const DEFAULT_POLICY = path.join(ROOT, "policies", "default.json");
const DEFAULT_USAGE = path.join(ROOT, "secrets", "usage.json");

function parseArgs(argv) {
  const result = { url: process.env.SENTINEL_DEMO_URL || DEFAULT_URL, buildOnly: false, confirmTestnet: false, approved: false };
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === "--build-only") result.buildOnly = true;
    else if (arg === "--confirm-testnet") result.confirmTestnet = true;
    else if (arg === "--approved") result.approved = true;
    else if (arg === "--help" || arg === "-h") result.help = true;
    else if (["--url", "--policy", "--usage-file", "--output", "--agent-id"].includes(arg)) {
      if (i + 1 >= argv.length) throw new Error(`${arg} requires a value`);
      const key = arg.slice(2).replace(/-([a-z])/g, (_, letter) => letter.toUpperCase());
      result[key] = argv[++i];
    } else throw new Error(`unknown argument: ${arg}`);
  }
  return result;
}

function usageHelp() {
  return `Sentinel402 Testnet sidecar\n\n` +
    `node signer/pay.mjs --url https://stellar.org/x402-demo/api/protected/testnet --confirm-testnet\n` +
    `node signer/pay.mjs --url https://stellar.org/x402-demo/api/protected/testnet --build-only\n\n` +
    `Options: --policy FILE --usage-file FILE --output FILE --agent-id ID --approved\n` +
    `STELLAR_SECRET_KEY is read from the environment and is never printed.`;
}

function redact(value, secret) {
  const text = typeof value === "string" ? value : JSON.stringify(value, null, 2);
  return secret ? text.split(secret).join("[redacted]") : text;
}

function writeJson(file, value, secret) {
  const destination = path.resolve(file);
  fs.mkdirSync(path.dirname(destination), { recursive: true });
  fs.writeFileSync(destination, redact(value, secret) + "\n", { mode: 0o600 });
}

function scalar(output) {
  const lines = output.split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
  if (!lines.length) throw new Error("empty SEP-41 simulation result");
  return JSON.parse(lines[lines.length - 1]);
}

function sep41Preflight(requirement, signer, policy) {
  const cli = process.env.STELLAR_CLI || path.join(ROOT, "tools", "stellar.exe");
  const invoke = (fn, args = []) => {
    const result = spawnSync(cli, [
      "contract", "invoke", "--contract-id", requirement.asset,
      "--source-account", signer.address, "--network", "testnet",
      "--send=no", "--", fn, ...args,
    ], {
      encoding: "utf8", timeout: 45000,
      env: {
        ...process.env,
        STELLAR_RPC_URL: process.env.STELLAR_RPC_URL || "https://soroban-testnet.stellar.org",
        STELLAR_NETWORK_PASSPHRASE: process.env.STELLAR_NETWORK_PASSPHRASE || "Test SDF Network ; September 2015",
      },
    });
    if (result.error) throw result.error;
    if (result.status !== 0) throw new Error((result.stderr || result.stdout || "SEP-41 simulation failed").slice(-500));
    return scalar(result.stdout);
  };
  const decimals = Number(invoke("decimals"));
  const allowance = invoke("allowance", ["--from", signer.address, "--spender", requirement.payTo]);
  const allowanceAtomic = String(allowance);
  const sufficient = BigInt(allowanceAtomic) >= BigInt(requirement.amount);
  return {
    ok: sufficient || !policy.require_allowance,
    simulation: "stellar contract invoke --send=no",
    decimals,
    allowanceAtomic,
    allowanceSufficient: sufficient,
    allowanceRequired: Boolean(policy.require_allowance),
    asset: requirement.asset,
    payer: signer.address,
    spender: requirement.payTo,
  };
}

function findTxHash(value) {
  if (!value || typeof value !== "object") return null;
  for (const [key, child] of Object.entries(value)) {
    if (["hash", "txHash", "tx_hash", "transactionHash", "transaction"].includes(key) && typeof child === "string" && /^[0-9a-fA-F]{64}$/.test(child)) {
      return child.toLowerCase();
    }
    const nested = findTxHash(child);
    if (nested) return nested;
  }
  return null;
}

function makeClient({ signer, policy, usage, agentId, url, approved, buildOnly, preflightCache }) {
  const scheme = new ExactStellarScheme(signer, {
    url: process.env.STELLAR_RPC_URL || "https://soroban-testnet.stellar.org",
    horizonUrl: process.env.STELLAR_HORIZON_URL || "https://horizon-testnet.stellar.org",
  });
  const client = new x402Client().register(policy.network, scheme);
  client.setSpendControls({
    maxAmountPerPayment: false,
    allowedAssets: (policy.allowed_assets || []).map((asset) => ({
      network: policy.network,
      asset,
      maxAmountPerPayment: policy.max_per_transaction_atomic,
    })),
  });
  const preflightFor = (requirement) => {
    const key = JSON.stringify([requirement.asset, requirement.payTo, requirement.amount]);
    if (!preflightCache.has(key)) {
      const canSimulate = (policy.allowed_assets || []).includes(requirement.asset) && (policy.allowed_pay_to || []).includes(requirement.payTo);
      preflightCache.set(key, policy.require_sep41_preflight && canSimulate ? sep41Preflight(requirement, signer, policy) : null);
    }
    return preflightCache.get(key);
  };
  client.registerPolicy((_version, requirements) => {
    const viable = requirements.map(normalizeRequirement).filter((requirement) => {
      const decision = evaluateRequirement({
        requirement, policy, usage, agentId, url, approved,
        preflight: preflightFor(requirement), now: new Date(),
      });
      return (buildOnly || approved) ? !decision.hardDenied : decision.allowed;
    });
    if (!viable.length) throw new PolicyDeniedError(["no_policy_compliant_requirement"]);
    return viable;
  });
  return { client, preflightFor };
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  if (args.help) { console.log(usageHelp()); return; }
  const secret = process.env.STELLAR_SECRET_KEY;
  if (!secret) throw new Error("STELLAR_SECRET_KEY is required (Testnet only; do not use an owner key)");
  const policy = loadPolicy(args.policy || process.env.SENTINEL_POLICY_FILE || DEFAULT_POLICY);
  if (!policy.allow_testnet_payments && !args.buildOnly) throw new PolicyDeniedError(["testnet_payments_disabled"]);
  if (!args.buildOnly && !args.confirmTestnet) throw new Error("refusing payment without --confirm-testnet");
  const usageFile = args.usageFile || process.env.SENTINEL_USAGE_FILE || DEFAULT_USAGE;
  const usage = loadUsage(usageFile);
  const signer = createEd25519Signer(secret, "stellar:testnet");
  const agentId = args.agentId || signer.address;
  const preflightCache = new Map();
  const { client, preflightFor } = makeClient({ signer, policy, usage, agentId, url: args.url, approved: args.approved, buildOnly: args.buildOnly, preflightCache });

  const initial = await fetch(args.url, { method: "GET", headers: { accept: "application/json" }, redirect: "error" });
  const initialBody = await initial.text();
  if (initial.status !== 402) {
    const result = { mode: args.buildOnly ? "build-only" : "dry-run", broadcast: false, status: initial.status, body: initialBody, message: "endpoint did not return 402; no payment attempted" };
    if (args.output) writeJson(args.output, result, secret);
    console.log(redact(result, secret));
    return;
  }
  const paymentRequired = decodePaymentRequired(initial.headers.get("payment-required") || "");
  const candidates = paymentRequired.accepts.map(normalizeRequirement).map((requirement) => {
    const decision = evaluateRequirement({
      requirement, policy, usage, agentId, url: args.url, approved: args.approved,
      preflight: preflightFor(requirement), now: new Date(),
    });
    return { requirement, decision };
  });
  const selected = candidates.find((item) => item.decision.allowed) || candidates.find((item) => item.decision.queue) || candidates[0];
  if (!selected) throw new PolicyDeniedError(["no_payment_requirement"]);
  const { requirement, decision } = selected;

  if (args.buildOnly) {
    if (decision.hardDenied || (!decision.allowed && !decision.queue)) throw new PolicyDeniedError(decision.reasons);
    const payload = await client.createPaymentPayload(paymentRequired);
    const output = args.output || path.join(ROOT, "secrets", `build-only-${Date.now()}.json`);
    const resolved = path.resolve(output);
    const secretsRoot = path.join(ROOT, "secrets") + path.sep;
    if (!resolved.startsWith(secretsRoot)) throw new Error("build-only output must stay inside secrets/");
    const result = {
      mode: "build-only", broadcast: false, paymentSubmitted: false,
      outputPath: resolved, signer: signer.address, url: args.url,
      requirement, decision, accepted: payload.accepted,
      note: "Signed x402 payload is stored locally only; no HTTP payment retry and no broadcast were performed.",
      payload,
    };
    writeJson(resolved, result, secret);
    const publicResult = { ...result, payload: "[stored locally in secrets/; not printed]" };
    console.log(redact(publicResult, secret));
    return;
  }

  assertAutomatic(decision);
  const fetchWithPayment = wrapFetchWithPayment(fetch, client);
  const response = await fetchWithPayment(args.url, { method: "GET", headers: { accept: "application/json" }, redirect: "error" });
  const body = await response.text();
  const responseHeader = response.headers.get("payment-response");
  let paymentResponse = null;
  let paymentResponseError = null;
  if (responseHeader) {
    try { paymentResponse = decodePaymentResponseHeader(responseHeader); }
    catch (error) { paymentResponseError = String(error.message || error); }
  }
  let bodyJson = null;
  try { bodyJson = JSON.parse(body); } catch { /* non-JSON response bodies are retained as text */ }
  const transactionHash = findTxHash(paymentResponse) || findTxHash(bodyJson);
  const confirmed = response.ok && Boolean(transactionHash);
  const result = {
    mode: "pay", broadcast: true, confirmed,
    status: response.status, body, paymentResponse, paymentResponseError,
    transactionHash,
    horizonTransactionUrl: transactionHash ? `https://horizon-testnet.stellar.org/transactions/${transactionHash}` : null,
    signer: signer.address, url: args.url, requirement, decision,
  };
  let nextUsage = usage;
  if (confirmed) {
    nextUsage = recordUsage(usageFile, usage, {
      ts: new Date().toISOString(), kind: "payment_confirmed", agentId,
      asset: requirement.asset, payTo: requirement.payTo,
      amountAtomic: requirement.amount, txHash: transactionHash, url: args.url,
    });
    result.usageRecorded = true;
  } else {
    result.usageRecorded = false;
  }
  if (args.output) writeJson(args.output, result, secret);
  console.log(redact(result, secret));
  if (!confirmed) process.exitCode = 2;
}

main().catch((error) => {
  const secret = process.env.STELLAR_SECRET_KEY || "";
  console.error(redact(error?.stack || error?.message || String(error), secret));
  process.exitCode = 1;
});
