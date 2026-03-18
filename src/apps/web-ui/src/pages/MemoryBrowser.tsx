import { useQuery } from "@tanstack/react-query";
import { AlertCircle, Loader2, Search, SlidersHorizontal } from "lucide-react";
import { useState } from "react";
import { listMemories, listTags } from "../api/client";
import { useUserIdContext } from "../App";
import MemoryCard from "../components/MemoryCard";
import MemoryDetailModal from "../components/MemoryDetailModal";
import type { MemoryRecord, MemoryScope, MemoryType, TagNode } from "../types/api";

const PAGE_SIZE = 20;

const MEMORY_TYPES: MemoryType[] = [
  "episodic",
  "semantic",
  "procedural",
  "working",
];

export default function MemoryBrowser() {
  const { userId } = useUserIdContext();

  // Filters
  const [q, setQ] = useState("");
  const [debouncedQ, setDebouncedQ] = useState("");
  const [selectedTags, setSelectedTags] = useState<string[]>([]);
  const [scope, setScope] = useState<MemoryScope | "">("");
  const [memoryType, setMemoryType] = useState<MemoryType | "">("");
  const [status, setStatus] = useState<"valid" | "invalid" | "">("");
  const [sort, setSort] = useState<"recent" | "importance">("recent");
  const [page, setPage] = useState(1);
  const [selectedMemory, setSelectedMemory] = useState<MemoryRecord | null>(
    null
  );
  const [showFilters, setShowFilters] = useState(false);

  // Debounce search
  const [searchTimer, setSearchTimer] = useState<ReturnType<
    typeof setTimeout
  > | null>(null);
  function handleSearchChange(val: string) {
    setQ(val);
    if (searchTimer) clearTimeout(searchTimer);
    const t = setTimeout(() => {
      setDebouncedQ(val);
      setPage(1);
    }, 400);
    setSearchTimer(t);
  }

  const memoriesQuery = useQuery({
    queryKey: [
      "memories",
      userId,
      debouncedQ,
      selectedTags,
      scope,
      memoryType,
      status,
      sort,
      page,
    ],
    queryFn: () =>
      listMemories({
        user_id: userId,
        q: debouncedQ || undefined,
        tags: selectedTags.length > 0 ? selectedTags : undefined,
        scope: scope || undefined,
        memory_type: memoryType || undefined,
        status: status || undefined,
        sort,
        page,
        page_size: PAGE_SIZE,
      }),
    enabled: !!userId,
  });

  const tagsQuery = useQuery({
    queryKey: ["tags"],
    queryFn: listTags,
  });

  // Flatten tags for multi-select
  function flattenTags(nodes: TagNode[] | undefined): string[] {
    if (!nodes) return [];
    const result: string[] = [];
    function walk(n: TagNode) {
      result.push(n.path);
      n.children.forEach(walk);
    }
    nodes.forEach(walk);
    return result;
  }

  const allTagPaths = flattenTags(tagsQuery.data);

  function toggleTag(t: string) {
    setPage(1);
    setSelectedTags((prev) =>
      prev.includes(t) ? prev.filter((x) => x !== t) : [...prev, t]
    );
  }

  const data = memoriesQuery.data;

  return (
    <div className="h-full flex flex-col">
      {/* Top bar */}
      <div className="border-b border-gray-800 bg-gray-900/80 backdrop-blur px-6 py-4">
        <div className="flex items-center gap-3">
          <h1 className="text-lg font-semibold text-gray-100 mr-2">
            Memories
          </h1>

          {/* Search */}
          <div className="flex-1 relative">
            <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-gray-500 pointer-events-none" />
            <input
              type="text"
              value={q}
              onChange={(e) => handleSearchChange(e.target.value)}
              placeholder="Search memories…"
              className="w-full bg-gray-800 border border-gray-700 rounded-lg pl-9 pr-3 py-2 text-sm text-gray-200 placeholder-gray-600 focus:outline-none focus:border-brand-500 focus:ring-1 focus:ring-brand-500"
            />
          </div>

          {/* Sort */}
          <select
            value={sort}
            onChange={(e) => {
              setSort(e.target.value as "recent" | "importance");
              setPage(1);
            }}
            className="bg-gray-800 border border-gray-700 rounded-lg px-3 py-2 text-sm text-gray-200 focus:outline-none focus:border-brand-500"
          >
            <option value="recent">Most recent</option>
            <option value="importance">By importance</option>
          </select>

          {/* Filter toggle */}
          <button
            onClick={() => setShowFilters((v) => !v)}
            className={`flex items-center gap-1.5 px-3 py-2 rounded-lg text-sm transition-colors ${
              showFilters || selectedTags.length > 0 || scope || memoryType || status
                ? "bg-brand-700/40 text-brand-300 border border-brand-700/60"
                : "bg-gray-800 text-gray-400 border border-gray-700 hover:text-gray-200"
            }`}
          >
            <SlidersHorizontal className="w-4 h-4" />
            Filters
            {(selectedTags.length > 0 || scope || memoryType || status) && (
              <span className="bg-brand-600 text-white text-xs rounded-full w-4 h-4 flex items-center justify-center leading-none">
                {[
                  selectedTags.length > 0 ? 1 : 0,
                  scope ? 1 : 0,
                  memoryType ? 1 : 0,
                  status ? 1 : 0,
                ].reduce((a, b) => a + b, 0)}
              </span>
            )}
          </button>
        </div>

        {/* Filter panel */}
        {showFilters && (
          <div className="mt-4 grid grid-cols-2 md:grid-cols-4 gap-3">
            {/* Scope */}
            <div>
              <label className="text-xs text-gray-500 mb-1 block">Scope</label>
              <select
                value={scope}
                onChange={(e) => {
                  setScope(e.target.value as MemoryScope | "");
                  setPage(1);
                }}
                className="w-full bg-gray-800 border border-gray-700 rounded-lg px-2.5 py-1.5 text-sm text-gray-200 focus:outline-none focus:border-brand-500"
              >
                <option value="">All scopes</option>
                <option value="global">Global</option>
                <option value="session">Session</option>
              </select>
            </div>

            {/* Memory type */}
            <div>
              <label className="text-xs text-gray-500 mb-1 block">Type</label>
              <select
                value={memoryType}
                onChange={(e) => {
                  setMemoryType(e.target.value as MemoryType | "");
                  setPage(1);
                }}
                className="w-full bg-gray-800 border border-gray-700 rounded-lg px-2.5 py-1.5 text-sm text-gray-200 focus:outline-none focus:border-brand-500"
              >
                <option value="">All types</option>
                {MEMORY_TYPES.map((t) => (
                  <option key={t} value={t}>
                    {t}
                  </option>
                ))}
              </select>
            </div>

            {/* Status */}
            <div>
              <label className="text-xs text-gray-500 mb-1 block">
                Status
              </label>
              <select
                value={status}
                onChange={(e) => {
                  setStatus(e.target.value as "valid" | "invalid" | "");
                  setPage(1);
                }}
                className="w-full bg-gray-800 border border-gray-700 rounded-lg px-2.5 py-1.5 text-sm text-gray-200 focus:outline-none focus:border-brand-500"
              >
                <option value="">All statuses</option>
                <option value="valid">Valid</option>
                <option value="invalid">Invalidated</option>
              </select>
            </div>

            {/* Tag filter */}
            <div>
              <label className="text-xs text-gray-500 mb-1 block">
                Tags{" "}
                {selectedTags.length > 0 && (
                  <button
                    onClick={() => {
                      setSelectedTags([]);
                      setPage(1);
                    }}
                    className="text-brand-400 hover:text-brand-300 ml-1"
                  >
                    (clear)
                  </button>
                )}
              </label>
              <div className="bg-gray-800 border border-gray-700 rounded-lg px-2.5 py-1.5 max-h-24 overflow-y-auto space-y-1">
                {allTagPaths.slice(0, 30).map((t) => (
                  <label
                    key={t}
                    className="flex items-center gap-2 cursor-pointer"
                  >
                    <input
                      type="checkbox"
                      checked={selectedTags.includes(t)}
                      onChange={() => toggleTag(t)}
                      className="accent-brand-500"
                    />
                    <span className="text-xs text-gray-300 font-mono truncate">
                      {t}
                    </span>
                  </label>
                ))}
                {allTagPaths.length === 0 && (
                  <span className="text-xs text-gray-600">No tags</span>
                )}
              </div>
            </div>
          </div>
        )}
      </div>

      {/* Content */}
      <div className="flex-1 overflow-y-auto p-6">
        {/* Loading */}
        {memoriesQuery.isLoading && (
          <div className="flex items-center justify-center py-20">
            <Loader2 className="w-8 h-8 animate-spin text-brand-400" />
          </div>
        )}

        {/* Error */}
        {memoriesQuery.error && (
          <div className="flex items-center gap-3 bg-red-900/20 border border-red-700/40 rounded-xl px-4 py-3 text-red-300">
            <AlertCircle className="w-5 h-5 flex-shrink-0" />
            <span className="text-sm">
              {memoriesQuery.error instanceof Error
                ? memoriesQuery.error.message
                : "Failed to load memories"}
            </span>
          </div>
        )}

        {/* Empty */}
        {data && data.items.length === 0 && (
          <div className="text-center py-20 text-gray-600">
            <p className="text-lg mb-1">No memories found</p>
            <p className="text-sm">Try adjusting your filters or search query</p>
          </div>
        )}

        {/* Results */}
        {data && data.items.length > 0 && (
          <>
            <div className="flex items-center justify-between mb-4">
              <p className="text-sm text-gray-500">
                {data.total} memor{data.total === 1 ? "y" : "ies"} · page{" "}
                {data.page} of {data.pages}
              </p>
            </div>

            <div className="grid grid-cols-1 lg:grid-cols-2 xl:grid-cols-3 gap-3">
              {data.items.map((memory) => (
                <MemoryCard
                  key={memory.id}
                  memory={memory}
                  onClick={() => setSelectedMemory(memory)}
                />
              ))}
            </div>

            {/* Pagination */}
            {data.pages > 1 && (
              <div className="flex items-center justify-center gap-2 mt-8">
                <button
                  onClick={() => setPage((p) => Math.max(1, p - 1))}
                  disabled={page <= 1}
                  className="px-3 py-1.5 bg-gray-800 border border-gray-700 rounded-lg text-sm text-gray-300 hover:bg-gray-700 disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
                >
                  Previous
                </button>
                {Array.from({ length: Math.min(5, data.pages) }, (_, i) => {
                  const pg =
                    data.pages <= 5
                      ? i + 1
                      : Math.max(
                          1,
                          Math.min(
                            data.pages - 4,
                            page - 2
                          )
                        ) + i;
                  return (
                    <button
                      key={pg}
                      onClick={() => setPage(pg)}
                      className={`w-8 h-8 rounded-lg text-sm transition-colors ${
                        pg === page
                          ? "bg-brand-600 text-white"
                          : "bg-gray-800 border border-gray-700 text-gray-400 hover:bg-gray-700"
                      }`}
                    >
                      {pg}
                    </button>
                  );
                })}
                <button
                  onClick={() =>
                    setPage((p) => Math.min(data.pages, p + 1))
                  }
                  disabled={page >= data.pages}
                  className="px-3 py-1.5 bg-gray-800 border border-gray-700 rounded-lg text-sm text-gray-300 hover:bg-gray-700 disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
                >
                  Next
                </button>
              </div>
            )}
          </>
        )}
      </div>

      {/* Memory detail modal */}
      {selectedMemory && (
        <MemoryDetailModal
          memory={selectedMemory}
          onClose={() => setSelectedMemory(null)}
          onUpdated={() => {
            void memoriesQuery.refetch();
            setSelectedMemory(null);
          }}
        />
      )}
    </div>
  );
}
