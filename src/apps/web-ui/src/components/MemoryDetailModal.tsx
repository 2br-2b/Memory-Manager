import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ChevronDown,
  ChevronUp,
  Loader2,
  Pin,
  PinOff,
  Save,
  Trash2,
  X,
} from "lucide-react";
import { useEffect, useState } from "react";
import {
  getMemoryHistory,
  invalidateMemory,
  patchMemory,
  pinMemory,
  unpinMemory,
} from "../api/client";
import type { MemoryRecord } from "../api/client";

interface Props {
  memory: MemoryRecord;
  onClose: () => void;
  onUpdated: () => void;
}

function Field({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div>
      <dt className="text-xs font-medium text-gray-500 uppercase tracking-wide mb-0.5">
        {label}
      </dt>
      <dd className="text-sm text-gray-200">{value}</dd>
    </div>
  );
}

export default function MemoryDetailModal({ memory, onClose, onUpdated }: Props) {
  const qc = useQueryClient();
  const [showHistory, setShowHistory] = useState(false);
  const [editing, setEditing] = useState(false);
  const [editContent, setEditContent] = useState(memory.content);
  const [editImportance, setEditImportance] = useState(memory.importance);

  // Reset edit state when memory changes
  useEffect(() => {
    setEditContent(memory.content);
    setEditImportance(memory.importance);
  }, [memory.id, memory.content, memory.importance]);

  const historyQuery = useQuery({
    queryKey: ["memory-history", memory.id],
    queryFn: () => getMemoryHistory(memory.id),
    enabled: showHistory,
  });

  const patchMut = useMutation({
    mutationFn: () =>
      patchMemory(memory.id, {
        content: editContent,
        importance: editImportance,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["memories"] });
      onUpdated();
      setEditing(false);
    },
  });

  const pinMut = useMutation({
    mutationFn: () =>
      memory.pinned ? unpinMemory(memory.id) : pinMemory(memory.id),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["memories"] });
      onUpdated();
    },
  });

  const invalidateMut = useMutation({
    mutationFn: () => invalidateMemory(memory.id),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["memories"] });
      onClose();
    },
  });

  const isInvalidated = !!memory.t_system_invalidated;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-sm p-4"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="bg-gray-900 border border-gray-700 rounded-2xl w-full max-w-2xl max-h-[90vh] flex flex-col shadow-2xl">
        {/* Header */}
        <div className="flex items-center justify-between px-6 py-4 border-b border-gray-800">
          <div className="flex items-center gap-2">
            <h2 className="font-semibold text-gray-100">Memory Detail</h2>
            {memory.pinned && (
              <Pin className="w-4 h-4 text-yellow-400" />
            )}
            {isInvalidated && (
              <span className="text-xs bg-red-900/40 text-red-400 border border-red-700/40 px-2 py-0.5 rounded-full">
                invalidated
              </span>
            )}
          </div>
          <button
            onClick={onClose}
            className="p-1.5 rounded-lg text-gray-500 hover:text-gray-200 hover:bg-gray-800 transition-colors"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto px-6 py-5 space-y-5">
          {/* Content */}
          <div>
            <label className="text-xs font-medium text-gray-500 uppercase tracking-wide mb-1.5 block">
              Content
            </label>
            {editing ? (
              <textarea
                value={editContent}
                onChange={(e) => setEditContent(e.target.value)}
                rows={5}
                className="w-full bg-gray-800 border border-gray-600 rounded-lg px-3 py-2 text-sm text-gray-200 focus:outline-none focus:border-brand-500 focus:ring-1 focus:ring-brand-500 resize-none"
              />
            ) : (
              <p className="text-sm text-gray-200 leading-relaxed whitespace-pre-wrap">
                {memory.content}
              </p>
            )}
          </div>

          {/* Importance */}
          <div>
            <label className="text-xs font-medium text-gray-500 uppercase tracking-wide mb-1.5 block">
              Importance
            </label>
            {editing ? (
              <div className="flex items-center gap-3">
                <input
                  type="range"
                  min={0}
                  max={1}
                  step={0.01}
                  value={editImportance}
                  onChange={(e) =>
                    setEditImportance(parseFloat(e.target.value))
                  }
                  className="flex-1 accent-brand-500"
                />
                <span className="text-sm text-gray-300 w-10 text-right">
                  {(editImportance * 10).toFixed(1)}
                </span>
              </div>
            ) : (
              <span className="text-sm text-gray-200">
                {(memory.importance * 10).toFixed(1)} / 10
              </span>
            )}
          </div>

          {/* Fields grid */}
          <dl className="grid grid-cols-2 gap-4">
            <Field label="ID" value={<code className="text-xs">{memory.id}</code>} />
            <Field label="User" value={memory.user_id} />
            <Field label="Type" value={memory.memory_type} />
            <Field label="Category" value={memory.memory_category} />
            <Field label="Scope" value={memory.scope} />
            <Field label="Epistemological" value={memory.epistemological_status} />
            <Field label="Source" value={memory.source_type} />
            <Field label="Access count" value={memory.access_count} />
            <Field
              label="Created"
              value={new Date(memory.created_at).toLocaleString()}
            />
            <Field
              label="Valid start"
              value={memory.t_valid_start ? new Date(memory.t_valid_start).toLocaleString() : "—"}
            />
            {memory.t_valid_end && (
              <Field
                label="Valid end"
                value={new Date(memory.t_valid_end).toLocaleString()}
              />
            )}
            {memory.t_system_invalidated && (
              <Field
                label="Invalidated"
                value={new Date(memory.t_system_invalidated).toLocaleString()}
              />
            )}
            {memory.superseded_by && (
              <Field
                label="Superseded by"
                value={
                  <code className="text-xs break-all">{memory.superseded_by}</code>
                }
              />
            )}
            {memory.source_mcp_tool && (
              <Field label="MCP tool" value={memory.source_mcp_tool} />
            )}
          </dl>

          {/* Tags */}
          {memory.tags.length > 0 && (
            <div>
              <p className="text-xs font-medium text-gray-500 uppercase tracking-wide mb-2">
                Tags
              </p>
              <div className="flex flex-wrap gap-1.5">
                {memory.tags.map((tag) => (
                  <span
                    key={tag}
                    className="text-xs bg-gray-800 text-gray-400 border border-gray-700 px-2 py-0.5 rounded"
                  >
                    {tag}
                  </span>
                ))}
              </div>
            </div>
          )}

          {/* History accordion */}
          <div>
            <button
              onClick={() => setShowHistory((v) => !v)}
              className="flex items-center gap-1.5 text-sm text-gray-400 hover:text-gray-200 transition-colors"
            >
              {showHistory ? (
                <ChevronUp className="w-4 h-4" />
              ) : (
                <ChevronDown className="w-4 h-4" />
              )}
              Version history
            </button>

            {showHistory && (
              <div className="mt-3 space-y-2">
                {historyQuery.isLoading && (
                  <div className="flex items-center gap-2 text-sm text-gray-500">
                    <Loader2 className="w-4 h-4 animate-spin" />
                    Loading history…
                  </div>
                )}
                {historyQuery.error && (
                  <p className="text-sm text-red-400">
                    Failed to load history.
                  </p>
                )}
                {historyQuery.data?.map((rec) => (
                  <div
                    key={rec.id + rec.t_system_start}
                    className="bg-gray-800 border border-gray-700 rounded-lg p-3 text-sm"
                  >
                    <p className="text-gray-200 text-sm leading-relaxed mb-1">
                      {rec.content}
                    </p>
                    <p className="text-xs text-gray-500">
                      {rec.t_system_start ? new Date(rec.t_system_start).toLocaleString() : "—"}
                      {rec.t_system_invalidated &&
                        ` → ${new Date(rec.t_system_invalidated).toLocaleString()}`}
                    </p>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>

        {/* Footer actions */}
        <div className="px-6 py-4 border-t border-gray-800 flex items-center gap-2 flex-wrap">
          {editing ? (
            <>
              <button
                onClick={() => patchMut.mutate()}
                disabled={patchMut.isPending}
                className="flex items-center gap-1.5 px-3 py-1.5 bg-brand-600 hover:bg-brand-700 text-white text-sm rounded-lg transition-colors disabled:opacity-50"
              >
                {patchMut.isPending ? (
                  <Loader2 className="w-4 h-4 animate-spin" />
                ) : (
                  <Save className="w-4 h-4" />
                )}
                Save
              </button>
              <button
                onClick={() => setEditing(false)}
                className="px-3 py-1.5 bg-gray-700 hover:bg-gray-600 text-sm rounded-lg transition-colors"
              >
                Cancel
              </button>
            </>
          ) : (
            <>
              {!isInvalidated && (
                <button
                  onClick={() => setEditing(true)}
                  className="px-3 py-1.5 bg-gray-700 hover:bg-gray-600 text-sm rounded-lg transition-colors"
                >
                  Edit
                </button>
              )}
              <button
                onClick={() => pinMut.mutate()}
                disabled={pinMut.isPending}
                className="flex items-center gap-1.5 px-3 py-1.5 bg-gray-700 hover:bg-gray-600 text-sm rounded-lg transition-colors disabled:opacity-50"
              >
                {pinMut.isPending ? (
                  <Loader2 className="w-4 h-4 animate-spin" />
                ) : memory.pinned ? (
                  <PinOff className="w-4 h-4" />
                ) : (
                  <Pin className="w-4 h-4" />
                )}
                {memory.pinned ? "Unpin" : "Pin"}
              </button>
              {!isInvalidated && (
                <button
                  onClick={() => {
                    if (confirm("Invalidate this memory? This cannot be undone."))
                      invalidateMut.mutate();
                  }}
                  disabled={invalidateMut.isPending}
                  className="flex items-center gap-1.5 px-3 py-1.5 bg-red-900/50 hover:bg-red-800/60 text-red-300 text-sm rounded-lg transition-colors disabled:opacity-50 ml-auto"
                >
                  {invalidateMut.isPending ? (
                    <Loader2 className="w-4 h-4 animate-spin" />
                  ) : (
                    <Trash2 className="w-4 h-4" />
                  )}
                  Invalidate
                </button>
              )}
            </>
          )}
        </div>
      </div>
    </div>
  );
}
