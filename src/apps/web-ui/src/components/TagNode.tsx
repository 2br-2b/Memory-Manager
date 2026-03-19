import { ChevronDown, ChevronRight, Lock, Merge, Plus, Tag } from "lucide-react";
import { useState } from "react";
import type { TagNode as TagNodeType } from "../api/client";

const PROTECTED_PREFIXES = ["source.", "context.system."];

function isProtected(path: string): boolean {
  return PROTECTED_PREFIXES.some(
    (prefix) => path === prefix.slice(0, -1) || path.startsWith(prefix)
  );
}

interface Props {
  node: TagNodeType;
  depth?: number;
  onCreateChild: (parentPath: string) => void;
  onMerge: (path: string) => void;
  onRename: (path: string, currentDescription: string) => void;
}

export default function TagNode({
  node,
  depth = 0,
  onCreateChild,
  onMerge,
  onRename,
}: Props) {
  const [expanded, setExpanded] = useState(depth < 2);
  const protected_ = isProtected(node.path);
  const hasChildren = node.children.length > 0;

  return (
    <div>
      <div
        className={`group flex items-center gap-1.5 py-1.5 px-2 rounded-lg hover:bg-gray-800 transition-colors ${
          node.deprecated ? "opacity-50" : ""
        }`}
        style={{ paddingLeft: `${depth * 16 + 8}px` }}
      >
        {/* Expand toggle */}
        <button
          onClick={() => setExpanded((v) => !v)}
          className={`w-4 h-4 flex-shrink-0 text-gray-600 ${hasChildren ? "hover:text-gray-300" : "invisible"}`}
        >
          {hasChildren &&
            (expanded ? (
              <ChevronDown className="w-4 h-4" />
            ) : (
              <ChevronRight className="w-4 h-4" />
            ))}
        </button>

        {/* Tag icon */}
        {protected_ ? (
          <Lock className="w-3.5 h-3.5 text-amber-500 flex-shrink-0" />
        ) : (
          <Tag className="w-3.5 h-3.5 text-gray-500 flex-shrink-0" />
        )}

        {/* Path */}
        <span className="text-sm text-gray-200 font-mono flex-1 min-w-0 truncate">
          {node.path}
        </span>

        {/* Memory count */}
        <span className="text-xs text-gray-600 flex-shrink-0">
          {node.memory_count}
        </span>

        {/* Description */}
        {node.description && (
          <span className="text-xs text-gray-500 hidden group-hover:block truncate max-w-40">
            {node.description}
          </span>
        )}

        {/* Deprecated badge */}
        {node.deprecated && (
          <span className="text-xs bg-red-900/30 text-red-400 px-1 py-0.5 rounded flex-shrink-0">
            deprecated
          </span>
        )}

        {/* Actions (hidden unless hover, only for non-protected) */}
        {!protected_ && (
          <div className="flex items-center gap-1 opacity-0 group-hover:opacity-100 transition-opacity flex-shrink-0">
            <button
              onClick={() => onRename(node.path, node.description ?? "")}
              className="p-1 rounded text-gray-500 hover:text-gray-200 hover:bg-gray-700 transition-colors text-xs"
              title="Edit description"
            >
              Edit
            </button>
            <button
              onClick={() => onCreateChild(node.path)}
              className="p-1 rounded text-gray-500 hover:text-green-300 hover:bg-gray-700 transition-colors"
              title="Create child tag"
            >
              <Plus className="w-3.5 h-3.5" />
            </button>
            <button
              onClick={() => onMerge(node.path)}
              className="p-1 rounded text-gray-500 hover:text-orange-300 hover:bg-gray-700 transition-colors"
              title="Merge into another tag"
            >
              <Merge className="w-3.5 h-3.5" />
            </button>
          </div>
        )}
      </div>

      {/* Children */}
      {expanded && hasChildren && (
        <div>
          {node.children.map((child) => (
            <TagNode
              key={child.path}
              node={child}
              depth={depth + 1}
              onCreateChild={onCreateChild}
              onMerge={onMerge}
              onRename={onRename}
            />
          ))}
        </div>
      )}
    </div>
  );
}
