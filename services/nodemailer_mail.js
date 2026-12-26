#!/usr/bin/env node
/*
 * nodemailer_mail.js — one-shot e-mail sender used by the Flask app.
 * ==================================================================
 * The customer portal delivers its sign-in OTP through e-mail. Python
 * (which cannot import a Node library) calls this script via subprocess
 * with a JSON payload on stdin:
 *
 *   echo '{"to":"a@b.com","subject":"Your code","text":"...","html":"..."}' \
 *     | node services/nodemailer_mail.js
 *
 * SMTP configuration comes from the environment — the same variables the
 * rest of the project already knows about:
 *
 *   SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASS, SMTP_FROM
 *   SMTP_SERVICE   optional well-known service name (e.g. "gmail")
 *   SMTP_SECURE    optional "1" to force implicit TLS (default: port 465)
 *
 * It prints exactly one line of JSON on stdout and exits 0 on success:
 *   {"ok": true}
 * Failures print {"ok": false, "error": "..."} and exit 1.
 */

"use strict";

const os = require("os");
const path = require("path");

function loadNodemailer() {
  try {
    return require("nodemailer");
  } catch (e) {
    // Fall back to a user-level install (~/node_modules) so the script works
    // even when the project itself has no node_modules.
    return require(path.join(os.homedir(), "node_modules", "nodemailer"));
  }
}

function fail(message) {
  process.stdout.write(JSON.stringify({ ok: false, error: message }) + "\n");
  process.exit(1);
}

function readStdin() {
  return new Promise((resolve, reject) => {
    let data = "";
    process.stdin.setEncoding("utf8");
    process.stdin.on("data", (chunk) => (data += chunk));
    process.stdin.on("end", () => resolve(data));
    process.stdin.on("error", reject);
  });
}

async function main() {
  let payload;
  try {
    payload = JSON.parse((await readStdin()).trim() || "{}");
  } catch (e) {
    return fail("invalid JSON payload: " + e.message);
  }

  const to = String(payload.to || "").trim();
  const subject = String(payload.subject || "").trim();
  const text = String(payload.text || "");
  if (!to || !subject || !text) {
    return fail("to, subject and text are required");
  }

  const host = process.env.SMTP_HOST || "";
  const service = process.env.SMTP_SERVICE || "";
  if (!host && !service) {
    return fail("SMTP is not configured (set SMTP_HOST or SMTP_SERVICE)");
  }

  const user = process.env.SMTP_USER || "";
  const pass = process.env.SMTP_PASS || "";
  const port = parseInt(process.env.SMTP_PORT || (host ? "587" : "465"), 10);
  const secure = process.env.SMTP_SECURE
    ? process.env.SMTP_SECURE === "1"
    : port === 465;

  const transport = { port, secure };
  if (host) transport.host = host;
  else transport.service = service;
  if (user) transport.auth = { user, pass };

  let nodemailer;
  try {
    nodemailer = loadNodemailer();
  } catch (e) {
    return fail("nodemailer is not installed: " + e.message);
  }

  try {
    const info = await nodemailer.createTransport(transport).sendMail({
      from: process.env.SMTP_FROM || user || "no-reply@localhost",
      to,
      subject,
      text,
      html: payload.html || undefined,
    });
    process.stdout.write(JSON.stringify({ ok: true, id: info.messageId || "" }) + "\n");
    process.exit(0);
  } catch (e) {
    return fail("send failed: " + e.message);
  }
}

main();
