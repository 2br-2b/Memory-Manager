import { z } from "zod";
import {
  AdminStats,
  AdminStatsSchema,
  ApiKeyRecord,
  ApiKeyRecordSchema,
  ApiTagsResponseSchema,
  ClarificationQuestion,
  ClarificationQuestionSchema,
  CreateTagRequest,
  MemoryListResponse,
  MemoryListResponseSchema,
  MemoryPatch,
  MemoryRecord,
  MemoryRecordSchema,
  MergeTagRequest,
  QuestionPatch,
  QuestionStatus,
  QuestionsResponseSchema,
  TagNode,
} from "../types/api";
import { getStoredApiKey } from "../hooks/useApiKey";

const API_BASE = (import.meta.env["VITE_API_BASE"] as string | undefined) ?? "";

// ── Core fetch wrapper ────────────────────────────────────────────────────────

async function request(path: string, options?: RequestInit): Promise<unknown> {
  const url = `${API_BASE}${path}`;
  const apiKey = getStoredApiKey();
  const authHeaders: Record<string, string> = apiKey
    ? { Authorization: `Bearer ${apiKey}` }
    : {};
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json", ...authHeaders, ...(options?.headers ?? {}) },
    ...options,
  });
  if (res.status === 401) {
    // Bubble up as a typed error so the app can show the login screen
    throw new AuthError(res.status);
  }
  if (!res.ok) {
    const text = await res.text().catch(() => res.statusText);
    throw new Error(`${res.status} ${res.statusText}: ${text}`);
  }
  if (res.status === 204) return undefined;
  return res.json();
}

export class AuthError extends Error {
  constructor(public status: number) {
    super("Authentication required");
  }
}

// Parse raw API data through a Zod schema; throw with a clear message on mismatch.
function parse<T>(schema: z.ZodType<T>, data: unknown): T {
  const result = schema.safeParse(data);
  if (!result.success) {
    const summary = result.error.issues
      .slice(0, 3)
      .map((i) => `${i.path.join(".")}: ${i.message}`)
      .join("; ");
    throw new Error(`API response validation failed — ${summary}`);
  }
  return result.data;
}

// ── Tags — build recursive tree from flat API response ────────────────────────

function buildTagTree(nodes: Record<string, z.infer<typeof ApiTagsResponseSchema>["nodes"][string]>, roots: string[]): TagNode[] {
  function toNode(path: string): TagNode {
    const n = nodes[path];
    if (!n) return { path, description: "", memory_count: 0, deprecated: false, children: [] };
    const children = Object.keys(nodes)
      .filter((p) => nodes[p]?.parent_path === path)
      .sort()
      .map(toNode);
    return {
      path: n.path,
      description: n.description,
      memory_count: n.memory_count,
      deprecated: n.is_deprecated,
      parent_path: n.parent_path ?? undefined,
      children,
    };
  }
  return roots.slice().sort().map(toNode);
}

// ── Memories ──────────────────────────────────────────────────────────────────

export interface ListMemoriesParams {
  user_id: string;
  q?: string;
  tags?: string[];
  scope?: string;
  memory_type?: string;
  status?: "valid" | "invalid";
  sort?: "recent" | "importance";
  page?: number;
  page_size?: number;
}

export async function listMemories(params: ListMemoriesParams): Promise<MemoryListResponse> {
  const sp = new URLSearchParams();
  sp.set("user_id", params.user_id);
  if (params.q) sp.set("q", params.q);
  if (params.tags?.length) params.tags.forEach((t) => sp.append("tags", t));
  if (params.scope) sp.set("scope", params.scope);
  if (params.memory_type) sp.set("memory_type", params.memory_type);
  if (params.status) sp.set("status", params.status);
  if (params.sort) sp.set("sort", params.sort);
  if (params.page != null) sp.set("page", String(params.page));
  if (params.page_size != null) sp.set("page_size", String(params.page_size));
  return parse(MemoryListResponseSchema, await request(`/api/v1/memories?${sp.toString()}`));
}

export async function getMemory(id: string): Promise<MemoryRecord> {
  return parse(MemoryRecordSchema, await request(`/api/v1/memories/${id}`));
}

export async function getMemoryHistory(id: string): Promise<MemoryRecord[]> {
  return parse(z.array(MemoryRecordSchema), await request(`/api/v1/memories/${id}/history`));
}

export async function patchMemory(id: string, patch: MemoryPatch): Promise<MemoryRecord> {
  return parse(
    MemoryRecordSchema,
    await request(`/api/v1/memories/${id}`, { method: "PATCH", body: JSON.stringify(patch) })
  );
}

export async function invalidateMemory(id: string): Promise<void> {
  await request(`/api/v1/memories/${id}`, { method: "DELETE" });
}

export async function deleteAllMemories(userId: string): Promise<{ deleted: boolean; memories: number; episodes: number }> {
  const sp = new URLSearchParams({ user_id: userId });
  const raw = await request(`/api/v1/memories?${sp.toString()}`, { method: "DELETE" });
  return raw as { deleted: boolean; memories: number; episodes: number };
}

export async function pinMemory(id: string): Promise<MemoryRecord> {
  return parse(MemoryRecordSchema, await request(`/api/v1/memories/${id}/pin`, { method: "POST" }));
}

export async function unpinMemory(id: string): Promise<MemoryRecord> {
  return parse(MemoryRecordSchema, await request(`/api/v1/memories/${id}/unpin`, { method: "POST" }));
}

// ── Tags ──────────────────────────────────────────────────────────────────────

export async function listTags(): Promise<TagNode[]> {
  const raw = parse(ApiTagsResponseSchema, await request("/api/v1/tags"));
  return buildTagTree(raw.nodes, raw.roots);
}

export async function createTag(data: CreateTagRequest): Promise<void> {
  await request("/api/v1/tags", { method: "POST", body: JSON.stringify(data) });
}

export async function mergeTag(path: string, body: MergeTagRequest): Promise<void> {
  await request(`/api/v1/tags/${encodeURIComponent(path)}/merge`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export async function renameTag(path: string, description: string): Promise<void> {
  await request(`/api/v1/tags/${encodeURIComponent(path)}`, {
    method: "PATCH",
    body: JSON.stringify({ description }),
  });
}

// ── Questions ─────────────────────────────────────────────────────────────────

export async function getQuestions(
  userId: string,
  status?: QuestionStatus
): Promise<ClarificationQuestion[]> {
  const sp = new URLSearchParams({ user_id: userId });
  if (status) sp.set("status", status);
  const raw = parse(QuestionsResponseSchema, await request(`/api/v1/questions/?${sp.toString()}`));
  return raw.questions;
}

export async function patchQuestion(
  id: string,
  patch: QuestionPatch
): Promise<ClarificationQuestion> {
  return parse(
    ClarificationQuestionSchema,
    await request(`/api/v1/questions/${id}`, { method: "PATCH", body: JSON.stringify(patch) })
  );
}

// ── Admin ─────────────────────────────────────────────────────────────────────

export async function getUserStats(userId: string): Promise<AdminStats> {
  return parse(AdminStatsSchema, await request(`/api/v1/admin/stats/${userId}`));
}

export async function getConsolidationStatus(): Promise<{ last_run: string | null; current_run: string | null }> {
  const raw = await request("/api/v1/admin/consolidate/status");
  return raw as { last_run: string | null; current_run: string | null };
}

export async function triggerConsolidation(): Promise<void> {
  await request("/api/v1/admin/consolidate", { method: "POST" });
}

// ── Auth ──────────────────────────────────────────────────────────────────────

export async function getAuthMode(): Promise<{ mode: "none" | "api_key" }> {
  const raw = await request("/api/v1/auth/mode");
  return raw as { mode: "none" | "api_key" };
}

export async function listApiKeys(userId?: string): Promise<ApiKeyRecord[]> {
  const sp = new URLSearchParams();
  if (userId) sp.set("user_id", userId);
  const qs = sp.toString() ? `?${sp.toString()}` : "";
  const raw = await request(`/api/v1/admin/api-keys${qs}`);
  return parse(z.array(ApiKeyRecordSchema), raw);
}

export interface CreateApiKeyRequest {
  name: string;
  user_id: string;
}

export interface CreateApiKeyResponse {
  key: string;
  record: ApiKeyRecord;
}

export async function createApiKey(body: CreateApiKeyRequest): Promise<CreateApiKeyResponse> {
  const raw = await request("/api/v1/admin/api-keys", {
    method: "POST",
    body: JSON.stringify(body),
  });
  const result = raw as { key: string; record: unknown };
  return { key: result.key, record: parse(ApiKeyRecordSchema, result.record) };
}

export async function revokeApiKey(keyId: string): Promise<void> {
  await request(`/api/v1/admin/api-keys/${keyId}`, { method: "DELETE" });
}
