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
    switch (event) {
      case "UserPromptSubmit":
        await handleUserPromptSubmit(input);
        break;
      case "Stop":
        await handleStop(input);
        break;
      default:
        // Unknown event — ignore silently
        break;
    }
  } catch (err) {
    // Non-blocking: log and exit non-zero so Claude shows a warning in verbose mode
    process.stderr.write(`[persistag-hook] ${event} error: ${String(err)}\n`);
    process.exit(1);
  }
}

main();
