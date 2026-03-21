/**
 * Stop hook — fires when Claude finishes responding.
 * Ingests the assistant's final message into PersisTag.
 *
 * Hook input (stdin):
 * {
 *   session_id: string,
 *   hook_event_name: "Stop",
 *   last_assistant_message: string,
 *   stop_hook_active: boolean,
 *   cwd: string,
 *   ...
 * }
 *
 * We never output a blocking decision — this hook is purely additive.
 */
import { loadConfig } from "../lib/config.js";
import { ingestTurn } from "../lib/persistag.js";

interface StopInput {
  session_id: string;
  hook_event_name: string;
  last_assistant_message: string;
  stop_hook_active: boolean;
  cwd?: string;
}

export async function handleStop(raw: unknown): Promise<void> {
  const input = raw as StopInput;

  // Avoid infinite loops: if a Stop hook triggers another Stop, bail.
  if (input.stop_hook_active) {
    return;
  }

  const message = input.last_assistant_message?.trim();
  if (!message) {
    return;
  }

  const config = loadConfig();

  await ingestTurn(config, {
    session_id: input.session_id,
    role: "assistant",
    content: message,
    source_type: "conversation",
  });
}
