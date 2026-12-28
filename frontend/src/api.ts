export const FRAMEWORKS = ["IND_AS_SCH_III", "US_GAAP", "IFRS"] as const;
export type Framework = (typeof FRAMEWORKS)[number];

export interface Project {
  id: string;
  name: string;
  entity_name: string;
  default_framework: Framework;
  created_at: string;
}

export interface RunMetadata {
  id: string;
  project_id: string;
  source_filename: string;
  source_filenames?: string[];
  file_type: string;
  framework: Framework;
  status?: "COMPLETED" | "INGESTION_FAILED" | string;
  ingestion_error_count?: number;
  source_format?: string;
  document_mode?: "TRIAL_BALANCE" | "PUBLISHED_STATEMENT";
  detected_scale?: string;
  detected_scale_label?: string;
  ocr_job_id?: string;
  ocr_state?: string;
  ocr_v0_count?: number;
  ocr_v3_count?: number;
  ocr_open_flag_count?: number;
  ocr_export_blocked?: boolean;
  ocr_rounds_executed?: number;
  ocr_workbench_url?: string;
  created_at: string;
}

export interface MoneyValue {
  amount: string;
  currency: string;
  scale: string;
  scale_label: string;
}

export interface SourceRef {
  file_name: string;
  sheet: string | null;
  cell: string | null;
  row: number | null;
  page: number | null;
}

export interface ComputationTrace {
  formula_label: string;
  input_refs: string[];
  input_values: MoneyValue[];
}

export interface AuditException {
  code: string;
  severity: string;
  message: string;
  source_ref: SourceRef | null;
}

export interface Figure {
  value: MoneyValue | null;
  trace: ComputationTrace | null;
  source_refs: SourceRef[];
  exceptions: AuditException[];
  input_refs: string[];
}

export interface CheckResult {
  code: string;
  passed: boolean;
  status?: "PASS" | "FAIL" | "NOT_RUN" | "BLOCKED" | "NOT_APPLICABLE" | string;
  message: string;
  difference: MoneyValue | null;
  source_refs: SourceRef[];
}

export interface StatementLine {
  code: string;
  label: string;
  figure: Figure;
  is_subtotal: boolean;
  input_codes: string[];
  section: string;
}

export interface Statement {
  statement_type: "PROFIT_AND_LOSS" | "BALANCE_SHEET" | "CASH_FLOW";
  framework: Framework;
  period: string;
  currency: string;
  scale: string;
  lines: StatementLine[];
  checks: CheckResult[];
}

export interface RatioResult {
  code: string;
  name: string;
  category: "Profitability" | "Liquidity" | "Leverage / Solvency" | "Efficiency" | "Cash Flow";
  period: string;
  value: string | null;
  unit: "%" | "x";
  formula: string;
  numerator_ref: string;
  denominator_ref: string;
  numerator: MoneyValue | null;
  denominator: MoneyValue | null;
  trace: ComputationTrace;
  source_refs: SourceRef[];
  exceptions: AuditException[];
}

export interface MappingAllocationItem {
  canonical_code: string;
  canonical_key: string;
  label?: string;
  section?: string;
  percentage: string;
}

export interface MappingAllocationInput {
  canonical_key: string;
  percentage: string;
}

export interface MappingItem {
  source_account_name: string;
  source_account_code: string;
  period?: string;
  canonical_code: string | null;
  label: string | null;
  section: string | null;
  normal_balance: string | null;
  confidence: string;
  status: "MAPPED" | "UNMAPPED" | "OVERRIDDEN";
  allocations?: MappingAllocationItem[];
}

export interface LedgerRow {
  account_code: string;
  account_name: string;
  period: string;
  debit: Figure;
  credit: Figure;
  source_ref: SourceRef;
}

export interface RunSnapshot {
  framework: Framework;
  status?: string;
  statements: Statement[];
  checks: CheckResult[];
  ratios: RatioResult[];
  mappings: MappingItem[];
  unmapped_items: MappingItem[];
  audit_exceptions: AuditException[];
  trial_balance: LedgerRow[];
  run: RunMetadata;
}

export interface ApiFailure {
  error?: {
    code?: string;
    message?: string;
  };
  details?: Array<{
    location?: Array<string | number>;
    message?: string;
    type?: string;
  }>;
}

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;

  constructor(message: string, status: number, code = "http_error") {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

const configuredBaseUrl = import.meta.env.VITE_API_BASE_URL?.trim() ?? "";
export const API_BASE_URL = configuredBaseUrl.replace(/\/$/, "");

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

async function readFailure(response: Response): Promise<ApiError> {
  let body: unknown;
  try {
    body = await response.json();
  } catch {
    body = undefined;
  }

  if (isRecord(body)) {
    const error = body.error;
    if (isRecord(error)) {
      const message = typeof error.message === "string" ? error.message : response.statusText;
      const code = typeof error.code === "string" ? error.code : "http_error";
      const details = Array.isArray(body.details) ? body.details : [];
      const detailMessages = details.flatMap((detail) => {
        if (!isRecord(detail) || typeof detail.message !== "string") return [];
        const location = Array.isArray(detail.location)
          ? detail.location.map(String).join(" → ")
          : "";
        return [location ? `${location}: ${detail.message}` : detail.message];
      });
      return new ApiError(
        detailMessages.length > 0 ? `${message} ${detailMessages.join("; ")}` : message,
        response.status,
        code,
      );
    }
  }

  return new ApiError(response.statusText || "The API request could not be completed.", response.status);
}

async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE_URL}${path}`, init);
  if (!response.ok) throw await readFailure(response);
  return (await response.json()) as T;
}

export function listProjects(): Promise<{ projects: Project[] }> {
  return requestJson("/api/projects");
}

export function getProject(projectId: string): Promise<Project> {
  return requestJson(`/api/projects/${encodeURIComponent(projectId)}`);
}

export function createProject(input: {
  name: string;
  entity_name: string;
  default_framework: Framework;
}): Promise<Project> {
  return requestJson("/api/projects", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(input),
  });
}

export function updateProject(
  projectId: string,
  input: { name: string; entity_name: string; default_framework: Framework },
): Promise<Project> {
  return requestJson(`/api/projects/${encodeURIComponent(projectId)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(input),
  });
}

export async function deleteProject(projectId: string): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/api/projects/${encodeURIComponent(projectId)}`, {
    method: "DELETE",
  });
  if (!response.ok) throw await readFailure(response);
}

export function uploadRun(projectId: string, file: File, framework: Framework): Promise<RunSnapshot> {
  const form = new FormData();
  form.append("file", file);
  form.append("framework", framework);
  return requestJson(`/api/projects/${encodeURIComponent(projectId)}/runs`, {
    method: "POST",
    body: form,
  });
}

export function uploadMergedRun(
  projectId: string,
  files: File[],
  framework: Framework,
  runName?: string,
): Promise<RunSnapshot> {
  const form = new FormData();
  for (const file of files) {
    form.append("files", file);
  }
  form.append("framework", framework);
  if (runName && runName.trim().length > 0) {
    form.append("run_name", runName.trim());
  }
  return requestJson(`/api/projects/${encodeURIComponent(projectId)}/runs/merged`, {
    method: "POST",
    body: form,
  });
}

export function getRun(runId: string): Promise<RunSnapshot> {
  return requestJson(`/api/runs/${encodeURIComponent(runId)}`);
}

export function updateFramework(runId: string, framework: Framework): Promise<RunSnapshot> {
  return requestJson(`/api/runs/${encodeURIComponent(runId)}/framework`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ framework }),
  });
}

export function updateMappings(
  runId: string,
  overrides: Record<string, string>,
): Promise<RunSnapshot> {
  return requestJson(`/api/runs/${encodeURIComponent(runId)}/mappings`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ overrides }),
  });
}

export function updateMappingAllocations(
  runId: string,
  allocations: Record<string, MappingAllocationInput[]>,
): Promise<RunSnapshot> {
  return requestJson(`/api/runs/${encodeURIComponent(runId)}/mappings`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ allocations }),
  });
}

export function getCanonicalCodes(): Promise<{ canonical_codes: string[] }> {
  return requestJson("/api/taxonomy/canonical-codes");
}

export async function downloadRunWorkbook(runId: string): Promise<Blob> {
  const response = await fetch(
    `${API_BASE_URL}/api/runs/${encodeURIComponent(runId)}/export/xlsx`,
  );
  if (!response.ok) throw await readFailure(response);
  return response.blob();
}

export type ExportTarget = "excel" | "powerbi" | "both";
export type ExportFramework = "IND_AS" | "US_GAAP" | "IFRS";
export type StatementKey = "pnl" | "balance_sheet" | "cash_flow";
export type NumberFormatStyle = "INDIAN" | "INTERNATIONAL";
export type DisplayScale = "units" | "thousands" | "lakhs" | "millions" | "crores";
export type PowerBITable =
  | "fact_statements"
  | "fact_pnl"
  | "fact_balance_sheet"
  | "fact_cash_flow"
  | "fact_ratios"
  | "fact_checks"
  | "dim_accounts"
  | "dim_periods"
  | "dim_statement_lines"
  | "fact_audit_trail";

export interface IncludeSections {
  pnl: boolean;
  balance_sheet: boolean;
  cash_flow: boolean;
  ratios: boolean;
  sanity_checks: boolean;
  exceptions: boolean;
  ledger_mapping: boolean;
  audit_trail: boolean;
  dupont_analysis?: boolean;
  working_capital?: boolean;
}

export interface ExcelOptions {
  include_cover_sheet: boolean;
  include_formulas: boolean;
  number_format: NumberFormatStyle;
  freeze_panes: boolean;
  include_print_headers_footers?: boolean;
  professional_sheet_names?: boolean;
  include_yoy_variance?: boolean;
  include_common_size?: boolean;
  include_charts?: boolean;
  wall_street_color_coding?: boolean;
  display_scale?: DisplayScale;
  enable_row_grouping?: boolean;
  enable_conditional_formatting?: boolean;
  protect_formulas?: boolean;
}

export interface PowerBIOptions {
  tables: PowerBITable[];
  include_dax_guide: boolean;
  include_schema_json: boolean;
  include_star_schema_dims?: boolean;
  include_dax_measures?: boolean;
  include_power_query_script?: boolean;
  include_relationships_manifest?: boolean;
  include_semantic_model_tmdl?: boolean;
  include_report?: boolean;
  fy_start_month?: number;
}

export interface ExportConfig {
  target: ExportTarget;
  framework: ExportFramework;
  periods: string[];
  include_sections: IncludeSections;
  selected_line_items: Partial<Record<StatementKey, string[]>>;
  selected_ratios: string[];
  hide_zero_rows: boolean;
  excel_options: ExcelOptions;
  powerbi_options: PowerBIOptions;
}

export interface ExcelExportConfigPayload {
  framework: ExportFramework;
  periods: string[];
  include_pnl: boolean;
  include_balance_sheet: boolean;
  include_cash_flow: boolean;
  include_ratios: boolean;
  include_checks: boolean;
  include_audit_trail: boolean;
  include_dupont_analysis: boolean;
  include_working_capital: boolean;
  include_executive_summary: boolean;
  use_live_formulas: boolean;
  number_format_style: "indian" | "international";
  include_print_headers_footers: boolean;
  freeze_panes: boolean;
  include_yoy_variance: boolean;
  include_common_size: boolean;
  include_charts: boolean;
  wall_street_color_coding: boolean;
  display_scale: DisplayScale;
  enable_row_grouping: boolean;
  enable_conditional_formatting: boolean;
  protect_formulas: boolean;
  selected_line_items: Partial<Record<StatementKey, string[]>>;
  selected_ratios: string[];
  hide_zero_rows: boolean;
}

export interface PowerBiExportConfigPayload {
  framework: ExportFramework;
  periods: string[];
  include_pnl: boolean;
  include_balance_sheet: boolean;
  include_cash_flow: boolean;
  include_ratios: boolean;
  include_checks: boolean;
  include_audit_trail: boolean;
  include_star_schema_dims: boolean;
  include_dax_measures: boolean;
  include_power_query_script: boolean;
  include_relationships_manifest: boolean;
  include_semantic_model_tmdl?: boolean;
  include_report?: boolean;
  fy_start_month?: number;
  selected_line_items: Partial<Record<StatementKey, string[]>>;
  selected_ratios: string[];
  hide_zero_rows: boolean;
}

export interface ExportBundleRequest {
  excel: ExcelExportConfigPayload;
  powerbi: PowerBiExportConfigPayload;
  framework?: ExportFramework;
}

export async function exportRunExcel(runId: string, config: ExportConfig): Promise<Blob> {
  const response = await fetch(
    `${API_BASE_URL}/api/runs/${encodeURIComponent(runId)}/export/excel`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(config),
    },
  );
  if (!response.ok) throw await readFailure(response);
  return response.blob();
}

export async function exportRunPowerBI(runId: string, config: ExportConfig): Promise<Blob> {
  const response = await fetch(
    `${API_BASE_URL}/api/runs/${encodeURIComponent(runId)}/export/powerbi`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(config),
    },
  );
  if (!response.ok) throw await readFailure(response);
  return response.blob();
}

function readContentDispositionFilename(header: string | null): string | null {
  if (!header) return null;
  const match = header.match(/filename\*?=(?:UTF-8'')?"?([^";]+)"?/i);
  if (!match || !match[1]) return null;
  try {
    return decodeURIComponent(match[1].trim());
  } catch {
    return match[1].trim();
  }
}

export async function exportRunPowerBIPro(
  runId: string,
  fyStartMonth: number,
  config?: ExportConfig,
  includeReport = false,
): Promise<{ blob: Blob; filename: string | null }> {
  const query =
    `?fy_start_month=${encodeURIComponent(String(fyStartMonth))}` +
    `&include_report=${includeReport ? "true" : "false"}`;
  const init: RequestInit = config
    ? {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(config),
      }
    : { method: "POST" };
  const response = await fetch(
    `${API_BASE_URL}/api/runs/${encodeURIComponent(runId)}/export/powerbi-pro${query}`,
    init,
  );
  if (!response.ok) throw await readFailure(response);
  return {
    blob: await response.blob(),
    filename: readContentDispositionFilename(response.headers.get("Content-Disposition")),
  };
}

export async function exportRunBundle(runId: string, payload: ExportBundleRequest): Promise<Blob> {
  const response = await fetch(
    `${API_BASE_URL}/api/runs/${encodeURIComponent(runId)}/export/bundle`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
  );
  if (!response.ok) throw await readFailure(response);
  return response.blob();
}

export interface CatalogV2Item {
  code: string;
  label: string;
  version: string;
  status: string;
  statement: "BS" | "PL" | "CF";
  section: string;
  family: string;
  parent: string;
  level: number;
  normal_balance: "debit" | "credit";
  selectable: boolean;
  derived: boolean;
  report_line_id: string;
  report_order: number;
  schedule_iii: { div1: string; div2: string; div3: string };
  tally_groups: string[];
  xbrl_concept: string;
  xbrl_fallback: string;
  taxonomy_version: string;
  cashflow_bucket: string;
  cashflow_direction: string;
  financial: boolean;
  industry: string[];
  aliases: string[];
  description: string;
  calculation: string;
  popular: boolean;
  report_preview: string;
  industry_pack_enabled?: boolean;
}

export interface CatalogV2Section {
  id: string;
  label: string;
  items: CatalogV2Item[];
}

export interface CatalogV2Family {
  id: string;
  label: string;
  statement: "BS" | "PL" | "CF";
  count: number;
  sections: CatalogV2Section[];
}

export interface CatalogV2Response {
  version: string;
  count: number;
  selectable_count: number;
  derived_count: number;
  total_count: number;
  enabled_industries: string[];
  families: CatalogV2Family[];
  derived_lines: CatalogV2Item[];
}

export interface GuardResultV2 {
  control_id: string;
  rule: string;
  status: "PASS" | "WARNING" | "FAIL" | "NOT_APPLICABLE";
  message: string;
  blocking: boolean;
}

export interface ResolveCandidateV2 {
  code: string;
  label: string;
  score: string;
  reason: string;
  report_preview: string;
  normal_balance: "debit" | "credit";
  industry: string[];
  industry_pack_enabled: boolean;
  sign_flag: boolean;
}

export interface ResolveMappingV2Response {
  version: string;
  normalised: string;
  auto_accept_code: string | null;
  candidates: ResolveCandidateV2[];
}

export interface ConfirmMappingV2Response {
  saved: boolean;
  version: string;
  ledger_id: string;
  period_id: string;
  code: string;
  label: string;
  old_code: string | null;
  legacy_alias_resolved_from: string | null;
  report_preview: string;
  warnings: GuardResultV2[];
  guards: GuardResultV2[];
}

export async function fetchCatalogV2(params?: {
  industry?: string[];
  selectable?: boolean;
  search?: string;
}): Promise<CatalogV2Response> {
  const qs = new URLSearchParams();
  if (params?.industry && params.industry.length > 0) {
    qs.set("industry", params.industry.join(","));
  }
  if (params?.selectable !== undefined) {
    qs.set("selectable", String(params.selectable));
  }
  if (params?.search && params.search.trim()) {
    qs.set("search", params.search.trim());
  }
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  const response = await fetch(`${API_BASE_URL}/api/catalog/v2${suffix}`);
  if (!response.ok) throw await readFailure(response);
  return (await response.json()) as CatalogV2Response;
}

export async function resolveMappingV2(payload: {
  ledger: string;
  group?: string;
  amount?: string;
  industry?: string[];
}): Promise<ResolveMappingV2Response> {
  const response = await fetch(`${API_BASE_URL}/api/mappings/resolve`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!response.ok) throw await readFailure(response);
  return (await response.json()) as ResolveMappingV2Response;
}

export async function confirmMappingV2(payload: {
  ledger_id: string;
  code: string;
  period_id?: string;
  entity_id?: string;
  enabled_industries?: string[];
  reason?: string;
}): Promise<ConfirmMappingV2Response> {
  const response = await fetch(`${API_BASE_URL}/api/mappings/confirm`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!response.ok) throw await readFailure(response);
  return (await response.json()) as ConfirmMappingV2Response;
}
