import { FormEvent, MouseEvent, useCallback, useEffect, useMemo, useState } from "react";

import {
  analyzeRepository,
  fetchArchitectureGraph,
  fetchArchitectureOverview,
  fetchCallGraph,
  fetchRepositoryDependencies,
  fetchRepositorySymbols,
  fetchSymbolDetail,
  traceCallChains,
} from "../api/client";
import type {
  ArchitectureGraphResponse,
  ArchitectureOverviewResponse,
  CallChainResponse,
  CallGraphResponse,
  CodeSymbol,
  DependencyListResponse,
  GraphEdge,
  GraphEdgeType,
  GraphNode,
  GraphNodeType,
  GraphViewType,
  RepositoryMetadata,
  ResolutionStatus,
  SymbolDetailResponse,
  SymbolListResponse,
} from "../types/api";

interface CodeIntelligencePanelProps {
  repository: RepositoryMetadata | null;
  languageOptions: string[];
}

type CodeIntelTab = "overview" | "graph" | "symbols" | "dependencies" | "calls";

const ALL_NODE_TYPES: GraphNodeType[] = [
  "directory",
  "file",
  "module",
  "class",
  "function",
  "method",
];

const ALL_EDGE_TYPES: GraphEdgeType[] = [
  "CONTAINS",
  "IMPORTS",
  "DEFINES",
  "INHERITS",
  "CALLS",
  "DEPENDS_ON",
];

const NODE_COLORS: Record<GraphNodeType, { fill: string; stroke: string; badge: string }> = {
  repository: {
    fill: "#1e1b4b",
    stroke: "#818cf8",
    badge: "border-indigo-500/40 bg-indigo-500/15 text-indigo-200",
  },
  directory: {
    fill: "#1e293b",
    stroke: "#64748b",
    badge: "border-slate-600 bg-slate-800 text-slate-200",
  },
  file: {
    fill: "#0f172a",
    stroke: "#38bdf8",
    badge: "border-sky-500/40 bg-sky-500/15 text-sky-200",
  },
  module: {
    fill: "#042f2e",
    stroke: "#2dd4bf",
    badge: "border-teal-500/40 bg-teal-500/15 text-teal-200",
  },
  class: {
    fill: "#2e1065",
    stroke: "#c084fc",
    badge: "border-purple-500/40 bg-purple-500/15 text-purple-200",
  },
  function: {
    fill: "#052e16",
    stroke: "#34d399",
    badge: "border-emerald-500/40 bg-emerald-500/15 text-emerald-200",
  },
  method: {
    fill: "#451a03",
    stroke: "#fbbf24",
    badge: "border-amber-500/40 bg-amber-500/15 text-amber-200",
  },
};

const RESOLUTION_BADGE: Record<ResolutionStatus, string> = {
  resolved: "border-emerald-500/40 bg-emerald-500/10 text-emerald-300",
  partially_resolved: "border-sky-500/40 bg-sky-500/10 text-sky-300",
  ambiguous: "border-amber-500/40 bg-amber-500/10 text-amber-300",
  unresolved: "border-slate-700 bg-slate-800/80 text-slate-300",
};

interface PositionedNode {
  node: GraphNode;
  x: number;
  y: number;
}

function computeLayeredLayout(
  nodes: GraphNode[],
  width = 880,
  height = 480,
): { positioned: Map<string, PositionedNode>; canvasWidth: number; canvasHeight: number } {
  const layerOrder: GraphNodeType[] = [
    "repository",
    "directory",
    "file",
    "module",
    "class",
    "function",
    "method",
  ];
  const buckets = new Map<GraphNodeType, GraphNode[]>();
  for (const t of layerOrder) buckets.set(t, []);
  for (const node of nodes) {
    const list = buckets.get(node.type) ?? [];
    list.push(node);
    buckets.set(node.type, list);
  }

  const activeLayers = layerOrder.filter((t) => (buckets.get(t)?.length ?? 0) > 0);
  const positioned = new Map<string, PositionedNode>();
  if (activeLayers.length === 0) {
    return { positioned, canvasWidth: width, canvasHeight: height };
  }

  const maxPerColumn = Math.max(...activeLayers.map((t) => buckets.get(t)?.length ?? 1), 1);
  const canvasHeight = Math.max(height, maxPerColumn * 52 + 80);
  const canvasWidth = Math.max(width, activeLayers.length * 195 + 120);
  const colSpacing =
    activeLayers.length === 1 ? 0 : (canvasWidth - 180) / (activeLayers.length - 1);

  activeLayers.forEach((layerType, colIdx) => {
    const items = buckets.get(layerType) ?? [];
    const x = activeLayers.length === 1 ? canvasWidth / 2 : 90 + colIdx * colSpacing;
    const rowSpacing = items.length === 1 ? 0 : (canvasHeight - 90) / (items.length - 1);
    items.forEach((node, rowIdx) => {
      const y = items.length === 1 ? canvasHeight / 2 : 45 + rowIdx * rowSpacing;
      positioned.set(node.id, { node, x, y });
    });
  });

  return { positioned, canvasWidth, canvasHeight };
}

function truncateLabel(text: string, maxLen = 22): string {
  return text.length > maxLen ? `${text.slice(0, maxLen - 1)}…` : text;
}

function InteractiveSvgGraph({
  nodes,
  edges,
  selectedNodeId,
  onSelectNode,
  emptyMessage,
}: {
  nodes: GraphNode[];
  edges: GraphEdge[];
  selectedNodeId: string | null;
  onSelectNode: (node: GraphNode) => void;
  emptyMessage: string;
}) {
  const [zoom, setZoom] = useState(1);
  const [pan, setPan] = useState({ x: 0, y: 0 });
  const [dragStart, setDragStart] = useState<{ x: number; y: number } | null>(null);

  useEffect(() => {
    setZoom(1);
    setPan({ x: 0, y: 0 });
  }, [nodes.length, edges.length]);

  const { positioned, canvasWidth, canvasHeight } = useMemo(
    () => computeLayeredLayout(nodes),
    [nodes],
  );

  const neighborIds = useMemo(() => {
    const set = new Set<string>();
    if (!selectedNodeId) return set;
    set.add(selectedNodeId);
    for (const edge of edges) {
      if (edge.source === selectedNodeId) set.add(edge.target);
      if (edge.target === selectedNodeId) set.add(edge.source);
    }
    return set;
  }, [edges, selectedNodeId]);

  if (nodes.length === 0) {
    return (
      <div className="rounded-lg border border-dashed border-slate-700 bg-slate-950/50 p-6 text-center text-xs text-slate-400">
        {emptyMessage}
      </div>
    );
  }

  function handleMouseDown(e: MouseEvent<SVGSVGElement>) {
    if ((e.target as HTMLElement).closest("[data-graph-node='true']")) return;
    setDragStart({ x: e.clientX - pan.x, y: e.clientY - pan.y });
  }

  function handleMouseMove(e: MouseEvent<SVGSVGElement>) {
    if (!dragStart) return;
    setPan({ x: e.clientX - dragStart.x, y: e.clientY - dragStart.y });
  }

  function handleMouseUp() {
    setDragStart(null);
  }

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
        <div className="flex flex-wrap items-center gap-2 text-slate-400">
          <span>{nodes.length} nodes</span>
          <span>•</span>
          <span>{edges.length} edges</span>
          <span>•</span>
          <span>Drag canvas to pan, click nodes to inspect</span>
        </div>
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={() => setZoom((z) => Math.max(0.4, Number((z - 0.15).toFixed(2))))}
            className="rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-200 hover:border-slate-500"
            aria-label="Zoom out graph"
          >
            -
          </button>
          <span className="min-w-[3.2rem] text-center font-mono text-[11px] text-slate-300">
            {Math.round(zoom * 100)}%
          </span>
          <button
            type="button"
            onClick={() => setZoom((z) => Math.min(2.5, Number((z + 0.15).toFixed(2))))}
            className="rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-200 hover:border-slate-500"
            aria-label="Zoom in graph"
          >
            +
          </button>
          <button
            type="button"
            onClick={() => {
              setZoom(1);
              setPan({ x: 0, y: 0 });
            }}
            className="rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-300 hover:border-slate-500"
          >
            Reset view
          </button>
        </div>
      </div>

      <div className="overflow-hidden rounded-lg border border-slate-800 bg-slate-950/90">
        <svg
          role="img"
          aria-label="Repository architecture graph"
          viewBox={`0 0 ${canvasWidth} ${canvasHeight}`}
          className="h-[440px] w-full cursor-grab active:cursor-grabbing select-none"
          onMouseDown={handleMouseDown}
          onMouseMove={handleMouseMove}
          onMouseUp={handleMouseUp}
          onMouseLeave={handleMouseUp}
        >
          <defs>
            <marker
              id="reposage-arrow"
              viewBox="0 0 10 10"
              refX="9"
              refY="5"
              markerWidth="6"
              markerHeight="6"
              orient="auto-start-reverse"
            >
              <path d="M 0 1 L 10 5 L 0 9 z" fill="#64748b" />
            </marker>
            <marker
              id="reposage-arrow-active"
              viewBox="0 0 10 10"
              refX="9"
              refY="5"
              markerWidth="6"
              markerHeight="6"
              orient="auto-start-reverse"
            >
              <path d="M 0 1 L 10 5 L 0 9 z" fill="#818cf8" />
            </marker>
          </defs>

          <g transform={`translate(${pan.x}, ${pan.y}) scale(${zoom})`}>
            {edges.map((edge) => {
              const src = positioned.get(edge.source);
              const tgt = positioned.get(edge.target);
              if (!src || !tgt) return null;

              const isHighlighted =
                selectedNodeId !== null &&
                (edge.source === selectedNodeId || edge.target === selectedNodeId);
              const isDimmed = selectedNodeId !== null && !isHighlighted;
              const isUncertain = edge.confidence !== "resolved";

              return (
                <g key={edge.id} opacity={isDimmed ? 0.16 : isHighlighted ? 1 : 0.65}>
                  <line
                    x1={src.x}
                    y1={src.y}
                    x2={tgt.x}
                    y2={tgt.y}
                    stroke={isHighlighted ? "#818cf8" : isUncertain ? "#f59e0b" : "#475569"}
                    strokeWidth={isHighlighted ? 2 : 1.25}
                    strokeDasharray={isUncertain ? "4 3" : undefined}
                    markerEnd={
                      isHighlighted
                        ? "url(#reposage-arrow-active)"
                        : "url(#reposage-arrow)"
                    }
                  />
                </g>
              );
            })}

            {Array.from(positioned.values()).map(({ node, x, y }) => {
              const colors = NODE_COLORS[node.type] ?? NODE_COLORS.module;
              const isSelected = selectedNodeId === node.id;
              const isNeighbor = neighborIds.has(node.id);
              const isDimmed = selectedNodeId !== null && !isNeighbor;

              return (
                <g
                  key={node.id}
                  data-graph-node="true"
                  transform={`translate(${x}, ${y})`}
                  onClick={() => onSelectNode(node)}
                  className="cursor-pointer"
                  opacity={isDimmed ? 0.25 : 1}
                >
                  <rect
                    x={-68}
                    y={-17}
                    width={136}
                    height={34}
                    rx={7}
                    fill={colors.fill}
                    stroke={isSelected ? "#ffffff" : colors.stroke}
                    strokeWidth={isSelected ? 2.2 : 1.3}
                  />
                  <text
                    x={0}
                    y={-2}
                    textAnchor="middle"
                    fill="#f8fafc"
                    fontSize={10}
                    fontFamily="ui-monospace, SFMono-Regular, monospace"
                    fontWeight={600}
                  >
                    {truncateLabel(node.label, 19)}
                  </text>
                  <text
                    x={0}
                    y={10}
                    textAnchor="middle"
                    fill="#94a3b8"
                    fontSize={8}
                    fontFamily="ui-sans-serif, system-ui, sans-serif"
                  >
                    {node.type.toUpperCase()}
                  </text>
                </g>
              );
            })}
          </g>
        </svg>
      </div>
    </div>
  );
}

export function CodeIntelligencePanel({
  repository,
  languageOptions,
}: CodeIntelligencePanelProps) {
  const [activeTab, setActiveTab] = useState<CodeIntelTab>("overview");
  const [isAnalyzing, setIsAnalyzing] = useState(false);
  const [statusBanner, setStatusBanner] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  // Overview state
  const [overview, setOverview] = useState<ArchitectureOverviewResponse | null>(null);
  const [isLoadingOverview, setIsLoadingOverview] = useState(false);
  const [includeLlmSummary, setIncludeLlmSummary] = useState(false);

  // Graph Explorer state
  const [graphView, setGraphView] = useState<GraphViewType>("architecture");
  const [graphSearch, setGraphSearch] = useState("");
  const [selectedNodeTypes, setSelectedNodeTypes] = useState<GraphNodeType[]>([]);
  const [selectedEdgeTypes, setSelectedEdgeTypes] = useState<GraphEdgeType[]>([]);
  const [archGraph, setArchGraph] = useState<ArchitectureGraphResponse | null>(null);
  const [isLoadingGraph, setIsLoadingGraph] = useState(false);
  const [selectedGraphNode, setSelectedGraphNode] = useState<GraphNode | null>(null);

  // Symbol Explorer state
  const [symbolsData, setSymbolsData] = useState<SymbolListResponse | null>(null);
  const [isLoadingSymbols, setIsLoadingSymbols] = useState(false);
  const [symbolQuery, setSymbolQuery] = useState("");
  const [symbolTypeFilter, setSymbolTypeFilter] = useState("");
  const [symbolLanguageFilter, setSymbolLanguageFilter] = useState("");
  const [symbolOffset, setSymbolOffset] = useState(0);
  const [selectedSymbolDetail, setSelectedSymbolDetail] =
    useState<SymbolDetailResponse | null>(null);
  const [isLoadingSymbolDetail, setIsLoadingSymbolDetail] = useState(false);

  // Dependency Explorer state
  const [depsData, setDepsData] = useState<DependencyListResponse | null>(null);
  const [isLoadingDeps, setIsLoadingDeps] = useState(false);
  const [depRelationshipFilter, setDepRelationshipFilter] = useState<
    "" | "internal" | "external"
  >("");
  const [depResolutionFilter, setDepResolutionFilter] = useState<"" | ResolutionStatus>("");
  const [depModuleFilter, setDepModuleFilter] = useState("");
  const [depOffset, setDepOffset] = useState(0);

  // Call Graph & Chain Explorer state
  const [callSymbolInput, setCallSymbolInput] = useState("");
  const [callDirection, setCallDirection] = useState<"both" | "outgoing" | "incoming">("both");
  const [callDepth, setCallDepth] = useState(2);
  const [callGraphData, setCallGraphData] = useState<CallGraphResponse | null>(null);
  const [isLoadingCallGraph, setIsLoadingCallGraph] = useState(false);
  const [selectedCallNode, setSelectedCallNode] = useState<GraphNode | null>(null);

  const [chainSource, setChainSource] = useState("");
  const [chainTarget, setChainTarget] = useState("");
  const [chainQuestion, setChainQuestion] = useState("");
  const [chainDepth, setChainDepth] = useState(4);
  const [callChainResult, setCallChainResult] = useState<CallChainResponse | null>(null);
  const [isTracingChain, setIsTracingChain] = useState(false);

  const repoId = repository?.repository_id ?? null;

  const loadOverview = useCallback(
    async (withLlm = includeLlmSummary) => {
      if (!repoId) return;
      setIsLoadingOverview(true);
      setError(null);
      try {
        const result = await fetchArchitectureOverview(repoId, withLlm);
        setOverview(result);
      } catch (err) {
        setError(
          err instanceof Error ? err.message : "Failed to load architecture overview.",
        );
      } finally {
        setIsLoadingOverview(false);
      }
    },
    [includeLlmSummary, repoId],
  );

  const loadGraph = useCallback(async () => {
    if (!repoId) return;
    setIsLoadingGraph(true);
    setError(null);
    try {
      const result = await fetchArchitectureGraph(repoId, {
        graph_type: graphView,
        node_types: selectedNodeTypes,
        edge_types: selectedEdgeTypes,
        search: graphSearch.trim() || undefined,
        limit_nodes: 120,
        limit_edges: 300,
      });
      setArchGraph(result);
      setSelectedGraphNode(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load architecture graph.");
    } finally {
      setIsLoadingGraph(false);
    }
  }, [graphSearch, graphView, repoId, selectedEdgeTypes, selectedNodeTypes]);

  const loadSymbols = useCallback(
    async (offsetOverride?: number) => {
      if (!repoId) return;
      const effectiveOffset = offsetOverride ?? symbolOffset;
      setIsLoadingSymbols(true);
      setError(null);
      try {
        const result = await fetchRepositorySymbols(repoId, {
          symbol_type: symbolTypeFilter || undefined,
          language: symbolLanguageFilter || undefined,
          q: symbolQuery.trim() || undefined,
          limit: 20,
          offset: effectiveOffset,
        });
        setSymbolsData(result);
      } catch (err) {
        setError(err instanceof Error ? err.message : "Failed to load repository symbols.");
      } finally {
        setIsLoadingSymbols(false);
      }
    },
    [repoId, symbolLanguageFilter, symbolOffset, symbolQuery, symbolTypeFilter],
  );

  const loadDependencies = useCallback(
    async (offsetOverride?: number) => {
      if (!repoId) return;
      const effectiveOffset = offsetOverride ?? depOffset;
      setIsLoadingDeps(true);
      setError(null);
      try {
        const result = await fetchRepositoryDependencies(repoId, {
          relationship_type: depRelationshipFilter || undefined,
          resolution_status: depResolutionFilter || undefined,
          module: depModuleFilter.trim() || undefined,
          limit: 25,
          offset: effectiveOffset,
        });
        setDepsData(result);
      } catch (err) {
        setError(
          err instanceof Error ? err.message : "Failed to load repository dependencies.",
        );
      } finally {
        setIsLoadingDeps(false);
      }
    },
    [depModuleFilter, depOffset, depRelationshipFilter, depResolutionFilter, repoId],
  );

  const loadCallGraph = useCallback(
    async (symbolOverride?: string) => {
      if (!repoId) return;
      setIsLoadingCallGraph(true);
      setError(null);
      try {
        const result = await fetchCallGraph(repoId, {
          symbol: (symbolOverride ?? callSymbolInput).trim() || undefined,
          direction: callDirection,
          depth: callDepth,
          limit: 100,
        });
        setCallGraphData(result);
        setSelectedCallNode(null);
      } catch (err) {
        setError(err instanceof Error ? err.message : "Failed to load call graph.");
      } finally {
        setIsLoadingCallGraph(false);
      }
    },
    [callDepth, callDirection, callSymbolInput, repoId],
  );

  // Reset per-repository state when user switches repositories
  useEffect(() => {
    setOverview(null);
    setArchGraph(null);
    setSymbolsData(null);
    setSelectedSymbolDetail(null);
    setDepsData(null);
    setCallGraphData(null);
    setCallChainResult(null);
    setSelectedGraphNode(null);
    setSelectedCallNode(null);
    setStatusBanner(null);
    setError(null);
    setSymbolOffset(0);
    setDepOffset(0);
  }, [repoId]);

  useEffect(() => {
    if (!repoId) return;
    if (activeTab === "overview" && !overview) {
      void loadOverview(includeLlmSummary);
    } else if (activeTab === "graph" && !archGraph) {
      void loadGraph();
    } else if (activeTab === "symbols" && !symbolsData) {
      void loadSymbols(0);
    } else if (activeTab === "dependencies" && !depsData) {
      void loadDependencies(0);
    } else if (activeTab === "calls" && !callGraphData) {
      void loadCallGraph();
    }
  }, [
    activeTab,
    archGraph,
    callGraphData,
    depsData,
    includeLlmSummary,
    loadCallGraph,
    loadDependencies,
    loadGraph,
    loadOverview,
    loadSymbols,
    overview,
    repoId,
    symbolsData,
  ]);

  async function handleRunAnalysis() {
    if (!repoId) return;
    setIsAnalyzing(true);
    setError(null);
    setStatusBanner(null);
    try {
      const result = await analyzeRepository(repoId);
      setStatusBanner(
        `${result.message} (${result.total_symbols} symbols, ${result.total_dependencies} dependencies, ${result.total_graph_edges} graph edges)`,
      );
      setOverview(null);
      setArchGraph(null);
      setSymbolsData(null);
      setDepsData(null);
      setCallGraphData(null);
      if (activeTab === "overview") await loadOverview(includeLlmSummary);
      if (activeTab === "graph") await loadGraph();
      if (activeTab === "symbols") await loadSymbols(0);
      if (activeTab === "dependencies") await loadDependencies(0);
      if (activeTab === "calls") await loadCallGraph();
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Failed to run static code analysis.",
      );
    } finally {
      setIsAnalyzing(false);
    }
  }

  async function handleSelectSymbol(sym: CodeSymbol) {
    if (!repoId) return;
    setIsLoadingSymbolDetail(true);
    setError(null);
    try {
      const detail = await fetchSymbolDetail(repoId, sym.symbol_id);
      setSelectedSymbolDetail(detail);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load symbol detail.");
    } finally {
      setIsLoadingSymbolDetail(false);
    }
  }

  function handleInspectCallGraphForSymbol(symbolNameOrId: string) {
    setCallSymbolInput(symbolNameOrId);
    setActiveTab("calls");
    void loadCallGraph(symbolNameOrId);
  }

  async function handleTraceCallChain(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!repoId) return;
    if (!chainSource.trim() && !chainQuestion.trim()) {
      setError("Provide a starting symbol or a natural-language call-chain question.");
      return;
    }
    setIsTracingChain(true);
    setError(null);
    try {
      const result = await traceCallChains(repoId, {
        source_symbol: chainSource.trim() || null,
        target_symbol: chainTarget.trim() || null,
        question: chainQuestion.trim() || null,
        max_depth: chainDepth,
        max_paths: 15,
      });
      setCallChainResult(result);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Call-chain tracing failed.");
    } finally {
      setIsTracingChain(false);
    }
  }

  function toggleNodeTypeFilter(nodeType: GraphNodeType) {
    setSelectedNodeTypes((prev) =>
      prev.includes(nodeType) ? prev.filter((t) => t !== nodeType) : [...prev, nodeType],
    );
  }

  function toggleEdgeTypeFilter(edgeType: GraphEdgeType) {
    setSelectedEdgeTypes((prev) =>
      prev.includes(edgeType) ? prev.filter((t) => t !== edgeType) : [...prev, edgeType],
    );
  }

  const effectiveAnalysisStatus =
    overview?.analysis_status ?? repository?.analysis_status ?? "pending";

  return (
    <section
      aria-label="Code Intelligence & Architecture"
      className="rounded-xl border border-slate-800 bg-slate-900/70 p-6"
    >
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <div className="flex flex-wrap items-center gap-2.5">
            <h2 className="text-lg font-semibold text-white">
              Code Intelligence & Architecture
            </h2>
            <span className="rounded-full border border-indigo-500/40 bg-indigo-500/10 px-2.5 py-0.5 text-xs font-medium text-indigo-200">
              {effectiveAnalysisStatus}
            </span>
          </div>
          <p className="mt-1 text-sm text-slate-400">
            Explore Tree-sitter symbols, module dependencies, call graphs, and static repository architecture.
          </p>
        </div>

        {repository && (
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => void handleRunAnalysis()}
              disabled={isAnalyzing}
              className="rounded-lg bg-indigo-600 px-3.5 py-2 text-xs font-medium text-white transition hover:bg-indigo-500 disabled:cursor-not-allowed disabled:opacity-60"
            >
              {isAnalyzing ? "Analyzing..." : "Run Static Analysis"}
            </button>
          </div>
        )}
      </div>

      {!repository ? (
        <div className="mt-4 rounded-lg border border-dashed border-slate-700 bg-slate-950/50 p-4 text-sm text-slate-400">
          Ingest and select a repository above to explore static architecture, symbols, dependencies, and call graphs.
        </div>
      ) : (
        <div className="mt-5 space-y-5">
          {/* Tabs */}
          <div
            role="tablist"
            aria-label="Code Intelligence Sections"
            className="flex flex-wrap gap-2 border-b border-slate-800 pb-3"
          >
            {(
              [
                { id: "overview", label: "Architecture Overview" },
                { id: "graph", label: "Architecture Graph" },
                { id: "symbols", label: "Symbol Explorer" },
                { id: "dependencies", label: "Dependency Explorer" },
                { id: "calls", label: "Call Graph Explorer" },
              ] as const
            ).map((tab) => {
              const isActive = activeTab === tab.id;
              return (
                <button
                  key={tab.id}
                  type="button"
                  role="tab"
                  aria-selected={isActive}
                  onClick={() => setActiveTab(tab.id)}
                  className={`rounded-lg px-3 py-1.5 text-xs font-medium transition ${
                    isActive
                      ? "bg-indigo-600 text-white"
                      : "border border-slate-800 bg-slate-950 text-slate-300 hover:border-slate-700"
                  }`}
                >
                  {tab.label}
                </button>
              );
            })}
          </div>

          {statusBanner && (
            <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/10 p-3 text-xs text-emerald-200">
              {statusBanner}
            </div>
          )}

          {error && (
            <div className="rounded-lg border border-rose-500/30 bg-rose-500/10 p-3 text-xs text-rose-200">
              {error}
            </div>
          )}

          {/* TAB 1: ARCHITECTURE OVERVIEW */}
          {activeTab === "overview" && (
            <div className="space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <label className="flex items-center gap-2 text-xs text-slate-300">
                  <input
                    type="checkbox"
                    checked={includeLlmSummary}
                    onChange={(e) => {
                      const next = e.target.checked;
                      setIncludeLlmSummary(next);
                      void loadOverview(next);
                    }}
                    className="h-3.5 w-3.5 rounded border-slate-700 bg-slate-950 text-indigo-500"
                  />
                  Include Groq architectural summary (falls back to deterministic summary if unavailable)
                </label>
                <button
                  type="button"
                  onClick={() => void loadOverview(includeLlmSummary)}
                  disabled={isLoadingOverview}
                  className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-200 hover:border-slate-500 disabled:opacity-60"
                >
                  {isLoadingOverview ? "Refreshing..." : "Refresh Overview"}
                </button>
              </div>

              {isLoadingOverview && !overview ? (
                <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-6 text-center text-xs text-slate-400">
                  Loading static architecture analysis...
                </div>
              ) : overview ? (
                <div className="space-y-4">
                  <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                    <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-3">
                      <p className="text-[11px] uppercase tracking-wider text-slate-400">
                        Extracted Symbols
                      </p>
                      <p className="mt-1 text-lg font-semibold text-white">
                        {overview.total_symbols}
                      </p>
                    </div>
                    <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-3">
                      <p className="text-[11px] uppercase tracking-wider text-slate-400">
                        Dependencies
                      </p>
                      <p className="mt-1 text-lg font-semibold text-white">
                        {overview.total_dependencies}
                      </p>
                    </div>
                    <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-3">
                      <p className="text-[11px] uppercase tracking-wider text-slate-400">
                        Graph Nodes
                      </p>
                      <p className="mt-1 text-lg font-semibold text-white">
                        {overview.total_graph_nodes}
                      </p>
                    </div>
                    <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-3">
                      <p className="text-[11px] uppercase tracking-wider text-slate-400">
                        Graph Edges
                      </p>
                      <p className="mt-1 text-lg font-semibold text-white">
                        {overview.total_graph_edges}
                      </p>
                    </div>
                  </div>

                  <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-4">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <h3 className="text-sm font-semibold text-white">
                        Architecture Summary
                      </h3>
                      <span className="rounded border border-slate-700 bg-slate-900 px-2 py-0.5 text-[11px] text-slate-300">
                        {overview.llm_summary_used
                          ? "Deterministic Facts + Groq Summary"
                          : "Deterministic Static Analysis"}
                      </span>
                    </div>
                    <p className="mt-2 whitespace-pre-line text-sm leading-relaxed text-slate-200">
                      {overview.summary}
                    </p>
                  </div>

                  <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
                    <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-4">
                      <h3 className="text-xs font-semibold uppercase tracking-wider text-emerald-300">
                        Extracted Static Facts
                      </h3>
                      <ul className="mt-2 list-disc space-y-1 pl-4 text-xs text-slate-300">
                        {overview.extracted_facts.map((fact, idx) => (
                          <li key={idx}>{fact}</li>
                        ))}
                      </ul>
                    </div>
                    <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-4">
                      <h3 className="text-xs font-semibold uppercase tracking-wider text-amber-300">
                        Heuristic Static Inferences
                      </h3>
                      {overview.static_inferences.length === 0 ? (
                        <p className="mt-2 text-xs text-slate-400">
                          No structural heuristics triggered for this repository.
                        </p>
                      ) : (
                        <ul className="mt-2 list-disc space-y-1 pl-4 text-xs text-slate-300">
                          {overview.static_inferences.map((item, idx) => (
                            <li key={idx}>{item}</li>
                          ))}
                        </ul>
                      )}
                    </div>
                  </div>

                  <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
                    <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-4">
                      <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
                        Entry Points & Key Components
                      </h3>
                      <div className="mt-2 space-y-2">
                        {[...overview.entry_points, ...overview.high_connectivity_components]
                          .slice(0, 8)
                          .map((comp) => (
                            <div
                              key={`${comp.id}-${comp.reason}`}
                              className="flex flex-wrap items-center justify-between gap-2 rounded border border-slate-800 bg-slate-900/60 px-3 py-2 text-xs"
                            >
                              <div>
                                <span className="font-mono font-medium text-white">
                                  {comp.name}
                                </span>
                                <span className="ml-2 text-slate-400">
                                  ({comp.component_type})
                                </span>
                                {comp.file_path && (
                                  <p className="font-mono text-[11px] text-slate-400">
                                    {comp.file_path}
                                    {comp.start_line ? `:${comp.start_line}` : ""}
                                  </p>
                                )}
                              </div>
                              <span className="text-[11px] text-indigo-300">{comp.reason}</span>
                            </div>
                          ))}
                        {overview.entry_points.length === 0 &&
                          overview.high_connectivity_components.length === 0 && (
                            <p className="text-xs text-slate-400">
                              No entry points or high-connectivity nodes identified.
                            </p>
                          )}
                      </div>
                    </div>

                    <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-4">
                      <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
                        Inferred Layers & Directories
                      </h3>
                      <div className="mt-2 space-y-2">
                        {overview.inferred_layers.map((layer) => (
                          <div
                            key={layer.layer_name}
                            className="rounded border border-slate-800 bg-slate-900/60 px-3 py-2 text-xs"
                          >
                            <p className="font-medium text-indigo-200">{layer.layer_name}</p>
                            <p className="mt-0.5 font-mono text-[11px] text-slate-400">
                              {layer.modules.slice(0, 5).join(", ")}
                              {layer.modules.length > 5
                                ? ` +${layer.modules.length - 5} more`
                                : ""}
                            </p>
                          </div>
                        ))}
                        {overview.directories.length > 0 && (
                          <div className="pt-1">
                            <p className="text-[11px] text-slate-400">
                              Top directories:{" "}
                              {overview.directories
                                .slice(0, 6)
                                .map((d) => `${d.path} (${d.file_count}f/${d.symbol_count}s)`)
                                .join(" • ")}
                            </p>
                          </div>
                        )}
                      </div>
                    </div>
                  </div>

                  {(overview.circular_dependencies.length > 0 ||
                    overview.limitations.length > 0) && (
                    <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-4 text-xs text-slate-400 space-y-1.5">
                      {overview.circular_dependencies.length > 0 && (
                        <p className="text-amber-300">
                          Circular dependency cycles detected:{" "}
                          {overview.circular_dependencies
                            .map((cycle) => cycle.join(" -> "))
                            .join(" | ")}
                        </p>
                      )}
                      {overview.limitations.map((lim, idx) => (
                        <p key={idx}>• {lim}</p>
                      ))}
                    </div>
                  )}
                </div>
              ) : null}
            </div>
          )}

          {/* TAB 2: INTERACTIVE ARCHITECTURE GRAPH */}
          {activeTab === "graph" && (
            <div className="space-y-4">
              <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
                <div>
                  <label
                    htmlFor="graph-view-select"
                    className="block text-xs font-medium text-slate-300"
                  >
                    Graph Projection
                  </label>
                  <select
                    id="graph-view-select"
                    value={graphView}
                    onChange={(e) => setGraphView(e.target.value as GraphViewType)}
                    className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
                  >
                    <option value="architecture">Architecture Overview (Dirs/Files/Modules)</option>
                    <option value="dependencies">Module Dependencies</option>
                    <option value="classes">Classes & Inheritance</option>
                    <option value="calls">Function & Method Calls</option>
                  </select>
                </div>

                <div>
                  <label
                    htmlFor="graph-search-input"
                    className="block text-xs font-medium text-slate-300"
                  >
                    Filter Nodes by Name / Path
                  </label>
                  <input
                    id="graph-search-input"
                    type="text"
                    value={graphSearch}
                    onChange={(e) => setGraphSearch(e.target.value)}
                    placeholder="e.g. service, auth, router..."
                    className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100 placeholder-slate-500"
                  />
                </div>

                <div className="flex items-end">
                  <button
                    type="button"
                    onClick={() => void loadGraph()}
                    disabled={isLoadingGraph}
                    className="w-full rounded-lg bg-indigo-600 px-3.5 py-2 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-60"
                  >
                    {isLoadingGraph ? "Loading graph..." : "Apply Graph Filters"}
                  </button>
                </div>
              </div>

              <div className="space-y-2">
                <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                  <span className="text-slate-400 mr-1">Node types:</span>
                  {ALL_NODE_TYPES.map((nt) => {
                    const active = selectedNodeTypes.includes(nt);
                    return (
                      <button
                        key={nt}
                        type="button"
                        onClick={() => toggleNodeTypeFilter(nt)}
                        className={`rounded border px-2 py-0.5 transition ${
                          active
                            ? "border-indigo-400 bg-indigo-500/20 text-indigo-100"
                            : "border-slate-700 bg-slate-950 text-slate-400 hover:border-slate-500"
                        }`}
                      >
                        {nt}
                      </button>
                    );
                  })}
                </div>
                <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                  <span className="text-slate-400 mr-1">Edge types:</span>
                  {ALL_EDGE_TYPES.map((et) => {
                    const active = selectedEdgeTypes.includes(et);
                    return (
                      <button
                        key={et}
                        type="button"
                        onClick={() => toggleEdgeTypeFilter(et)}
                        className={`rounded border px-2 py-0.5 font-mono transition ${
                          active
                            ? "border-emerald-400 bg-emerald-500/20 text-emerald-100"
                            : "border-slate-700 bg-slate-950 text-slate-400 hover:border-slate-500"
                        }`}
                      >
                        {et}
                      </button>
                    );
                  })}
                </div>
              </div>

              {archGraph?.truncated && (
                <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
                  Showing {archGraph.nodes.length} of {archGraph.total_nodes_available} nodes
                  and {archGraph.edges.length} of {archGraph.total_edges_available} edges to
                  keep visualization responsive. Use search or filters to narrow down.
                </div>
              )}

              {isLoadingGraph && !archGraph ? (
                <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-6 text-center text-xs text-slate-400">
                  Building graph projection...
                </div>
              ) : (
                <InteractiveSvgGraph
                  nodes={archGraph?.nodes ?? []}
                  edges={archGraph?.edges ?? []}
                  selectedNodeId={selectedGraphNode?.id ?? null}
                  onSelectNode={(node) => setSelectedGraphNode(node)}
                  emptyMessage="No graph nodes match the current projection and filters."
                />
              )}

              {selectedGraphNode && archGraph && (
                <div className="rounded-lg border border-indigo-500/30 bg-slate-950/80 p-4">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <span
                        className={`rounded border px-2 py-0.5 text-[11px] font-medium ${
                          (NODE_COLORS[selectedGraphNode.type] ?? NODE_COLORS.module).badge
                        }`}
                      >
                        {selectedGraphNode.type}
                      </span>
                      <span className="ml-2 font-mono text-sm font-semibold text-white">
                        {selectedGraphNode.label}
                      </span>
                    </div>
                    {(selectedGraphNode.type === "function" ||
                      selectedGraphNode.type === "method" ||
                      selectedGraphNode.type === "class") && (
                      <button
                        type="button"
                        onClick={() =>
                          handleInspectCallGraphForSymbol(selectedGraphNode.label)
                        }
                        className="rounded border border-indigo-500/40 bg-indigo-500/10 px-2.5 py-1 text-xs text-indigo-200 hover:bg-indigo-500/20"
                      >
                        Inspect Call Graph
                      </button>
                    )}
                  </div>
                  {selectedGraphNode.file_path && (
                    <p className="mt-1.5 font-mono text-xs text-slate-400">
                      Location: {selectedGraphNode.file_path}
                      {selectedGraphNode.start_line
                        ? `:${selectedGraphNode.start_line}-${selectedGraphNode.end_line ?? selectedGraphNode.start_line}`
                        : ""}
                    </p>
                  )}
                  <div className="mt-2 grid grid-cols-1 gap-2 md:grid-cols-2 text-xs">
                    <div>
                      <p className="font-semibold text-slate-300">Incoming Connections</p>
                      <ul className="mt-1 space-y-1 text-slate-400">
                        {archGraph.edges
                          .filter((e) => e.target === selectedGraphNode.id)
                          .slice(0, 6)
                          .map((e) => (
                            <li key={e.id} className="font-mono text-[11px]">
                              {e.source} --[{e.type}]--&gt; ({e.confidence})
                            </li>
                          ))}
                      </ul>
                    </div>
                    <div>
                      <p className="font-semibold text-slate-300">Outgoing Connections</p>
                      <ul className="mt-1 space-y-1 text-slate-400">
                        {archGraph.edges
                          .filter((e) => e.source === selectedGraphNode.id)
                          .slice(0, 6)
                          .map((e) => (
                            <li key={e.id} className="font-mono text-[11px]">
                              --[{e.type}]--&gt; {e.target} ({e.confidence})
                            </li>
                          ))}
                      </ul>
                    </div>
                  </div>
                </div>
              )}
            </div>
          )}

          {/* TAB 3: SYMBOL EXPLORER */}
          {activeTab === "symbols" && (
            <div className="space-y-4">
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  setSymbolOffset(0);
                  void loadSymbols(0);
                }}
                className="grid grid-cols-1 gap-3 md:grid-cols-4"
              >
                <input
                  type="text"
                  aria-label="Search symbols"
                  value={symbolQuery}
                  onChange={(e) => setSymbolQuery(e.target.value)}
                  placeholder="Search symbol name or file..."
                  className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100 placeholder-slate-500"
                />
                <select
                  aria-label="Filter symbol type"
                  value={symbolTypeFilter}
                  onChange={(e) => setSymbolTypeFilter(e.target.value)}
                  className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
                >
                  <option value="">All symbol types</option>
                  <option value="class">Classes</option>
                  <option value="function">Functions</option>
                  <option value="method">Methods</option>
                </select>
                <select
                  aria-label="Filter symbol language"
                  value={symbolLanguageFilter}
                  onChange={(e) => setSymbolLanguageFilter(e.target.value)}
                  className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
                >
                  <option value="">All languages</option>
                  {languageOptions.map((lang) => (
                    <option key={lang} value={lang}>
                      {lang}
                    </option>
                  ))}
                </select>
                <button
                  type="submit"
                  disabled={isLoadingSymbols}
                  className="rounded-lg bg-indigo-600 px-3 py-2 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-60"
                >
                  {isLoadingSymbols ? "Searching..." : "Search Symbols"}
                </button>
              </form>

              <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
                <div className="space-y-2">
                  <div className="flex items-center justify-between text-xs text-slate-400">
                    <span>
                      {symbolsData
                        ? `Showing ${symbolsData.items.length} of ${symbolsData.total} symbols`
                        : "Symbols"}
                    </span>
                    {symbolsData && symbolsData.total > symbolsData.limit && (
                      <div className="flex gap-2">
                        <button
                          type="button"
                          disabled={symbolOffset === 0}
                          onClick={() => {
                            const next = Math.max(0, symbolOffset - 20);
                            setSymbolOffset(next);
                            void loadSymbols(next);
                          }}
                          className="rounded border border-slate-700 px-2 py-0.5 disabled:opacity-40"
                        >
                          Prev
                        </button>
                        <button
                          type="button"
                          disabled={symbolOffset + symbolsData.limit >= symbolsData.total}
                          onClick={() => {
                            const next = symbolOffset + 20;
                            setSymbolOffset(next);
                            void loadSymbols(next);
                          }}
                          className="rounded border border-slate-700 px-2 py-0.5 disabled:opacity-40"
                        >
                          Next
                        </button>
                      </div>
                    )}
                  </div>

                  {symbolsData?.items.map((sym) => (
                    <button
                      key={sym.symbol_id}
                      type="button"
                      onClick={() => void handleSelectSymbol(sym)}
                      className={`w-full rounded-lg border p-3 text-left transition ${
                        selectedSymbolDetail?.symbol.symbol_id === sym.symbol_id
                          ? "border-indigo-500 bg-indigo-500/10"
                          : "border-slate-800 bg-slate-950/70 hover:border-slate-700"
                      }`}
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="font-mono text-xs font-semibold text-white">
                          {sym.qualified_name}
                        </span>
                        <span className="rounded bg-slate-800 px-2 py-0.5 text-[11px] text-slate-300">
                          {sym.symbol_type} • {sym.language}
                        </span>
                      </div>
                      <p className="mt-1 font-mono text-[11px] text-slate-400">
                        {sym.file_path}:{sym.start_line}-{sym.end_line}
                      </p>
                    </button>
                  ))}

                  {symbolsData && symbolsData.items.length === 0 && (
                    <p className="rounded-lg border border-dashed border-slate-700 p-4 text-center text-xs text-slate-400">
                      No symbols matched the current filters.
                    </p>
                  )}
                </div>

                <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-4">
                  {isLoadingSymbolDetail ? (
                    <p className="text-xs text-slate-400">Loading symbol relationships...</p>
                  ) : selectedSymbolDetail ? (
                    <div className="space-y-3 text-xs">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <h3 className="font-mono text-sm font-semibold text-white">
                          {selectedSymbolDetail.symbol.qualified_name}
                        </h3>
                        <button
                          type="button"
                          onClick={() =>
                            handleInspectCallGraphForSymbol(
                              selectedSymbolDetail.symbol.symbol_id,
                            )
                          }
                          className="rounded border border-indigo-500/40 bg-indigo-500/10 px-2.5 py-1 text-indigo-200 hover:bg-indigo-500/20"
                        >
                          Open Call Graph
                        </button>
                      </div>
                      <p className="font-mono text-slate-400">
                        {selectedSymbolDetail.symbol.file_path}:
                        {selectedSymbolDetail.symbol.start_line}-
                        {selectedSymbolDetail.symbol.end_line}
                      </p>
                      {selectedSymbolDetail.symbol.signature && (
                        <pre className="overflow-x-auto rounded border border-slate-800 bg-slate-900 p-2 font-mono text-[11px] text-slate-200">
                          {selectedSymbolDetail.symbol.signature}
                        </pre>
                      )}
                      {selectedSymbolDetail.symbol.docstring && (
                        <p className="text-slate-300">
                          {selectedSymbolDetail.symbol.docstring}
                        </p>
                      )}
                      {selectedSymbolDetail.symbol.bases.length > 0 && (
                        <p className="text-slate-300">
                          <span className="text-slate-400">Bases: </span>
                          {selectedSymbolDetail.symbol.bases.join(", ")}
                        </p>
                      )}
                      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                        <div>
                          <p className="font-semibold text-slate-300">
                            Incoming ({selectedSymbolDetail.incoming_edges.length})
                          </p>
                          <ul className="mt-1 space-y-1 font-mono text-[11px] text-slate-400">
                            {selectedSymbolDetail.incoming_edges.slice(0, 8).map((e) => (
                              <li key={e.id}>
                                {e.source} [{e.type}]
                              </li>
                            ))}
                          </ul>
                        </div>
                        <div>
                          <p className="font-semibold text-slate-300">
                            Outgoing ({selectedSymbolDetail.outgoing_edges.length})
                          </p>
                          <ul className="mt-1 space-y-1 font-mono text-[11px] text-slate-400">
                            {selectedSymbolDetail.outgoing_edges.slice(0, 8).map((e) => (
                              <li key={e.id}>
                                [{e.type}] -&gt; {e.target}
                              </li>
                            ))}
                          </ul>
                        </div>
                      </div>
                    </div>
                  ) : (
                    <p className="text-xs text-slate-400">
                      Select any symbol from the list to inspect its signature, parameters, docstring, and graph relationships.
                    </p>
                  )}
                </div>
              </div>
            </div>
          )}

          {/* TAB 4: DEPENDENCY EXPLORER */}
          {activeTab === "dependencies" && (
            <div className="space-y-4">
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  setDepOffset(0);
                  void loadDependencies(0);
                }}
                className="grid grid-cols-1 gap-3 md:grid-cols-4"
              >
                <input
                  type="text"
                  aria-label="Filter dependency module"
                  value={depModuleFilter}
                  onChange={(e) => setDepModuleFilter(e.target.value)}
                  placeholder="Filter target module..."
                  className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100 placeholder-slate-500"
                />
                <select
                  aria-label="Filter dependency scope"
                  value={depRelationshipFilter}
                  onChange={(e) =>
                    setDepRelationshipFilter(e.target.value as "" | "internal" | "external")
                  }
                  className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
                >
                  <option value="">Internal & External</option>
                  <option value="internal">Internal Only</option>
                  <option value="external">External Only</option>
                </select>
                <select
                  aria-label="Filter resolution status"
                  value={depResolutionFilter}
                  onChange={(e) =>
                    setDepResolutionFilter(e.target.value as "" | ResolutionStatus)
                  }
                  className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
                >
                  <option value="">All Resolution Statuses</option>
                  <option value="resolved">Resolved</option>
                  <option value="partially_resolved">Partially Resolved</option>
                  <option value="ambiguous">Ambiguous</option>
                  <option value="unresolved">Unresolved</option>
                </select>
                <button
                  type="submit"
                  disabled={isLoadingDeps}
                  className="rounded-lg bg-indigo-600 px-3 py-2 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-60"
                >
                  {isLoadingDeps ? "Loading..." : "Filter Dependencies"}
                </button>
              </form>

              {depsData && (
                <div className="space-y-3">
                  {depsData.circular_dependencies.length > 0 && (
                    <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 p-3 text-xs text-amber-200">
                      Circular dependencies:{" "}
                      {depsData.circular_dependencies
                        .map((cycle) => cycle.join(" -> "))
                        .join(" | ")}
                    </div>
                  )}

                  <div className="text-xs text-slate-400">
                    Showing {depsData.items.length} of {depsData.total} extracted import/include relationships
                  </div>

                  <div className="space-y-2">
                    {depsData.items.map((dep) => (
                      <div
                        key={dep.dependency_id}
                        className="rounded-lg border border-slate-800 bg-slate-950/70 p-3 text-xs"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="font-mono text-slate-200">
                            <span>
                              {dep.source_file}:{dep.line_number}
                            </span>
                            <span className="mx-2 text-slate-500">-&gt;</span>
                            <span className="text-indigo-200">{dep.target_module}</span>
                            {dep.target_file && (
                              <span className="ml-2 text-slate-400">
                                ({dep.target_file})
                              </span>
                            )}
                          </div>
                          <div className="flex items-center gap-1.5">
                            <span className="rounded bg-slate-800 px-2 py-0.5 text-[11px] text-slate-300">
                              {dep.is_internal ? "internal" : "external"}
                            </span>
                            <span
                              className={`rounded border px-2 py-0.5 text-[11px] ${
                                RESOLUTION_BADGE[dep.resolution_status]
                              }`}
                            >
                              {dep.resolution_status}
                            </span>
                          </div>
                        </div>
                        <p className="mt-1 font-mono text-[11px] text-slate-400">
                          {dep.raw_statement}
                        </p>
                      </div>
                    ))}
                    {depsData.items.length === 0 && (
                      <p className="rounded-lg border border-dashed border-slate-700 p-4 text-center text-xs text-slate-400">
                        No dependency edges match the current filters.
                      </p>
                    )}
                  </div>
                </div>
              )}
            </div>
          )}

          {/* TAB 5: CALL GRAPH & CALL-CHAIN EXPLORER */}
          {activeTab === "calls" && (
            <div className="space-y-6">
              {/* Sub-panel A: Neighborhood Call Graph */}
              <div className="space-y-3 rounded-lg border border-slate-800 bg-slate-950/50 p-4">
                <h3 className="text-sm font-semibold text-white">
                  Neighborhood Call Graph
                </h3>
                <div className="grid grid-cols-1 gap-3 md:grid-cols-4">
                  <input
                    type="text"
                    aria-label="Center call graph symbol"
                    value={callSymbolInput}
                    onChange={(e) => setCallSymbolInput(e.target.value)}
                    placeholder="Symbol name or ID (blank = overview)"
                    className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100 placeholder-slate-500"
                  />
                  <select
                    aria-label="Call graph direction"
                    value={callDirection}
                    onChange={(e) =>
                      setCallDirection(e.target.value as "both" | "outgoing" | "incoming")
                    }
                    className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
                  >
                    <option value="both">Incoming & Outgoing</option>
                    <option value="outgoing">Outgoing Calls</option>
                    <option value="incoming">Incoming Callers</option>
                  </select>
                  <select
                    aria-label="Call graph depth"
                    value={callDepth}
                    onChange={(e) => setCallDepth(Number(e.target.value))}
                    className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
                  >
                    {[1, 2, 3, 4, 5].map((d) => (
                      <option key={d} value={d}>
                        Depth {d}
                      </option>
                    ))}
                  </select>
                  <button
                    type="button"
                    onClick={() => void loadCallGraph()}
                    disabled={isLoadingCallGraph}
                    className="rounded-lg bg-indigo-600 px-3 py-2 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-60"
                  >
                    {isLoadingCallGraph ? "Loading..." : "Load Call Graph"}
                  </button>
                </div>

                {callGraphData && (
                  <div className="space-y-2">
                    <InteractiveSvgGraph
                      nodes={callGraphData.nodes}
                      edges={callGraphData.edges}
                      selectedNodeId={selectedCallNode?.id ?? null}
                      onSelectNode={(n) => setSelectedCallNode(n)}
                      emptyMessage="No static call relationships found for this symbol or query."
                    />
                    {selectedCallNode && (
                      <p className="font-mono text-xs text-indigo-200">
                        Selected: {selectedCallNode.label} ({selectedCallNode.type})
                        {selectedCallNode.file_path
                          ? ` — ${selectedCallNode.file_path}:${selectedCallNode.start_line ?? 1}`
                          : ""}
                      </p>
                    )}
                    {callGraphData.limitations.length > 0 && (
                      <p className="text-[11px] text-slate-400">
                        {callGraphData.limitations.join(" ")}
                      </p>
                    )}
                  </div>
                )}
              </div>

              {/* Sub-panel B: Call-Chain Flow Tracer */}
              <div className="space-y-3 rounded-lg border border-slate-800 bg-slate-950/50 p-4">
                <h3 className="text-sm font-semibold text-white">
                  Static Call-Chain Tracer
                </h3>
                <form onSubmit={(e) => void handleTraceCallChain(e)} className="space-y-3">
                  <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
                    <input
                      type="text"
                      aria-label="Source symbol"
                      value={chainSource}
                      onChange={(e) => setChainSource(e.target.value)}
                      placeholder="Source symbol (e.g. handle_login)"
                      className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100 placeholder-slate-500"
                    />
                    <input
                      type="text"
                      aria-label="Target symbol"
                      value={chainTarget}
                      onChange={(e) => setChainTarget(e.target.value)}
                      placeholder="Optional target symbol (e.g. query_db)"
                      className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100 placeholder-slate-500"
                    />
                    <select
                      aria-label="Call chain max depth"
                      value={chainDepth}
                      onChange={(e) => setChainDepth(Number(e.target.value))}
                      className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
                    >
                      {[2, 3, 4, 5, 6].map((d) => (
                        <option key={d} value={d}>
                          Max Depth {d}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div className="flex flex-col gap-2 sm:flex-row">
                    <input
                      type="text"
                      aria-label="Natural language call chain question"
                      value={chainQuestion}
                      onChange={(e) => setChainQuestion(e.target.value)}
                      placeholder="Or ask a flow question, e.g. How does login reach the database?"
                      className="flex-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100 placeholder-slate-500"
                    />
                    <button
                      type="submit"
                      disabled={isTracingChain}
                      className="rounded-lg bg-indigo-600 px-4 py-2 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-60"
                    >
                      {isTracingChain ? "Tracing..." : "Trace Call Chains"}
                    </button>
                  </div>
                </form>

                {callChainResult && (
                  <div className="space-y-3 pt-2 text-xs">
                    <p className="text-slate-200">{callChainResult.explanation}</p>
                    {callChainResult.insufficient_static_info && (
                      <div className="rounded border border-amber-500/30 bg-amber-500/10 p-2.5 text-amber-200">
                        Insufficient confirmed static call links were available to fully verify this chain.
                      </div>
                    )}
                    {callChainResult.paths.map((path) => (
                      <div
                        key={path.path_id}
                        className="rounded-lg border border-slate-800 bg-slate-900/70 p-3 space-y-2"
                      >
                        <div className="flex items-center justify-between">
                          <span className="font-mono font-semibold text-white">
                            {path.path_id}
                          </span>
                          <span
                            className={`rounded border px-2 py-0.5 text-[11px] ${
                              path.confirmed
                                ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-300"
                                : "border-amber-500/40 bg-amber-500/10 text-amber-300"
                            }`}
                          >
                            {path.confirmed
                              ? "Confirmed Static Chain"
                              : "Contains Uncertain Links"}
                          </span>
                        </div>
                        <div className="flex flex-wrap items-center gap-1.5 font-mono text-[11px]">
                          {path.steps.map((step, idx) => (
                            <span key={`${path.path_id}-${step.step_index}`} className="flex items-center gap-1.5">
                              {idx > 0 && (
                                <span className="text-slate-400">
                                  --({step.edge_confidence ?? "static"}
                                  {step.call_site_line ? ` L${step.call_site_line}` : ""})--&gt;
                                </span>
                              )}
                              <span className="rounded border border-slate-700 bg-slate-950 px-2 py-0.5 text-slate-200">
                                {step.symbol_name}
                                {step.file_path && step.start_line
                                  ? ` (${step.file_path}:${step.start_line})`
                                  : ""}
                              </span>
                            </span>
                          ))}
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>
          )}
        </div>
      )}
    </section>
  );
}
