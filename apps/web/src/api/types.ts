export interface ApiErrorDetail {
  field: string;
  message: string;
  type?: string;
}

export interface ApiErrorEnvelope {
  error: {
    code: string;
    message: string;
    details?: ApiErrorDetail[] | null;
  };
}

export interface AuthTokens {
  access_token: string;
  refresh_token: string;
  token_type: string;
  expires_in: number;
  projects: string[];
  scopes: string[];
}

export interface AuthMe {
  subject: string;
  projects: string[];
  scopes: string[];
}

export interface HealthInfo {
  status: string;
  version: string;
  active_run: boolean;
}

export interface ProjectSummary {
  id: string;
  name: string;
  source_path: string;
  intake_mode: string;
  target_url: string | null;
  status: string;
  scope_types: string[];
  risk_approval: string;
  ownership_confirmed: boolean;
  authorization_confirmed: boolean;
  max_workers: number;
  created_at?: string;
  updated_at?: string;
  archived_at?: string | null;
  profile?: Record<string, unknown>;
}

export interface PlanSummaryRow {
  plan_revision: number;
  plan_name?: string | null;
  content_hash: string;
  scope_types: string[];
  approval_status?: string;
  active?: boolean;
  approved?: boolean;
  selected?: boolean;
  generated_at?: string;
}

export interface PlanCheck {
  key: string;
  capability_id: string;
  test_type?: string;
  risk_level?: string;
  target?: string | null;
  command?: string | string[] | null;
  expectation_source?: string;
  reason?: string;
  network_disabled?: boolean;
  execution_spec?: {
    command_argv?: string[];
    command?: string | string[];
    expectation_source?: string;
    [key: string]: unknown;
  };
}

export interface PlanDetail {
  plan_revision: number;
  plan_name?: string | null;
  content_hash: string;
  scope_types: string[];
  included_checks: PlanCheck[];
  excluded_checks: PlanCheck[];
  blocked_checks?: PlanCheck[];
  unsupported_checks?: PlanCheck[];
}

export interface RunSummary {
  run_id: string;
  project_id?: string;
  project_name?: string;
  run_name?: string | null;
  plan_revision?: number;
  state?: string;
  status?: string;
  verdict?: string;
  started_at?: string;
  completed_at?: string | null;
  checks_total?: number;
  checks_completed?: number;
  checks_failed?: number;
}

export interface LeaseRow {
  lease_id: string;
  run_id: string;
  check_id: string;
  worker_id: string;
  resource_group?: string | null;
  acquired_at?: string;
  lease_expires_at?: string;
}

export interface RunCheckRow {
  check_id: string;
  check_key: string;
  capability_id: string;
  state: string;
  attempt_count: number;
  worker_id?: string | null;
  error_message?: string | null;
  completed_at?: string | null;
  browser?: string | null;
  viewport?: string | null;
  theme?: string | null;
}

export interface VisualDiffRecord {
  snapshot_key: string;
  browser: string;
  viewport: string;
  theme: string;
  status: 'passed' | 'failed' | 'no_baseline' | 'error';
  baseline_sha256?: string | null;
  actual_sha256?: string | null;
  diff_sha256?: string | null;
  width?: number;
  height?: number;
  baseline_width?: number | null;
  baseline_height?: number | null;
  total_pixels?: number;
  changed_pixels?: number;
  diff_ratio?: number;
  max_diff_ratio?: number;
  channel_tolerance?: number;
  dimension_mismatch?: boolean;
  dom_changes?: string[];
  reason?: string | null;
  baseline_artifact_id?: string | null;
  actual_artifact_id?: string | null;
  diff_artifact_id?: string | null;
  check_id?: string | null;
}

export interface ReportCheck {
  check_id?: string | null;
  check_key: string;
  capability_id: string;
  test_type: string;
  domain?: string | null;
  browser?: string | null;
  viewport?: string | null;
  theme?: string | null;
  status: string;
  reason?: string;
}

export interface RunReport {
  run_id: string;
  verdict?: string;
  quality_disposition?: string;
  checks?: ReportCheck[];
  visual_diffs?: VisualDiffRecord[];
}

export interface RunDetail {
  run_id: string;
  project_id: string;
  state?: string;
  checks_total?: number;
  checks_completed?: number;
  checks_failed?: number;
  checks_blocked?: number;
  checks_unsupported?: number;
  partial_reason?: string | null;
  startup_error?: string;
  leases: LeaseRow[];
  checks: RunCheckRow[];
  summary?: Record<string, unknown>;
}

export interface BugCard {
  bug_id: string;
  title: string;
  severity: string;
  category: string;
  affected_checks?: string[];
  evidence_refs?: Array<{ artifact_id?: string; artifact_type?: string }>;
  ai_explanation?: {
    summary: string;
    confidence?: number;
    cited_evidence_ids?: string[];
  } | null;
}

export interface ArtifactMeta {
  artifact_id: string;
  attempt_id?: string | null;
  artifact_type: string;
  content_hash: string;
  redaction_state?: string | null;
  size_bytes?: number;
  created_at: string;
  run_id: string;
  project_id: string;
}

export interface TraceEvent {
  call_id: string;
  action: string;
  url?: string | null;
  selector?: string | null;
  duration_ms?: number | null;
  error?: string | null;
}

export interface TraceSummary {
  schema_version: string;
  artifact_id: string;
  event_count: number;
  truncated: boolean;
  total_duration_ms: number;
  events: TraceEvent[];
  console_errors: string[];
  network_errors: Array<{
    method: string;
    url: string;
    status?: number | null;
    status_text: string;
    duration_ms?: number | null;
  }>;
  warnings: string[];
}

export interface DiffResult {
  regressions: Array<Record<string, unknown>>;
  fixes: Array<Record<string, unknown>>;
  new_flaky: Array<Record<string, unknown>>;
  resolved_flaky: Array<Record<string, unknown>>;
  new_tests: Array<Record<string, unknown>>;
  removed_tests: Array<Record<string, unknown>>;
  duration_changes: Array<Record<string, unknown>>;
  total_duration_delta: number;
  coverage_delta?: {
    run_a_line_rate?: number | null;
    run_b_line_rate?: number | null;
    delta?: number | null;
  };
}

export interface UseCaseEvidence {
  file: string | null;
  line_start: number | null;
  line_end: number | null;
  symbol: string | null;
  route: string | null;
  url: string | null;
  citation: string;
}

export interface UseCase {
  id: string;
  title: string;
  actor: string;
  goal: string;
  flows: string[];
  alternate_flows: string[];
  preconditions: string[];
  evidence: UseCaseEvidence[];
  confidence: string;
  source: string;
  status: string;
  stale: boolean;
}

export interface UseCaseBundle {
  project_id: string;
  project_name: string;
  mode: string;
  notice: string | null;
  count: number;
  approved_count: number;
  use_cases: UseCase[];
}

export interface TestCaseStep {
  action: string;
  input: string;
}

export interface TestCaseItem {
  id: string;
  use_case_id: string;
  title: string;
  type: string;
  level: string;
  technique: string;
  box: string;
  preconditions: string[];
  steps: TestCaseStep[];
  expected_result: string;
  expected_source: string;
  execution: string;
  evidence: UseCaseEvidence[];
  confidence: string;
  status: string;
  stale: boolean;
}

export interface TestCaseBundle {
  project_id: string;
  project_name: string;
  mode: string;
  notice: string | null;
  count: number;
  approved_count: number;
  manual_count: number;
  selection: {
    types: string[];
    level: string | null;
    techniques: string[];
    proposed: boolean;
    reasons: string[];
  };
  cases: TestCaseItem[];
}

export interface GeneratedTestItem {
  case_id: string;
  use_case_id: string;
  title: string;
  type: string;
  target_file: string;
  test_name: string;
  node_id: string;
  generator: string;
  assertion_strength: string;
  expected_source: string;
  concrete_inputs: Record<string, unknown>;
  assertions: { kind: string; field: string | null; value: unknown }[];
  status: string;
  code: string;
}

export interface CodegenBundle {
  project_id: string;
  project_name: string;
  mode: string;
  notice: string | null;
  notices: string[];
  count: number;
  approved_count: number;
  concrete_count: number;
  weak_count: number;
  user_confirmed_count: number;
  content_hash: string | null;
  approved_hash: string | null;
  applied_branch: string | null;
  applied_commit: string | null;
  applied_base_branch: string | null;
  pr_url: string | null;
  declined: { case_id: string; reason: string }[];
  files: { path: string; hash: string; case_ids: string[] }[];
  tests: GeneratedTestItem[];
  diff: string;
  diff_label: string;
  apply?: {
    branch: string;
    commit: string;
    already_applied: boolean;
    pr_url: string | null;
    message: string;
  };
}

export interface RunCaseEvidence {
  file: string | null;
  line_start: number | null;
  line_end: number | null;
  symbol: string | null;
  route: string | null;
  url: string | null;
  note: string | null;
  citation: string;
}

export interface RunCaseRow {
  case_id: string;
  use_case_id: string | null;
  title: string | null;
  type: string | null;
  level: string | null;
  technique: string | null;
  box: string | null;
  execution: string | null;
  preconditions: string[];
  steps: TestCaseStep[];
  expected_result: string | null;
  expected_source: string | null;
  expected_confirmed: boolean;
  evidence: RunCaseEvidence[];
  assertion_strength: string | null;
  concrete_inputs: Record<string, unknown>;
  verdict: string;
  reason: string | null;
  actual: string | null;
  failure_detail: string | null;
  message: string;
  duration_seconds: number | null;
  attempt: number | null;
  attempt_number: number | null;
  node_id: string | null;
  check_id: string | null;
  declined: boolean;
  weak_assertions: boolean;
  weak_reason: string | null;
  detail_source: string;
  defect_id: string | null;
  selection_reasons: string[];
}

export interface RunCaseReport {
  project_id: string;
  project_name: string;
  run_id: string;
  run_name: string | null;
  verdict: string | null;
  counts: Record<string, number>;
  detail_source: string | null;
  detail_note: string | null;
  groups: { use_case_id: string | null; case_ids: string[] }[];
  cases: RunCaseRow[];
  rejected_case_ids: string[];
  notice: string | null;
  regression?: Record<string, unknown>;
}

export interface DefectHistoryEntry {
  run_id: string;
  verdict: string;
  timestamp: string;
  note: string;
}

export interface DefectItem {
  id: string;
  case_id: string;
  use_case_id: string | null;
  title: string;
  severity_suggestion: string;
  severity_confirmed: string | null;
  effective_severity: string;
  status: string;
  first_seen_run: string;
  last_seen_run: string;
  history: DefectHistoryEntry[];
  preconditions: string[];
  steps: TestCaseStep[];
  concrete_inputs: Record<string, unknown>;
  expected: string | null;
  expected_source: string | null;
  expected_confirmed: boolean;
  actual: string | null;
  failure_detail: string | null;
  message: string;
  environment: {
    run_id: string;
    plan_name: string | null;
    plan_revision: number | null;
    plan_hash: string | null;
    check_id: string | null;
    adapter: string | null;
    branch: string | null;
    commit: string | null;
    asta_version: string;
  };
  evidence_refs: string[];
  triage_cluster_id: string | null;
  markdown: string;
}

export interface DefectList {
  project_id: string;
  project_name: string;
  count: number;
  defects: DefectItem[];
  index_markdown: string;
  notice: string | null;
}

export interface MockStub {
  id: string;
  name: string;
  service: string;
  method: string;
  path_pattern: string;
  response_status: number;
  response_body?: unknown;
  delay_ms: number;
  fault_mode: string;
  status: string;
  inferred: boolean;
  source: string;
  evidence?: string;
  redactions?: string[];
}

export interface MockList {
  project_id?: string;
  project_name?: string;
  count: number;
  approved_count: number;
  services: string[];
  stubs: MockStub[];
  notice?: string | null;
}

export interface MutantRow {
  id: string;
  file: string;
  line: number;
  operator: string;
  original: string;
  mutated: string;
  status: string;
  suggested_case_id?: string | null;
}

export interface MutationResults {
  measured: boolean;
  mutation_score: number | null;
  mutation_score_label: string;
  counts?: Record<string, number> | null;
  per_file?: Array<{
    file: string;
    killed: number;
    survived: number;
    mutation_score: number | null;
  }>;
  survivors?: MutantRow[];
  suggested_case_ids?: string[];
  notice?: string;
}

export interface RunMocks {
  run_id: string;
  mocks: {
    runtime_label?: string;
    verified: boolean;
    journal: Array<{
      service: string;
      method: string;
      path: string;
      status: number;
      matched: boolean;
      unstubbed: boolean;
    }>;
    unstubbed: unknown[];
    findings: string[];
  } | null;
  notice?: string | null;
}

export interface ProtocolAssertion {
  name: string;
  passed: boolean;
  expected?: unknown;
  actual?: unknown;
  message?: string;
}

export interface ProtocolAsyncResult {
  id: string;
  name: string;
  kind: string;
  status: string;
  expected_source?: string;
  expected_confirmed?: boolean;
  case_id?: string | null;
  assertions: ProtocolAssertion[];
  evidence?: Record<string, unknown>;
  first_error?: string | null;
  unsupported_reason?: string | null;
  schema_diff?: string[];
  soap_fault?: string | null;
  polling?: {
    attempts: number;
    elapsed_seconds: number;
    timeout_seconds: number;
    poll_interval_ms: number;
    last_observed?: unknown;
    last_error?: string | null;
  } | null;
}

export interface ProtocolResults {
  measured: boolean;
  protocols: Record<
    string,
    { passed: number; total: number; results: ProtocolAsyncResult[] }
  >;
  summary_lines: string[];
  notice?: string | null;
  discovery?: {
    total: number;
    by_group: Record<string, number>;
    signals: Array<Record<string, unknown>>;
    notice?: string | null;
  };
}

export interface AsyncResults {
  measured: boolean;
  async: {
    passed: number;
    total: number;
    max_wait_seconds: number;
    results: ProtocolAsyncResult[];
  };
  summary_lines: string[];
  notice?: string | null;
}

export interface MobileResults {
  measured: boolean;
  groups: Record<string, { passed: number; total: number; results: ProtocolAsyncResult[] }>;
  summary_lines: string[];
  notice?: string | null;
}

export interface M5dResults {
  measured: boolean;
  groups: Record<string, { passed: number; total: number; results: ProtocolAsyncResult[] }>;
  summary_lines: string[];
  notice?: string | null;
}
