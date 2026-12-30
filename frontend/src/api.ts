import type {
  AdminUserCreatePayload,
  AdminUserRecord,
  AdminUserUpdatePayload,
  AiBriefCurrentResponse,
  AiBriefReport,
  AutoSyncConfig,
  AutoSyncRunNowResponse,
  AutoSyncStatusResponse,
  BatchSyncStartPayload,
  BatchSyncStatusResponse,
  DashboardPageKey,
  DerivedColumnSpec,
  FilterOptionsResponse,
  FilterState,
  FormulaValidateResponse,
  LlmGatewayStatus,
  MemberAssetsResponse,
  MemberStructureResponse,
  ModelConfigProbePayload,
  ModelConfigProbeResult,
  ModelConfigUpdatePayload,
  ModelConfigView,
  MultiMonthTrendResponse,
  NLViewPatchResponse,
  OnlineSalesResponse,
  OverviewResponse,
  PageReportLayout,
  ReportCatalogItem,
  ReportLayoutPayload,
  RulePreviewResponse,
  RuleProfileConfig,
  RuleProfileRecord,
  RuleStoresResponse,
  SavedViewRecord,
  SavedViewSpec,
  SnapshotCleanupResponse,
  SnapshotVersion,
  StoreDetailResponse,
  TokenResponse,
  UpstreamAvailableMonthsResponse,
  UpstreamConnection,
  UpstreamConnectionUpsertPayload,
  UserProfile
} from "./types";
import type { ThemeId } from "./themes";

const TOKEN_STORAGE_KEY = "retailinsight_jwt_v1";

export class ApiError extends Error {
  status: number;
  data?: unknown;
  constructor(status: number, message: string, data?: unknown) {
    super(message);
    this.status = status;
    this.data = data;
  }
}

let onUnauthorizedCb: (() => void) | null = null;

export function setUnauthorizedHandler(cb: () => void): void {
  onUnauthorizedCb = cb;
}

export function getStoredToken(): string {
  try {
    return localStorage.getItem(TOKEN_STORAGE_KEY) || "";
  } catch {
    return "";
  }
}

export function setStoredToken(token: string): void {
  try {
    if (token) localStorage.setItem(TOKEN_STORAGE_KEY, token);
    else localStorage.removeItem(TOKEN_STORAGE_KEY);
  } catch {
    // ignore
  }
}

const HTML_BODY_RE = /<!doctype\s+html|<html[\s>]|<head[\s>]|<body[\s>]|<title[\s>]/i;

export function formatHttpErrorDetail(status: number, rawBody: string, fallbackPrefix = "请求失败"): string {
  const trimmed = (rawBody || "").trim();
  if (trimmed) {
    try {
      const parsed = JSON.parse(trimmed);
      if (parsed && typeof parsed === "object" && "detail" in parsed) {
        const d = (parsed as { detail: unknown }).detail;
        if (typeof d === "string" && d.trim()) return d.trim();
        if (Array.isArray(d)) {
          const msgs = d
            .map((item) => (typeof item === "object" && item && "msg" in item ? String((item as { msg: unknown }).msg) : String(item)))
            .filter(Boolean);
          if (msgs.length > 0) return msgs.join("；");
        }
      }
    } catch {
      // non-JSON response (e.g. Nginx HTML error page)
    }
  }

  const isHtml = HTML_BODY_RE.test(trimmed);
  if (status === 504) {
    return "网关超时（504）：后台仍在处理数据计算，请稍后刷新查看";
  }
  if (status === 502) {
    return "后端服务暂不可达（502），请稍候重试";
  }
  if (status === 503) {
    return "后端服务暂不可用（503），服务可能正在启动或重启，请稍候重试";
  }
  if (status === 413) {
    return "上传文件体积超出网关限制（413），请检查文件大小后重试";
  }
  if (isHtml) {
    if (status === 500) {
      return "服务器内部处理异常（500），请稍候重试或联系管理员查看日志";
    }
    return `${fallbackPrefix}（HTTP ${status}）：服务返回异常页面，请稍候重试`;
  }
  if (trimmed) {
    return trimmed.length > 300 ? `${trimmed.slice(0, 300)}...` : trimmed;
  }
  return `${fallbackPrefix}（HTTP ${status}）`;
}

async function requestJson<T>(path: string, init: RequestInit = {}, auth = true): Promise<T> {
  const headers = new Headers(init.headers || {});
  if (auth) {
    const token = getStoredToken();
    if (token) headers.set("Authorization", `Bearer ${token}`);
  }
  if (init.body && !(init.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const resp = await fetch(path, { ...init, headers });
  if (resp.status === 401 && auth) {
    setStoredToken("");
    if (onUnauthorizedCb) onUnauthorizedCb();
  }
  const text = await resp.text();
  if (!resp.ok) {
    let parsedErr: unknown = undefined;
    try {
      parsedErr = text ? JSON.parse(text) : undefined;
    } catch {
      parsedErr = undefined;
    }
    throw new ApiError(resp.status, formatHttpErrorDetail(resp.status, text, "请求失败"), parsedErr);
  }
  if (!text) return null as T;
  try {
    return JSON.parse(text) as T;
  } catch {
    throw new ApiError(resp.status, formatHttpErrorDetail(resp.status, text, "响应解析失败"));
  }
}

async function downloadBinary(path: string, fallbackName: string, init: RequestInit = {}): Promise<void> {
  const headers = new Headers(init.headers || {});
  const token = getStoredToken();
  if (token) headers.set("Authorization", `Bearer ${token}`);
  if (init.body && !(init.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const resp = await fetch(path, { ...init, headers });
  if (resp.status === 401) {
    setStoredToken("");
    if (onUnauthorizedCb) onUnauthorizedCb();
    throw new ApiError(401, "登录已过期，请重新登录");
  }
  if (!resp.ok) {
    const txt = await resp.text();
    throw new ApiError(resp.status, formatHttpErrorDetail(resp.status, txt, "下载失败"));
  }
  const disp = resp.headers.get("Content-Disposition") || "";
  let filename = fallbackName;
  const mUtf = disp.match(/filename\*=UTF-8''([^;]+)/i);
  if (mUtf && mUtf[1]) {
    try {
      filename = decodeURIComponent(mUtf[1]);
    } catch {
      // ignore
    }
  } else {
    const mAscii = disp.match(/filename="([^"]+)"/i);
    if (mAscii && mAscii[1]) filename = mAscii[1];
  }
  const blob = await resp.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 30000);
}

function buildFilterQuery(flt: Partial<FilterState>): string {
  const qs = new URLSearchParams();
  if (flt.version_id) qs.set("version_id", flt.version_id);
  if (flt.line) qs.set("line", flt.line);
  if (flt.supervisor) qs.set("supervisor", flt.supervisor);
  if (flt.brand) qs.set("brand", flt.brand);
  if (flt.biz_type) qs.set("biz_type", flt.biz_type);
  if (flt.hide_closed_zero !== undefined) qs.set("hide_closed_zero", String(flt.hide_closed_zero));
  if (flt.keyword) qs.set("keyword", flt.keyword);
  if (flt.sort_by) qs.set("sort_by", flt.sort_by);
  if (flt.sort_asc !== undefined) qs.set("sort_asc", String(flt.sort_asc));
  const str = qs.toString();
  return str ? `?${str}` : "";
}

export const api = {
  health: () => requestJson<{ status: string; version: string; db_dialect: string }>("/health", {}, false),

  login: (username: string, password: string) =>
    requestJson<TokenResponse>(
      "/api/v1/auth/login",
      { method: "POST", body: JSON.stringify({ username, password }) },
      false
    ),

  getMe: () => requestJson<UserProfile>("/api/v1/auth/me"),

  changePassword: (old_password: string, new_password: string) =>
    requestJson<{ ok: boolean; message: string }>("/api/v1/auth/change-password", {
      method: "POST",
      body: JSON.stringify({ old_password, new_password })
    }),

  getPreferences: () => requestJson<{ preferences: { theme?: string } }>("/api/v1/auth/preferences"),

  saveThemePreference: (theme: ThemeId) =>
    requestJson<{ preferences: { theme?: string } }>("/api/v1/auth/preferences", {
      method: "PUT",
      body: JSON.stringify({ theme })
    }),

  getReportCatalog: () => requestJson<{ total: number; reports: ReportCatalogItem[] }>("/api/v1/catalog/reports"),

  listUpstreamConnections: () => requestJson<{ connections: UpstreamConnection[] }>("/api/v1/upstream/connections"),

  upsertUpstreamConnection: (payload: UpstreamConnectionUpsertPayload) =>
    requestJson<{ connection: UpstreamConnection }>("/api/v1/upstream/connections", {
      method: "PUT",
      body: JSON.stringify(payload)
    }),

  probeUpstreamConnection: (connection_name?: string) =>
    requestJson<{
      ok: boolean;
      auth_mode: string;
      base_url: string;
      tenant_id: string;
      default_area_code: string;
      recent_jobs_count: number;
      latest_job_id: string | null;
    }>("/api/v1/upstream/connections/probe", {
      method: "POST",
      body: JSON.stringify(connection_name ? { connection_name } : {})
    }),

  listUpstreamAvailableMonths: (opts: { connection_name?: string; area_code?: string; limit?: number } = {}) => {
    const qs = new URLSearchParams();
    if (opts.connection_name) qs.set("connection_name", opts.connection_name);
    if (opts.area_code) qs.set("area_code", opts.area_code);
    if (opts.limit !== undefined) qs.set("limit", String(opts.limit));
    const q = qs.toString();
    return requestJson<UpstreamAvailableMonthsResponse>(`/api/v1/upstream/available-months${q ? `?${q}` : ""}`);
  },

  listSnapshots: (limit = 50) => requestJson<{ versions: SnapshotVersion[] }>(`/api/v1/snapshots?limit=${limit}`),

  getSnapshot: (versionId: string) =>
    requestJson<{ version: SnapshotVersion }>(`/api/v1/snapshots/${encodeURIComponent(versionId)}`),

  syncWebOperon: (payload: {
    connection_name?: string | null;
    job_id?: string | null;
    target_month?: string | null;
    area_code?: string | null;
    force_resync?: boolean;
    activate?: boolean;
  }) =>
    requestJson<{ idempotent_reused: boolean; fallback_keys: string[]; version: SnapshotVersion }>(
      "/api/v1/snapshots/sync",
      { method: "POST", body: JSON.stringify(payload) }
    ),

  startBatchSync: (payload: BatchSyncStartPayload) =>
    requestJson<BatchSyncStatusResponse>("/api/v1/snapshots/batch-sync", {
      method: "POST",
      body: JSON.stringify(payload)
    }),

  getBatchSyncStatus: () => requestJson<BatchSyncStatusResponse>("/api/v1/snapshots/batch-sync/status"),

  uploadSnapshotZip: (file: File, opts: { target_month?: string; title?: string; activate?: boolean } = {}) => {
    const fd = new FormData();
    fd.append("file", file);
    if (opts.target_month) fd.append("target_month", opts.target_month);
    if (opts.title) fd.append("title", opts.title);
    fd.append("activate", String(opts.activate ?? true));
    return requestJson<{ version: SnapshotVersion }>("/api/v1/snapshots/upload-zip", { method: "POST", body: fd });
  },

  uploadSnapshotFiles: (files: File[], opts: { target_month?: string; title?: string; activate?: boolean } = {}) => {
    const fd = new FormData();
    files.forEach((f) => fd.append("files", f));
    if (opts.target_month) fd.append("target_month", opts.target_month);
    if (opts.title) fd.append("title", opts.title);
    fd.append("activate", String(opts.activate ?? true));
    return requestJson<{ version: SnapshotVersion }>("/api/v1/snapshots/upload-files", { method: "POST", body: fd });
  },

  activateSnapshot: (versionId: string) =>
    requestJson<{ version: SnapshotVersion }>(`/api/v1/snapshots/${encodeURIComponent(versionId)}/activate`, {
      method: "POST"
    }),

  deleteSnapshot: (versionId: string) =>
    requestJson<{ deleted: boolean; version_id: string }>(`/api/v1/snapshots/${encodeURIComponent(versionId)}`, {
      method: "DELETE"
    }),

  cleanupSnapshots: (dryRun = true) =>
    requestJson<SnapshotCleanupResponse>("/api/v1/snapshots/cleanup", {
      method: "POST",
      body: JSON.stringify({ dry_run: dryRun })
    }),

  recomputeSnapshot: (versionId: string) =>
    requestJson<{
      version_id: string;
      store_count: number;
      daily_row_count: number;
      segment_row_count: number;
      parsed_report_count: number;
    }>(`/api/v1/snapshots/${encodeURIComponent(versionId)}/recompute`, { method: "POST" }),

  downloadSnapshotFile: (versionId: string, reportKey: string, fallbackName: string) =>
    downloadBinary(
      `/api/v1/snapshots/${encodeURIComponent(versionId)}/files/${encodeURIComponent(reportKey)}`,
      fallbackName
    ),

  downloadSnapshotZip: (versionId: string, reportKeys?: string[] | null, fallbackName = "零售原件.zip") =>
    downloadBinary(`/api/v1/snapshots/${encodeURIComponent(versionId)}/download-zip`, fallbackName, {
      method: "POST",
      body: JSON.stringify(reportKeys && reportKeys.length ? { report_keys: reportKeys } : {})
    }),

  getDashboardFilters: (versionId?: string) =>
    requestJson<FilterOptionsResponse>(
      `/api/v1/dashboard/filters${versionId ? `?version_id=${encodeURIComponent(versionId)}` : ""}`
    ),

  getOverview: (flt: FilterState) => requestJson<OverviewResponse>(`/api/v1/dashboard/overview${buildFilterQuery(flt)}`),

  getOnlineSales: (flt: FilterState) =>
    requestJson<OnlineSalesResponse>(`/api/v1/dashboard/online-sales${buildFilterQuery(flt)}`),

  getMemberStructure: (flt: FilterState) =>
    requestJson<MemberStructureResponse>(`/api/v1/dashboard/member-structure${buildFilterQuery(flt)}`),

  getMemberAssets: (flt: FilterState) =>
    requestJson<MemberAssetsResponse>(`/api/v1/dashboard/member-assets${buildFilterQuery(flt)}`),

  getStoreDetail: (storeName: string, versionId?: string) =>
    requestJson<StoreDetailResponse>(
      `/api/v1/dashboard/stores/${encodeURIComponent(storeName)}${versionId ? `?version_id=${encodeURIComponent(versionId)}` : ""}`
    ),

  exportDashboardXlsx: (page: DashboardPageKey, flt: FilterState) => {
    const base = buildFilterQuery(flt);
    const sep = base ? "&" : "?";
    return downloadBinary(`/api/v1/dashboard/export-xlsx${base}${sep}page=${encodeURIComponent(page)}`, `看板导出_${page}.xlsx`);
  },

  getActiveRules: () => requestJson<{ rule: RuleProfileRecord }>("/api/v1/rules/active"),

  updateActiveRules: (config: RuleProfileConfig, name?: string) =>
    requestJson<{ rule: RuleProfileRecord }>("/api/v1/rules/active", {
      method: "PUT",
      body: JSON.stringify({ name: name || undefined, config })
    }),

  resetActiveRules: () => requestJson<{ rule: RuleProfileRecord }>("/api/v1/rules/reset", { method: "POST" }),

  listRuleHistory: (limit = 20) =>
    requestJson<{ history: RuleProfileRecord[] }>(`/api/v1/rules/history?limit=${limit}`),

  activateRuleProfile: (ruleId: number) =>
    requestJson<{ rule: RuleProfileRecord }>(`/api/v1/rules/${ruleId}/activate`, { method: "POST" }),

  listRuleStores: (versionId?: string) =>
    requestJson<RuleStoresResponse>(
      `/api/v1/rules/stores${versionId ? `?version_id=${encodeURIComponent(versionId)}` : ""}`
    ),

  previewRuleDiff: (config: RuleProfileConfig, versionId?: string) =>
    requestJson<RulePreviewResponse>("/api/v1/rules/preview", {
      method: "POST",
      body: JSON.stringify({ version_id: versionId || null, config })
    }),

  getAiStatus: () => requestJson<{ llm: LlmGatewayStatus }>("/api/v1/ai/status"),

  getAiModelConfig: () => requestJson<{ config: ModelConfigView }>("/api/v1/ai/model-config"),

  updateAiModelConfig: (payload: ModelConfigUpdatePayload) =>
    requestJson<{ config: ModelConfigView }>("/api/v1/ai/model-config", {
      method: "PUT",
      body: JSON.stringify(payload)
    }),

  resetAiModelConfig: () =>
    requestJson<{ config: ModelConfigView }>("/api/v1/ai/model-config/reset", {
      method: "POST"
    }),

  probeAiModelConfig: (payload: ModelConfigProbePayload = {}) =>
    requestJson<ModelConfigProbeResult>("/api/v1/ai/model-config/probe", {
      method: "POST",
      body: JSON.stringify(payload)
    }),

  getCurrentAiBrief: (flt: FilterState) =>
    requestJson<AiBriefCurrentResponse>(
      `/api/v1/ai/brief/current${buildFilterQuery({
        version_id: flt.version_id,
        line: flt.line,
        supervisor: flt.supervisor,
        brand: flt.brand,
        biz_type: flt.biz_type,
        hide_closed_zero: flt.hide_closed_zero
      })}`
    ),

  generateAiBrief: (
    flt: FilterState,
    opts: { force_refresh?: boolean; force_deterministic?: boolean } = {}
  ) =>
    requestJson<{ cached: boolean; llm_status: LlmGatewayStatus; report: AiBriefReport }>("/api/v1/ai/brief/generate", {
      method: "POST",
      body: JSON.stringify({
        version_id: flt.version_id || null,
        line: flt.line || null,
        supervisor: flt.supervisor || null,
        brand: flt.brand || null,
        biz_type: flt.biz_type || null,
        hide_closed_zero: flt.hide_closed_zero,
        force_refresh: Boolean(opts.force_refresh),
        force_deterministic: Boolean(opts.force_deterministic)
      })
    }),

  listAiBriefHistory: (versionId?: string, limit = 20) =>
    requestJson<{ reports: AiBriefReport[] }>(
      `/api/v1/ai/brief/history?limit=${limit}${versionId ? `&version_id=${encodeURIComponent(versionId)}` : ""}`
    ),

  getAiBriefDetail: (reportId: number) =>
    requestJson<{ report: AiBriefReport }>(`/api/v1/ai/brief/${reportId}`),

  exportAiBriefMarkdown: (reportId: number) =>
    downloadBinary(`/api/v1/ai/brief/${reportId}/export`, `经营简报_R${reportId}.md`),

  parseNlViewPatch: (payload: {
    query: string;
    current_page: DashboardPageKey;
    version_id?: string | null;
    force_deterministic?: boolean;
  }) =>
    requestJson<NLViewPatchResponse>("/api/v1/ai/view-patch", {
      method: "POST",
      body: JSON.stringify({
        query: payload.query,
        current_page: payload.current_page,
        version_id: payload.version_id || null,
        force_deterministic: Boolean(payload.force_deterministic)
      })
    }),

  listSavedViews: (pageKey?: DashboardPageKey) =>
    requestJson<{ views: SavedViewRecord[] }>(
      `/api/v1/views${pageKey ? `?page_key=${encodeURIComponent(pageKey)}` : ""}`
    ),

  createSavedView: (payload: {
    name: string;
    page_key: DashboardPageKey;
    is_shared: boolean;
    view_spec: SavedViewSpec;
  }) =>
    requestJson<{ view: SavedViewRecord }>("/api/v1/views", {
      method: "POST",
      body: JSON.stringify(payload)
    }),

  updateSavedView: (
    viewId: number,
    payload: { name?: string; is_shared?: boolean; view_spec?: SavedViewSpec }
  ) =>
    requestJson<{ view: SavedViewRecord }>(`/api/v1/views/${viewId}`, {
      method: "PUT",
      body: JSON.stringify(payload)
    }),

  deleteSavedView: (viewId: number) =>
    requestJson<{ deleted: boolean; view_id: number }>(`/api/v1/views/${viewId}`, {
      method: "DELETE"
    }),

  getReportLayout: () => requestJson<ReportLayoutPayload>("/api/v1/report-layout"),

  updateReportLayout: (page: DashboardPageKey, layout: PageReportLayout) =>
    requestJson<ReportLayoutPayload>("/api/v1/report-layout", {
      method: "PUT",
      body: JSON.stringify({ page, layout })
    }),

  resetReportLayout: (page?: DashboardPageKey) =>
    requestJson<ReportLayoutPayload>("/api/v1/report-layout/reset", {
      method: "POST",
      body: JSON.stringify(page ? { page } : {})
    }),

  updateSharedDerivedColumns: (page: DashboardPageKey, derived_columns: DerivedColumnSpec[]) =>
    requestJson<ReportLayoutPayload>("/api/v1/report-layout/shared", {
      method: "PUT",
      body: JSON.stringify({ page, derived_columns })
    }),

  validateDerivedFormula: (payload: {
    page: DashboardPageKey;
    expression: string;
    digits?: number;
    version_id?: string | null;
  }) =>
    requestJson<FormulaValidateResponse>("/api/v1/report-layout/validate-formula", {
      method: "POST",
      body: JSON.stringify({
        page: payload.page,
        expression: payload.expression,
        digits: payload.digits ?? 2,
        version_id: payload.version_id || null
      })
    }),

  listAdminUsers: () =>
    requestJson<{ users: AdminUserRecord[]; available_supervisors: string[] }>("/api/v1/admin/users"),

  createAdminUser: (payload: AdminUserCreatePayload) =>
    requestJson<{ user: AdminUserRecord }>("/api/v1/admin/users", {
      method: "POST",
      body: JSON.stringify(payload)
    }),

  updateAdminUser: (userId: number, payload: AdminUserUpdatePayload) =>
    requestJson<{ user: AdminUserRecord }>(`/api/v1/admin/users/${userId}`, {
      method: "PUT",
      body: JSON.stringify(payload)
    }),

  getAutoSyncStatus: () => requestJson<AutoSyncStatusResponse>("/api/v1/upstream/auto-sync"),

  updateAutoSyncConfig: (payload: AutoSyncConfig) =>
    requestJson<AutoSyncStatusResponse>("/api/v1/upstream/auto-sync", {
      method: "PUT",
      body: JSON.stringify(payload)
    }),

  runAutoSyncNow: () =>
    requestJson<AutoSyncRunNowResponse>("/api/v1/upstream/auto-sync/run-now", {
      method: "POST"
    }),

  getMultiMonthTrend: (flt: FilterState, months: string[] = []) => {
    const qs = new URLSearchParams();
    if (months.length > 0) qs.set("months", months.join(","));
    if (flt.line) qs.set("line", flt.line);
    if (flt.supervisor) qs.set("supervisor", flt.supervisor);
    if (flt.brand) qs.set("brand", flt.brand);
    if (flt.biz_type) qs.set("biz_type", flt.biz_type);
    qs.set("hide_closed_zero", String(flt.hide_closed_zero));
    const qstr = qs.toString();
    return requestJson<MultiMonthTrendResponse>(`/api/v1/dashboard/multi-month-trend${qstr ? `?${qstr}` : ""}`);
  },

  exportMultiMonthTrendXlsx: (flt: FilterState, months: string[] = []) => {
    const qs = new URLSearchParams();
    if (months.length > 0) qs.set("months", months.join(","));
    if (flt.line) qs.set("line", flt.line);
    if (flt.supervisor) qs.set("supervisor", flt.supervisor);
    if (flt.brand) qs.set("brand", flt.brand);
    if (flt.biz_type) qs.set("biz_type", flt.biz_type);
    qs.set("hide_closed_zero", String(flt.hide_closed_zero));
    const qstr = qs.toString();
    return downloadBinary(
      `/api/v1/dashboard/multi-month-trend/export-xlsx${qstr ? `?${qstr}` : ""}`,
      "多月历史趋势对比.xlsx"
    );
  }
};
