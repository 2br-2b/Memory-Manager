import { z } from "zod";

// ── Branded ID types ─────────────────────────────────────────────────────────
// Using Zod's .brand() so MemoryId and QuestionId are nominally distinct
// even though they're both UUID strings at runtime.

export const MemoryId = z.string().uuid().brand("MemoryId");
export const QuestionId = z.string().uuid().brand("QuestionId");
export type MemoryId = z.infer<typeof MemoryId>;
export type QuestionId = z.infer<typeof QuestionId>;

// ── Enums ────────────────────────────────────────────────────────────────────

export const MemoryScopeSchema = z.enum(["global", "session"]);
export type MemoryScope = z.infer<typeof MemoryScopeSchema>;

export const MemoryTypeSchema = z.enum(["episodic", "semantic", "reflection"]);
export type MemoryType = z.infer<typeof MemoryTypeSchema>;

export const MemoryCategorySchema = z.enum([
  "trait", "state", "value", "goal", "anti_goal", "relationship", "event",
  "procedure", "environment", "skill", "constraint", "habit", "identity",
  "knowledge", "uncategorized",
]);
export type MemoryCategory = z.infer<typeof MemoryCategorySchema>;

export const EpistemologicalStatusSchema = z.enum([
  "fact", "opinion", "belief", "preference", "hypothesis", "intention",
]);
export type EpistemologicalStatus = z.infer<typeof EpistemologicalStatusSchema>;

export const SourceTypeSchema = z.enum([
  "conversation", "document", "mcp_tool", "system", "web_search", "explicit",
]);
export type SourceType = z.infer<typeof SourceTypeSchema>;

export const QuestionPrioritySchema = z.enum(["critical", "normal", "low"]);
export type QuestionPriority = z.infer<typeof QuestionPrioritySchema>;

export const QuestionStatusSchema = z.enum([
  "pending", "answered", "dismissed", "auto_answered",
]);
export type QuestionStatus = z.infer<typeof QuestionStatusSchema>;

// ── Core records ─────────────────────────────────────────────────────────────

// Helper: accept null from the API but treat it as undefined in the type
const nullableStr = z.string().nullish().transform((v) => v ?? undefined);
const nullableMemoryId = MemoryId.nullish().transform((v) => v ?? undefined);

export const MemoryRecordSchema = z.object({
  id: MemoryId,
  user_id: z.string(),
  content: z.string(),
  importance: z.number(),
  memory_type: MemoryTypeSchema,
  memory_category: MemoryCategorySchema,
  scope: MemoryScopeSchema,
  epistemological_status: EpistemologicalStatusSchema,
  source_type: SourceTypeSchema,
  source_mcp_tool: nullableStr,
  source_document_id: nullableStr,
  tags: z.array(z.string()),
  pinned: z.boolean(),
  t_valid_start: nullableStr,
  t_valid_end: nullableStr,
  t_system_start: nullableStr,
  t_system_invalidated: nullableStr,
  created_at: z.string(),
  access_count: z.number(),
  superseded_by: nullableMemoryId,
});
export type MemoryRecord = z.infer<typeof MemoryRecordSchema>;

export const MemoryListResponseSchema = z.object({
  items: z.array(MemoryRecordSchema),
  total: z.number(),
  page: z.number(),
  pages: z.number(),
});
export type MemoryListResponse = z.infer<typeof MemoryListResponseSchema>;

// ── Tags ─────────────────────────────────────────────────────────────────────
// The API returns a flat { nodes: Record<path, ApiTagNode>, roots: string[] }.
// We parse that into the recursive TagNode tree that the UI consumes.

// Raw shape from the wire
export const ApiTagNodeSchema = z.object({
  id: z.string(),
  path: z.string(),
  label: z.string(),
  parent_path: z.string().nullable(),
  description: z.string(),
  depth: z.number(),
  memory_count: z.number(),
  is_deprecated: z.boolean(),
  deprecated_replaced_by: z.string().nullable(),
});

export const ApiTagsResponseSchema = z.object({
  nodes: z.record(z.string(), ApiTagNodeSchema),
  roots: z.array(z.string()),
});
export type ApiTagsResponse = z.infer<typeof ApiTagsResponseSchema>;

// UI-facing recursive tree node
export type TagNode = {
  path: string;
  description: string;
  memory_count: number;
  deprecated: boolean;
  parent_path?: string;
  children: TagNode[];
};

export const ClarificationQuestionSchema = z.object({
  id: QuestionId,
  user_id: z.string(),
  question: z.string(),
  priority: QuestionPrioritySchema,
  status: QuestionStatusSchema,
  presented_to_user: z.boolean(),
  presented_at: nullableStr,
  auto_answerable: z.boolean(),
  mcp_tool_hint: nullableStr,
  created_at: z.string(),
  answer: nullableStr,
});
export type ClarificationQuestion = z.infer<typeof ClarificationQuestionSchema>;

export const QuestionsResponseSchema = z.object({
  questions: z.array(ClarificationQuestionSchema),
});

export const AdminStatsSchema = z.object({
  user_id: z.string(),
  total_memories: z.number(),
  pinned_memories: z.number(),
  total_turns_ingested: z.number(),
  total_bytes_stored: z.number(),
  pending_questions: z.number(),
});
export type AdminStats = z.infer<typeof AdminStatsSchema>;

// ── Request / patch types ────────────────────────────────────────────────────
// These are outbound — no runtime parsing needed, just types.

export interface MemoryPatch {
  content?: string;
  importance?: number;
  pinned?: boolean;
}

export interface QuestionPatch {
  status?: QuestionStatus;
  answer?: string;
}

export interface CreateTagRequest {
  path: string;
  description?: string;
  parent_path?: string;
}

export interface MergeTagRequest {
  into_path: string;
}

// ── API Keys ──────────────────────────────────────────────────────────────────

export const ApiKeyRecordSchema = z.object({
  id: z.string().uuid(),
  name: z.string(),
  user_id: z.string(),
  key_prefix: z.string(),
  created_at: z.string(),
  last_used_at: z.string().nullable(),
  revoked_at: z.string().nullable(),
});

export type ApiKeyRecord = z.infer<typeof ApiKeyRecordSchema>;
