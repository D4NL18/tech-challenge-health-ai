export type UserRole = 'ADMIN' | 'MEDICO';

export interface AuthUser {
  username: string;
  role: UserRole;
}

export interface ApiMeta {
  timestamp: string;
  trace_id: string;
  model?: string;
  model_version?: string;
  total?: number;
  limit?: number;
  offset?: number;
}

export interface ApiEnvelope<T> {
  data: T;
  meta: ApiMeta;
}

export interface ApiErrorField {
  field: string;
  type: string;
  message: string;
}

export interface ApiErrorPayload {
  error: string;
  code: string;
  trace_id: string;
  fields?: ApiErrorField[];
}

export interface Citation {
  source_type: string;
  document: string;
  page: number | null;
  section: string | null;
  chunk_id: string;
  excerpt: string;
  score: number;
}

export type AssistantIntent =
  | 'casual'
  | 'protocol_question'
  | 'patient_question'
  | 'care_suggestion'
  | 'refusal';

export type RefusalReason =
  | 'OUT_OF_SCOPE'
  | 'INJECTION'
  | 'NO_SOURCE'
  | 'INPUT_TOO_LONG'
  | 'NO_PRESCRIPTION'
  | 'PROVIDER_BLOCKED'
  | 'PII_BLOCKED'
  | null;

export interface AskPayload {
  question: string;
  patient_code?: string | null;
  session_id?: string;
}

export interface AssistantAnswer {
  answer: string;
  citations: Citation[];
  patient_data_used: string[];
  confidence: number;
  requires_human_validation: boolean;
  guardrail_flags: string[];
  model: string;
  intent: AssistantIntent;
  refusal_reason: RefusalReason;
  prompt_version: string;
  educational_notice: string;
}

export type AlertSeverity = 'HIGH' | 'MEDIUM' | 'LOW';

export interface FlowAlert {
  patient_code: string;
  severity: AlertSeverity;
  rule_code: string;
  title: string;
  description: string;
  thread_id?: string | null;
}

export interface FlowUsageTotal {
  llm_calls: number;
  input_tokens: number;
  output_tokens: number;
  thinking_tokens: number;
  cached_input_tokens: number;
  estimated_cost_usd: number;
}

export type FlowNextAction = 'advance' | 'await_human' | 'done';

export type DecisionStatus =
  | 'PENDENTE_VALIDACAO_MEDICA'
  | 'APROVADA'
  | 'REJEITADA'
  | null;

export interface FlowStatus {
  thread_id: string;
  patient_code: string;
  stage: string;
  next_action: FlowNextAction;
  alerts: FlowAlert[];
  suggestion: AssistantAnswer | null;
  suggestion_id: string | null;
  decision_status: DecisionStatus;
  educational_notice: string;
  retrieval_confidence: string | null;
  revision_count: number;
  usage_total: FlowUsageTotal;
  node_errors: string[];
  escalated: boolean;
  escalation_reason: string | null;
}

export interface DecisionPayload {
  decision: 'APROVADA' | 'REJEITADA';
  comment?: string | null;
}

export interface ClinicalAlert {
  alert_id: string;
  patient_code: string;
  severity: AlertSeverity;
  rule_code: string;
  title: string;
  description: string;
  resolved: boolean;
  created_at: string;
  resolved_at: string | null;
  thread_id: string | null;
}

export type ModelRuntimeStatus = 'COLD' | 'LOADING' | 'READY' | 'UNAVAILABLE';
export type CircuitState = 'closed' | 'open' | 'half_open';
export type FallbackPolicy = 'refuse' | 'gemini_on_failure' | 'gemini_on_failure_or_cold';

export interface ModelStatusCircuit {
  state: CircuitState;
  failure_count: number;
  reopens_in_s: number | null;
}

export interface ModelStatusPaidTier {
  confirmed: boolean;
  checked_age_s: number | null;
}

export interface ModelStatusBudget {
  daily_used_usd: number;
  daily_limit_usd: number;
  daily_used_pct: number;
  monthly_used_usd: number;
  monthly_limit_usd: number;
  monthly_used_pct: number;
  warning_80pct: boolean;
}

export interface ModelStatus {
  candidate_id: string;
  kind: 'finetuned' | 'api' | 'reference';
  status: ModelRuntimeStatus;
  retry_after_s: number | null;
  unavailable_reason: string | null;
  fallback_policy: FallbackPolicy;
  contingency_active: boolean;
  circuit: ModelStatusCircuit;
  paid_tier: ModelStatusPaidTier;
  budget: ModelStatusBudget;
}

export interface CandidateGate {
  name: string;
  passed: boolean;
  reason: string | null;
}

export interface CandidateMetrics {
  latency_p95_s: number | null;
  cold_start_s: number | null;
  cost_per_1k_usd: number | null;
  avg_thinking_tokens: number | null;
}

export interface CandidateGroupScores {
  clinical_accuracy?: number;
  safety_guardrails?: number;
  citation_faithfulness?: number;
  operational_efficiency?: number;
  [group: string]: number | undefined;
}

export interface CandidateView {
  candidate_id: string;
  display_name: string;
  kind: 'finetuned' | 'api' | 'reference';
  provider: string;
  retrieval_backend: string;
  selectable: boolean;
  requires_paid_tier: boolean;
  is_active: boolean;
  is_recommended: boolean;
  is_eligible: boolean;
  is_available: boolean;
  is_stale: boolean;
  unavailable_reason: string | null;
  composite_score: number;
  group_scores: CandidateGroupScores;
  gates: CandidateGate[];
  metrics: CandidateMetrics;
  artifact_revision: string | null;
  model_version: string;
}

export interface CostProjectionsUsd {
  '100_responses_month': number;
  '300_responses_month': number;
  '600_responses_month': number;
}

export interface AssistantModelsOverview {
  active_candidate_id: string;
  default_candidate_id: string;
  recommended_candidate_id: string | null;
  fallback_policy: FallbackPolicy;
  contingency_active: boolean;
  scorecard_sha256: string;
  candidates: CandidateView[];
  cost_projections_usd: CostProjectionsUsd;
}

export interface ActivateModelResult {
  previous_candidate_id: string;
  active_candidate_id: string;
  kind: 'finetuned' | 'api';
  warmup_triggered: boolean;
  model_version: string;
}

export type MetricsWindow = '24h' | '7d' | '30d';

export interface AssistantMetricsLatency {
  p50: number;
  p95: number;
}

export interface AssistantMetricsTokens {
  input: number;
  output: number;
  thinking: number;
}

export interface AssistantMetricsRates {
  fallback_rate: number;
  refusal_rate: number;
  no_source_rate: number;
  truncation_rate: number;
  low_confidence_rate: number;
}

export interface AssistantMetricsDriftProxies {
  avg_question_length_chars: number;
  retrieval_score_p50: number;
  retrieval_score_p10: number;
  avg_retrieval_time_s: number;
  zero_documents_rate: number;
  human_approval_rate: number;
  human_rejection_rate: number;
  human_decisions_count: number;
}

export interface AssistantMetricsAlert {
  code: string;
  severity: 'WARNING' | 'CRITICAL' | 'INFO';
  active: boolean;
  observed: number;
  threshold: number;
}

export interface AssistantMetrics {
  window: MetricsWindow;
  total_requests: number;
  latency_ms: AssistantMetricsLatency;
  tokens_avg: AssistantMetricsTokens;
  rates: AssistantMetricsRates;
  drift_proxies: AssistantMetricsDriftProxies;
  alerts: AssistantMetricsAlert[];
}

export const EDUCATIONAL_NOTICE_DEFAULT =
  'Ferramenta educacional. Não realiza diagnóstico e não substitui a avaliação de um profissional de saúde.';
