/**
 * UserPromptSubmit hook — fires before Claude processes the user's prompt.
 * Ingests the user turn into PersisTag asynchronously so it doesn't block Claude.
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
import { ingestTurn } from "../lib/persistag.js";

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

  await ingestTurn(config, {
    session_id: input.session_id,
    role: "user",
    content: prompt,
    source_label: "claude-code",
  });
}
