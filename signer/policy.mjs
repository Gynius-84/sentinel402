import fs from "node:fs";
import crypto from "node:crypto";

export class PolicyDeniedError extends Error {
  constructor(reasons) {
    super(`policy denied: ${reasons.join(", ")}`);
    this.name = "PolicyDeniedError";
    this.reasons = reasons;
  }
}

export const DEFAULT_POLICY = {
  network: "stellar:testnet",
  scheme: "exact",
  allowed_url_prefixes: ["https://stellar.org/x402-demo/"],
  allowed_pay_to: [],
  allowed_assets: [],
  max_per_transaction_atomic: "1000000",
  auto_approve_max_atomic: "100000",
  max_hourly_atomic: "1000000",
  max_daily_atomic: "5000000",
  require_sep41_preflight: true,
  require_allowance: false,
  allow_testnet_payments: true,
  revoked: false,
  revoked_pay_to: [],
  revoked_agents: [],
};

export function parseAtomic(value, field = "amount") {
  if (value === null || value === undefined || typeof value === "boolean") {
    throw new PolicyDeniedError([`${field}_invalid`]);
  }
  const text = String(value);
  if (!/^\d+$/.test(text)) throw new PolicyDeniedError([`${field}_invalid`]);
  return BigInt(text);
}

export function canonicalize(value) {
  if (Array.isArray(value)) return value.map(canonicalize);
  if (value && typeof value === "object") {
    return Object.fromEntries(Object.keys(value).sort().map((key) => [key, canonicalize(value[key])]));
  }
  return value;
}

export function policyDigest(policy) {
  return crypto.createHash("sha256").update(JSON.stringify(canonicalize(policy))).digest("hex");
}

export function loadPolicy(file) {
  const supplied = JSON.parse(fs.readFileSync(file, "utf8"));
  const policy = { ...DEFAULT_POLICY, ...supplied };
  if (policy.network !== "stellar:testnet") throw new PolicyDeniedError(["network_not_allowed"]);
  for (const key of ["max_per_transaction_atomic", "auto_approve_max_atomic", "max_hourly_atomic", "max_daily_atomic"]) {
    parseAtomic(policy[key], key);
  }
  return policy;
}

export function validateUrl(url, policy) {
  let parsed;
  try { parsed = new URL(url); } catch { throw new PolicyDeniedError(["invalid_url"]); }
  if (parsed.protocol !== "https:" || parsed.username || parsed.password) {
    throw new PolicyDeniedError(["url_not_allowed"]);
  }
  if (!(policy.allowed_url_prefixes || []).some((prefix) => url.startsWith(prefix))) {
    throw new PolicyDeniedError(["url_not_allowlisted"]);
  }
}

export function decodePaymentRequired(header) {
  if (!header || header.length > 65536 || !/^[A-Za-z0-9+/]*={0,2}$/.test(header)) {
    throw new PolicyDeniedError(["invalid_payment_required"]);
  }
  let value;
  try {
    value = JSON.parse(Buffer.from(header, "base64").toString("utf8"));
  } catch {
    throw new PolicyDeniedError(["invalid_payment_required"]);
  }
  if (!value || value.x402Version !== 2 || !Array.isArray(value.accepts) || value.accepts.length === 0) {
    throw new PolicyDeniedError(["unsupported_payment_required"]);
  }
  return value;
}

export function normalizeRequirement(value) {
  if (!value || typeof value !== "object") throw new PolicyDeniedError(["invalid_requirement"]);
  const amount = value.amount ?? value.maxAmountRequired;
  parseAtomic(amount);
  const timeout = value.maxTimeoutSeconds ?? 300;
  if (!Number.isInteger(timeout) || timeout <= 0) throw new PolicyDeniedError(["invalid_timeout"]);
  if (value.extra !== undefined && value.extra !== null && typeof value.extra !== "object") {
    throw new PolicyDeniedError(["invalid_extra"]);
  }
  return {
    scheme: String(value.scheme ?? ""),
    network: String(value.network ?? ""),
    amount: String(amount),
    asset: String(value.asset ?? ""),
    payTo: String(value.payTo ?? value.pay_to ?? ""),
    maxTimeoutSeconds: timeout,
    extra: value.extra ?? {},
  };
}

export function loadUsage(file) {
  if (!fs.existsSync(file)) return { events: [] };
  const value = JSON.parse(fs.readFileSync(file, "utf8"));
  if (!value || !Array.isArray(value.events)) throw new PolicyDeniedError(["invalid_usage_file"]);
  return value;
}

function eventTime(event) {
  const timestamp = Date.parse(event.ts);
  if (!Number.isFinite(timestamp)) throw new PolicyDeniedError(["invalid_usage_timestamp"]);
  return timestamp;
}

export function rollingSpend(usage, agentId, asset, now, windowMs) {
  const cutoff = now.getTime() - windowMs;
  return usage.events
    .filter((event) => event.kind === "payment_confirmed" && (agentId === null || event.agentId === agentId) && event.asset === asset && eventTime(event) >= cutoff)
    .reduce((total, event) => total + parseAtomic(event.amountAtomic, "usage_amount"), 0n);
}

export function evaluateRequirement({ requirement, policy, usage, agentId, url, now = new Date(), preflight = null, approved = false }) {
  const reasons = [];
  let hard = false;
  let requiresApproval = false;
  const deny = (reason) => { hard = true; reasons.push(reason); };
  let amount;
  try { amount = parseAtomic(requirement.amount); } catch { amount = 0n; deny("amount_invalid"); }
  try { validateUrl(url, policy); } catch (error) { deny(error.reasons?.[0] ?? "url_not_allowed"); }
  if (policy.revoked) deny("policy_revoked");
  if ((policy.revoked_agents || []).includes(agentId)) deny("agent_revoked");
  if ((policy.revoked_pay_to || []).includes(requirement.payTo)) deny("destination_revoked");
  if (requirement.network !== policy.network) deny("network_not_allowed");
  if (requirement.scheme !== policy.scheme) deny("scheme_not_allowed");
  if (!(policy.allowed_pay_to || []).includes(requirement.payTo)) deny("destination_not_allowlisted");
  if (!(policy.allowed_assets || []).includes(requirement.asset)) deny("asset_not_allowlisted");
  if (amount <= 0n) deny("amount_must_be_positive");
  if (amount > parseAtomic(policy.max_per_transaction_atomic)) deny("per_transaction_cap_exceeded");
  // Global per-asset caps prevent resetting spend by changing the audit label.
  const hourly = rollingSpend(usage, null, requirement.asset, now, 3600000);
  const daily = rollingSpend(usage, null, requirement.asset, now, 86400000);
  const agentHourly = rollingSpend(usage, agentId, requirement.asset, now, 3600000);
  const agentDaily = rollingSpend(usage, agentId, requirement.asset, now, 86400000);
  if (hourly + amount > parseAtomic(policy.max_hourly_atomic)) deny("hourly_budget_exceeded");
  if (daily + amount > parseAtomic(policy.max_daily_atomic)) deny("daily_budget_exceeded");
  if (policy.require_sep41_preflight) {
    if (!preflight) deny("sep41_preflight_unavailable");
    else if (!preflight.ok) deny("sep41_preflight_failed");
    else if (policy.require_allowance && BigInt(preflight.allowanceAtomic ?? "0") < amount) deny("allowance_insufficient");
  }
  if (amount > parseAtomic(policy.auto_approve_max_atomic) && !approved) {
    requiresApproval = true;
    reasons.push("above_auto_approve_threshold");
  }
  return {
    allowed: !hard && !requiresApproval,
    requiresApproval,
    hardDenied: hard,
    queue: requiresApproval && !hard,
    reasons,
    amountAtomic: amount.toString(),
    budgetScope: "global_per_asset",
    hourlySpentAtomic: hourly.toString(),
    dailySpentAtomic: daily.toString(),
    agentHourlySpentAtomic: agentHourly.toString(),
    agentDailySpentAtomic: agentDaily.toString(),
    evaluatedAt: now.toISOString(),
    policySha256: policyDigest(policy),
    preflight,
  };
}

export function recordUsage(file, usage, event) {
  const next = { events: [...usage.events, event] };
  const temporary = `${file}.tmp-${process.pid}`;
  fs.writeFileSync(temporary, JSON.stringify(next, null, 2) + "\n", { mode: 0o600 });
  fs.renameSync(temporary, file);
  return next;
}

export function assertAutomatic(decision) {
  if (!decision.allowed || decision.requiresApproval || decision.hardDenied) {
    throw new PolicyDeniedError(decision.reasons.length ? decision.reasons : ["approval_required"]);
  }
}
