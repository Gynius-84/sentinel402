#!/usr/bin/env node
// Local Testnet convenience wrapper. The secret is never written to stdout/stderr.
import fs from "node:fs";
import { fileURLToPath } from "node:url";

if (!process.env.STELLAR_SECRET_KEY) {
  const secretPath = fileURLToPath(new URL("../secrets/testnet_secret.key", import.meta.url));
  process.env.STELLAR_SECRET_KEY = fs.readFileSync(secretPath, "utf8").trim();
}

await import("../signer/pay.mjs");
