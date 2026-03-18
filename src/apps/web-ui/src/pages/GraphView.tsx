import {
  Background,
  BackgroundVariant,
  Controls,
  Edge,
  EdgeChange,
  MiniMap,
  Node,
  NodeChange,
  NodeMouseHandler,
  ReactFlow,
  ReactFlowProvider,
  useEdgesState,
  useNodesState,
  useReactFlow,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import * as d3 from "d3-force";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertCircle, Loader2, Pause, Play, RefreshCw } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { listMemories } from "../api/client";
import { useUserIdContext } from "../App";
import MemoryDetailModal from "../components/MemoryDetailModal";
import type { MemoryCategory, MemoryRecord } from "../types/api";

const INITIAL_LIMIT = 50;
const NODE_W = 190;
const NODE_H = 60;

// ── Category colour palette ───────────────────────────────────────────────────
const CATEGORY_COLORS: Record<MemoryCategory, string> = {
  trait:         "#6366f1",
  state:         "#22d3ee",
  value:         "#f59e0b",
  goal:          "#34d399",
  anti_goal:     "#f87171",
  relationship:  "#a78bfa",
  event:         "#fb923c",
  procedure:     "#4ade80",
  environment:   "#38bdf8",
  skill:         "#e879f9",
  constraint:    "#facc15",
  habit:         "#2dd4bf",
  identity:      "#c084fc",
  knowledge:     "#60a5fa",
  uncategorized: "#6b7280",
};

// Vivid hues for tag colouring — cycling palette
const TAG_PALETTE = [
  "#6366f1", "#22d3ee", "#f59e0b", "#34d399", "#f87171",
  "#a78bfa", "#fb923c", "#4ade80", "#38bdf8", "#e879f9",
  "#facc15", "#2dd4bf", "#c084fc", "#60a5fa", "#f472b6",
  "#84cc16", "#06b6d4", "#d97706", "#10b981", "#ef4444",
];

// Map each unique top-level tag segment to a colour
function buildTagColorMap(memories: MemoryRecord[]): Map<string, string> {
  const rootSet = new Set<string>();
  for (const m of memories) {
    for (const tag of m.tags) {
      rootSet.add(tag.split("/")[0] ?? tag);
    }
  }
  const map = new Map<string, string>();
  let i = 0;
  for (const root of rootSet) {
    map.set(root, TAG_PALETTE[i % TAG_PALETTE.length] ?? "#6b7280");
    i++;
  }
  return map;
}

// Average colour of a memory's tags (mix RGB of mapped tag colours)
function memoryTagColor(
  m: MemoryRecord,
  tagColorMap: Map<string, string>
): string | null {
  if (m.tags.length === 0) return null;
  let r = 0, g = 0, b = 0, count = 0;
  for (const tag of m.tags) {
    const root = tag.split("/")[0] ?? tag;
    const hex = tagColorMap.get(root);
    if (!hex) continue;
    r += parseInt(hex.slice(1, 3), 16);
    g += parseInt(hex.slice(3, 5), 16);
    b += parseInt(hex.slice(5, 7), 16);
    count++;
  }
  if (count === 0) return null;
  return `rgb(${Math.round(r / count)},${Math.round(g / count)},${Math.round(b / count)})`;
}

function categoryColour(cat: MemoryCategory): string {
  return CATEGORY_COLORS[cat] ?? "#6b7280";
}

function nodeBg(colour: string): string {
  const hex = colour.startsWith("#") ? colour.replace("#", "") : null;
  if (!hex) return "rgba(99,102,241,0.15)";
  const r = parseInt(hex.slice(0, 2), 16);
  const g = parseInt(hex.slice(2, 4), 16);
  const b = parseInt(hex.slice(4, 6), 16);
  return `rgba(${r},${g},${b},0.15)`;
}

// Primary tag root for clustering (first tag's root segment, or "untagged")
function primaryTagRoot(m: MemoryRecord): string {
  if (m.tags.length === 0) return "untagged";
  return m.tags[0]?.split("/")[0] ?? "untagged";
}

// ── Simulation node type ──────────────────────────────────────────────────────
type SimNode = d3.SimulationNodeDatum & {
  id: string;
  cat: MemoryCategory;
  tagRoot: string;
  pinned: boolean;
};

// ── Build edges — no labels, only visual style ────────────────────────────────
function buildEdges(
  memories: MemoryRecord[],
  hoveredId: string | null,
  connectedIds: Set<string>
): Edge[] {
  const allEdges: Edge[] = [];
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

      const isHighlighted =
        hoveredId === null ||
        (connectedIds.has(a.id) && connectedIds.has(b.id));

      allEdges.push({
        id: key,
        source: a.id,
        target: b.id,
        // No labels — they cause visual jank on the hovered node
        style: {
          stroke: isHighlighted ? "#818cf8" : "#374151",
          strokeWidth: isHighlighted
            ? Math.min(3, 0.8 + shared.length * 0.6)
            : 0.5,
          opacity: hoveredId === null ? 0.35 : isHighlighted ? 0.9 : 0.04,
          transition: "opacity 0.2s, stroke-width 0.2s",
          pointerEvents: "none" as const,
        },
        type: "straight",
        animated: isHighlighted && hoveredId !== null,
        selectable: false,
        focusable: false,
      });
    }
  }
  return allEdges;
}

// ── Convert sim positions → ReactFlow nodes ───────────────────────────────────
function simNodesToRFNodes(
  simNodes: SimNode[],
  memoriesById: Map<string, MemoryRecord>,
  hoveredId: string | null,
  connectedIds: Set<string>,
  tagColorMap: Map<string, string>
): Node[] {
  return simNodes.map((n) => {
    const m = memoriesById.get(n.id);
    if (!m) return { id: n.id, data: { label: "" }, position: { x: n.x ?? 0, y: n.y ?? 0 } };

    const borderColour = categoryColour(m.memory_category);
    const tagColour = memoryTagColor(m, tagColorMap);
    const bgColour = tagColour ?? borderColour;
    const bg = nodeBg(bgColour);

    const isHovered = hoveredId === m.id;
    const isFaded = hoveredId !== null && !connectedIds.has(m.id);

    return {
      id: m.id,
      data: {
        label: m.content.slice(0, 52) + (m.content.length > 52 ? "…" : ""),
      },
      position: { x: (n.x ?? 0) - NODE_W / 2, y: (n.y ?? 0) - NODE_H / 2 },
      style: {
        background: bg,
        border: `1.5px solid ${borderColour}${isHovered ? "" : "88"}`,
        borderRadius: "14px",
        color: "#e5e7eb",
        fontSize: "11px",
        width: NODE_W,
        minHeight: NODE_H,
        padding: "8px 10px",
        boxShadow: isHovered
          ? `0 0 20px ${borderColour}66, 0 4px 24px #0008`
          : m.pinned
          ? `0 0 10px ${borderColour}44`
          : "0 2px 8px #0005",
        cursor: "pointer",
        // Use transform instead of scale property to avoid layout shifts
        transform: isHovered ? "scale(1.06)" : "scale(1)",
        opacity: isFaded ? 0.12 : 1,
        transition: "border 0.18s, box-shadow 0.18s, opacity 0.18s, transform 0.18s",
        zIndex: isHovered ? 10 : undefined,
      },
    };
  });
}

// ── Legend ────────────────────────────────────────────────────────────────────
function Legend({ categories }: { categories: MemoryCategory[] }) {
  if (categories.length === 0) return null;
  return (
    <div className="absolute bottom-16 left-3 z-10 bg-gray-900/90 backdrop-blur border border-gray-700 rounded-xl p-3 flex flex-col gap-1.5 max-h-64 overflow-y-auto">
      <p className="text-xs text-gray-500 font-medium mb-0.5">Border = category</p>
      {categories.map((cat) => (
        <div key={cat} className="flex items-center gap-2">
          <span
            className="w-2.5 h-2.5 rounded-full flex-shrink-0"
            style={{ background: categoryColour(cat) }}
          />
          <span className="text-xs text-gray-400">{cat}</span>
        </div>
      ))}
    </div>
  );
}

// ── Inner canvas — needs useReactFlow which requires being inside ReactFlowProvider
interface GraphCanvasProps {
  nodes: Node[];
  edges: Edge[];
  onNodesChange: (changes: NodeChange[]) => void;
  onEdgesChange: (changes: EdgeChange<Edge>[]) => void;
  onNodeClick: NodeMouseHandler;
  onNodeMouseEnter: NodeMouseHandler;
  onNodeMouseLeave: NodeMouseHandler;
  fitViewSignal: number;
  memoriesByIdRef: React.RefObject<Map<string, MemoryRecord>>;
  presentCategories: MemoryCategory[];
}

function GraphCanvas({
  nodes, edges, onNodesChange, onEdgesChange,
  onNodeClick, onNodeMouseEnter, onNodeMouseLeave,
  fitViewSignal, memoriesByIdRef, presentCategories,
}: GraphCanvasProps) {
  const { fitView } = useReactFlow();

  useEffect(() => {
    if (fitViewSignal === 0) return;
    const id = setTimeout(() => {
      void fitView({ padding: 0.15, duration: 400 });
    }, 30);
    return () => clearTimeout(id);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [fitViewSignal]);

  return (
    <div className="w-full h-full relative">
      <ReactFlow
        nodes={nodes}
        edges={edges}
        onNodesChange={onNodesChange}
        onEdgesChange={onEdgesChange}
        onNodeClick={onNodeClick}
        onNodeMouseEnter={onNodeMouseEnter}
        onNodeMouseLeave={onNodeMouseLeave}
        minZoom={0.05}
        maxZoom={4}
        nodesDraggable
        panOnDrag
        edgesUpdatable={false}
        edgesFocusable={false}
      >
        <Background variant={BackgroundVariant.Dots} color="#1f2937" gap={24} />
        <Controls style={{ background: "#111827", border: "1px solid #374151" }} />
        <MiniMap
          nodeColor={(n) => {
            const m = memoriesByIdRef.current?.get(n.id);
            return m ? categoryColour(m.memory_category) : "#374151";
          }}
          maskColor="#09090b99"
          style={{ background: "#111827", border: "1px solid #374151" }}
        />
      </ReactFlow>
      <Legend categories={presentCategories} />
    </div>
  );
}

// ── Build connected-id set for a hovered memory ───────────────────────────────
function buildConnectedIds(
  hoveredId: string | null,
  memories: MemoryRecord[]
): Set<string> {
  if (hoveredId === null) return new Set();
  const hoveredMem = memories.find((m) => m.id === hoveredId);
  if (!hoveredMem) return new Set([hoveredId]);
  const connected = new Set<string>([hoveredId]);
  for (const m of memories) {
    if (m.id === hoveredId) continue;
    if (m.tags.some((t) => hoveredMem.tags.includes(t))) {
      connected.add(m.id);
    }
  }
  return connected;
}

// ── Component ─────────────────────────────────────────────────────────────────
export default function GraphView() {
  const { userId } = useUserIdContext();
  const qc = useQueryClient();
  const [limit, setLimit] = useState(INITIAL_LIMIT);
  const [selectedMemory, setSelectedMemory] = useState<MemoryRecord | null>(null);
  const [hoveredId, setHoveredId] = useState<string | null>(null);
  const [paused, setPaused] = useState(false);
  const [fitViewSignal, setFitViewSignal] = useState(0);
  const [nodes, setNodes, onNodesChange] = useNodesState<Node>([]);
  const [edges, setEdges, onEdgesChange] = useEdgesState<Edge>([]);

  // Stable refs
  const memoriesByIdRef = useRef<Map<string, MemoryRecord>>(new Map());
  const memoriesRef = useRef<MemoryRecord[]>([]);
  const tagColorMapRef = useRef<Map<string, string>>(new Map());
  const hoveredIdRef = useRef<string | null>(null);
  const connectedIdsRef = useRef<Set<string>>(new Set());
  const pausedRef = useRef(false);
  const rafRef = useRef<number | null>(null);
  const simRef = useRef<d3.Simulation<SimNode, d3.SimulationLinkDatum<SimNode>> | null>(null);
  const simNodesRef = useRef<SimNode[]>([]);

  hoveredIdRef.current = hoveredId;
  pausedRef.current = paused;

  const memoriesQuery = useQuery({
    queryKey: ["memories-graph", userId, limit],
    queryFn: () =>
      listMemories({ user_id: userId, sort: "importance", page: 1, page_size: limit }),
    enabled: !!userId,
    refetchInterval: 10_000,
  });

  const memories = memoriesQuery.data?.items ?? [];
  const total = memoriesQuery.data?.total ?? 0;

  // ── Tick loop ─────────────────────────────────────────────────────────────
  const startTicking = useCallback(() => {
    if (rafRef.current !== null) return;

    function tick() {
      const sim = simRef.current;
      if (!sim || pausedRef.current) {
        rafRef.current = null;
        return;
      }
      sim.tick();
      setNodes(
        simNodesToRFNodes(
          simNodesRef.current,
          memoriesByIdRef.current,
          hoveredIdRef.current,
          connectedIdsRef.current,
          tagColorMapRef.current
        )
      );
      if (sim.alpha() > sim.alphaMin()) {
        rafRef.current = requestAnimationFrame(tick);
      } else {
        rafRef.current = null;
      }
    }

    rafRef.current = requestAnimationFrame(tick);
  }, [setNodes]);

  // ── When memories list changes, sync simulation ───────────────────────────
  useEffect(() => {
    if (memories.length === 0) {
      setNodes([]);
      setEdges([]);
      simRef.current?.stop();
      simRef.current = null;
      simNodesRef.current = [];
      return;
    }

    const newById = new Map(memories.map((m) => [m.id as string, m]));
    memoriesByIdRef.current = newById;
    memoriesRef.current = memories;

    const tagColorMap = buildTagColorMap(memories);
    tagColorMapRef.current = tagColorMap;

    const existingById = new Map(simNodesRef.current.map((n) => [n.id, n]));
    const hasAdded = memories.some((m) => !existingById.has(m.id as string));
    const hasRemoved = simNodesRef.current.some((n) => !newById.has(n.id));
    const hasChanges = hasAdded || hasRemoved;
    const isFirstLoad = simNodesRef.current.length === 0;

    // Tag-root cluster centres — arrange unique tag roots in a circle
    const tagRoots = [...new Set(memories.map((m) => primaryTagRoot(m)))];
    const clusterR = Math.max(400, tagRoots.length * 130);
    const clusterCentres = new Map(
      tagRoots.map((root, i) => {
        const angle = (2 * Math.PI * i) / tagRoots.length - Math.PI / 2;
        return [root, { x: Math.cos(angle) * clusterR, y: Math.sin(angle) * clusterR }];
      })
    );

    // Build sim nodes — preserve positions for existing, Vogel spiral for new
    const catNewCount = new Map<string, number>();
    const newSimNodes: SimNode[] = memories.map((m) => {
      const existing = existingById.get(m.id as string);
      if (existing) {
        existing.cat = m.memory_category;
        existing.tagRoot = primaryTagRoot(m);
        existing.pinned = m.pinned;
        return existing;
      }
      const tagRoot = primaryTagRoot(m);
      const centre = clusterCentres.get(tagRoot) ?? { x: 0, y: 0 };
      const idx = catNewCount.get(tagRoot) ?? 0;
      catNewCount.set(tagRoot, idx + 1);
      const r = idx === 0 ? 30 : 80 + Math.sqrt(idx) * 90;
      const angle = idx * 2.399963; // golden angle
      return {
        id: m.id as string,
        cat: m.memory_category,
        tagRoot,
        pinned: m.pinned,
        x: centre.x + Math.cos(angle) * r,
        y: centre.y + Math.sin(angle) * r,
        vx: 0,
        vy: 0,
      };
    });
    simNodesRef.current = newSimNodes;

    const connectedIds = buildConnectedIds(hoveredIdRef.current, memories);
    connectedIdsRef.current = connectedIds;

    const allEdges = buildEdges(memories, hoveredIdRef.current, connectedIds);
    const simLinks: d3.SimulationLinkDatum<SimNode>[] = allEdges.map((e) => ({
      source: e.source as string,
      target: e.target as string,
    }));

    setEdges(allEdges);

    // Stop any running sim/RAF
    simRef.current?.stop();
    if (rafRef.current !== null) {
      cancelAnimationFrame(rafRef.current);
      rafRef.current = null;
    }

    let sim: d3.Simulation<SimNode, d3.SimulationLinkDatum<SimNode>>;

    function makeClusterForce() {
      return () => {
        const alpha = sim.alpha();
        for (const n of newSimNodes) {
          const centre = clusterCentres.get(n.tagRoot);
          if (!centre) continue;
          n.vx = (n.vx ?? 0) + (centre.x - (n.x ?? 0)) * 0.06 * alpha;
          n.vy = (n.vy ?? 0) + (centre.y - (n.y ?? 0)) * 0.06 * alpha;
        }
      };
    }

    sim = d3
      .forceSimulation<SimNode>(newSimNodes)
      .force(
        "link",
        d3
          .forceLink<SimNode, d3.SimulationLinkDatum<SimNode>>(simLinks)
          .id((d) => d.id)
          .distance(220)
          .strength(0.15)
      )
      .force("charge", d3.forceManyBody().strength(-500).distanceMax(900))
      .force("collision", d3.forceCollide<SimNode>(NODE_W / 2 + 28).strength(1).iterations(4))
      .force("cluster", makeClusterForce())
      .force("center", d3.forceCenter(0, 0).strength(0.02))
      .alphaDecay(0.06)
      .alphaMin(0.005)
      .alphaTarget(0)
      .stop();

    simRef.current = sim;

    if (isFirstLoad) {
      sim.alpha(1);
      for (let i = 0; i < 500; i++) sim.tick();
      const settled = simNodesToRFNodes(newSimNodes, newById, hoveredIdRef.current, connectedIds, tagColorMap);
      setNodes(settled);
      setFitViewSignal((s) => s + 1);
      // Small reheat for the settle animation; decays quickly
      sim.alpha(0.08);
    } else if (hasChanges) {
      const current = simNodesToRFNodes(newSimNodes, newById, hoveredIdRef.current, connectedIds, tagColorMap);
      setNodes(current);
      for (const n of newSimNodes) {
        if (!existingById.has(n.id)) {
          n.vx = (Math.random() - 0.5) * 60;
          n.vy = (Math.random() - 0.5) * 60;
        }
      }
      sim.alpha(0.5);
    }
    // No-change refetch: don't reheat — sim stays settled

    if (!pausedRef.current && (isFirstLoad || hasChanges)) startTicking();

    return () => { sim.stop(); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [memoriesQuery.dataUpdatedAt, limit]);

  // ── Rebuild edges + restyle nodes on hover change ─────────────────────────
  useEffect(() => {
    const mems = [...memoriesByIdRef.current.values()];
    if (mems.length === 0) return;

    const connectedIds = buildConnectedIds(hoveredId, mems);
    connectedIdsRef.current = connectedIds;

    setEdges(buildEdges(mems, hoveredId, connectedIds));
    setNodes((prev) =>
      prev.map((n) => {
        const m = memoriesByIdRef.current.get(n.id);
        if (!m) return n;
        const borderColour = categoryColour(m.memory_category);
        const tagColour = memoryTagColor(m, tagColorMapRef.current);
        const bgColour = tagColour ?? borderColour;
        const isHovered = hoveredId === m.id;
        const isFaded = hoveredId !== null && !connectedIds.has(m.id);
        return {
          ...n,
          style: {
            ...n.style,
            background: nodeBg(bgColour),
            border: `1.5px solid ${borderColour}${isHovered ? "" : "88"}`,
            boxShadow: isHovered
              ? `0 0 20px ${borderColour}66, 0 4px 24px #0008`
              : m.pinned
              ? `0 0 10px ${borderColour}44`
              : "0 2px 8px #0005",
            transform: isHovered ? "scale(1.06)" : "scale(1)",
            opacity: isFaded ? 0.12 : 1,
          },
        };
      })
    );
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hoveredId]);

  // ── Pause / resume ────────────────────────────────────────────────────────
  const togglePause = useCallback(() => {
    setPaused((p) => {
      const next = !p;
      pausedRef.current = next;
      if (!next) {
        simRef.current?.alpha(0.12);
        if (rafRef.current !== null) cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
        startTicking();
      }
      return next;
    });
  }, [startTicking]);

  // ── Node drag: pin during drag, release with bounce ───────────────────────
  const handleNodesChange = useCallback(
    (changes: NodeChange[]) => {
      const nonPositionChanges = changes.filter((c) => c.type !== "position");
      if (nonPositionChanges.length > 0) onNodesChange(nonPositionChanges);

      for (const change of changes) {
        if (change.type === "position" && change.position) {
          const sn = simNodesRef.current.find((n) => n.id === change.id);
          if (sn) {
            sn.x = change.position.x + NODE_W / 2;
            sn.y = change.position.y + NODE_H / 2;
            if (change.dragging) {
              sn.fx = sn.x;
              sn.fy = sn.y;
              sn.vx = 0;
              sn.vy = 0;
              simRef.current?.alpha(0.2);
              if (!pausedRef.current) startTicking();
            } else {
              sn.fx = null;
              sn.fy = null;
              simRef.current?.alpha(0.3);
              if (!pausedRef.current) startTicking();
            }
          }
        }
      }
    },
    [onNodesChange, startTicking]
  );

  const onNodeClick: NodeMouseHandler = useCallback((_evt, node) => {
    const m = memoriesByIdRef.current.get(node.id);
    if (m) setSelectedMemory(m);
  }, []);

  const onNodeMouseEnter: NodeMouseHandler = useCallback((_evt, node) => {
    setHoveredId(node.id);
  }, []);

  const onNodeMouseLeave: NodeMouseHandler = useCallback(() => {
    setHoveredId(null);
  }, []);

  const presentCategories = [
    ...new Set(memories.map((m) => m.memory_category)),
  ] as MemoryCategory[];

  return (
    <div className="h-full flex flex-col">
      {/* Header */}
      <div className="border-b border-gray-800 bg-gray-900/80 backdrop-blur px-6 py-4 flex items-center justify-between z-10 flex-shrink-0">
        <div>
          <h1 className="text-lg font-semibold text-gray-100">Graph View</h1>
          <p className="text-xs text-gray-500 mt-0.5">
            {memoriesQuery.data
              ? `${memories.length} of ${total} memories — hover to highlight · drag to reposition`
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
            onClick={togglePause}
            className={`flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-sm transition-colors border ${
              paused
                ? "bg-indigo-900/40 border-indigo-700/60 text-indigo-300 hover:bg-indigo-800/50"
                : "bg-gray-800 border-gray-700 text-gray-400 hover:text-gray-200 hover:bg-gray-700"
            }`}
            title={paused ? "Resume animations" : "Pause animations"}
          >
            {paused ? <Play className="w-3.5 h-3.5" /> : <Pause className="w-3.5 h-3.5" />}
            {paused ? "Resume animations" : "Pause animations"}
          </button>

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
            <p className="text-lg mb-1">No memories to display 😢</p>
            <p className="text-sm">Use PersisTag in your LLM conversations first!</p>
          </div>
        </div>
      )}

      {/* Graph */}
      {!memoriesQuery.isLoading && memories.length > 0 && (
        <div className="flex-1 relative overflow-hidden">
          <ReactFlowProvider>
            <GraphCanvas
              nodes={nodes}
              edges={edges}
              onNodesChange={handleNodesChange}
              onEdgesChange={onEdgesChange}
              onNodeClick={onNodeClick}
              onNodeMouseEnter={onNodeMouseEnter}
              onNodeMouseLeave={onNodeMouseLeave}
              fitViewSignal={fitViewSignal}
              memoriesByIdRef={memoriesByIdRef}
              presentCategories={presentCategories}
            />
          </ReactFlowProvider>
        </div>
      )}

      {/* Full-featured memory detail modal (with edit) */}
      {selectedMemory && (
        <MemoryDetailModal
          memory={selectedMemory}
          onClose={() => setSelectedMemory(null)}
          onUpdated={() => {
            void qc.invalidateQueries({ queryKey: ["memories-graph"] });
            setSelectedMemory(null);
          }}
        />
      )}
    </div>
  );
}
