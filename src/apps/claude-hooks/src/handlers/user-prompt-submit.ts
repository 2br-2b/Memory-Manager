/**
 * UserPromptSubmit hook — fires before Claude processes the user's prompt.
 *
 * 1. Retrieves relevant memories from PersisTag and writes them to stdout
 *    so Claude Code injects them into the context.
 * 2. Ingests the user turn asynchronously (fire-and-forget) so it doesn't
 *    block Claude from responding.
 *
 * Hook input (stdin):
 * {
 *   session_id: string,
 *   hook_event_name: "UserPromptSubmit",
 *   prompt: string,
 *   cwd: string,
 *   ...
 * }
 */
import { loadConfig } from "../lib/config.js";
import { ingestTurn, retrieveMemories } from "../lib/persistag.js";

interface UserPromptSubmitInput {
  session_id: string;
  hook_event_name: string;
  prompt: string;
  cwd?: string;
}

export async function handleUserPromptSubmit(raw: unknown): Promise<void> {
  const input = raw as UserPromptSubmitInput;
  const prompt = input.prompt?.trim();

  if (!prompt) {
    return;
  }

  const config = loadConfig();

  // Retrieve relevant memories and inject into context via stdout.
  // Errors are swallowed — a retrieval failure must never block the user.
  try {
    const contextBlock = await retrieveMemories(config, prompt);
    if (contextBlock) {
      process.stdout.write(contextBlock + "\n");
    }
  } catch {
    // retrieval failure is non-fatal
  }

  // Ingest the user turn (fire-and-forget — don't await so Claude isn't blocked).
  ingestTurn(config, {
    session_id: input.session_id,
    role: "user",
    content: prompt,
    source_type: "conversation",
  }).catch(() => {});
}
