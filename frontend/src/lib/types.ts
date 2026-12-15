export type CheckStateName = "healthy" | "warning" | "critical" | "unknown" | "stale" | "not_applicable";
export type AssuranceStatus = "verified" | "verified_with_exceptions" | "partial" | "failed" | "stale" | "not_collected" | "unverifiable";
export type Severity = "critical" | "warning" | "info";

export interface Me {
  id: string;
  email: string;
  display_name: string;
  role: string;
  preferences: Record<string, any>;
  permissions: string[];
  csrf_token: string;
  auth_source: "entra" | "local" | "ad";
  must_change_password: boolean;
}
export interface AuthConfig {
  sso_enabled: boolean;
  local_auth_enabled: boolean;
  ad_auth_enabled: boolean;
  min_password_length: number;
  dev_auth_enabled: boolean;
  version: string;
  environment: string;
}
export interface Paged<T> {
  items: T[];
  total: number;
  page: number;
  page_size: number;
}
export interface PassRate {
  pct: number | null;
  healthy: number;
  assessed: number;
  not_assessed: number;
}
export interface Summary {
  generated_at: string;
  operational_date: string;
  health: { state: CheckStateName; checks: Record<CheckStateName, number>; pass_rate: PassRate; method: string };
  issues: Record<string, any>;
  assurance: { status: AssuranceStatus; label: string; by_status: Record<string, number>; completeness: { usable: number; total: number; pct: number | null; method: string }; stale_sources: number };
  collection: { last_global_success_at: string | null; instances_enabled: number; instances_total: number };
  assets: { total: number };
  inventory_changes_24h: Record<string, number>;
  integration_matrix: MatrixRow[];
  instances: any[];
  sections: Record<string, { label: string; configured: boolean; instances: number; checks: Record<string, number>; state: string; pass_rate: PassRate; open_issues: number; assurance_status: string }>;
  accepted_risks_active: number;
  exclusions_active: number;
}
export interface MatrixRow {
  type_key: string;
  display_name: string;
  instances: number;
  assets: number;
  healthy: number;
  warning: number;
  critical: number;
  unknown: number;
  stale: number;
  issues_critical: number;
  issues_warning: number;
  last_attempt_at: string | null;
  last_success_at: string | null;
  next_run_at: string | null;
  assurance_status: AssuranceStatus;
}
export interface Issue {
  /** Last time the device behind this issue contacted NinjaOne; null when it has no NinjaOne record. */
  ninjaone_last_contact_at?: string | null;
  id: string;
  ref: string;
  title: string;
  description: string;
  severity: Severity;
  technical_state: "open" | "resolved" | "unknown";
  workflow_state: string;
  classification: string;
  origin: string;
  integration_type: string;
  instance_id: string | null;
  instance_name: string | null;
  asset_id: string | null;
  asset_name?: string | null;
  asset_type?: string | null;
  source_record_id: number | null;
  check_id: string | null;
  recurrence_count: number;
  detection_count: number;
  first_detected_at: string;
  last_detected_at: string;
  opened_at: string;
  assigned_to_id: string | null;
  assigned_to_name: string | null;
  acknowledged_at: string | null;
  suppressed_until: string | null;
  evidence: Record<string, any>;
  source_url: string | null;
  unknown_reason: string | null;
  resolved_at: string | null;
  resolution_method: string | null;
  resolution_note: string | null;
  in_maintenance: boolean;
  age_days: number;
  tickets: { id: string; number: string; url: string | null }[];
  [k: string]: any;
}
