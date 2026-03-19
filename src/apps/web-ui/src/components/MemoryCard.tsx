import { Pin, Tag } from "lucide-react";
import type { MemoryRecord } from "../api/client";

interface Props {
  memory: MemoryRecord;
  onClick: () => void;
}

const scopeColors: Record<string, string> = {
  global: "bg-blue-900/50 text-blue-300 border-blue-700/50",
  session: "bg-purple-900/50 text-purple-300 border-purple-700/50",
};

const statusColors: Record<string, string> = {
  fact: "text-green-400",
  opinion: "text-yellow-400",
  belief: "text-orange-400",
  preference: "text-pink-400",
  hypothesis: "text-cyan-400",
  intention: "text-indigo-400",
};

function importanceBar(importance: number) {
  // importance is stored 0–1; display as 0–10
  const pct = Math.min(100, Math.max(0, importance * 100));
  const color =
    importance >= 0.8
      ? "bg-red-500"
      : importance >= 0.6
        ? "bg-orange-500"
        : importance >= 0.4
          ? "bg-yellow-500"
          : "bg-green-500";
  return (
    <div className="flex items-center gap-1.5">
      <div className="w-16 h-1.5 bg-gray-700 rounded-full overflow-hidden">
        <div
          className={`h-full rounded-full ${color}`}
          style={{ width: `${pct}%` }}
        />
      </div>
      <span className="text-xs text-gray-500">{(importance * 10).toFixed(1)}</span>
    </div>
  );
}

export default function MemoryCard({ memory, onClick }: Props) {
  const isInvalidated = !!memory.t_system_invalidated;

  return (
    <button
      onClick={onClick}
      className={`w-full text-left p-4 rounded-xl border transition-all hover:border-brand-600/60 hover:bg-gray-750 focus:outline-none focus:ring-2 focus:ring-brand-500/50 ${
        isInvalidated
          ? "bg-gray-800/40 border-gray-700/40 opacity-60"
          : "bg-gray-800 border-gray-700"
      }`}
    >
      <div className="flex items-start justify-between gap-3 mb-2">
        {/* Content */}
        <p className="text-sm text-gray-200 line-clamp-3 flex-1 leading-relaxed">
          {memory.content}
        </p>
        {memory.pinned && (
          <Pin className="w-3.5 h-3.5 text-yellow-400 flex-shrink-0 mt-0.5" />
        )}
      </div>

      {/* Meta row */}
      <div className="flex flex-wrap items-center gap-2 mt-3">
        {/* Scope badge */}
        <span
          className={`text-xs px-1.5 py-0.5 rounded-md border font-medium ${scopeColors[memory.scope] ?? "bg-gray-700 text-gray-300 border-gray-600"}`}
        >
          {memory.scope}
        </span>

        {/* Epistemological status */}
        <span
          className={`text-xs font-medium ${statusColors[memory.epistemological_status] ?? "text-gray-400"}`}
        >
          {memory.epistemological_status}
        </span>

        {/* Category */}
        <span className="text-xs text-gray-500">{memory.memory_category}</span>

        {/* Importance */}
        {importanceBar(memory.importance)}

        {/* Invalidated */}
        {isInvalidated && (
          <span className="text-xs bg-red-900/40 text-red-400 border border-red-700/40 px-1.5 py-0.5 rounded-md">
            invalidated
          </span>
        )}
      </div>

      {/* Tags */}
      {memory.tags.length > 0 && (
        <div className="flex flex-wrap gap-1.5 mt-2.5">
          <Tag className="w-3 h-3 text-gray-600 mt-0.5" />
          {memory.tags.slice(0, 5).map((tag) => (
            <span
              key={tag}
              className="text-xs bg-gray-700/60 text-gray-400 px-1.5 py-0.5 rounded"
            >
              {tag}
            </span>
          ))}
          {memory.tags.length > 5 && (
            <span className="text-xs text-gray-600">
              +{memory.tags.length - 5}
            </span>
          )}
        </div>
      )}

      {/* Created at */}
      <p className="text-xs text-gray-600 mt-2">
        {new Date(memory.created_at).toLocaleString()}
      </p>
    </button>
  );
}
