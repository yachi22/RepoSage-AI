export interface HealthResponse {
  status: "ok";
  service: string;
  version: string;
  environment: string;
  timestamp: string;
  uptime_seconds: number;
}

export type ConnectionState = "loading" | "connected" | "error";

export type IndexingStatus = "pending" | "indexing" | "indexed" | "failed";

export type AnalysisStatus = "pending" | "analyzing" | "completed" | "failed";

export type ResolutionStatus =
  | "resolved"
  | "partially_resolved"
  | "ambiguous"
  | "unresolved";

export type GraphNodeType =
  | "repository"
  | "directory"
  | "file"
  | "module"
  | "class"
  | "function"
  | "method";

export type GraphEdgeType =
  | "CONTAINS"
  | "IMPORTS"
  | "DEFINES"
  | "INHERITS"
  | "CALLS"
  | "DEPENDS_ON";

export type GraphViewType =
  | "architecture"
  | "dependencies"
  | "classes"
  | "calls";

export type JobStatus =
  | "pending"
  | "cloning"
  | "scanning"
  | "parsing"
  | "indexing"
  | "completed"
  | "failed";

export interface IngestRepositoryResponse {
  job_id: string;
  status: JobStatus;
  repository_url: string;
  message: string;
}

export interface IngestionProgress {
  stage: string;
  processed_files: number;
  total_files: number;
  extracted_symbols: number;
}

export interface IngestionSummary {
  repository_id: string;
  owner: string;
  repository_name: string;
  repository_url: string;
  default_branch: string | null;
  commit_sha: string | null;
  total_scanned_files: number;
  supported_source_files: number;
  unsupported_files: number;
  skipped_files: number;
  total_extracted_symbols: number;
  parsing_errors_count: number;
  language_distribution: Record<string, number>;
  indexing_status: IndexingStatus;
  indexed_chunks_count: number;
  embedding_model: string | null;
  embedding_dimension: number | null;
  indexing_error: string | null;
}

export interface JobStatusResponse {
  job_id: string;
  status: JobStatus;
  repository_url: string;
  repository_id: string | null;
  created_at: string;
  updated_at: string;
  progress: IngestionProgress | null;
  error_details: string | null;
  summary: IngestionSummary | null;
}

export interface RepositoryMetadata {
  repository_id: string;
  repository_name: string;
  owner: string;
  repository_url: string;
  default_branch: string | null;
  commit_sha: string | null;
  total_scanned_files: number;
  supported_source_files: number;
  unsupported_files: number;
  skipped_files: number;
  language_distribution: Record<string, number>;
  total_extracted_symbols: number;
  parsing_errors_count: number;
  ingestion_status: "completed" | "failed";
  ingested_at: string;
  indexing_status: IndexingStatus;
  indexed_chunks_count: number;
  embedding_model: string | null;
  embedding_dimension: number | null;
  indexing_error: string | null;
  indexed_at: string | null;
  analysis_status?: AnalysisStatus;
  analysis_error?: string | null;
  analyzed_at?: string | null;
}

export interface RepositoryInventoryResponse {
  metadata: RepositoryMetadata;
  files: Array<{
    relative_path: string;
    size_bytes: number;
    language: string | null;
    classification: "supported" | "unsupported" | "skipped";
    skip_reason: string | null;
    parsing_status: "parsed" | "syntax_error" | "not_applicable" | "error";
    error_message: string | null;
    line_count: number | null;
  }>;
  chunks: Array<{
    chunk_id: string;
    repository_id: string;
    relative_path: string;
    language: string;
    symbol_name: string;
    symbol_type: string;
    start_line: number;
    end_line: number;
    source_code: string;
    parent_symbol: string | null;
  }>;
  parsing_errors: Array<{
    relative_path: string;
    language: string | null;
    error_type: string;
    message: string;
    line: number | null;
  }>;
}

export interface SemanticSearchRequest {
  query: string;
  top_k: number;
  language: string | null;
}

export interface SearchResultItem {
  chunk_id: string;
  relative_path: string;
  symbol_name: string;
  symbol_type: string;
  language: string;
  start_line: number;
  end_line: number;
  parent_symbol: string | null;
  similarity_score: number;
  source_code: string;
}

export interface SemanticSearchResponse {
  repository_id: string;
  query: string;
  language_filter: string | null;
  top_k: number;
  score_metric: string;
  total_results: number;
  results: SearchResultItem[];
}

export interface ReindexRepositoryResponse {
  repository_id: string;
  indexing_status: IndexingStatus;
  indexed_chunks_count: number;
  embedding_model: string | null;
  embedding_dimension: number | null;
  message: string;
}

export interface RepositoryChatRequest {
  question: string;
  top_k: number;
  language: string | null;
}

export interface CitationItem {
  citation_id: string;
  chunk_id: string;
  relative_path: string;
  start_line: number;
  end_line: number;
  symbol_name: string | null;
  symbol_type: string | null;
  language: string | null;
  parent_symbol: string | null;
  source_code: string | null;
}

export interface RepositoryChatResponse {
  repository_id: string;
  question: string;
  answer: string;
  citations: CitationItem[];
  insufficient_context: boolean;
  retrieved_chunks: number;
  model: string;
  usage: Record<string, number>;
}

export type InvestigationConfidence = "high" | "medium" | "low" | "insufficient";

export type InvestigationStatus =
  | "completed"
  | "insufficient_evidence"
  | "failed";

export interface InvestigateRepositoryRequest {
  question: string;
  max_iterations: number;
  top_k_per_query: number;
  language: string | null;
}

export interface InvestigationFinding {
  title: string;
  explanation: string;
  reasoning: string;
  citation_ids: string[];
}

export interface InvestigateRepositoryResponse {
  repository_id: string;
  question: string;
  status: InvestigationStatus;
  objective: string;
  summary: string;
  technical_explanation: string;
  evidence_backed_reasoning: string;
  findings: InvestigationFinding[];
  citations: CitationItem[];
  unanswered_questions: string[];
  iterations: number;
  evidence_count: number;
  confidence: InvestigationConfidence;
  limitations: string[];
  model: string;
  usage: Record<string, number>;
}

export interface CodeSymbol {
  symbol_id: string;
  repository_id: string;
  file_path: string;
  name: string;
  qualified_name: string;
  symbol_type: string;
  start_line: number;
  end_line: number;
  language: string;
  parent_symbol_id: string | null;
  signature: string | null;
  docstring: string | null;
  parameters: string[];
  return_annotation: string | null;
  bases: string[];
  decorators: string[];
  metadata: Record<string, unknown>;
}

export interface SymbolListResponse {
  repository_id: string;
  total: number;
  limit: number;
  offset: number;
  items: CodeSymbol[];
}

export interface GraphNode {
  id: string;
  repository_id: string;
  label: string;
  type: GraphNodeType;
  file_path: string | null;
  language: string | null;
  start_line: number | null;
  end_line: number | null;
  metadata: Record<string, unknown>;
}

export interface GraphEdge {
  id: string;
  repository_id: string;
  source: string;
  target: string;
  type: GraphEdgeType;
  confidence: ResolutionStatus;
  file_path: string | null;
  start_line: number | null;
  end_line: number | null;
  metadata: Record<string, unknown>;
}

export interface SymbolDetailResponse {
  symbol: CodeSymbol;
  incoming_edges: GraphEdge[];
  outgoing_edges: GraphEdge[];
  related_nodes: GraphNode[];
}

export interface CodeDependency {
  dependency_id: string;
  repository_id: string;
  source_file: string;
  source_module: string;
  target_module: string;
  target_file: string | null;
  imported_symbols: string[];
  language: string;
  is_relative: boolean;
  is_internal: boolean;
  resolution_status: ResolutionStatus;
  line_number: number;
  raw_statement: string;
}

export interface DependencyListResponse {
  repository_id: string;
  total: number;
  limit: number;
  offset: number;
  circular_dependencies: string[][];
  isolated_modules: string[];
  items: CodeDependency[];
}

export interface CallGraphResponse {
  repository_id: string;
  root_symbol_id: string | null;
  root_symbol_name: string | null;
  direction: string;
  depth: number;
  truncated: boolean;
  nodes: GraphNode[];
  edges: GraphEdge[];
  limitations: string[];
}

export interface CallChainRequest {
  source_symbol?: string | null;
  target_symbol?: string | null;
  question?: string | null;
  max_depth?: number;
  max_paths?: number;
}

export interface CallChainStep {
  step_index: number;
  symbol_id: string;
  symbol_name: string;
  symbol_type: string;
  file_path: string | null;
  start_line: number | null;
  end_line: number | null;
  edge_confidence: ResolutionStatus | null;
  call_site_line: number | null;
}

export interface CallChainPath {
  path_id: string;
  confirmed: boolean;
  has_uncertain_links: boolean;
  steps: CallChainStep[];
}

export interface CallChainResponse {
  repository_id: string;
  query_summary: string;
  max_depth: number;
  total_paths: number;
  paths: CallChainPath[];
  insufficient_static_info: boolean;
  explanation: string;
  limitations: string[];
}

export interface DirectoryOverview {
  path: string;
  file_count: number;
  symbol_count: number;
  languages: Record<string, number>;
}

export interface ComponentHighlight {
  id: string;
  name: string;
  component_type: string;
  file_path: string | null;
  start_line: number | null;
  end_line: number | null;
  incoming_count: number;
  outgoing_count: number;
  reason: string;
}

export interface ArchitecturalLayer {
  layer_name: string;
  modules: string[];
  basis: string;
}

export interface ArchitectureOverviewResponse {
  repository_id: string;
  repository_name: string;
  owner: string;
  analysis_status: AnalysisStatus;
  analyzed_at: string | null;
  summary: string;
  llm_summary_used: boolean;
  total_symbols: number;
  total_dependencies: number;
  total_graph_nodes: number;
  total_graph_edges: number;
  directories: DirectoryOverview[];
  important_files: string[];
  detected_modules: string[];
  entry_points: ComponentHighlight[];
  high_connectivity_components: ComponentHighlight[];
  inferred_layers: ArchitecturalLayer[];
  circular_dependencies: string[][];
  isolated_modules: string[];
  potential_bottlenecks: ComponentHighlight[];
  extracted_facts: string[];
  static_inferences: string[];
  limitations: string[];
}

export interface ArchitectureGraphResponse {
  repository_id: string;
  graph_type: GraphViewType;
  total_nodes_available: number;
  total_edges_available: number;
  truncated: boolean;
  nodes: GraphNode[];
  edges: GraphEdge[];
}

export interface AnalyzeRepositoryResponse {
  repository_id: string;
  analysis_status: AnalysisStatus;
  total_symbols: number;
  total_dependencies: number;
  total_graph_nodes: number;
  total_graph_edges: number;
  message: string;
}

export type FindingSeverity = "CRITICAL" | "HIGH" | "MEDIUM" | "LOW" | "INFO";

export type FindingConfidence = "HIGH" | "MEDIUM" | "LOW";

export type FindingSourceType = "RULE_BASED" | "STATIC_ANALYSIS" | "LLM_ASSISTED";

export type FindingCategory =
  | "code_quality"
  | "bug_risk"
  | "injection"
  | "auth_and_access"
  | "secrets"
  | "insecure_config"
  | "cryptography"
  | "resource_management"
  | "validation"
  | "architecture_risk";

export type FindingStatus =
  | "confirmed_pattern"
  | "likely_issue"
  | "needs_manual_review"
  | "hypothesis";

export type ReviewScope = "full" | "security_only" | "quality_only";

export type ReviewStatus =
  | "pending"
  | "running"
  | "completed"
  | "completed_with_fallback"
  | "failed";

export interface ReviewSummaryCounts {
  total_findings: number;
  critical: number;
  high: number;
  medium: number;
  low: number;
  info: number;
  rule_based_count: number;
  static_analysis_count: number;
  llm_assisted_count: number;
}

export interface ReviewRunResponse {
  review_id: string;
  repository_id: string;
  status: ReviewStatus;
  scope: ReviewScope;
  ai_requested: boolean;
  ai_used: boolean;
  ai_unavailable_reason: string | null;
  model: string | null;
  files_scanned: number;
  rules_executed: number;
  counts: ReviewSummaryCounts;
  prioritization_explanation: string;
  limitations: string[];
  usage: Record<string, number>;
  started_at: string;
  completed_at: string | null;
  error_message: string | null;
}

export interface ReviewFinding {
  finding_id: string;
  review_id: string;
  repository_id: string;
  title: string;
  description: string;
  category: FindingCategory;
  severity: FindingSeverity;
  confidence: FindingConfidence;
  source_type: FindingSourceType;
  status: FindingStatus;
  file_path: string;
  start_line: number;
  end_line: number;
  evidence: string;
  recommendation: string;
  rule_id: string;
  language: string;
  cwe_id: string | null;
  owasp_category: string | null;
  owasp_reference: string | null;
  priority_score: number;
  priority_rationale: string | null;
  related_symbols: string[];
  reachability_notes: string | null;
  metadata: Record<string, unknown>;
}

export interface StartReviewRequest {
  scope?: ReviewScope;
  languages?: string[] | null;
  categories?: FindingCategory[] | null;
  max_files?: number | null;
  ai_assisted?: boolean;
}

export interface ReviewFindingsResponse {
  review_id: string;
  repository_id: string;
  total: number;
  limit: number;
  offset: number;
  items: ReviewFinding[];
}

export interface ReviewHistoryResponse {
  repository_id: string;
  total: number;
  items: ReviewRunResponse[];
}

export interface FixSuggestionResponse {
  finding_id: string;
  review_id: string;
  repository_id: string;
  rule_id: string;
  file_path: string;
  start_line: number;
  end_line: number;
  applied: boolean;
  disclaimer: string;
  explanation: string;
  why_it_matters: string;
  suggested_correction: string;
  before_snippet: string;
  after_snippet: string | null;
  potential_side_effects: string[];
  validation_steps: string[];
  llm_generated: boolean;
  model: string | null;
}

export interface UserProfile {
  user_id: string;
  email: string;
  username: string;
  is_active: boolean;
  created_at: string;
}

export interface TokenResponse {
  access_token: string;
  refresh_token: string;
  token_type: string;
  expires_in_seconds: number;
  user: UserProfile;
}

export interface RegisterRequest {
  email: string;
  username: string;
  password: string;
}

export interface LoginRequest {
  identifier: string;
  password: string;
}

export type DurableJobType =
  | "ingest"
  | "index"
  | "analyze"
  | "investigate"
  | "review";

export type DurableJobStatus =
  | "queued"
  | "running"
  | "completed"
  | "failed"
  | "cancelled";

export interface DurableJobResponse {
  job_id: string;
  job_type: DurableJobType;
  status: DurableJobStatus;
  owner_user_id: string | null;
  repository_id: string | null;
  repository_url: string | null;
  idempotency_key: string | null;
  progress: {
    stage: string;
    processed_files: number;
    total_files: number;
    extracted_symbols: number;
  };
  result: Record<string, unknown> | null;
  error_details: string | null;
  attempt: number;
  max_retries: number;
  cancel_requested: boolean;
  created_at: string;
  started_at: string | null;
  completed_at: string | null;
  updated_at: string;
}

export interface CreateDurableJobRequest {
  job_type: DurableJobType;
  repository_url?: string | null;
  repository_id?: string | null;
  payload?: Record<string, unknown>;
  idempotency_key?: string | null;
  max_retries?: number | null;
}

export interface DurableJobListResponse {
  total: number;
  items: DurableJobResponse[];
}
