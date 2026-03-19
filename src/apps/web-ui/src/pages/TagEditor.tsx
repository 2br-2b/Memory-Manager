import { useQuery } from "@tanstack/react-query";
import { AlertCircle, Loader2, Plus, RefreshCw } from "lucide-react";
import { useState } from "react";
import { createTag, listTags } from "../api/client";
import TagTree from "../components/TagTree";
import type { TagNode } from "../api/client";
import { useMutation, useQueryClient } from "@tanstack/react-query";

function countNodes(nodes: TagNode[]): number {
  return nodes.reduce(
    (acc, n) => acc + 1 + countNodes(n.children),
    0
  );
}

export default function TagEditor() {
  const qc = useQueryClient();
  const [showCreateRoot, setShowCreateRoot] = useState(false);
  const [rootPath, setRootPath] = useState("");
  const [rootDesc, setRootDesc] = useState("");

  const tagsQuery = useQuery({
    queryKey: ["tags"],
    queryFn: listTags,
    // poll every 5 s so newly created tags appear automatically
    refetchInterval: 5_000,
  });

  const createRootMut = useMutation({
    mutationFn: () =>
      createTag({
        path: rootPath.trim(),
        description: rootDesc.trim() || undefined,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["tags"] });
      setShowCreateRoot(false);
      setRootPath("");
      setRootDesc("");
    },
  });

  const tagCount = tagsQuery.data ? countNodes(tagsQuery.data) : 0;

  return (
    <div className="h-full flex flex-col">
      {/* Header */}
      <div className="border-b border-gray-800 bg-gray-900/80 backdrop-blur px-6 py-4">
        <div className="flex items-center justify-between">
          <div>
            <h1 className="text-lg font-semibold text-gray-100">Tag Editor</h1>
            {tagsQuery.data && (
              <p className="text-xs text-gray-500 mt-0.5">
                {tagCount} tags in tree
              </p>
            )}
          </div>
          <div className="flex items-center gap-2">
            {/* live indicator */}
            <span
              className="flex items-center gap-1.5 text-xs text-gray-500"
              title="Auto-refreshing every 5 s"
            >
              <span
                className={`w-1.5 h-1.5 rounded-full ${
                  tagsQuery.isFetching ? "bg-green-400 animate-pulse" : "bg-green-600"
                }`}
              />
              live
            </span>
            <button
              onClick={() => void tagsQuery.refetch()}
              className="p-2 rounded-lg text-gray-500 hover:text-gray-200 hover:bg-gray-800 transition-colors"
              title="Refresh now"
            >
              <RefreshCw
                className={`w-4 h-4 ${tagsQuery.isFetching ? "animate-spin" : ""}`}
              />
            </button>
            <button
              onClick={() => setShowCreateRoot(true)}
              className="flex items-center gap-1.5 px-3 py-2 bg-brand-600 hover:bg-brand-700 text-white text-sm rounded-lg transition-colors"
            >
              <Plus className="w-4 h-4" />
              New root tag
            </button>
          </div>
        </div>
      </div>

      {/* Content */}
      <div className="flex-1 overflow-y-auto p-6">
        {tagsQuery.isLoading && (
          <div className="flex items-center justify-center py-20">
            <Loader2 className="w-8 h-8 animate-spin text-brand-400" />
          </div>
        )}

        {tagsQuery.error && (
          <div className="flex items-center gap-3 bg-red-900/20 border border-red-700/40 rounded-xl px-4 py-3 text-red-300">
            <AlertCircle className="w-5 h-5 flex-shrink-0" />
            <span className="text-sm">
              {tagsQuery.error instanceof Error
                ? tagsQuery.error.message
                : "Failed to load tags"}
            </span>
          </div>
        )}

        {tagsQuery.data && tagsQuery.data.length === 0 && (
          <div className="text-center py-20 text-gray-600">
            <p className="text-lg mb-1">No tags yet</p>
            <p className="text-sm">Create a root tag to get started</p>
          </div>
        )}

        {tagsQuery.data && tagsQuery.data.length > 0 && (
          <div className="bg-gray-800/50 border border-gray-700 rounded-xl p-4">
            <div className="text-xs text-gray-600 mb-3 flex items-center gap-4">
              <span>Hover a tag to see actions</span>
              <span className="flex items-center gap-1">
                <span className="text-amber-500">🔒</span> Protected (read-only)
              </span>
            </div>
            <TagTree tags={tagsQuery.data} />
          </div>
        )}
      </div>

      {/* Create root tag modal */}
      {showCreateRoot && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-sm p-4"
          onClick={(e) => {
            if (e.target === e.currentTarget) setShowCreateRoot(false);
          }}
        >
          <div className="bg-gray-900 border border-gray-700 rounded-2xl w-full max-w-md shadow-2xl p-6">
            <h3 className="font-semibold text-gray-100 mb-4">
              Create root tag
            </h3>
            <div className="space-y-3">
              <div>
                <label className="text-xs text-gray-500 mb-1 block">
                  Tag path (e.g. person, project, topic)
                </label>
                <input
                  autoFocus
                  type="text"
                  value={rootPath}
                  onChange={(e) => setRootPath(e.target.value)}
                  className="w-full bg-gray-800 border border-gray-700 rounded-lg px-3 py-2 text-sm text-gray-200 focus:outline-none focus:border-brand-500 focus:ring-1 focus:ring-brand-500"
                  placeholder="root-tag"
                />
              </div>
              <div>
                <label className="text-xs text-gray-500 mb-1 block">
                  Description (optional)
                </label>
                <input
                  type="text"
                  value={rootDesc}
                  onChange={(e) => setRootDesc(e.target.value)}
                  className="w-full bg-gray-800 border border-gray-700 rounded-lg px-3 py-2 text-sm text-gray-200 focus:outline-none focus:border-brand-500 focus:ring-1 focus:ring-brand-500"
                  placeholder="What this tag subtree represents"
                />
              </div>
              {createRootMut.error && (
                <p className="text-sm text-red-400">
                  {createRootMut.error instanceof Error
                    ? createRootMut.error.message
                    : "Failed to create tag"}
                </p>
              )}
              <div className="flex items-center justify-end gap-2 pt-1">
                <button
                  onClick={() => setShowCreateRoot(false)}
                  className="px-3 py-1.5 bg-gray-700 hover:bg-gray-600 text-sm rounded-lg transition-colors"
                >
                  Cancel
                </button>
                <button
                  onClick={() => createRootMut.mutate()}
                  disabled={!rootPath.trim() || createRootMut.isPending}
                  className="flex items-center gap-1.5 px-3 py-1.5 bg-brand-600 hover:bg-brand-700 text-white text-sm rounded-lg transition-colors disabled:opacity-50"
                >
                  {createRootMut.isPending && (
                    <Loader2 className="w-4 h-4 animate-spin" />
                  )}
                  Create
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
