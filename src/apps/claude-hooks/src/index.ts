#!/usr/bin/env node
/**
 * PersisTag Claude Code hooks entry point.
 *
 * Reads JSON from stdin (Claude Code hook input), dispatches to the correct
 * handler based on hook_event_name, then exits cleanly.
 *
 * Exit codes:
 *   0 — success (Claude continues normally)
 *   Non-zero — non-blocking error (logged in verbose mode, Claude continues)
 *
 * We never exit with code 2 (blocking) — this plugin is purely additive.
 */
import { handleUserPromptSubmit } from "./handlers/user-prompt-submit.js";
import { handleStop } from "./handlers/stop.js";

async function main(): Promise<void> {
  const chunks: Buffer[] = [];

  for await (const chunk of process.stdin) {
    chunks.push(chunk as Buffer);
  }

  const raw = Buffer.concat(chunks).toString("utf8").trim();
  if (!raw) {
    return;
  }

  let input: unknown;
  try {
    input = JSON.parse(raw);
  } catch {
    process.stderr.write(`[persistag-hook] Failed to parse hook input as JSON\n`);
    process.exit(1);
  }

  const event = (input as Record<string, unknown>)["hook_event_name"] as string | undefined;

  try {
    const logPath = process.env["PERSISTAG_HOOK_LOG"] ?? `${process.env["HOME"] ?? process.env["USERPROFILE"] ?? "."}/persistag-hooks.log`;
    const log = (msg: string) => import("fs").then((fs) => fs.promises.appendFile(logPath, `${new Date().toISOString()} [${event}] ${msg}\n`).catch(() => {}));

    switch (event) {
      case "UserPromptSubmit":
        await log("firing");
        await handleUserPromptSubmit(input);
        await log("done");
        break;
      case "Stop":
        await log("firing");
        await handleStop(input);
        await log("done");
        break;
      default:
        // Unknown event — ignore silently
        break;
    }
  } catch (err) {
    // Log to file but never interrupt Claude
    const logPath = process.env["PERSISTAG_HOOK_LOG"] ?? `${process.env["HOME"] ?? process.env["USERPROFILE"] ?? "."}/persistag-hooks.log`;
    const line = `${new Date().toISOString()} [${event}] ERROR: ${String(err)}\n`;
    await import("fs").then((fs) => fs.promises.appendFile(logPath, line).catch(() => {}));
  }
}

main();
