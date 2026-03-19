import { z } from "zod";
import {
  ApiKeyRecordSchema,
  AuthModeApiV1AuthModeGetResponseSchema,
  ConsolidationStatusApiV1AdminConsolidateStatusGetResponseSchema,
  CreateApiKeyApiV1AdminApiKeysPostRequestBody,
  CreateApiKeyApiV1AdminApiKeysPostResponseSchema,
  CreateTagApiV1TagsPostRequestBody,
  GetMemoryApiV1MemoriesMemoryIdGetResponseSchema,
  GetMemoryHistoryApiV1MemoriesMemoryIdHistoryGetResponseSchema,
  GetQuestionsApiV1QuestionsGetResponseSchema,
  ListApiKeysApiV1AdminApiKeysGetResponseSchema,
  ListMemoriesApiV1MemoriesGetResponseSchema,
  ListTagsApiV1TagsGetResponseSchema,
  MergeTagApiV1TagsPathMergePostRequestBody,
  MemoryPatch,
  PatchQuestionApiV1QuestionsQuestionIdPatchResponseSchema,
  PatchMemoryApiV1MemoriesMemoryIdPatchRequestBody,
  DeleteAllMemoriesApiV1MemoriesDeleteResponseSchema,
  PatchMemoryApiV1MemoriesMemoryIdPatchResponseSchema,
  PinMemoryApiV1MemoriesMemoryIdPinPostResponseSchema,
  PatchQuestionApiV1QuestionsQuestionIdPatchRequestBody,
  QuestionPriority,
  QuestionStatus,
  MemoryCategory,
  MemoryScope,
  MemoryType,
  SourceType,
  EpistemologicalStatus,
  UnpinMemoryApiV1MemoriesMemoryIdUnpinPostResponseSchema,
  UserStatsApiV1AdminStatsUserIdGetResponseSchema,
  operations,
} from "@persistag/api-types";

export interface ApiClientOptions {
  baseUrl: string;
  apiKey?: string;
}

export type TagNode = {
  path: string;
  description: string;
  memory_count: number;
  deprecated: boolean;
  parent_path?: string;
  children: TagNode[];
};

export interface MemoryRecord {
  id: string;
  user_id: string;
  content: string;
  importance: number;
  memory_type: MemoryType;
  memory_category: MemoryCategory;
  scope: MemoryScope;
  epistemological_status: EpistemologicalStatus;
  source_type: SourceType;
  source_mcp_tool?: string;
  source_document_id?: string;
  tags: string[];
  pinned: boolean;
  t_valid_start: string;
  t_valid_end?: string | null;
  t_system_start?: string;
  t_system_invalidated?: string | null;
  created_at: string;
  access_count: number;
  superseded_by?: string | null;
}

export interface MemoryListResponse {
  items: MemoryRecord[];
  total: number;
  page: number;
  page_size: number;
  pages: number;
}

export interface ClarificationQuestion {
  id: string;
  user_id: string;
  question: string;
  priority: QuestionPriority;
  status: QuestionStatus;
  presented_to_user: boolean;
  presented_at?: string | null;
  auto_answerable: boolean;
  mcp_tool_hint?: string | null;
  created_at: string;
  answer?: string | null;
}

export interface ApiKeyRecord {
  id: string;
  name: string;
  user_id: string;
  key_prefix: string;
  created_at: string;
  last_used_at: string | null;
  revoked_at: string | null;
}

export interface ConsolidationStatusResponse {
  last_run: string | null;
  current_run: string | null;
}

export interface AuthModeResponse {
  mode: "none" | "api_key";
}

export type {
  EpistemologicalStatus,
  MemoryCategory,
  MemoryScope,
  MemoryType,
  QuestionPriority,
  QuestionStatus,
  SourceType,
};

const API_BASE =
  (typeof import.meta !== "undefined" &&
    (import.meta as ImportMeta & { env?: Record<string, string | undefined> }).env?.[
      "VITE_API_BASE"
    ]) ??
  "";

export function createApiClient(options: ApiClientOptions): {
  buildUrl(path: string): string;
  headers(): HeadersInit;
} {
  return {
    buildUrl(pathname: string) {
      return new URL(pathname, options.baseUrl).toString();
    },
    headers() {
      return options.apiKey ? { "X-API-Key": options.apiKey } : ({} as HeadersInit);
    },
  };
}

function operationUrl(
  operation: { path: string },
  pathParams?: Record<string, string>,
  query?: URLSearchParams
): string {
  let pathname = operation.path;
  for (const [key, value] of Object.entries(pathParams ?? {})) {
    pathname = pathname.replace(`{${key}}`, encodeURIComponent(value));
  }
  const queryString = query?.toString();
  return `${API_BASE}${pathname}${queryString ? `?${queryString}` : ""}`;
}

async function request(
  url: string,
  options?: RequestInit,
  apiKeyResolver?: () => string | null
): Promise<unknown> {
  const apiKey = apiKeyResolver?.();
  const authHeaders: Record<string, string> = apiKey
    ? { Authorization: `Bearer ${apiKey}` }
    : {};
  const response = await fetch(url, {
    headers: {
      "Content-Type": "application/json",
      ...authHeaders,
      ...(options?.headers ?? {}),
    },
    ...options,
  });

  if (response.status === 401) {
    throw new AuthError(response.status);
  }

  if (!response.ok) {
    const text = await response.text().catch(() => response.statusText);
    throw new Error(`${response.status} ${response.statusText}: ${text}`);
  }

  if (response.status === 204) {
    return undefined;
  }

  return response.json();
}

export class AuthError extends Error {
  constructor(public status: number) {
    super("Authentication required");
  }
}

function parse<T>(schema: z.ZodType<T>, data: unknown): T {
  const result = schema.safeParse(data);
  if (!result.success) {
    const summary = result.error.issues
      .slice(0, 3)
      .map((issue: z.ZodIssue) => `${issue.path.join(".")}: ${issue.message}`)
      .join("; ");
    throw new Error(`API response validation failed - ${summary}`);
  }
  return result.data;
}

function buildTagTree(
  nodes: Record<
    string,
    z.infer<typeof ListTagsApiV1TagsGetResponseSchema>["nodes"][string]
  >,
  roots: string[]
): TagNode[] {
  function toNode(tagPath: string): TagNode {
    const node = nodes[tagPath];
    if (!node) {
      return {
        path: tagPath,
        description: "",
        memory_count: 0,
        deprecated: false,
        children: [],
      };
    }

    const children = Object.keys(nodes)
      .filter((candidatePath) => nodes[candidatePath]?.parent_path === tagPath)
      .sort()
      .map(toNode);

    return {
      path: node.path ?? tagPath,
      description: node.description ?? "",
      memory_count: node.memory_count ?? 0,
      deprecated: node.is_deprecated ?? false,
      parent_path: node.parent_path ?? undefined,
      children,
    };
  }

  return roots.slice().sort().map(toNode);
}

function getStoredApiKey(): string | null {
  if (typeof window === "undefined") {
    return null;
  }
  return window.localStorage.getItem("persistag_api_key");
}

function normalizeMemory(record: z.infer<typeof GetMemoryApiV1MemoriesMemoryIdGetResponseSchema>): MemoryRecord {
  return {
    id: record.id ?? "",
    user_id: record.user_id,
    content: record.content,
    importance: record.importance ?? 0,
    memory_type: record.memory_type,
    memory_category: record.memory_category ?? "uncategorized",
    scope: record.scope ?? "global",
    epistemological_status: record.epistemological_status ?? "fact",
    source_type: record.source_type ?? "conversation",
    source_mcp_tool: record.source_mcp_tool ?? undefined,
    source_document_id: record.source_document_id ?? undefined,
    tags: record.tags ?? [],
    pinned: record.pinned ?? false,
    t_valid_start: record.t_valid_start,
    t_valid_end: record.t_valid_end ?? undefined,
    t_system_start: record.t_system_created ?? undefined,
    t_system_invalidated: record.t_system_invalidated ?? undefined,
    created_at: record.created_at ?? record.t_valid_start,
    access_count: record.access_count ?? 0,
    superseded_by: record.superseded_by ?? undefined,
  };
}

function normalizeQuestion(
  question: z.infer<typeof PatchQuestionApiV1QuestionsQuestionIdPatchResponseSchema>
): ClarificationQuestion {
  return {
    id: question.id ?? "",
    user_id: question.user_id,
    question: question.question,
    priority: question.priority ?? "normal",
    status: question.status ?? "pending",
    presented_to_user: question.presented_to_user ?? false,
    presented_at: question.presented_at ?? undefined,
    auto_answerable: question.auto_answerable ?? false,
    mcp_tool_hint: question.mcp_tool_hint ?? undefined,
    created_at: question.created_at ?? "",
    answer: question.answer ?? undefined,
  };
}

function normalizeApiKey(
  record: z.infer<typeof ApiKeyRecordSchema>
): ApiKeyRecord {
  return {
    id: record.id,
    name: record.name,
    user_id: record.user_id,
    key_prefix: record.key_prefix,
    created_at: record.created_at,
    last_used_at: record.last_used_at ?? null,
    revoked_at: record.revoked_at ?? null,
  };
}

function normalizeConsolidationRun(value: unknown): string | null {
  if (!value) return null;
  if (typeof value === "string") return value;
  if (typeof value === "object") {
    const run = value as Record<string, unknown>;
    const completedAt = typeof run.completed_at === "string" ? run.completed_at : null;
    const startedAt = typeof run.started_at === "string" ? run.started_at : null;
    return completedAt ?? startedAt;
  }
  return null;
}

export interface ListMemoriesParams {
  user_id?: string;
  q?: string;
  tags?: string[];
  memory_type?: MemoryType;
  scope?: MemoryScope;
  status?: "valid" | "invalid" | "all";
  sort?: "recent" | "importance" | "created";
  page?: number;
  page_size?: number;
}

export async function listMemories(params: ListMemoriesParams) {
  const searchParams = new URLSearchParams();
  if (params.user_id) searchParams.set("user_id", params.user_id);
  if (params.q) searchParams.set("q", params.q);
  if (params.tags?.length) searchParams.set("tags", params.tags.join(","));
  if (params.memory_type) searchParams.set("memory_types", params.memory_type);
  if (params.status) searchParams.set("status", params.status);
  if (params.sort) searchParams.set("sort", params.sort);
  if (params.page != null) searchParams.set("page", String(params.page));
  if (params.page_size != null) searchParams.set("page_size", String(params.page_size));

  const raw = await request(
    operationUrl(operations.list_memories_api_v1_memories_get, undefined, searchParams),
    undefined,
    getStoredApiKey
  );
  const parsed = parse(ListMemoriesApiV1MemoriesGetResponseSchema, raw);
  return {
    ...parsed,
    items: parsed.items.map(normalizeMemory),
  } satisfies MemoryListResponse;
}

export async function getMemory(id: string) {
  const raw = await request(
    operationUrl(operations.get_memory_api_v1_memories__memory_id__get, {
      memory_id: id,
    }),
    undefined,
    getStoredApiKey
  );
  return normalizeMemory(parse(GetMemoryApiV1MemoriesMemoryIdGetResponseSchema, raw));
}

export async function getMemoryHistory(id: string) {
  const raw = await request(
    operationUrl(operations.get_memory_history_api_v1_memories__memory_id__history_get, {
      memory_id: id,
    }),
    undefined,
    getStoredApiKey
  );
  return parse(GetMemoryHistoryApiV1MemoriesMemoryIdHistoryGetResponseSchema, raw).map(normalizeMemory);
}

export async function patchMemory(id: string, patch: PatchMemoryApiV1MemoriesMemoryIdPatchRequestBody) {
  const raw = await request(
    operationUrl(operations.patch_memory_api_v1_memories__memory_id__patch, {
      memory_id: id,
    }),
    { method: "PATCH", body: JSON.stringify(patch) },
    getStoredApiKey
  );
  return normalizeMemory(parse(PatchMemoryApiV1MemoriesMemoryIdPatchResponseSchema, raw));
}

export async function invalidateMemory(id: string): Promise<void> {
  await request(
    operationUrl(operations.invalidate_memory_api_v1_memories__memory_id__delete, {
      memory_id: id,
    }),
    { method: "DELETE" },
    getStoredApiKey
  );
}

export async function deleteAllMemories(userId: string) {
  const searchParams = new URLSearchParams({ user_id: userId });
  const raw = await request(
    operationUrl(operations.delete_all_memories_api_v1_memories_delete, undefined, searchParams),
    { method: "DELETE" },
    getStoredApiKey
  );
  return parse(DeleteAllMemoriesApiV1MemoriesDeleteResponseSchema, raw);
}

export async function pinMemory(id: string) {
  const raw = await request(
    operationUrl(operations.pin_memory_api_v1_memories__memory_id__pin_post, {
      memory_id: id,
    }),
    { method: "POST" },
    getStoredApiKey
  );
  return normalizeMemory(parse(PinMemoryApiV1MemoriesMemoryIdPinPostResponseSchema, raw));
}

export async function unpinMemory(id: string) {
  const raw = await request(
    operationUrl(operations.unpin_memory_api_v1_memories__memory_id__unpin_post, {
      memory_id: id,
    }),
    { method: "POST" },
    getStoredApiKey
  );
  return normalizeMemory(parse(UnpinMemoryApiV1MemoriesMemoryIdUnpinPostResponseSchema, raw));
}

export async function listTags(): Promise<TagNode[]> {
  const raw = await request(
    operationUrl(operations.list_tags_api_v1_tags_get),
    undefined,
    getStoredApiKey
  );
  const parsed = parse(ListTagsApiV1TagsGetResponseSchema, raw);
  return buildTagTree(parsed.nodes, parsed.roots);
}

export async function createTag(data: CreateTagApiV1TagsPostRequestBody): Promise<void> {
  await request(
    operationUrl(operations.create_tag_api_v1_tags_post),
    { method: "POST", body: JSON.stringify(data) },
    getStoredApiKey
  );
}

export async function mergeTag(pathValue: string, body: MergeTagApiV1TagsPathMergePostRequestBody): Promise<void> {
  await request(
    operationUrl(operations.merge_tag_api_v1_tags__path__merge_post, { path: pathValue }),
    { method: "POST", body: JSON.stringify(body) },
    getStoredApiKey
  );
}

export async function renameTag(pathValue: string, description: string): Promise<void> {
  await request(
    operationUrl(operations.update_tag_api_v1_tags__path__patch, { path: pathValue }),
    { method: "PATCH", body: JSON.stringify({ description }) },
    getStoredApiKey
  );
}

export async function getQuestions(userId: string, status?: QuestionStatus) {
  const searchParams = new URLSearchParams({ user_id: userId });
  if (status) searchParams.set("status", status);
  const raw = await request(
    operationUrl(operations.get_questions_api_v1_questions__get, undefined, searchParams),
    undefined,
    getStoredApiKey
  );
  const parsed = parse(GetQuestionsApiV1QuestionsGetResponseSchema, raw);
  return parsed.questions.map(normalizeQuestion);
}

export async function patchQuestion(id: string, patch: PatchQuestionApiV1QuestionsQuestionIdPatchRequestBody) {
  const raw = await request(
    operationUrl(operations.patch_question_api_v1_questions__question_id__patch, {
      question_id: id,
    }),
    { method: "PATCH", body: JSON.stringify(patch) },
    getStoredApiKey
  );
  return normalizeQuestion(parse(PatchQuestionApiV1QuestionsQuestionIdPatchResponseSchema, raw));
}

export async function getUserStats(userId: string) {
  const raw = await request(
    operationUrl(operations.user_stats_api_v1_admin_stats__user_id__get, {
      user_id: userId,
    }),
    undefined,
    getStoredApiKey
  );
  return parse(UserStatsApiV1AdminStatsUserIdGetResponseSchema, raw);
}

export async function getConsolidationStatus() {
  const raw = await request(
    operationUrl(operations.consolidation_status_api_v1_admin_consolidate_status_get),
    undefined,
    getStoredApiKey
  );
  const parsed = parse(ConsolidationStatusApiV1AdminConsolidateStatusGetResponseSchema, raw);
  return {
    last_run: normalizeConsolidationRun(parsed.last_run),
    current_run: normalizeConsolidationRun(parsed.current_run),
  } satisfies ConsolidationStatusResponse;
}

export async function triggerConsolidation(): Promise<void> {
  await request(
    operationUrl(operations.trigger_consolidation_api_v1_admin_consolidate_post),
    { method: "POST" },
    getStoredApiKey
  );
}

export async function getAuthMode() {
  const raw = await request(
    operationUrl(operations.auth_mode_api_v1_auth_mode_get),
    undefined,
    getStoredApiKey
  );
  const parsed = parse(AuthModeApiV1AuthModeGetResponseSchema, raw) as { mode?: string };
  return {
    mode: parsed.mode === "none" ? "none" : "api_key",
  } satisfies AuthModeResponse;
}

export async function listApiKeys(userId?: string) {
  const searchParams = new URLSearchParams();
  if (userId) searchParams.set("user_id", userId);
  const raw = await request(
    operationUrl(operations.list_api_keys_api_v1_admin_api_keys_get, undefined, searchParams),
    undefined,
    getStoredApiKey
  );
  return parse(ListApiKeysApiV1AdminApiKeysGetResponseSchema, raw).map(normalizeApiKey);
}

export type CreateApiKeyRequest = CreateApiKeyApiV1AdminApiKeysPostRequestBody;

export interface CreateApiKeyResponse {
  key: string;
  record: z.infer<typeof ApiKeyRecordSchema>;
}

export async function createApiKey(body: CreateApiKeyApiV1AdminApiKeysPostRequestBody): Promise<CreateApiKeyResponse> {
  const raw = await request(
    operationUrl(operations.create_api_key_api_v1_admin_api_keys_post),
    { method: "POST", body: JSON.stringify(body) },
    getStoredApiKey
  );
  const parsed = parse(CreateApiKeyApiV1AdminApiKeysPostResponseSchema, raw);
  return { key: parsed.key, record: normalizeApiKey(parsed.record) };
}

export async function revokeApiKey(keyId: string): Promise<void> {
  await request(
    operationUrl(operations.revoke_api_key_api_v1_admin_api_keys__key_id__delete, {
      key_id: keyId,
    }),
    { method: "DELETE" },
    getStoredApiKey
  );
}

export type { MemoryPatch };
