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
  file_type: string;
  framework: Framework;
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

export interface MappingItem {
  source_account_name: string;
  source_account_code: string;
  canonical_code: string | null;
  label: string | null;
  section: string | null;
  normal_balance: string | null;
  confidence: string;
  status: "MAPPED" | "UNMAPPED" | "OVERRIDDEN";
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
const API_BASE_URL = configuredBaseUrl.replace(/\/$/, "");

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

export type ExportTarget = "excel" | "powerbi";
export type ExportFramework = "IND_AS" | "US_GAAP" | "IFRS";
export type StatementKey = "pnl" | "balance_sheet" | "cash_flow";
export type NumberFormatStyle = "INDIAN" | "INTERNATIONAL";
export type PowerBITable =
  | "fact_statements"
  | "fact_ratios"
  | "dim_accounts"
  | "dim_periods"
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
}

export interface ExcelOptions {
  include_cover_sheet: boolean;
  include_formulas: boolean;
  number_format: NumberFormatStyle;
  freeze_panes: boolean;
}

export interface PowerBIOptions {
  tables: PowerBITable[];
  include_dax_guide: boolean;
  include_schema_json: boolean;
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
