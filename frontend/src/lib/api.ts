export const API_BASE_URL =
  process.env.NEXT_PUBLIC_API_URL?.replace(/\/+$/, "") || "http://127.0.0.1:8000";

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

export interface PipelineItem {
  id: string;
  slug: string;
  name: string;
  description: string | null;
  data_source_id: string;
  data_source_name: string | null;
  source_type: string | null;
  schedule_cron: string | null;
  is_active: boolean;
  created_at: string;
}

export interface PipelineRunItem {
  id: string;
  pipeline_id: string;
  pipeline_name: string | null;
  status: string;
  trigger_type: string;
  started_at: string;
  finished_at: string | null;
  duration_ms: number;
  rows_extracted: number;
  rows_processed: number;
  rows_quarantined: number;
  quality_score: number | null;
  error_summary: string | null;
}

export interface IncidentItem {
  id: string;
  pipeline_id: string;
  pipeline_name: string | null;
  pipeline_run_id: string | null;
  title: string;
  description: string;
  severity: string;
  status: string;
  root_cause: string | null;
  opened_at: string;
  resolved_at: string | null;
}

export interface CollectionResponse<T> {
  items: T[];
  total: number;
}

export interface SeedSummary {
  status: string;
  created: Record<string, number>;
}

export class ApiError extends Error {
  status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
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
    let detail = `Erro HTTP ${response.status}`;
    try {
      const errBody = (await response.json()) as { detail?: string };
      if (errBody.detail) {
        detail = errBody.detail;
      }
    } catch {
      // ignore non-JSON error payload
    }
    throw new ApiError(detail, response.status);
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

export function fetchOverview(): Promise<OverviewMetrics> {
  return apiRequest<OverviewMetrics>("/api/v1/analytics/overview");
}

export function fetchPipelines(): Promise<CollectionResponse<PipelineItem>> {
  return apiRequest<CollectionResponse<PipelineItem>>("/api/v1/pipelines");
}

export function fetchRuns(limit = 15): Promise<CollectionResponse<PipelineRunItem>> {
  return apiRequest<CollectionResponse<PipelineRunItem>>(`/api/v1/runs?limit=${limit}`);
}

export function fetchIncidents(): Promise<CollectionResponse<IncidentItem>> {
  return apiRequest<CollectionResponse<IncidentItem>>("/api/v1/incidents");
}
