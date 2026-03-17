import {
  Background,
  BackgroundVariant,
  Controls,
  Edge,
  MiniMap,
  Node,
  NodeMouseHandler,
  ReactFlow,
  useEdgesState,
  useNodesState,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import * as d3 from "d3-force";
import { useQuery } from "@tanstack/react-query";
import { AlertCircle, Loader2, RefreshCw, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { listMemories } from "../api/client";
import { useUserIdContext } from "../App";
import type { MemoryRecord } from "../types/api";

const INITIAL_LIMIT = 50;
const NODE_W = 200;
const NODE_H = 64;

// --- colour helpers ---------------------------------------------------------

function importanceColour(importance: number): string {
  // map 0–10 → dark blue through bright indigo/purple
  const t = Math.min(1, Math.max(0, importance / 10));
  const r = Math.round(31 + t * (99 - 31));
  const g = Math.round(41 + t * (50 - 41));
  const b = Math.round(55 + t * (200 - 55));
  return `rgb(${r},${g},${b})`;
}

function buildGraph(memories: MemoryRecord[]): {
  nodes: Node[];
  edges: Edge[];
} {
  // --- edges (shared tags) --------------------------------------------------
  const edges: Edge[] = [];
  const seen = new Set<string>();
  for (let i = 0; i < memories.length; i++) {
    for (let j = i + 1; j < memories.length; j++) {
      const a = memories[i];
      const b = memories[j];
      const shared = a.tags.filter((t) => b.tags.includes(t));
      if (shared.length === 0) continue;
      const key = `${a.id}--${b.id}`;
      if (seen.has(key)) continue;
      seen.add(key);
      edges.push({
        id: key,
        source: a.id,
        target: b.id,
        label: shared[0],
        labelStyle: { fill: "#6b7280", fontSize: 9 },
        style: {
          stroke: "#4b5563",
          strokeWidth: Math.min(3, 0.5 + shared.length * 0.5),
          opacity: 0.7,
        },
        type: "straight",
      });
    }
  }

  // build adjacency for link distance: more shared tags → shorter spring
  const linkMap = new Map<string, number>();
  for (const e of edges) {
    linkMap.set(`${e.source}--${e.target}`, (e.style?.strokeWidth as number) ?? 1);
  }

  // --- d3-force layout ------------------------------------------------------
  type SimNode = d3.SimulationNodeDatum & { id: string };
  const simNodes: SimNode[] = memories.map((m) => ({ id: m.id }));
  const simLinks: d3.SimulationLinkDatum<SimNode>[] = edges.map((e) => ({
    source: e.source,
    target: e.target,
  }));

  const sim = d3
    .forceSimulation(simNodes)
    .force(
      "link",
      d3
        .forceLink<SimNode, d3.SimulationLinkDatum<SimNode>>(simLinks)
        .id((d) => d.id)
        .distance((l) => {
          const key = `${(l.source as SimNode).id}--${(l.target as SimNode).id}`;
          const w = linkMap.get(key) ?? 1;
          return Math.max(180, 380 - w * 60);
        })
        .strength(0.4)
    )
    .force("charge", d3.forceManyBody().strength(-350))
    .force("collision", d3.forceCollide(NODE_W / 2 + 20))
    .force("center", d3.forceCenter(0, 0))
    .stop();

  // run synchronously (120 ticks is plenty for a static layout)
  sim.tick(120);

  const posMap = new Map(simNodes.map((n) => [n.id, { x: n.x ?? 0, y: n.y ?? 0 }]));

  const nodes: Node[] = memories.map((m) => {
    const pos = posMap.get(m.id) ?? { x: 0, y: 0 };
    return {
      id: m.id,
      data: {
        label: m.content.slice(0, 55) + (m.content.length > 55 ? "…" : ""),
      },
      position: { x: pos.x - NODE_W / 2, y: pos.y - NODE_H / 2 },
      style: {
        background: importanceColour(m.importance),
        border: m.pinned ? "2px solid #818cf8" : "1px solid #374151",
        borderRadius: "12px",
        color: "#e5e7eb",
        fontSize: "11px",
        width: NODE_W,
        minHeight: NODE_H,
        padding: "8px 10px",
        boxShadow: m.pinned ? "0 0 12px #818cf844" : undefined,
        cursor: "pointer",
        transition: "border 0.15s, box-shadow 0.15s",
      },
    };
  });

  return { nodes, edges };
}

// ---------------------------------------------------------------------------

export default function GraphView() {
  const { userId } = useUserIdContext();
  const [limit, setLimit] = useState(INITIAL_LIMIT);
  const [selectedMemory, setSelectedMemory] = useState<MemoryRecord | null>(null);
  const [nodes, setNodes, onNodesChange] = useNodesState<Node>([]);
  const [edges, setEdges, onEdgesChange] = useEdgesState<Edge>([]);
  // keep a ref to memories for click handler without stale closure
  const memoriesRef = useRef<MemoryRecord[]>([]);

  const memoriesQuery = useQuery({
    queryKey: ["memories-graph", userId, limit],
    queryFn: () =>
      listMemories({ user_id: userId, sort: "importance", page: 1, page_size: limit }),
    enabled: !!userId,
    // auto-refresh every 10 s so new memories appear automatically
    refetchInterval: 10_000,
  });

  const memories = memoriesQuery.data?.items ?? [];
  const total = memoriesQuery.data?.total ?? 0;
  memoriesRef.current = memories;

  useEffect(() => {
    if (memories.length === 0) {
      setNodes([]);
      setEdges([]);
      return;
    }
    const { nodes: newNodes, edges: newEdges } = buildGraph(memories);
    setNodes(newNodes);
    setEdges(newEdges);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [memoriesQuery.dataUpdatedAt, limit]);

  const onNodeClick: NodeMouseHandler = useCallback((_evt, node) => {
    const m = memoriesRef.current.find((x) => x.id === node.id);
    if (m) setSelectedMemory(m);
  }, []);

  return (
    <div className="h-full flex flex-col">
      {/* Header */}
      <div className="border-b border-gray-800 bg-gray-900/80 backdrop-blur px-6 py-4 flex items-center justify-between z-10 flex-shrink-0">
        <div>
          <h1 className="text-lg font-semibold text-gray-100">Graph View</h1>
          <p className="text-xs text-gray-500 mt-0.5">
            {memoriesQuery.data
              ? `${memories.length} of ${total} memories — edges = shared tags — force layout`
              : "Loading…"}
          </p>
        </div>
        <div className="flex items-center gap-2">
          {total > limit && (
            <button
              onClick={() => setLimit((l) => l + 50)}
              className="px-3 py-1.5 bg-gray-800 border border-gray-700 text-sm text-gray-300 hover:bg-gray-700 rounded-lg transition-colors"
            >
              Load 50 more
            </button>
          )}
          <button
            onClick={() => void memoriesQuery.refetch()}
            className="p-2 rounded-lg text-gray-500 hover:text-gray-200 hover:bg-gray-800 transition-colors"
            title="Refresh now"
          >
            <RefreshCw
              className={`w-4 h-4 ${memoriesQuery.isFetching ? "animate-spin" : ""}`}
            />
          </button>
        </div>
      </div>

      {/* Loading */}
      {memoriesQuery.isLoading && (
        <div className="flex-1 flex items-center justify-center">
          <Loader2 className="w-8 h-8 animate-spin text-indigo-400" />
        </div>
      )}

      {/* Error */}
      {memoriesQuery.error && (
        <div className="flex-1 flex items-center justify-center p-6">
          <div className="flex items-center gap-3 bg-red-900/20 border border-red-700/40 rounded-xl px-4 py-3 text-red-300">
            <AlertCircle className="w-5 h-5 flex-shrink-0" />
            <span className="text-sm">
              {memoriesQuery.error instanceof Error
                ? memoriesQuery.error.message
                : "Failed to load memories"}
            </span>
          </div>
        </div>
      )}

      {/* Empty */}
      {!memoriesQuery.isLoading && memories.length === 0 && !memoriesQuery.error && (
        <div className="flex-1 flex items-center justify-center text-gray-600">
          <div className="text-center">
            <p className="text-lg mb-1">No memories to display</p>
            <p className="text-sm">Ingest some turns first</p>
          </div>
        </div>
      )}

      {/* Graph + sidebar */}
      {!memoriesQuery.isLoading && memories.length > 0 && (
        <div className="flex-1 flex overflow-hidden">
          {/* React Flow */}
          <div className="flex-1 min-w-0">
            <ReactFlow
              nodes={nodes}
              edges={edges}
              onNodesChange={onNodesChange}
              onEdgesChange={onEdgesChange}
              onNodeClick={onNodeClick}
              fitView
              fitViewOptions={{ padding: 0.15 }}
              minZoom={0.05}
              maxZoom={4}
              nodesDraggable
              panOnDrag
            >
              <Background variant={BackgroundVariant.Dots} color="#1f2937" gap={24} />
              <Controls style={{ background: "#111827", border: "1px solid #374151" }} />
              <MiniMap
                nodeColor={(n) => (n.style?.background as string | undefined) ?? "#1f2937"}
                maskColor="#09090b99"
                style={{ background: "#111827", border: "1px solid #374151" }}
              />
            </ReactFlow>
          </div>

          {/* Detail sidebar */}
          {selectedMemory && (
            <div className="w-72 flex-shrink-0 border-l border-gray-800 bg-gray-900 overflow-y-auto p-4 flex flex-col gap-3">
              <div className="flex items-center justify-between">
                <h2 className="font-semibold text-sm text-gray-100">Memory</h2>
                <button
                  onClick={() => setSelectedMemory(null)}
                  className="p-1 rounded text-gray-500 hover:text-gray-200 hover:bg-gray-800"
                >
                  <X className="w-4 h-4" />
                </button>
              </div>

              <p className="text-sm text-gray-200 leading-relaxed">
                {selectedMemory.content}
              </p>

              <dl className="grid grid-cols-2 gap-x-3 gap-y-1.5 text-xs">
                {(
                  [
                    ["Importance", selectedMemory.importance.toFixed(1)],
                    ["Type", selectedMemory.memory_type],
                    ["Category", selectedMemory.memory_category],
                    ["Scope", selectedMemory.scope],
                    ["Status", selectedMemory.epistemological_status],
                    ["Accesses", String(selectedMemory.access_count)],
                  ] as [string, string][]
                ).map(([label, value]) => (
                  <div key={label}>
                    <dt className="text-gray-500">{label}</dt>
                    <dd className="text-gray-300">{value}</dd>
                  </div>
                ))}
              </dl>

              {selectedMemory.tags.length > 0 && (
                <div>
                  <p className="text-xs text-gray-500 mb-1.5">Tags</p>
                  <div className="flex flex-wrap gap-1">
                    {selectedMemory.tags.map((t) => (
                      <span
                        key={t}
                        className="text-xs bg-gray-800 text-gray-400 border border-gray-700 px-1.5 py-0.5 rounded font-mono"
                      >
                        {t}
                      </span>
                    ))}
                  </div>
                </div>
              )}

              <p className="text-xs text-gray-600 mt-auto">
                {new Date(selectedMemory.created_at).toLocaleString()}
              </p>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
