const USE_API_PROXY =
  process.env.NEXT_PUBLIC_USE_API_PROXY?.trim().toLowerCase() === "true";

export const API_BASE_URL = USE_API_PROXY
  ? ""
  : process.env.NEXT_PUBLIC_API_URL?.replace(/\/+$/, "") || "http://127.0.0.1:8000";

export const API_DOCS_URL = `${API_BASE_URL}/docs`;

export interface UserPublic {
  id: string;
  email: string;
  full_name: string;
  role: string;
}

export interface AuthMeResponse {
  mode: "demo" | "admin";
  user: UserPublic | null;
}

export interface LoginResponse {
  token_type: "bearer";
  expires_in: number;
  user: UserPublic;
}

export interface OverviewMetrics {
  total_runs: number;
  success_count: number;
  partial_success_count: number;
  failed_count: number;
  success_rate: number;
  avg_duration_ms: number;
  total_rows_processed: number;
  total_rows_quarantined: number;
  open_incidents: number;
}

export type SourceType = "csv" | "rest" | "excel" | "postgres";
export type ScheduleType = "manual" | "interval" | "cron";

export interface ActiveCsvUpload {
  id: string;
  filename: string;
  size_bytes: number;
  sha256: string;
  row_count: number;
  file_format?: string;
  uploaded_at: string;
}

export interface DataSourceItem {
  id: string;
  slug: string;
  name: string;
  source_type: string;
  description: string | null;
  config: Record<string, unknown>;
  is_active: boolean;
  is_demo_seed: boolean;
  has_credentials: boolean;
  credential_keys: string[];
  credentials_key_version: number | null;
  last_tested_at: string | null;
  last_test_status: string | null;
  active_csv_upload: ActiveCsvUpload | null;
  created_at: string;
  updated_at: string;
}

export interface DataSourceCreatePayload {
  name: string;
  slug?: string;
  source_type: SourceType;
  description?: string | null;
  config: Record<string, unknown>;
  credentials?: Record<string, string>;
  is_active?: boolean;
}

export interface DataSourceUpdatePayload {
  name?: string;
  description?: string | null;
  config?: Record<string, unknown>;
  credentials?: Record<string, string>;
  is_active?: boolean;
}

export interface SourceTestResult {
  source_id: string;
  source_type: string;
  status: string;
  last_test_status: string;
  tested_at: string;
  message: string;
  latency_ms: number;
  columns: string[];
  sample_row_count: number;
  dtypes: Record<string, string>;
  http_status: number | null;
  content_type: string | null;
  size_bytes: number | null;
  redirect_hops: number | null;
  sheet_names?: string[];
  active_sheet?: string | null;
  schema_name?: string | null;
  table_name?: string | null;
}

export interface PipelineItem {
  id: string;
  slug: string;
  name: string;
  description: string | null;
  source_id: string;
  data_source_id: string;
  data_source_name: string | null;
  source_type: string | null;
  target_dataset: string;
  expected_schema_json: Record<string, unknown>;
  transform_rules_json: Record<string, unknown>;
  quality_rules_json: Record<string, unknown>;
  schedule_type: ScheduleType;
  schedule_expr: string | null;
  schedule_cron: string | null;
  next_run_at: string | null;
  is_active: boolean;
  is_demo_seed: boolean;
  created_at: string;
  updated_at: string;
}

export interface PipelineCreatePayload {
  name: string;
  slug?: string;
  description?: string | null;
  source_id: string;
  target_dataset: string;
  expected_schema_json?: Record<string, unknown>;
  transform_rules_json?: Record<string, unknown>;
  quality_rules_json?: Record<string, unknown>;
  schedule_type: ScheduleType;
  schedule_expr?: string | null;
  is_active?: boolean;
}

export interface PipelineUpdatePayload {
  name?: string;
  description?: string | null;
  source_id?: string;
  target_dataset?: string;
  expected_schema_json?: Record<string, unknown>;
  transform_rules_json?: Record<string, unknown>;
  quality_rules_json?: Record<string, unknown>;
  schedule_type?: ScheduleType;
  schedule_expr?: string | null;
  is_active?: boolean;
}

export interface PipelineTriggerResponse {
  run_id: string;
  pipeline_id: string;
  status: string;
  job_id: string;
}

export interface PipelineRunItem {
  id: string;
  pipeline_id: string;
  pipeline_name: string | null;
  status: string;
  trigger_type: string;
  attempt: number;
  started_at: string;
  finished_at: string | null;
  duration_ms: number;
  rows_extracted: number;
  rows_processed: number;
  rows_loaded: number;
  rows_quarantined: number;
  quality_score: number | null;
  schema_drift_detected: boolean;
  error_summary: string | null;
}

export interface SchemaDriftTypeChange {
  column: string;
  expected_type: string;
  actual_type: string;
}

export interface SchemaDriftDetails {
  detected?: boolean;
  added_columns?: string[];
  missing_columns?: string[];
  type_changes?: SchemaDriftTypeChange[];
}

export interface QualityReportItem {
  pipeline_run_id: string;
  total_rows: number;
  valid_rows: number;
  invalid_rows: number;
  duplicate_rows: number;
  null_violations: number;
  type_violations: number;
  consistency_violations: number;
  quality_score: number;
  schema_drift_detected: boolean;
  schema_drift_details: SchemaDriftDetails;
  rule_results_json: Record<string, unknown>;
  checks_summary_json: Record<string, unknown>;
  created_at: string;
}

export interface QuarantineRecordItem {
  id: string;
  row_number: number;
  column_name: string | null;
  rule_type: string;
  reason: string;
  raw_snapshot: Record<string, unknown>;
  created_at: string;
}

export interface QuarantineListResponse {
  run_id: string;
  items: QuarantineRecordItem[];
  total: number;
  limit: number;
  offset: number;
}

export interface RunLogItem {
  id: string;
  level: string;
  stage: string;
  message: string;
  context_json: Record<string, unknown>;
  logged_at: string;
}

export interface RunLogListResponse {
  run_id: string;
  items: RunLogItem[];
  total: number;
  limit: number;
  offset: number;
}

export interface ProcessedSampleItem {
  row_number: number;
  record_key: string | null;
  processed_payload: Record<string, unknown>;
  processed_at: string;
}

export interface ProcessedSampleResponse {
  run_id: string;
  items: ProcessedSampleItem[];
  total: number;
  limit: number;
  offset: number;
}

export type IncidentStatus = "open" | "acknowledged" | "resolved";

export interface IncidentItem {
  id: string;
  pipeline_id: string;
  pipeline_name: string | null;
  pipeline_run_id: string | null;
  category: string;
  title: string;
  description: string;
  severity: string;
  status: string;
  root_cause: string | null;
  opened_at: string;
  resolved_at: string | null;
  resolved_by: string | null;
  resolved_by_email: string | null;
}

export interface IncidentUpdatePayload {
  status?: IncidentStatus;
  root_cause?: string | null;
}

export interface IncidentQueryParams {
  status?: string;
  severity?: string;
  pipeline_id?: string;
  category?: string;
  limit?: number;
  offset?: number;
}

export interface PipelineRunDetail extends PipelineRunItem {
  quality_report: QualityReportItem | null;
  incidents: IncidentItem[];
}

export type TimeseriesBucket = "day" | "hour";

export interface TimeseriesPoint {
  bucket: string;
  total_runs: number;
  success_count: number;
  partial_success_count: number;
  failed_count: number;
  avg_duration_ms: number;
  rows_loaded: number;
  rows_quarantined: number;
}

export interface TimeseriesResponse {
  bucket: TimeseriesBucket;
  items: TimeseriesPoint[];
  total: number;
}

export interface AnalyticsQueryParams {
  from?: string;
  to?: string;
  bucket?: TimeseriesBucket;
  pipeline_id?: string;
}

export interface CollectionResponse<T> {
  items: T[];
  total: number;
}

export interface SeedSummary {
  status: string;
  created: Record<string, number>;
}

export interface AssistantHistoryTurn {
  role: "user" | "assistant";
  content: string;
}

export interface AssistantChatContext {
  pipeline_id?: string | null;
  run_id?: string | null;
  incident_id?: string | null;
}

export interface AssistantCitation {
  type: string;
  id: string;
}

export interface AssistantToolUsage {
  name: string;
  args: Record<string, unknown>;
}

export interface AssistantChatResponse {
  answer: string;
  citations: AssistantCitation[];
  tools_used: AssistantToolUsage[];
  provider: "mock" | "gemini";
  model: string;
  refusal: boolean;
}

export class ApiError extends Error {
  status: number;
  retryAfter?: number;

  constructor(message: string, status: number, retryAfter?: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.retryAfter = retryAfter;
  }
}

async function extractErrorDetail(response: Response): Promise<string> {
  let detail = `Erro HTTP ${response.status}`;
  try {
    const errBody = (await response.json()) as {
      detail?: string | Array<{ msg?: string }>;
    };
    if (typeof errBody.detail === "string" && errBody.detail) {
      detail = errBody.detail;
    } else if (Array.isArray(errBody.detail) && errBody.detail.length > 0) {
      detail = errBody.detail
        .map((item) => item.msg)
        .filter(Boolean)
        .join("; ");
    }
  } catch {
    // ignore non-JSON error payload
  }
  return detail;
}

async function apiRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE_URL}${path}`, {
    ...init,
    credentials: "include",
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers ?? {}),
    },
    cache: "no-store",
  });

  if (!response.ok) {
    const retryAfterHeader = response.headers.get("Retry-After");
    const parsedRetry = retryAfterHeader ? Number.parseInt(retryAfterHeader, 10) : NaN;
    throw new ApiError(
      await extractErrorDetail(response),
      response.status,
      Number.isFinite(parsedRetry) ? parsedRetry : undefined
    );
  }

  if (response.status === 204) {
    return undefined as T;
  }

  return (await response.json()) as T;
}

export function fetchAuthMe(): Promise<AuthMeResponse> {
  return apiRequest<AuthMeResponse>("/api/v1/auth/me");
}

export function loginAdmin(email: string, password: string): Promise<LoginResponse> {
  return apiRequest<LoginResponse>("/api/v1/auth/login", {
    method: "POST",
    body: JSON.stringify({ email, password }),
  });
}

export function logoutAdmin(): Promise<{ mode: "demo"; message: string }> {
  return apiRequest<{ mode: "demo"; message: string }>("/api/v1/auth/logout", {
    method: "POST",
  });
}

export function triggerAdminSeed(): Promise<SeedSummary> {
  return apiRequest<SeedSummary>("/api/v1/admin/seed", {
    method: "POST",
  });
}

export function fetchOverview(params?: { from?: string; to?: string }): Promise<OverviewMetrics> {
  const qs = new URLSearchParams();
  if (params?.from) qs.set("from", params.from);
  if (params?.to) qs.set("to", params.to);
  const query = qs.toString();
  return apiRequest<OverviewMetrics>(`/api/v1/analytics/overview${query ? `?${query}` : ""}`);
}

export function fetchTimeseries(params?: AnalyticsQueryParams): Promise<TimeseriesResponse> {
  const qs = new URLSearchParams();
  if (params?.bucket) qs.set("bucket", params.bucket);
  if (params?.from) qs.set("from", params.from);
  if (params?.to) qs.set("to", params.to);
  if (params?.pipeline_id) qs.set("pipeline_id", params.pipeline_id);
  const query = qs.toString();
  return apiRequest<TimeseriesResponse>(`/api/v1/analytics/timeseries${query ? `?${query}` : ""}`);
}

export function getReportExportUrl(
  format: "json" | "csv",
  params?: { from?: string; to?: string; pipeline_id?: string }
): string {
  const qs = new URLSearchParams({ format });
  if (params?.from) qs.set("from", params.from);
  if (params?.to) qs.set("to", params.to);
  if (params?.pipeline_id) qs.set("pipeline_id", params.pipeline_id);
  return `${API_BASE_URL}/api/v1/reports/export?${qs.toString()}`;
}

export function fetchSources(): Promise<CollectionResponse<DataSourceItem>> {
  return apiRequest<CollectionResponse<DataSourceItem>>("/api/v1/sources");
}

export function fetchSource(sourceId: string): Promise<DataSourceItem> {
  return apiRequest<DataSourceItem>(`/api/v1/sources/${encodeURIComponent(sourceId)}`);
}

export function createSource(payload: DataSourceCreatePayload): Promise<DataSourceItem> {
  return apiRequest<DataSourceItem>("/api/v1/sources", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function updateSource(
  sourceId: string,
  payload: DataSourceUpdatePayload
): Promise<DataSourceItem> {
  return apiRequest<DataSourceItem>(`/api/v1/sources/${encodeURIComponent(sourceId)}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function deleteSource(sourceId: string): Promise<void> {
  return apiRequest<void>(`/api/v1/sources/${encodeURIComponent(sourceId)}`, {
    method: "DELETE",
  });
}

async function uploadSourceFile(
  sourceId: string,
  endpoint: "upload-csv" | "upload-excel",
  file: File
): Promise<ActiveCsvUpload> {
  const formData = new FormData();
  formData.append("file", file);

  const response = await fetch(
    `${API_BASE_URL}/api/v1/sources/${encodeURIComponent(sourceId)}/${endpoint}`,
    {
      method: "POST",
      credentials: "include",
      body: formData,
      cache: "no-store",
    }
  );

  if (!response.ok) {
    throw new ApiError(await extractErrorDetail(response), response.status);
  }

  return (await response.json()) as ActiveCsvUpload;
}

export function uploadSourceCsv(sourceId: string, file: File): Promise<ActiveCsvUpload> {
  return uploadSourceFile(sourceId, "upload-csv", file);
}

export function uploadSourceExcel(sourceId: string, file: File): Promise<ActiveCsvUpload> {
  return uploadSourceFile(sourceId, "upload-excel", file);
}

export function testSourceConnection(sourceId: string): Promise<SourceTestResult> {
  return apiRequest<SourceTestResult>(`/api/v1/sources/${encodeURIComponent(sourceId)}/test`, {
    method: "POST",
  });
}

export function fetchPipelines(): Promise<CollectionResponse<PipelineItem>> {
  return apiRequest<CollectionResponse<PipelineItem>>("/api/v1/pipelines");
}

export function fetchPipeline(pipelineId: string): Promise<PipelineItem> {
  return apiRequest<PipelineItem>(`/api/v1/pipelines/${encodeURIComponent(pipelineId)}`);
}

export function createPipeline(payload: PipelineCreatePayload): Promise<PipelineItem> {
  return apiRequest<PipelineItem>("/api/v1/pipelines", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function updatePipeline(
  pipelineId: string,
  payload: PipelineUpdatePayload
): Promise<PipelineItem> {
  return apiRequest<PipelineItem>(`/api/v1/pipelines/${encodeURIComponent(pipelineId)}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function deletePipeline(pipelineId: string): Promise<void> {
  return apiRequest<void>(`/api/v1/pipelines/${encodeURIComponent(pipelineId)}`, {
    method: "DELETE",
  });
}

export function triggerPipeline(
  pipelineId: string,
  idempotencyKey?: string
): Promise<PipelineTriggerResponse> {
  const headers: Record<string, string> = {};
  if (idempotencyKey) {
    headers["Idempotency-Key"] = idempotencyKey;
  }
  return apiRequest<PipelineTriggerResponse>(
    `/api/v1/pipelines/${encodeURIComponent(pipelineId)}/trigger`,
    {
      method: "POST",
      headers,
    }
  );
}

export function fetchRuns(
  limit = 20,
  pipelineId?: string
): Promise<CollectionResponse<PipelineRunItem>> {
  const params = new URLSearchParams({ limit: String(limit) });
  if (pipelineId) {
    params.set("pipeline_id", pipelineId);
  }
  return apiRequest<CollectionResponse<PipelineRunItem>>(`/api/v1/runs?${params.toString()}`);
}

export function fetchRun(runId: string): Promise<PipelineRunDetail> {
  return apiRequest<PipelineRunDetail>(`/api/v1/runs/${encodeURIComponent(runId)}`);
}

export function fetchRunQuality(runId: string): Promise<QualityReportItem> {
  return apiRequest<QualityReportItem>(`/api/v1/runs/${encodeURIComponent(runId)}/quality`);
}

export function fetchRunQuarantine(
  runId: string,
  options?: { ruleType?: string; limit?: number; offset?: number }
): Promise<QuarantineListResponse> {
  const params = new URLSearchParams({
    limit: String(options?.limit ?? 25),
    offset: String(options?.offset ?? 0),
  });
  if (options?.ruleType) {
    params.set("rule_type", options.ruleType);
  }
  return apiRequest<QuarantineListResponse>(
    `/api/v1/runs/${encodeURIComponent(runId)}/quarantine?${params.toString()}`
  );
}

export function fetchRunLogs(
  runId: string,
  options?: { level?: string; limit?: number; offset?: number }
): Promise<RunLogListResponse> {
  const params = new URLSearchParams({
    limit: String(options?.limit ?? 100),
    offset: String(options?.offset ?? 0),
  });
  if (options?.level) {
    params.set("level", options.level);
  }
  return apiRequest<RunLogListResponse>(
    `/api/v1/runs/${encodeURIComponent(runId)}/logs?${params.toString()}`
  );
}

export function fetchRunProcessedSample(
  runId: string,
  limit = 25,
  offset = 0
): Promise<ProcessedSampleResponse> {
  const params = new URLSearchParams({
    limit: String(limit),
    offset: String(offset),
  });
  return apiRequest<ProcessedSampleResponse>(
    `/api/v1/runs/${encodeURIComponent(runId)}/processed-sample?${params.toString()}`
  );
}

export function fetchIncidents(
  params?: IncidentQueryParams
): Promise<CollectionResponse<IncidentItem>> {
  const qs = new URLSearchParams();
  if (params?.status) qs.set("status", params.status);
  if (params?.severity) qs.set("severity", params.severity);
  if (params?.pipeline_id) qs.set("pipeline_id", params.pipeline_id);
  if (params?.category) qs.set("category", params.category);
  if (params?.limit !== undefined) qs.set("limit", String(params.limit));
  if (params?.offset !== undefined) qs.set("offset", String(params.offset));
  const query = qs.toString();
  return apiRequest<CollectionResponse<IncidentItem>>(
    `/api/v1/incidents${query ? `?${query}` : ""}`
  );
}

export function fetchIncident(incidentId: string): Promise<IncidentItem> {
  return apiRequest<IncidentItem>(`/api/v1/incidents/${encodeURIComponent(incidentId)}`);
}

export function updateIncident(
  incidentId: string,
  payload: IncidentUpdatePayload
): Promise<IncidentItem> {
  return apiRequest<IncidentItem>(`/api/v1/incidents/${encodeURIComponent(incidentId)}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function sendAssistantMessage(payload: {
  message: string;
  history?: AssistantHistoryTurn[];
  context?: AssistantChatContext;
}): Promise<AssistantChatResponse> {
  return apiRequest<AssistantChatResponse>("/api/v1/assistant/chat", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}
