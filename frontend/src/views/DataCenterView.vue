<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from "vue";
import { api, ApiError } from "../api";
import type {
  AutoSyncStatusResponse,
  BatchSyncStatusResponse,
  ReportCatalogItem,
  SnapshotCleanupResponse,
  SnapshotVersion,
  UpstreamAvailableMonthItem,
  UpstreamConnection,
  UserProfile
} from "../types";
import { fmtDateTimeCn, fmtNum, fmtShortTimeCn, fmtSize } from "../utils/format";
import UpstreamConnModal from "../components/UpstreamConnModal.vue";

const props = defineProps<{
  user: UserProfile;
  snapshots: SnapshotVersion[];
  active?: boolean;
  dataSyncVersion?: number;
  batchSyncStatus?: BatchSyncStatusResponse | null;
  openBatchNonce?: number;
}>();

const emit = defineEmits<{
  (e: "refresh-all"): void;
  (e: "batch-sync-started", status: BatchSyncStatusResponse): void;
  (e: "back-dashboard"): void;
  (e: "open-caliber"): void;
}>();

const catalog = ref<ReportCatalogItem[]>([]);
const connections = ref<UpstreamConnection[]>([]);
const inspectedVersionId = ref("");
const sysFilter = ref("ALL");
const fileKw = ref("");
const busyAction = ref("");
const notice = ref<{ kind: "ok" | "warn" | "err"; text: string } | null>(null);
const connModalOpen = ref(false);
const reconcileModalVersionId = ref<string | null>(null);
const cleanupModalOpen = ref(false);
const cleanupPreview = ref<SnapshotCleanupResponse | null>(null);
const cleanupModalErr = ref("");
const syncMonth = ref("");
const zipInputRef = ref<HTMLInputElement | null>(null);
const filesInputRef = ref<HTMLInputElement | null>(null);

// R10.6: 历史版本快照年份筛选与多维排序（当前激活版永远置顶）
type SnapshotSortMode = "month_desc" | "created_desc" | "month_asc";
const snapshotYearFilter = ref<string>("ALL");
const snapshotSortMode = ref<SnapshotSortMode>("month_desc");

// R10.6 / R10.7: 批量同步上游历史月弹窗状态（支持收起后台运行与跨 Worker 进度追踪）
const batchModalOpen = ref(false);
const batchLoading = ref(false);
const batchStarting = ref(false);
const batchModalErr = ref("");
const batchKeepActive = ref(true);
const batchMonths = ref<UpstreamAvailableMonthItem[]>([]);
const batchSelectedJobIds = ref<string[]>([]);
const batchRunning = computed(() => batchStarting.value || props.batchSyncStatus?.status === "running");

function formatElapsedMs(ms: number): string {
  if (!ms || ms <= 0) return "";
  if (ms < 1000) return `${ms}ms`;
  return `${(ms / 1000).toFixed(1)}s`;
}

const batchProgressText = computed(() => {
  const st = props.batchSyncStatus;
  if (!st || st.status !== "running") return "";
  const base = st.summary_text || `正在后台同步 ${st.completed_count}/${st.total}...`;
  return `后台运行中（已完成 ${st.completed_count}/${st.total}）：${base}（可点击「后台运行 / 收起」自由切页看数）`;
});

const batchSummaryText = computed(() => {
  const st = props.batchSyncStatus;
  if (!st || st.status === "idle" || st.status === "running") return "";
  return st.summary_text || "";
});

const batchRowStatus = computed<Record<string, { kind: "strip" | "ok" | "warn" | "err"; text: string }>>(() => {
  const st = props.batchSyncStatus;
  const map: Record<string, { kind: "strip" | "ok" | "warn" | "err"; text: string }> = {};
  if (!st || !Array.isArray(st.items)) return map;
  for (const item of st.items) {
    const dur = formatElapsedMs(item.elapsed_ms);
    const suffix = dur ? ` · ${dur}` : "";
    if (item.status === "synced" || item.status === "reused") {
      map[item.job_id] = { kind: "ok", text: `${item.message || "已完成"}${suffix}` };
    } else if (item.status === "blocked") {
      map[item.job_id] = { kind: "warn", text: `${item.message || "缺表草稿"}${suffix}` };
    } else if (item.status === "failed") {
      const msg = item.message || "同步失败";
      map[item.job_id] = { kind: "err", text: `${msg.length > 48 ? `${msg.slice(0, 48)}...` : msg}${suffix}` };
    } else if (item.status === "running") {
      map[item.job_id] = { kind: "strip", text: "同步入库中..." };
    } else {
      map[item.job_id] = { kind: "strip", text: "排队等待" };
    }
  }
  return map;
});

// R09: 自动同步调度状态与配置草稿
const autoSyncStatus = ref<AutoSyncStatusResponse | null>(null);
const autoSyncForm = reactive({
  enabled: false,
  interval_minutes: 30,
  area_code: "QY1201",
  schedule_window: "all_day" as "all_day" | "work_hours",
  work_start_hour: 8,
  work_end_hour: 22
});

function applyAutoSyncToForm(st: AutoSyncStatusResponse): void {
  autoSyncStatus.value = st;
  autoSyncForm.enabled = st.config.enabled;
  autoSyncForm.interval_minutes = st.config.interval_minutes;
  autoSyncForm.area_code = st.config.area_code || "QY1201";
  autoSyncForm.schedule_window = st.config.schedule_window;
  autoSyncForm.work_start_hour = st.config.work_start_hour;
  autoSyncForm.work_end_hour = st.config.work_end_hour;
}

function autoSyncResultLabel(res: string): { text: string; kind: string } {
  if (res === "new_snapshot") return { text: "已拉取新批次", kind: "ok" };
  if (res === "up_to_date") return { text: "已是最新（无需重复下载）", kind: "ok" };
  if (res === "partial_blocked") return { text: "缺表已拦截（保留完整版）", kind: "warn" };
  if (res === "skipped_window") return { text: "非工作时段跳过", kind: "strip" };
  if (res === "no_connection") return { text: "未配置上游连接", kind: "warn" };
  if (res === "error") return { text: "最近轮询异常", kind: "err" };
  return { text: "待首次检查", kind: "strip" };
}

function formatAutoSyncSummary(raw: string | null | undefined): string {
  const txt = (raw || "").trim();
  if (!txt) return "尚未执行自动轮询检查。";
  if (txt.includes("已入库且校验一致")) {
    return "上游最新批次已入库且校验一致，无需重复下载。";
  }
  return txt
    .replace(/\s*(?:bc|sync|zip|upl|ver)_[A-Za-z0-9_]+\s*/g, " ")
    .replace(/批次\s+已/g, "批次已")
    .replace(/批次\s+，/g, "批次，")
    .replace(/\s{2,}/g, " ")
    .trim();
}

type ReconcileKind = "ok" | "warn" | "err" | "muted";
interface ReconcileBadge {
  label: string;
  short: string;
  kind: ReconcileKind;
}

function roleLabel(role: string): string {
  if (role === "ADMIN") return "管理员";
  if (role === "ANALYST") return "分析师";
  if (role === "VIEWER") return "只读";
  return role;
}

function systemLabel(sys: string): string {
  if (sys === "ALL") return `全部 (${catalog.value.length || 24})`;
  if (sys === "bi_finereport") return "BI 常规报表";
  if (sys === "bi_finebi") return "BI 仪表板";
  if (sys === "pos") return "POS 系统";
  if (sys === "ec") return "企微 EC";
  return sys;
}

function expectedTotalForVersion(v: SnapshotVersion | null | undefined): number {
  if (!v) return catalog.value.length || 24;
  return Math.max(24, Number(v.file_count || 0), Number(v.parsed_ok_count || 0));
}

function versionMonthKey(v: SnapshotVersion): string {
  return (v.target_month || (v.period_start ? v.period_start.slice(0, 7) : "") || "").trim();
}

function versionYearKey(v: SnapshotVersion): string {
  const m = versionMonthKey(v);
  return /^\d{4}/.test(m) ? m.slice(0, 4) : "";
}

const availableSnapshotYears = computed<string[]>(() => {
  const set = new Set<string>();
  for (const v of props.snapshots) {
    const y = versionYearKey(v);
    if (y) set.add(y);
  }
  return Array.from(set).sort((a, b) => b.localeCompare(a));
});

watch(availableSnapshotYears, (years) => {
  if (snapshotYearFilter.value !== "ALL" && !years.includes(snapshotYearFilter.value)) {
    snapshotYearFilter.value = "ALL";
  }
});

const displayedSnapshots = computed<SnapshotVersion[]>(() => {
  const yr = snapshotYearFilter.value;
  const list = yr === "ALL" ? [...props.snapshots] : props.snapshots.filter((v) => versionYearKey(v) === yr);
  const mode = snapshotSortMode.value;
  return list.sort((a, b) => {
    // 当前激活版本永远置顶
    const actDiff = (b.is_active ? 1 : 0) - (a.is_active ? 1 : 0);
    if (actDiff !== 0) return actDiff;
    const ma = versionMonthKey(a);
    const mb = versionMonthKey(b);
    const ca = a.created_at || "";
    const cb = b.created_at || "";
    if (mode === "created_desc") {
      const cDiff = cb.localeCompare(ca);
      if (cDiff !== 0) return cDiff;
      return mb.localeCompare(ma);
    }
    if (mode === "month_asc") {
      const mDiff = ma.localeCompare(mb);
      if (mDiff !== 0) return mDiff;
      return cb.localeCompare(ca);
    }
    // 默认：月份倒序（激活置顶）
    const mDiff = mb.localeCompare(ma);
    if (mDiff !== 0) return mDiff;
    const cDiff = cb.localeCompare(ca);
    if (cDiff !== 0) return cDiff;
    return (b.version_id || "").localeCompare(a.version_id || "");
  });
});

function getReconcileStatus(v: SnapshotVersion | null): ReconcileBadge {
  if (!v) return { label: "暂无数据", short: "无数据", kind: "muted" };
  if (v.parsed_ok_count < 24) {
    return {
      label: `存在缺表（${v.parsed_ok_count}/24）`,
      short: `缺表(${v.parsed_ok_count}/24)`,
      kind: "warn"
    };
  }
  const rec = v.reconciliation;
  if (!rec?.all_passed) {
    return { label: "核心核对异常", short: "核对异常", kind: "err" };
  }
  if (rec.bi_4406_sales_reference_match === false) {
    return { label: "核心通过 · 参考项有差", short: "核心通过(参考有差)", kind: "warn" };
  }
  return { label: "零误差通过", short: "零误差通过", kind: "ok" };
}

function openReconcileModal(v: SnapshotVersion | null): void {
  if (!v) return;
  reconcileModalVersionId.value = v.version_id;
}

function formatSignedWanStr(diffStr: string | null | undefined): string {
  if (!diffStr) return "—";
  const clean = diffStr.trim();
  if (!clean) return "—";
  if (clean === "0.000000" || clean === "0" || Number(clean) === 0) return "0.000000（一致）";
  return clean.startsWith("-") || clean.startsWith("+") ? `${clean} 万` : `+${clean} 万`;
}

const CORE_SOURCE_LABELS: { key: string; label: string }[] = [
  { key: "bi_2106_current", label: "2106 商品及会员自由查询（全渠道）" },
  { key: "bi_4203_current", label: "4203 区域销售计划达成" },
  { key: "bi_2101_area_current", label: "2101 销售计划达成（区域）" },
  { key: "bi_2101_store_current", label: "2101 销售计划达成（店铺明细汇总）" }
];

const reconcileDetail = computed(() => {
  const vid = reconcileModalVersionId.value;
  if (!vid) return null;
  const v = props.snapshots.find((x) => x.version_id === vid) || null;
  if (!v) return null;
  const rec = v.reconciliation || {};
  const fw = rec.four_way_sales_wan || { sources: {}, exact_match: false };
  const allSrc = fw.sources || {};
  const coreSrc = fw.core_sources || allSrc;
  const baseline =
    coreSrc.bi_2106_current ??
    CORE_SOURCE_LABELS.map((x) => coreSrc[x.key]).find((val) => val !== null && val !== undefined) ??
    null;

  const coreRows = CORE_SOURCE_LABELS.map((item) => {
    const val = coreSrc[item.key] ?? allSrc[item.key] ?? null;
    let diffText = "—";
    let matched: boolean | null = null;
    if (val !== null && val !== undefined && baseline !== null && baseline !== undefined) {
      if (val === baseline) {
        diffText = "0.000000（一致）";
        matched = true;
      } else {
        const diffNum = Number(val) - Number(baseline);
        diffText = `${diffNum >= 0 ? "+" : ""}${diffNum.toFixed(6)} 万`;
        matched = false;
      }
    }
    return { key: item.key, label: item.label, val, diffText, matched };
  });

  const ref4406Val = allSrc.bi_4406_current ?? null;
  const summaryChecks = [
    { label: "4406 礼品核销门店表「整体 - 汇总」行核验", passed: rec.bi_4406_summary_match },
    { label: "4407 礼品核销明细表「整体 - 汇总」行核验", passed: rec.bi_4407_summary_match },
    { label: "4104 会员资产表合计行核验", passed: rec.bi_4104_summary_match }
  ];

  const isLegacyCaliber =
    v.parsed_ok_count >= 24 &&
    rec.bi_4406_sales_reference_match === undefined &&
    coreRows.every((r) => r.matched === true) &&
    summaryChecks.every((c) => c.passed !== false);

  return {
    version: v,
    status: getReconcileStatus(v),
    baseline,
    coreRows,
    ref4406Val,
    ref4406Match: rec.bi_4406_sales_reference_match ?? null,
    ref4406DiffText: formatSignedWanStr(rec.bi_4406_sales_diff_wan),
    summaryChecks,
    isLegacyCaliber
  };
});

const canWrite = computed(() => props.user.role === "ADMIN" || props.user.role === "ANALYST");
const isAdmin = computed(() => props.user.role === "ADMIN");
const isRestrictedScope = computed(() => (props.user.scope_supervisors?.length || 0) > 0);
const selectedKeys = ref<string[]>([]);

function formatShortMmDd(isoDate: string): string {
  const m = isoDate.match(/^\d{4}-(\d{2})-(\d{2})/);
  return m ? `${m[1]}.${m[2]}` : isoDate;
}

function formatHeroVersionTitle(v: SnapshotVersion | null): string {
  if (!v) return "尚未入库数据";
  const month = (v.target_month || (v.period_start ? v.period_start.slice(0, 7) : "")).trim();
  if (month && v.period_start && v.period_end) {
    return `${month}（${formatShortMmDd(v.period_start)}~${formatShortMmDd(v.period_end)}）`;
  }
  if (month) return month;
  return v.title || v.version_id;
}

function formatFriendlyVersionLabel(v: SnapshotVersion | null | undefined): string {
  if (!v) return "最新快照";
  return formatHeroVersionTitle(v);
}

function formatVersionSelectOption(v: SnapshotVersion): string {
  const month = (v.target_month || (v.period_start ? v.period_start.slice(0, 7) : "未标月")).trim();
  const period =
    v.period_start && v.period_end && v.period_start.length >= 10 && v.period_end.length >= 10
      ? `${formatShortMmDd(v.period_start)}~${formatShortMmDd(v.period_end)}`
      : "";
  const src = v.source_type === "weboperon" ? "" : "手工 ";
  const ts = v.created_at ? fmtShortTimeCn(v.created_at) : "";
  const inner = [period, ts ? `${src}${ts}` : src.trim()].filter(Boolean).join(" · ");
  const activeTag = v.is_active ? " · 当前" : "";
  return inner ? `${month}（${inner}）${activeTag}` : `${month}${activeTag}`;
}

function titleContainsTime(v: SnapshotVersion): boolean {
  const title = (v.title || "").trim();
  if (!title) return false;
  if (v.created_at) {
    const shortTs = fmtShortTimeCn(v.created_at);
    if (shortTs && title.includes(shortTs)) return true;
  }
  return /\d{2}-\d{2}\s+\d{2}:\d{2}/.test(title);
}

const defaultConn = computed<UpstreamConnection | null>(
  () => connections.value.find((c) => c.is_default) || connections.value[0] || null
);

const activeVersion = computed<SnapshotVersion | null>(
  () => props.snapshots.find((v) => v.is_active) || props.snapshots[0] || null
);

const inspectedVersion = computed<SnapshotVersion | null>(() => {
  if (inspectedVersionId.value) {
    const found = props.snapshots.find((v) => v.version_id === inspectedVersionId.value);
    if (found) return found;
  }
  return activeVersion.value;
});

watch(
  () => inspectedVersion.value?.version_id,
  () => {
    selectedKeys.value = [];
  }
);

const availableKeysInVersion = computed<Set<string>>(() => {
  const set = new Set<string>();
  for (const f of inspectedVersion.value?.files || []) {
    set.add(f.report_key);
  }
  return set;
});

const effectiveSelectedKeys = computed<string[]>(() =>
  selectedKeys.value.filter((k) => availableKeysInVersion.value.has(k))
);

const visibleSelectableKeys = computed<string[]>(() =>
  inspectedRows.value.filter((r) => Boolean(r.file)).map((r) => r.report_key)
);

const allVisibleSelected = computed<boolean>(
  () =>
    visibleSelectableKeys.value.length > 0 &&
    visibleSelectableKeys.value.every((k) => effectiveSelectedKeys.value.includes(k))
);

const someVisibleSelected = computed<boolean>(
  () =>
    visibleSelectableKeys.value.some((k) => effectiveSelectedKeys.value.includes(k)) &&
    !allVisibleSelected.value
);

function toggleRowSelect(reportKey: string): void {
  if (!availableKeysInVersion.value.has(reportKey)) return;
  const idx = selectedKeys.value.indexOf(reportKey);
  if (idx >= 0) {
    selectedKeys.value = selectedKeys.value.filter((k) => k !== reportKey);
  } else {
    selectedKeys.value = [...selectedKeys.value, reportKey];
  }
}

function toggleSelectAllVisible(): void {
  const visible = visibleSelectableKeys.value;
  if (!visible.length) return;
  if (allVisibleSelected.value) {
    const visibleSet = new Set(visible);
    selectedKeys.value = selectedKeys.value.filter((k) => !visibleSet.has(k));
  } else {
    const merged = new Set(selectedKeys.value);
    visible.forEach((k) => merged.add(k));
    selectedKeys.value = Array.from(merged);
  }
}

function clearSelection(): void {
  selectedKeys.value = [];
}

const catalogMap = computed(() => {
  const m = new Map<string, ReportCatalogItem>();
  catalog.value.forEach((c) => m.set(c.report_key, c));
  return m;
});

const inspectedRows = computed(() => {
  const ver = inspectedVersion.value;
  const filesByKey = new Map((ver?.files || []).map((f) => [f.report_key, f]));
  const list = catalog.value.map((cat, idx) => {
    const f = filesByKey.get(cat.report_key) || null;
    return {
      idx: idx + 1,
      report_key: cat.report_key,
      name: cat.name,
      system: cat.system,
      period: cat.period === "current" ? "当期" : "同期",
      area_policy: cat.area_policy,
      contains_pii: cat.contains_pii,
      optional: Boolean(cat.optional),
      file_ext: cat.file_ext,
      file: f
    };
  });
  const kw = fileKw.value.trim().toLowerCase();
  return list.filter(
    (item) =>
      (sysFilter.value === "ALL" || item.system === sysFilter.value) &&
      (!kw || item.report_key.toLowerCase().includes(kw) || item.name.toLowerCase().includes(kw))
  );
});

const inspectedStats = computed(() => {
  const ver = inspectedVersion.value;
  const files = ver?.files || [];
  const totalRows = files.reduce((a, f) => a + (f.row_count || 0), 0);
  const totalBytes = files.reduce((a, f) => a + (f.size_bytes || 0), 0);
  const piiCount = catalog.value.filter((c) => c.contains_pii).length;
  const rec = ver?.reconciliation;
  const coreSrc = rec?.four_way_sales_wan?.core_sources || rec?.four_way_sales_wan?.sources || {};
  const fourWayVal =
    coreSrc.bi_2106_current ??
    Object.values(coreSrc).find((v) => v !== null && v !== undefined) ??
    null;
  const status = getReconcileStatus(ver);
  const refMatch = rec?.bi_4406_sales_reference_match ?? null;
  const refDiff = rec?.bi_4406_sales_diff_wan ?? null;
  return { totalRows, totalBytes, piiCount, fourWayVal, status, refMatch, refDiff };
});

const isScopeMasked = computed(
  () => isRestrictedScope.value || Boolean(inspectedVersion.value?.reconciliation?.scope_masked)
);

async function refreshAutoSyncQuietly(): Promise<void> {
  try {
    const syncSt = await api.getAutoSyncStatus();
    applyAutoSyncToForm(syncSt);
    const lastVerId = (syncSt.state?.last_version_id || "").trim();
    if (lastVerId && !props.snapshots.some((s) => s.version_id === lastVerId)) {
      emit("refresh-all");
    }
  } catch {
    // ignore background refresh error
  }
}

watch(
  () => props.active,
  (isNowActive) => {
    if (isNowActive) {
      void refreshAutoSyncQuietly();
    }
  }
);

watch(
  () => props.dataSyncVersion,
  (nextV, prevV) => {
    if (nextV !== undefined && nextV !== prevV && props.active !== false) {
      void refreshAutoSyncQuietly();
    }
  }
);

async function loadMeta(): Promise<void> {
  try {
    const catRes = await api.getReportCatalog();
    catalog.value = catRes.reports;
  } catch {
    // ignore
  }
  if (canWrite.value) {
    try {
      const connRes = await api.listUpstreamConnections();
      connections.value = connRes.connections;
    } catch {
      // ignore
    }
  }
  try {
    const syncSt = await api.getAutoSyncStatus();
    applyAutoSyncToForm(syncSt);
    const lastVerId = (syncSt.state?.last_version_id || "").trim();
    if (lastVerId && !props.snapshots.some((s) => s.version_id === lastVerId)) {
      emit("refresh-all");
    }
  } catch {
    // ignore
  }
}

async function handleSaveAutoSync(): Promise<void> {
  if (!isAdmin.value) return;
  busyAction.value = "autosync_save";
  notice.value = null;
  try {
    const updated = await api.updateAutoSyncConfig({
      enabled: autoSyncForm.enabled,
      interval_minutes: Math.max(5, Math.min(1440, Number(autoSyncForm.interval_minutes) || 30)),
      area_code: autoSyncForm.area_code.trim() || "QY1201",
      connection_name: null,
      schedule_window: autoSyncForm.schedule_window,
      work_start_hour: Number(autoSyncForm.work_start_hour),
      work_end_hour: Number(autoSyncForm.work_end_hour)
    });
    applyAutoSyncToForm(updated);
    showOk(
      updated.config.enabled
        ? `自动轮询调度已开启：每 ${updated.config.interval_minutes} 分钟检查上游最新批次（同批次零下载跳过）。`
        : "已暂停后台自动轮询调度。"
    );
  } catch (err) {
    showErr(err, "保存自动同步调度配置失败");
  } finally {
    busyAction.value = "";
  }
}

async function handleRunAutoSyncNow(): Promise<void> {
  if (!canWrite.value) return;
  busyAction.value = "autosync_run";
  notice.value = null;
  try {
    const res = await api.runAutoSyncNow();
    applyAutoSyncToForm(res.status);
    if (res.run.result === "error") {
      notice.value = { kind: "err", text: formatAutoSyncSummary(res.run.summary) };
    } else if (res.run.result === "partial_blocked") {
      showWarn(formatAutoSyncSummary(res.run.summary));
      if (res.run.version_id) {
        inspectedVersionId.value = res.run.version_id;
      }
      emit("refresh-all");
    } else {
      showOk(formatAutoSyncSummary(res.run.summary));
      if (res.run.result === "new_snapshot" || res.run.result === "up_to_date") {
        if (res.run.version_id) {
          inspectedVersionId.value = res.run.version_id;
        }
        emit("refresh-all");
      }
    }
  } catch (err) {
    showErr(err, "触发上游自动轮询检查失败");
  } finally {
    busyAction.value = "";
  }
}

function onDocKeydown(ev: KeyboardEvent): void {
  if (ev.key !== "Escape") return;
  if (reconcileModalVersionId.value) {
    reconcileModalVersionId.value = null;
  } else if (cleanupModalOpen.value && busyAction.value !== "cleanup_exec") {
    cleanupModalOpen.value = false;
  } else if (batchModalOpen.value) {
    batchModalOpen.value = false;
  }
}

onMounted(() => {
  void loadMeta();
  document.addEventListener("keydown", onDocKeydown);
});

onBeforeUnmount(() => {
  document.removeEventListener("keydown", onDocKeydown);
});

function showOk(text: string): void {
  notice.value = { kind: "ok", text };
}

function showWarn(text: string): void {
  notice.value = { kind: "warn", text };
}

function isAutoActivateBlocked(ver: SnapshotVersion): boolean {
  return !ver.is_active && (Boolean(ver.reconciliation?.auto_activate_blocked_reason) || ver.parsed_ok_count < 24);
}

function showErr(err: unknown, fallback: string): void {
  notice.value = { kind: "err", text: err instanceof ApiError ? err.message : fallback };
}

async function handleProbe(): Promise<void> {
  busyAction.value = "probe";
  notice.value = null;
  try {
    const res = await api.probeUpstreamConnection();
    showOk(
      `行者采集连通成功（${res.base_url} · 认证：${res.auth_mode === "api_key" ? "只读密钥" : "账号登录"} · 最新批次：${res.latest_job_id || "暂无"}）`
    );
  } catch (err) {
    showErr(err, "探测上游采集系统连接失败");
  } finally {
    busyAction.value = "";
  }
}

async function handleSync(): Promise<void> {
  busyAction.value = "sync";
  notice.value = null;
  try {
    const res = await api.syncWebOperon({
      target_month: syncMonth.value.trim() || null,
      activate: true
    });
    if (isAutoActivateBlocked(res.version)) {
      showWarn(
        `当前批次存在缺表（${res.version.parsed_ok_count}/24），已按非激活草稿保存，未覆盖当前看板数据，待上游补齐后重新拉取即可。`
      );
    } else {
      const reused = res.idempotent_reused ? "（同批次文件校验一致，已直接复用）" : "";
      const fb = res.fallback_keys.length ? `，自动单表补拉 ${res.fallback_keys.length} 表` : "";
      showOk(
        `行者采集同步完成：${formatFriendlyVersionLabel(res.version)}（${res.version.parsed_ok_count}/${expectedTotalForVersion(res.version)} 表已就绪${fb}）${reused}`
      );
    }
    inspectedVersionId.value = res.version.version_id;
    emit("refresh-all");
  } catch (err) {
    showErr(err, "行者采集跨机拉数失败");
  } finally {
    busyAction.value = "";
  }
}

function batchSyncStateBadge(item: UpstreamAvailableMonthItem): { text: string; kind: "ok" | "warn" | "strip" } {
  if (item.sync_state === "new") return { text: "待拉取", kind: "warn" };
  if (item.sync_state === "upgradable") {
    if (item.upstream_report_count >= 25 && item.local_parsed_ok_count < item.upstream_report_count) {
      return { text: `可升级${item.upstream_report_count}表`, kind: "warn" };
    }
    return { text: "可更新批次", kind: "warn" };
  }
  return { text: "已同步", kind: "ok" };
}

const batchPendingStats = computed(() => {
  let newCnt = 0;
  let upgCnt = 0;
  let syncedCnt = 0;
  for (const m of batchMonths.value) {
    if (m.sync_state === "new") newCnt += 1;
    else if (m.sync_state === "upgradable") upgCnt += 1;
    else syncedCnt += 1;
  }
  return { newCnt, upgCnt, syncedCnt };
});

function toggleBatchJob(jobId: string): void {
  if (batchRunning.value) return;
  if (batchSelectedJobIds.value.includes(jobId)) {
    batchSelectedJobIds.value = batchSelectedJobIds.value.filter((x) => x !== jobId);
  } else {
    batchSelectedJobIds.value = [...batchSelectedJobIds.value, jobId];
  }
}

function selectBatchPendingOrUpgradable(): void {
  if (batchRunning.value) return;
  batchSelectedJobIds.value = batchMonths.value
    .filter((m) => m.sync_state === "new" || m.sync_state === "upgradable")
    .map((m) => m.job_id);
}

function clearBatchSelection(): void {
  if (batchRunning.value) return;
  batchSelectedJobIds.value = [];
}

async function loadUpstreamAvailableMonths(autoSelectPending = false): Promise<void> {
  batchLoading.value = true;
  batchModalErr.value = "";
  try {
    const res = await api.listUpstreamAvailableMonths({ limit: 100 });
    batchMonths.value = res.months || [];
    if (autoSelectPending) {
      batchSelectedJobIds.value = batchMonths.value
        .filter((m) => m.sync_state === "new" || m.sync_state === "upgradable")
        .map((m) => m.job_id);
    } else {
      const validIds = new Set(batchMonths.value.map((m) => m.job_id));
      batchSelectedJobIds.value = batchSelectedJobIds.value.filter((id) => validIds.has(id));
    }
  } catch (err) {
    batchModalErr.value = err instanceof ApiError ? err.message : "查询上游可同步月份失败";
  } finally {
    batchLoading.value = false;
  }
}

watch(
  () => props.openBatchNonce,
  (nextN, prevN) => {
    if (nextN && nextN !== prevN) {
      batchModalOpen.value = true;
      void loadUpstreamAvailableMonths(false);
    }
  }
);

watch(
  () => props.batchSyncStatus?.status,
  (nextS, prevS) => {
    if (prevS === "running" && nextS && nextS !== "running" && batchModalOpen.value) {
      void loadUpstreamAvailableMonths(false);
    }
  }
);

async function handleOpenBatchSyncModal(): Promise<void> {
  batchModalOpen.value = true;
  batchModalErr.value = "";
  if (props.batchSyncStatus?.status === "running") {
    batchKeepActive.value = props.batchSyncStatus.keep_active;
    await loadUpstreamAvailableMonths(false);
    return;
  }
  batchKeepActive.value = true;
  await loadUpstreamAvailableMonths(true);
}

async function handleStartBatchSync(): Promise<void> {
  const chosen = batchMonths.value.filter((m) => batchSelectedJobIds.value.includes(m.job_id));
  if (!chosen.length || batchRunning.value) return;
  batchStarting.value = true;
  batchModalErr.value = "";
  try {
    const res = await api.startBatchSync({
      items: chosen.map((item) => ({
        job_id: item.job_id,
        target_month: item.target_month,
        area_code: item.area_code || null
      })),
      keep_active: batchKeepActive.value
    });
    emit("batch-sync-started", res);
    showOk(`已启动后台批量同步（共 ${res.total} 个月），可随时点击「后台运行 / 收起」切换至看板看数。`);
  } catch (err) {
    if (err instanceof ApiError && err.status === 409) {
      batchModalErr.value = err.message;
      try {
        const cur = await api.getBatchSyncStatus();
        emit("batch-sync-started", cur);
      } catch {
        // ignore
      }
    } else {
      batchModalErr.value = err instanceof ApiError ? err.message : "启动后台批量同步失败";
    }
  } finally {
    batchStarting.value = false;
  }
}

async function onZipPicked(ev: Event): Promise<void> {
  const input = ev.target as HTMLInputElement;
  const file = input.files?.[0];
  input.value = "";
  if (!file) return;
  busyAction.value = "zip";
  notice.value = null;
  try {
    const res = await api.uploadSnapshotZip(file, { target_month: syncMonth.value.trim() || undefined, activate: true });
    if (isAutoActivateBlocked(res.version)) {
      showWarn(
        `当前批次存在缺表（${res.version.parsed_ok_count}/24），已按非激活草稿保存，未覆盖当前看板数据，待补齐 24 表后重新上传即可。`
      );
    } else {
      showOk(
        `ZIP 整包入库成功：${formatFriendlyVersionLabel(res.version)}（已解析 ${res.version.parsed_ok_count} 表并设为当前版本）`
      );
    }
    inspectedVersionId.value = res.version.version_id;
    emit("refresh-all");
  } catch (err) {
    showErr(err, "ZIP 上传入库失败");
  } finally {
    busyAction.value = "";
  }
}

async function onFilesPicked(ev: Event): Promise<void> {
  const input = ev.target as HTMLInputElement;
  const files = input.files ? Array.from(input.files) : [];
  input.value = "";
  if (!files.length) return;
  busyAction.value = "files";
  notice.value = null;
  try {
    const res = await api.uploadSnapshotFiles(files, { target_month: syncMonth.value.trim() || undefined, activate: true });
    if (isAutoActivateBlocked(res.version)) {
      showWarn(
        `当前批次存在缺表（${res.version.parsed_ok_count}/24），已按非激活草稿保存，未覆盖当前看板数据，待补齐 24 表后重新上传即可。`
      );
    } else {
      showOk(
        `报表上传入库成功：${formatFriendlyVersionLabel(res.version)}（已解析 ${res.version.parsed_ok_count} 表并设为当前版本）`
      );
    }
    inspectedVersionId.value = res.version.version_id;
    emit("refresh-all");
  } catch (err) {
    showErr(err, "Excel 上传入库失败");
  } finally {
    busyAction.value = "";
  }
}

async function handleActivate(versionId: string): Promise<void> {
  const target = props.snapshots.find((x) => x.version_id === versionId);
  if (target && target.parsed_ok_count < 24) {
    const label = formatFriendlyVersionLabel(target);
    const confirmed = window.confirm(
      `提示：快照「${label}」存在缺表（仅 ${target.parsed_ok_count}/24 表成功），强行设为激活可能导致部分看板指标缺失或统计不完整。\n\n确认仍要将其设为当前激活版本吗？`
    );
    if (!confirmed) return;
  }
  busyAction.value = `act:${versionId}`;
  notice.value = null;
  try {
    await api.activateSnapshot(versionId);
    showOk(`已将「${formatFriendlyVersionLabel(target)}」设为当前激活快照，四页看板已同步切换。`);
    emit("refresh-all");
  } catch (err) {
    showErr(err, "切换激活版本失败");
  } finally {
    busyAction.value = "";
  }
}

async function handleRecompute(versionId: string): Promise<void> {
  busyAction.value = `rec:${versionId}`;
  notice.value = null;
  const target = props.snapshots.find((x) => x.version_id === versionId);
  try {
    const res = await api.recomputeSnapshot(versionId);
    showOk(
      `「${formatFriendlyVersionLabel(target)}」重新核算完成：${res.store_count} 家门店、${res.daily_row_count} 条日销售、${res.segment_row_count} 条切片。`
    );
    emit("refresh-all");
  } catch (err) {
    showErr(err, "重新物化计算失败");
  } finally {
    busyAction.value = "";
  }
}

async function handleDelete(versionId: string): Promise<void> {
  const target = props.snapshots.find((x) => x.version_id === versionId);
  const label = formatFriendlyVersionLabel(target);
  if (!window.confirm(`确认删除历史快照「${label}」？（原件将同步清理，操作写入审计）`)) return;
  busyAction.value = `del:${versionId}`;
  notice.value = null;
  try {
    await api.deleteSnapshot(versionId);
    showOk(`已安全删除历史快照「${label}」。`);
    if (inspectedVersionId.value === versionId) inspectedVersionId.value = "";
    emit("refresh-all");
  } catch (err) {
    showErr(err, "删除版本失败");
  } finally {
    busyAction.value = "";
  }
}

async function handleOpenCleanupPreview(): Promise<void> {
  if (!canWrite.value) return;
  busyAction.value = "cleanup_preview";
  cleanupModalErr.value = "";
  cleanupPreview.value = null;
  notice.value = null;
  try {
    const res = await api.cleanupSnapshots(true);
    cleanupPreview.value = res;
    cleanupModalOpen.value = true;
  } catch (err) {
    showErr(err, "预览待清理冗余快照失败");
  } finally {
    busyAction.value = "";
  }
}

async function handleConfirmCleanup(): Promise<void> {
  if (!canWrite.value || !cleanupPreview.value || cleanupPreview.value.delete_count === 0) return;
  busyAction.value = "cleanup_exec";
  cleanupModalErr.value = "";
  try {
    const res = await api.cleanupSnapshots(false);
    cleanupModalOpen.value = false;
    cleanupPreview.value = null;
    if (inspectedVersionId.value && res.deleted_version_ids.includes(inspectedVersionId.value)) {
      inspectedVersionId.value = "";
    }
    showOk(
      res.deleted_count > 0
        ? `已完成冗余快照清理：共删除 ${res.deleted_count} 份，预计释放 ${fmtSize(res.reclaimed_bytes)}（当前激活版、月度锚点与手工上传包均已完整保留）。`
        : "未执行删除：所有快照均受保留策略保护。"
    );
    emit("refresh-all");
  } catch (err) {
    cleanupModalErr.value = err instanceof ApiError ? err.message : "执行冗余快照清理失败";
  } finally {
    busyAction.value = "";
  }
}

async function handleDownloadOriginal(versionId: string, reportKey: string, filename: string): Promise<void> {
  try {
    await api.downloadSnapshotFile(versionId, reportKey, filename);
  } catch (err) {
    showErr(err, "下载原始报表失败");
  }
}

async function handleDownloadZip(): Promise<void> {
  const ver = inspectedVersion.value;
  if (!ver) return;
  const chosen = effectiveSelectedKeys.value;
  busyAction.value = "download_zip";
  notice.value = null;
  try {
    const monthTag = ver.target_month || (ver.period_start ? ver.period_start.slice(0, 7) : "快照");
    const fallback = chosen.length
      ? `零售原件_${monthTag}_已选${chosen.length}表.zip`
      : `零售原件_${monthTag}_全量${ver.file_count}表.zip`;
    await api.downloadSnapshotZip(ver.version_id, chosen.length ? chosen : null, fallback);
    showOk(
      chosen.length
        ? `已打包下载选中的 ${chosen.length} 份原始报表。`
        : `已打包下载「${formatFriendlyVersionLabel(ver)}」全量原始报表压缩包。`
    );
  } catch (err) {
    showErr(err, "打包下载原始报表失败");
  } finally {
    busyAction.value = "";
  }
}

function onConnSaved(msg: string): void {
  showOk(msg);
  void loadMeta();
}
</script>

<template>
  <div>
    <div class="topbar">
      <div class="title-wrap">
        <h1>数据管理与版本快照中心</h1>
        <span class="submeta">
          行者采集跨机同步（支持只读密钥 / 账号登录）· 手工 ZIP/Excel 兜底 · 原件只读保护
        </span>
      </div>
      <div class="filters">
        <button type="button" class="btn primary" @click="emit('back-dashboard')">← 返回经营看板</button>
      </div>
    </div>

    <div v-if="notice" class="banner" :class="notice.kind">{{ notice.text }}</div>

    <!-- 顶部 4 张总览卡 -->
    <div class="kpis k4">
      <div class="box kpi hero">
        <div class="k-lbl">
          <span>当前激活版本</span>
          <span>原件只读保护</span>
        </div>
        <div
          class="k-val hero-ver-title"
          :title="activeVersion ? `${activeVersion.title || activeVersion.version_id}（编号：${activeVersion.version_id}${activeVersion.upstream_job_id ? ` · 批次：${activeVersion.upstream_job_id}` : ''}）` : ''"
        >
          {{ formatHeroVersionTitle(activeVersion) }}
        </div>
        <div class="k-sub">
          <span>{{ activeVersion ? (activeVersion.source_type === "weboperon" ? "行者采集" : "手工上传") : "待接入" }}</span>
          <span v-if="activeVersion?.created_at">同步于 <b>{{ fmtShortTimeCn(activeVersion.created_at) }}</b></span>
          <span v-else>—</span>
        </div>
      </div>

      <div class="box kpi">
        <div class="k-lbl">
          <span>标准表用数与完整性</span>
          <span class="pill">
            {{ inspectedVersion?.parsed_ok_count || 0 }} / {{ expectedTotalForVersion(inspectedVersion) }} 成功
          </span>
        </div>
        <div class="k-val">{{ fmtNum(inspectedStats.totalRows) }}<span class="k-unit">行</span></div>
        <div class="k-sub">
          <span>原件体积 <b>{{ fmtSize(inspectedStats.totalBytes) }}</b></span>
          <span>历史版本 <b>{{ props.snapshots.length }}</b> 个</span>
        </div>
      </div>

      <div
        class="box kpi"
        :class="{ 'kpi-clickable': !!inspectedVersion }"
        :title="inspectedVersion ? '点击查看各数据源精确万元数值与差额明细' : ''"
        @click="openReconcileModal(inspectedVersion)"
      >
        <div class="k-lbl">
          <span>多源销售核对校验</span>
          <span class="pill" :class="inspectedStats.status.kind">
            {{ inspectedStats.status.label }}
          </span>
        </div>
        <div class="k-val" style="font-size: 24px">
          <template v-if="isScopeMasked">
            <span style="font-size: 18px">限本辖区范围</span>
          </template>
          <template v-else>
            {{ inspectedStats.fourWayVal || "—" }}<span class="k-unit">万元</span>
          </template>
        </div>
        <div class="k-sub">
          <span v-if="isScopeMasked">
            多源核对结论已验证 · 全区金额对受限账号脱敏 ↗
          </span>
          <span v-else-if="inspectedStats.refMatch === false">
            核心 4 表零误差 · 4406 参考差 {{ formatSignedWanStr(inspectedStats.refDiff) }} ↗
          </span>
          <span v-else>
            2106 = 4203 = 2101 · 点击查看核对明细 ↗
          </span>
        </div>
      </div>

      <div class="box kpi">
        <div class="k-lbl">
          <span>隐私安全与客资脱敏</span>
          <span class="pill">零明文隐私</span>
        </div>
        <div class="k-val">
          {{ inspectedStats.piiCount }} / {{ inspectedVersion ? expectedTotalForVersion(inspectedVersion) : (catalog.length || 24) }}<span class="k-unit">表自动脱敏</span>
        </div>
        <div class="k-sub"><span>隐私加密脱敏 · 汇总行自动剔除</span></div>
      </div>
    </div>

    <!-- 中部双栏：上游拉数与手工上传 + 版本快照列表 -->
    <div class="two-col eq">
      <div class="box">
        <div class="card-h">
          <h2>数据接入控制面（行者采集跨机拉数 & 手工上传）</h2>
          <small v-if="!canWrite">当前角色「{{ roleLabel(props.user.role) }}」仅可只读查看</small>
        </div>
        <div class="chart-body">
          <div class="conn-summary">
            <div>
              <b>当前上游采集系统：</b>
              <template v-if="defaultConn">
                <code>{{ defaultConn.name }}</code> · {{ defaultConn.base_url }}
                <span class="tag ok" style="margin-left: 6px">
                  {{ defaultConn.auth_mode === "api_key" ? "只读密钥" : "账号登录" }}
                </span>
              </template>
              <span v-else style="color: var(--muted)">尚未配置行者采集连接</span>
            </div>
            <div style="display: flex; gap: 6px">
              <button v-if="isAdmin" type="button" class="btn" @click="connModalOpen = true">
                配置上游连接
              </button>
              <button
                v-if="canWrite && defaultConn"
                type="button"
                class="btn"
                :disabled="!!busyAction"
                @click="handleProbe"
              >
                {{ busyAction === "probe" ? "探测中..." : "探测连通性" }}
              </button>
            </div>
          </div>

          <div class="dm-sync-row">
            <input
              v-model="syncMonth"
              class="search"
              style="width: 150px"
              placeholder="目标月(如 2026-12)"
              :disabled="!canWrite"
            />
            <button
              type="button"
              class="btn primary"
              :disabled="!canWrite || !defaultConn || !!busyAction"
              @click="handleSync"
            >
              {{ busyAction === "sync" ? "正在拉取并校验文件完整性..." : "一键拉取行者采集" }}
            </button>
            <button
              type="button"
              class="btn"
              :disabled="!canWrite || !defaultConn || !!busyAction"
              @click="handleOpenBatchSyncModal"
            >
              {{
                props.batchSyncStatus?.status === "running"
                  ? `查看后台同步 (${props.batchSyncStatus.completed_count}/${props.batchSyncStatus.total})`
                  : "批量同步历史月"
              }}
            </button>
            <button
              type="button"
              class="btn"
              :disabled="!canWrite || !!busyAction"
              @click="zipInputRef?.click()"
            >
              {{ busyAction === "zip" ? "ZIP 解析入库中..." : "手动上传 ZIP 整包" }}
            </button>
            <button
              type="button"
              class="btn"
              :disabled="!canWrite || !!busyAction"
              @click="filesInputRef?.click()"
            >
              {{ busyAction === "files" ? "Excel 解析中..." : "上传单表 / 多表 Excel" }}
            </button>
            <input ref="zipInputRef" type="file" accept=".zip" hidden @change="onZipPicked" />
            <input ref="filesInputRef" type="file" accept=".xlsx,.xls,.xlsm" multiple hidden @change="onFilesPicked" />
          </div>

          <div class="sec-note">
            <b>数据准确与隐私保护：</b>
            跨机拉取自动核验每份报表文件校验码（缺件或异常自动单表补拉，仍不一致则校验异常自动拒收）；
            原始报表落盘只读保护；<code>4113/4407/4404/POS/2106</code> 含客资报表入库即执行隐私加密脱敏。
          </div>

          <!-- R09 自动同步调度控制区 -->
          <div v-if="autoSyncStatus" class="autosync-box">
            <div class="as-hd">
              <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
                <b>定时自动同步调度</b>
                <span class="pill" :class="autoSyncStatus.config.enabled ? 'ok' : ''">
                  {{ autoSyncStatus.config.enabled ? `已启用 · 每 ${autoSyncStatus.config.interval_minutes} 分钟` : "未开启" }}
                </span>
                <span class="tag" :class="autoSyncResultLabel(autoSyncStatus.state.last_result).kind">
                  {{ autoSyncResultLabel(autoSyncStatus.state.last_result).text }}
                </span>
              </div>
              <button
                v-if="canWrite"
                type="button"
                class="btn"
                style="height: 26px; padding: 0 10px; font-size: 12px"
                :disabled="!!busyAction"
                @click="handleRunAutoSyncNow"
              >
                {{ busyAction === "autosync_run" ? "正在检查上游新批次..." : "立即检查拉取" }}
              </button>
            </div>

            <div class="as-controls">
              <label style="display: inline-flex; align-items: center; gap: 5px; font-size: 12.5px">
                <input v-model="autoSyncForm.enabled" type="checkbox" :disabled="!isAdmin" />
                启用自动轮询
              </label>
              <label class="as-field">
                <span>间隔(分)</span>
                <input
                  v-model.number="autoSyncForm.interval_minutes"
                  type="number"
                  min="5"
                  max="1440"
                  class="as-input"
                  style="width: 68px"
                  :disabled="!isAdmin"
                />
              </label>
              <label class="as-field">
                <span>区域</span>
                <input
                  v-model="autoSyncForm.area_code"
                  class="as-input"
                  style="width: 82px"
                  :disabled="!isAdmin"
                />
              </label>
              <label class="as-field">
                <span>时段</span>
                <select v-model="autoSyncForm.schedule_window" class="as-input" :disabled="!isAdmin">
                  <option value="all_day">全天运行</option>
                  <option value="work_hours">工作时段</option>
                </select>
              </label>
              <template v-if="autoSyncForm.schedule_window === 'work_hours'">
                <label class="as-field" title="工作时段开始小时（0–23，北京时间）">
                  <span>起(时)</span>
                  <input
                    v-model.number="autoSyncForm.work_start_hour"
                    type="number"
                    min="0"
                    max="23"
                    class="as-input"
                    style="width: 56px"
                    :disabled="!isAdmin"
                  />
                </label>
                <label class="as-field" title="工作时段结束小时（1–24，须大于开始小时）">
                  <span>止(时)</span>
                  <input
                    v-model.number="autoSyncForm.work_end_hour"
                    type="number"
                    min="1"
                    max="24"
                    class="as-input"
                    style="width: 56px"
                    :disabled="!isAdmin"
                  />
                </label>
              </template>
              <button
                v-if="isAdmin"
                type="button"
                class="btn primary"
                style="height: 28px; padding: 0 10px; font-size: 12px"
                :disabled="!!busyAction"
                @click="handleSaveAutoSync"
              >
                {{ busyAction === "autosync_save" ? "保存中..." : "保存调度" }}
              </button>
            </div>

            <div class="as-meta">
              <span>最近检查：<b>{{ autoSyncStatus.state.last_run_at ? fmtDateTimeCn(autoSyncStatus.state.last_run_at) : "尚未执行" }}</b></span>
              <span v-if="autoSyncStatus.config.enabled && autoSyncStatus.state.next_run_at">
                下次预计：<b>{{ fmtShortTimeCn(autoSyncStatus.state.next_run_at) }}</b>
              </span>
              <span>累计新入库：<b>{{ autoSyncStatus.state.total_synced_new }}</b> 次</span>
            </div>
            <div class="as-summary">{{ formatAutoSyncSummary(autoSyncStatus.state.last_summary) }}</div>
          </div>
        </div>
      </div>

      <div class="box">
        <div class="card-h">
          <h2>
            历史版本快照管理
            <span class="pill">
              {{
                snapshotYearFilter === "ALL"
                  ? `${props.snapshots.length} 个`
                  : `${displayedSnapshots.length} / ${props.snapshots.length} 个`
              }}
            </span>
          </h2>
          <div style="display: flex; align-items: center; gap: 6px; flex-wrap: wrap">
            <select
              v-model="snapshotYearFilter"
              class="as-input"
              aria-label="按年份筛选历史快照"
              title="按年份筛选历史版本快照"
            >
              <option value="ALL">全部年份</option>
              <option v-for="yr in availableSnapshotYears" :key="yr" :value="yr">{{ yr }} 年</option>
            </select>
            <select
              v-model="snapshotSortMode"
              class="as-input"
              aria-label="历史快照排序方式"
              title="排序方式（当前激活版本始终置顶）"
            >
              <option value="month_desc">月份倒序（激活置顶）</option>
              <option value="created_desc">入库时间倒序（激活置顶）</option>
              <option value="month_asc">月份正序（激活置顶）</option>
            </select>
            <button
              v-if="canWrite"
              type="button"
              class="btn"
              style="height: 28px; padding: 0 10px; font-size: 12px"
              :disabled="!!busyAction || props.snapshots.length === 0"
              @click="handleOpenCleanupPreview"
            >
              {{ busyAction === "cleanup_preview" ? "扫描中..." : "清理冗余快照" }}
            </button>
          </div>
        </div>
        <div class="scroll" style="max-height: 280px">
          <table>
            <thead>
              <tr>
                <th>版本名称</th>
                <th>来源</th>
                <th>月份</th>
                <th>表数</th>
                <th>核对状态</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="v in displayedSnapshots"
                :key="v.version_id"
                :style="{
                  background: inspectedVersion?.version_id === v.version_id ? 'var(--tint)' : '',
                  cursor: 'pointer'
                }"
                :title="`版本编号：${v.version_id} · 入库时间：${fmtDateTimeCn(v.created_at)}${v.upstream_job_id ? ` · 上游批次：${v.upstream_job_id}` : ''}${v.reconciliation?.auto_activate_blocked_reason ? ` · ${v.reconciliation.auto_activate_blocked_reason}` : ''}`"
                @click="inspectedVersionId = v.version_id"
              >
                <td>
                  <div style="font-weight: 600">{{ v.title || formatHeroVersionTitle(v) }}</div>
                  <div v-if="v.created_at && !titleContainsTime(v)" style="font-size: 11px; color: var(--muted)">
                    入库于 {{ fmtShortTimeCn(v.created_at) }}
                  </div>
                </td>
                <td>{{ v.source_type === "weboperon" ? "行者采集" : "手工上传" }}</td>
                <td>{{ v.target_month || "—" }}</td>
                <td><b>{{ v.parsed_ok_count }}</b> / {{ v.file_count }}</td>
                <td @click.stop>
                  <button
                    type="button"
                    class="tag badge-btn"
                    :class="getReconcileStatus(v).kind"
                    title="点击查看各表高精度核对明细"
                    @click="openReconcileModal(v)"
                  >
                    {{ getReconcileStatus(v).short }}
                  </button>
                </td>
                <td @click.stop>
                  <span v-if="v.is_active" class="pill" style="margin-right: 4px">当前激活</span>
                  <button
                    v-else-if="canWrite"
                    type="button"
                    class="btn"
                    style="height: 26px; padding: 0 8px; font-size: 12px; margin-right: 4px"
                    :disabled="!!busyAction"
                    @click="handleActivate(v.version_id)"
                  >
                    设为激活
                  </button>
                  <button
                    v-if="canWrite"
                    type="button"
                    class="btn"
                    style="height: 26px; padding: 0 8px; font-size: 12px; margin-right: 4px"
                    :disabled="!!busyAction"
                    @click="handleRecompute(v.version_id)"
                  >
                    重算
                  </button>
                  <button
                    v-if="canWrite && !v.is_active"
                    type="button"
                    class="btn danger"
                    style="height: 26px; padding: 0 8px; font-size: 12px"
                    :disabled="!!busyAction"
                    @click="handleDelete(v.version_id)"
                  >
                    删除
                  </button>
                </td>
              </tr>
              <tr v-if="displayedSnapshots.length === 0">
                <td colspan="6" style="text-align: center; padding: 24px; color: var(--muted)">
                  {{
                    props.snapshots.length === 0
                      ? "暂无数据快照，请先点击左侧一键拉取行者采集或上传 ZIP/Excel"
                      : `当前年份（${snapshotYearFilter} 年）暂无快照记录`
                  }}
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>

    <!-- 底部：选中版本的标准数据源清单 -->
    <div class="box tbl-box">
      <div class="card-h">
        <div class="dm-list-title">
          <h2>标准数据源清单（{{ inspectedVersion ? expectedTotalForVersion(inspectedVersion) : (catalog.length || 24) }} 表）</h2>
          <select
            v-if="props.snapshots.length > 0"
            class="dm-ver-select"
            aria-label="切换查看历史月份版本"
            :value="inspectedVersion?.version_id || ''"
            :title="
              inspectedVersion
                ? `版本编号：${inspectedVersion.version_id}${inspectedVersion.upstream_job_id ? ` · 上游批次：${inspectedVersion.upstream_job_id}` : ''}`
                : ''
            "
            @change="inspectedVersionId = ($event.target as HTMLSelectElement).value"
          >
            <option v-for="v in displayedSnapshots" :key="v.version_id" :value="v.version_id">
              {{ formatVersionSelectOption(v) }}
            </option>
          </select>
        </div>
        <div class="tbl-tools">
          <div class="sys-tabs">
            <button
              v-for="sys in ['ALL', 'bi_finereport', 'bi_finebi', 'pos', 'ec']"
              :key="sys"
              type="button"
              class="sys-tab"
              :class="{ on: sysFilter === sys }"
              @click="sysFilter = sys"
            >
              {{ systemLabel(sys) }}
            </button>
          </div>
          <input v-model="fileKw" class="search" placeholder="搜索表号 / 报表名" />
          <button
            v-if="effectiveSelectedKeys.length > 0"
            type="button"
            class="btn link-clear"
            @click="clearSelection"
          >
            取消勾选
          </button>
          <button
            type="button"
            class="btn"
            :class="{ primary: effectiveSelectedKeys.length > 0 }"
            :disabled="!inspectedVersion || availableKeysInVersion.size === 0 || isRestrictedScope || !!busyAction"
            :title="
              isRestrictedScope
                ? '受限运营负责人账号无权打包下载全区原始报表'
                : effectiveSelectedKeys.length > 0
                  ? `打包下载已勾选的 ${effectiveSelectedKeys.length} 份标准原件`
                  : '打包下载当前快照全部已就绪原件为 ZIP'
            "
            @click="handleDownloadZip"
          >
            <template v-if="busyAction === 'download_zip'">正在打包 ZIP...</template>
            <template v-else-if="effectiveSelectedKeys.length > 0">
              下载选中 ({{ effectiveSelectedKeys.length }} 份)
            </template>
            <template v-else>打包下载 ZIP</template>
          </button>
        </div>
      </div>

      <div class="scroll">
        <table>
          <thead>
            <tr>
              <th class="chk-col">
                <input
                  type="checkbox"
                  :checked="allVisibleSelected"
                  :indeterminate.prop="someVisibleSelected"
                  :disabled="visibleSelectableKeys.length === 0 || isRestrictedScope"
                  title="全选 / 取消全选当前列表已就绪报表"
                  aria-label="全选当前列表报表"
                  @change="toggleSelectAllVisible"
                />
              </th>
              <th>#</th>
              <th style="text-align: left">报表名称</th>
              <th>来源系统</th>
              <th>周期</th>
              <th>解析行数</th>
              <th>文件大小</th>
              <th style="text-align: left">安全与清洗规则</th>
              <th>文件校验码</th>
              <th>状态 / 原件</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="row in inspectedRows"
              :key="row.report_key"
              :class="{ 'row-selected': effectiveSelectedKeys.includes(row.report_key) }"
            >
              <td class="chk-col">
                <input
                  type="checkbox"
                  :checked="effectiveSelectedKeys.includes(row.report_key)"
                  :disabled="!row.file || isRestrictedScope"
                  :aria-label="`选择 ${row.name}`"
                  @change="toggleRowSelect(row.report_key)"
                />
              </td>
              <td>{{ row.idx }}</td>
              <td
                style="text-align: left; font-weight: 600"
                :title="`标准键：${row.report_key}${row.file ? ` · 原文件名：${row.file.filename}` : ''}`"
              >
                {{ row.name }}
                <span v-if="row.optional" class="tag strip" style="margin-left: 6px; font-weight: 500">可选扩展</span>
              </td>
              <td>{{ systemLabel(row.system) }}</td>
              <td>{{ row.period }}</td>
              <td>{{ row.file ? fmtNum(row.file.row_count) : "—" }}</td>
              <td>{{ row.file ? fmtSize(row.file.size_bytes) : "—" }}</td>
              <td style="text-align: left">
                <span v-if="row.contains_pii" class="tag pii">隐私脱敏</span>
                <span class="tag strip">剔除汇总行</span>
                <span class="tag ok">{{ row.file_ext === ".xlsx" ? "全量读取校验" : "旧版表格兼容" }}</span>
              </td>
              <td><code>{{ row.file ? row.file.sha256.slice(0, 12) : "—" }}</code></td>
              <td>
                <template v-if="row.file && inspectedVersion">
                  <span class="tag" :class="row.file.parse_status === 'ok' ? 'ok' : 'err'">
                    {{ row.file.parse_status === "ok" ? "已核验" : "失败" }}
                  </span>
                  <button
                    v-if="!isRestrictedScope"
                    type="button"
                    class="btn"
                    style="height: 24px; padding: 0 8px; font-size: 11.5px"
                    @click="handleDownloadOriginal(inspectedVersion.version_id, row.report_key, row.file.filename)"
                  >
                    下载原件
                  </button>
                  <span
                    v-else
                    class="tag strip"
                    style="margin-left: 4px"
                    title="当前账号仅限指定运营负责人数据范围，无权下载全区原始报表文件"
                  >
                    仅限全区下载
                  </span>
                </template>
                <span v-else style="color: var(--muted)">{{ row.optional ? "未包含（可选）" : "未上传" }}</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <div class="foot-note">
        <span>标准目录已锁定行者采集共 {{ catalogMap.size || 24 }} 份标准报表契约。</span>
        <button type="button" class="btn" @click="emit('open-caliber')">查看完整口径说明 ↗</button>
      </div>
    </div>

    <!-- 多源核对明细弹窗 -->
    <div v-if="reconcileDetail" class="modal-mask" @click.self="reconcileModalVersionId = null">
      <div class="modal-card" style="max-width: 760px">
        <div class="dlg-h">
          <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap">
            <h3 style="margin: 0">多源销售与汇总核对明细</h3>
            <span class="pill" :class="reconcileDetail.status.kind">{{ reconcileDetail.status.label }}</span>
          </div>
          <button type="button" class="btn" @click="reconcileModalVersionId = null">关闭</button>
        </div>
        <div class="dlg-b">
          <div v-if="reconcileDetail.version.reconciliation?.scope_masked || isRestrictedScope" class="banner" style="margin-bottom: 12px">
            当前账号为指定运营负责人权限范围，全区总销售明细金额已按隔离策略隐藏（仅展示核心核对校验结论）。
          </div>
          <div v-if="reconcileDetail.isLegacyCaliber" class="banner ok" style="margin-bottom: 12px">
            该快照为旧版口径入库（四张核心销售表已零误差一致且汇总核验通过），点击历史版本列表右侧「重算」即可升级为最新分级核对口径。
          </div>
          <p style="margin-top: 0; font-size: 13px; color: var(--muted)">
            <b>快照版本：</b>{{ reconcileDetail.version.title || reconcileDetail.version.version_id }}
            （编号 <code>{{ reconcileDetail.version.version_id }}</code>
            <template v-if="reconcileDetail.version.upstream_job_id">
              · 上游批次 <code>{{ reconcileDetail.version.upstream_job_id }}</code>
            </template>
            · 已成功解析 <b>{{ reconcileDetail.version.parsed_ok_count }} / {{ expectedTotalForVersion(reconcileDetail.version) }}</b> 表）
          </p>

          <h4 class="rec-sec-title">一、核心四方销售核对（高精度 6 位小数）</h4>
          <table class="rec-table">
            <thead>
              <tr>
                <th style="text-align: left">数据源报表</th>
                <th>核算销售额（万元）</th>
                <th>与 2106 基准差额</th>
                <th>核对结论</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="item in reconcileDetail.coreRows" :key="item.key">
                <td style="text-align: left; font-weight: 600">{{ item.label }}</td>
                <td>
                  <code>{{ reconcileDetail.version.reconciliation?.scope_masked || isRestrictedScope ? "限本辖区范围" : (item.val ?? "—") }}</code>
                </td>
                <td>{{ reconcileDetail.version.reconciliation?.scope_masked || isRestrictedScope ? "—" : item.diffText }}</td>
                <td>
                  <span v-if="reconcileDetail.version.reconciliation?.scope_masked || isRestrictedScope" class="tag ok">
                    {{ reconcileDetail.version.reconciliation?.core_sales_exact_match === false ? "待核对" : "已核对" }}
                  </span>
                  <span v-else-if="item.matched === true" class="tag ok">零误差一致</span>
                  <span v-else-if="item.matched === false" class="tag err">存在差额</span>
                  <span v-else class="tag strip">未包含</span>
                </td>
              </tr>
            </tbody>
          </table>

          <h4 class="rec-sec-title">二、参考交叉对照项（BI 礼品主题表）</h4>
          <table class="rec-table">
            <thead>
              <tr>
                <th style="text-align: left">参考数据源</th>
                <th>参考门店总销售额（万元）</th>
                <th>与核心四表差额</th>
                <th>状态</th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <td style="text-align: left; font-weight: 600">4406 礼品核销门店表（参考总销售列）</td>
                <td><code>{{ reconcileDetail.ref4406Val ?? "—" }}</code></td>
                <td>{{ reconcileDetail.ref4406DiffText }}</td>
                <td>
                  <span v-if="reconcileDetail.ref4406Match === true" class="tag ok">与核心一致</span>
                  <span v-else-if="reconcileDetail.ref4406Match === false" class="tag warn">刷新时差参考</span>
                  <span v-else class="tag strip">未包含</span>
                </td>
              </tr>
            </tbody>
          </table>
          <div v-if="reconcileDetail.ref4406Match === false" class="sec-note" style="margin-top: 8px">
            <b>差额说明：</b>4406 礼品核销门店表附带的「门店总销售额」列受 BI 主题表底层定时刷新时差影响，可能与 2106/4203/2101 等核心销售表存在差异；
            系统仅将其作为参考交叉提示，不影响核心 24 表经营核算与销售总达成精度。
          </div>

          <h4 class="rec-sec-title">三、自带汇总行剥离自检</h4>
          <table class="rec-table">
            <thead>
              <tr>
                <th style="text-align: left">校验项目</th>
                <th>核验结果</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="chk in reconcileDetail.summaryChecks" :key="chk.label">
                <td style="text-align: left">{{ chk.label }}</td>
                <td>
                  <span v-if="chk.passed === true" class="tag ok">明细加总与汇总行一致</span>
                  <span v-else-if="chk.passed === false" class="tag err">核验不一致</span>
                  <span v-else class="tag strip">未包含该表</span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>

    <!-- 冗余快照清理预览弹窗（禁用点击外部遮罩误关） -->
    <div v-if="cleanupModalOpen && cleanupPreview" class="modal-mask">
      <div class="modal-card" style="max-width: 780px">
        <div class="dlg-h">
          <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap">
            <h3 style="margin: 0">清理冗余快照预览</h3>
            <span class="pill" :class="cleanupPreview.delete_count > 0 ? 'warn' : 'ok'">
              {{
                cleanupPreview.delete_count > 0
                  ? `拟清理 ${cleanupPreview.delete_count} 份 · 预计释放 ${fmtSize(cleanupPreview.reclaimable_bytes)}`
                  : "暂无可清理项"
              }}
            </span>
          </div>
          <button
            type="button"
            class="btn"
            :disabled="busyAction === 'cleanup_exec'"
            @click="cleanupModalOpen = false"
          >
            关闭
          </button>
        </div>

        <div class="dlg-b">
          <div v-if="cleanupModalErr" class="banner err">{{ cleanupModalErr }}</div>

          <div class="sec-note" style="margin-bottom: 12px">
            <b>当前保留策略（{{ cleanupPreview.current_month }}）：</b>
            当月保留最新 <b>{{ cleanupPreview.policy.keep_current_month }}</b> 份完整自动采集快照（≥24 核心表），
            历史自然月各保留最新 <b>{{ cleanupPreview.policy.keep_history_month }}</b> 份完整锚点，
            非激活残缺/失败自动采集快照超过 <b>{{ cleanupPreview.policy.incomplete_ttl_days }}</b> 天可清理。
            <div style="margin-top: 5px">
              <b>已受防误删保护（共保留 {{ cleanupPreview.keep_count }} 份）：</b>
              当前激活版 <b>{{ cleanupPreview.protected_summary.active_count }}</b> 份 ·
              月度锚点/滚动窗口 <b>{{ cleanupPreview.protected_summary.month_anchor_count }}</b> 份 ·
              手工上传包 <b>{{ cleanupPreview.protected_summary.manual_upload_count }}</b> 份 ·
              近期残缺草稿 <b>{{ cleanupPreview.protected_summary.recent_incomplete_count }}</b> 份
              （以上均绝不自动删除）。
            </div>
          </div>

          <div v-if="cleanupPreview.candidates.length === 0" class="banner ok" style="margin-bottom: 0">
            当前暂无可清理的冗余快照，现有 {{ cleanupPreview.total_snapshots }} 份快照均处于保留策略保护范围内。
          </div>

          <template v-else>
            <div class="scroll" style="max-height: 300px; border: 1px solid var(--line); border-radius: 8px">
              <table>
                <thead>
                  <tr>
                    <th style="text-align: left">快照名称</th>
                    <th>月份</th>
                    <th>表数</th>
                    <th>预计释放</th>
                    <th style="text-align: left">清理原因</th>
                  </tr>
                </thead>
                <tbody>
                  <tr
                    v-for="item in cleanupPreview.candidates"
                    :key="item.version_id"
                    :title="`版本编号：${item.version_id} · 入库时间：${fmtDateTimeCn(item.created_at)}`"
                  >
                    <td style="text-align: left; font-weight: 600">{{ item.title }}</td>
                    <td>{{ item.target_month || "—" }}</td>
                    <td><b>{{ item.parsed_ok_count }}</b> / {{ item.file_count }}</td>
                    <td>{{ fmtSize(item.size_bytes) }}</td>
                    <td style="text-align: left; white-space: normal; font-size: 12px; color: var(--muted)">
                      {{ item.reason }}
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
          </template>

          <div class="cleanup-actions">
            <button
              type="button"
              class="btn"
              :disabled="busyAction === 'cleanup_exec'"
              @click="cleanupModalOpen = false"
            >
              取消
            </button>
            <button
              v-if="cleanupPreview.candidates.length > 0"
              type="button"
              class="btn danger"
              :disabled="busyAction === 'cleanup_exec'"
              @click="handleConfirmCleanup"
            >
              {{
                busyAction === "cleanup_exec"
                  ? "正在清理数据库与原件目录..."
                  : `确认清理（${cleanupPreview.delete_count} 份 · 释放 ${fmtSize(cleanupPreview.reclaimable_bytes)}）`
              }}
            </button>
          </div>
        </div>
      </div>
    </div>

    <!-- R10.6 批量同步上游历史月弹窗（禁用点击外部遮罩误关） -->
    <div v-if="batchModalOpen" class="modal-mask">
      <div class="modal-card" style="max-width: 820px">
        <div class="dlg-h">
          <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap">
            <h3 style="margin: 0">批量同步上游历史月</h3>
            <span v-if="!batchLoading" class="pill">
              共 {{ batchMonths.length }} 个月 · 待拉取 {{ batchPendingStats.newCnt }} · 可升级 {{ batchPendingStats.upgCnt }} · 已同步 {{ batchPendingStats.syncedCnt }}
            </span>
          </div>
          <button
            type="button"
            class="btn"
            @click="batchModalOpen = false"
          >
            {{ batchRunning ? "后台运行 / 收起" : "关闭" }}
          </button>
        </div>

        <div class="dlg-b">
          <div v-if="batchModalErr" class="banner err">{{ batchModalErr }}</div>
          <div v-if="batchProgressText" class="banner">{{ batchProgressText }}</div>
          <div v-if="batchSummaryText" class="banner ok">{{ batchSummaryText }}</div>

          <div class="batch-toolbar">
            <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
              <button
                type="button"
                class="btn"
                style="height: 28px; padding: 0 10px; font-size: 12px"
                :disabled="batchLoading || batchRunning || batchMonths.length === 0"
                @click="selectBatchPendingOrUpgradable"
              >
                全选待拉取 / 可升级
              </button>
              <button
                type="button"
                class="btn"
                style="height: 28px; padding: 0 10px; font-size: 12px"
                :disabled="batchLoading || batchRunning || batchSelectedJobIds.length === 0"
                @click="clearBatchSelection"
              >
                取消全选
              </button>
              <button
                type="button"
                class="btn"
                style="height: 28px; padding: 0 10px; font-size: 12px"
                :disabled="batchLoading || batchRunning"
                @click="loadUpstreamAvailableMonths(false)"
              >
                刷新上游清单
              </button>
            </div>
            <label style="display: inline-flex; align-items: center; gap: 6px; font-size: 12.5px; font-weight: 600">
              <input v-model="batchKeepActive" type="checkbox" :disabled="batchRunning" />
              保持当前激活版本不变（仅入库历史月）
            </label>
          </div>

          <div v-if="batchLoading" style="padding: 28px; text-align: center; color: var(--muted)">
            正在查询上游行者采集可同步月份清单...
          </div>

          <div v-else-if="batchMonths.length === 0" class="sec-note">
            上游暂未查询到完整终态采集批次，请先确认上游采集任务已完成。
          </div>

          <div v-else class="scroll" style="max-height: 340px; border: 1px solid var(--line); border-radius: 8px">
            <table>
              <thead>
                <tr>
                  <th class="chk-col">选</th>
                  <th>月份</th>
                  <th>区域</th>
                  <th>上游表数</th>
                  <th>本机状态</th>
                  <th>上游完成时间</th>
                  <th>本次同步结果</th>
                </tr>
              </thead>
              <tbody>
                <tr
                  v-for="m in batchMonths"
                  :key="m.job_id"
                  :class="{ 'row-selected': batchSelectedJobIds.includes(m.job_id) }"
                  :style="{ cursor: batchRunning ? 'default' : 'pointer' }"
                  :title="`上游批次：${m.job_id}${m.local_parsed_ok_count ? ` · 本机现有 ${m.local_parsed_ok_count} 表` : ''}`"
                  @click="toggleBatchJob(m.job_id)"
                >
                  <td class="chk-col" @click.stop>
                    <input
                      type="checkbox"
                      :checked="batchSelectedJobIds.includes(m.job_id)"
                      :disabled="batchRunning"
                      :aria-label="`勾选 ${m.target_month}`"
                      @change="toggleBatchJob(m.job_id)"
                    />
                  </td>
                  <td><b>{{ m.target_month }}</b></td>
                  <td>{{ m.area_code || "—" }}</td>
                  <td><b>{{ m.upstream_report_count }}</b> 表</td>
                  <td>
                    <span class="tag" :class="batchSyncStateBadge(m).kind">{{ batchSyncStateBadge(m).text }}</span>
                    <span v-if="m.local_is_active" class="tag strip" style="margin-left: 4px">当前激活</span>
                  </td>
                  <td>{{ m.created_at ? fmtShortTimeCn(m.created_at) : "—" }}</td>
                  <td>
                    <span v-if="batchRowStatus[m.job_id]" class="tag" :class="batchRowStatus[m.job_id].kind">
                      {{ batchRowStatus[m.job_id].text }}
                    </span>
                    <span v-else style="color: var(--muted)">—</span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>

          <div class="cleanup-actions">
            <button
              type="button"
              class="btn"
              @click="batchModalOpen = false"
            >
              {{ batchRunning ? "后台运行 / 收起" : "关闭" }}
            </button>
            <button
              type="button"
              class="btn primary"
              :disabled="batchLoading || batchRunning || batchSelectedJobIds.length === 0"
              @click="handleStartBatchSync"
            >
              {{
                batchRunning
                  ? `后台同步中（${props.batchSyncStatus?.completed_count || 0}/${props.batchSyncStatus?.total || batchSelectedJobIds.length}）...`
                  : `开始批量同步（已选 ${batchSelectedJobIds.length} 个月）`
              }}
            </button>
          </div>
        </div>
      </div>
    </div>

    <UpstreamConnModal
      :visible="connModalOpen"
      :existing="defaultConn"
      @close="connModalOpen = false"
      @saved="onConnSaved"
    />
  </div>
</template>

<style scoped>
.kpi-clickable {
  cursor: pointer;
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}

.kpi-clickable:hover {
  border-color: var(--accent);
  box-shadow: 0 2px 10px rgba(0, 0, 0, 0.06);
}

.badge-btn {
  border: 0;
  cursor: pointer;
  font-family: inherit;
}

.badge-btn:hover {
  filter: brightness(0.95);
}

.tag.warn,
.pill.warn {
  background: rgba(217, 119, 6, 0.12);
  color: #b45309;
}

.pill.err {
  background: rgba(220, 38, 38, 0.12);
  color: #b91c1c;
}

.pill.ok {
  background: rgba(22, 163, 74, 0.12);
  color: #15803d;
}

.rec-sec-title {
  margin: 14px 0 8px;
  font-size: 13.5px;
  color: var(--ink);
}

.rec-table {
  width: 100%;
  margin-bottom: 6px;
}

.conn-summary {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  padding: 10px 12px;
  border-radius: 10px;
  background: var(--soft);
  border: 1px solid var(--line);
  margin-bottom: 12px;
  font-size: 13px;
}

.dm-sync-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  margin-bottom: 12px;
}

.sec-note {
  background: var(--soft);
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 10px 12px;
  font-size: 12px;
  color: var(--muted);
  line-height: 1.6;
}

.sys-tabs {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}

.sys-tab {
  border: 1px solid var(--line);
  background: var(--panel);
  color: var(--muted);
  padding: 4px 10px;
  border-radius: 999px;
  font-size: 12px;
}

.sys-tab.on {
  background: var(--tint);
  border-color: var(--accent);
  color: var(--accent);
  font-weight: 600;
}

.autosync-box {
  margin-top: 12px;
  padding: 10px 12px;
  border-radius: 10px;
  border: 1px solid var(--line);
  background: var(--soft);
}

.as-hd {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 8px;
  font-size: 13px;
}

.as-controls {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 8px;
}

.as-field {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 12px;
  color: var(--muted);
}

.as-input {
  height: 28px;
  border: 1px solid var(--line);
  background: var(--panel);
  color: var(--ink);
  border-radius: 6px;
  padding: 0 7px;
  font-size: 12px;
}

.as-meta {
  display: flex;
  gap: 12px;
  flex-wrap: wrap;
  font-size: 11.5px;
  color: var(--muted);
}

.as-summary {
  margin-top: 4px;
  font-size: 12px;
  color: var(--ink);
}

.hero-ver-title {
  font-size: 20px;
  line-height: 1.35;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.chk-col {
  width: 34px;
  text-align: center;
  padding-left: 8px;
  padding-right: 4px;
}

.chk-col input[type="checkbox"] {
  width: 14px;
  height: 14px;
  accent-color: var(--accent);
  cursor: pointer;
  vertical-align: middle;
}

.chk-col input[type="checkbox"]:disabled {
  cursor: not-allowed;
  opacity: 0.4;
}

tr.row-selected {
  background: var(--tint);
}

.link-clear {
  border-color: transparent;
  background: transparent;
  color: var(--muted);
  padding: 0 8px;
}

.link-clear:hover {
  color: var(--accent);
  background: var(--soft);
  border-color: var(--line);
}

.dm-list-title {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.dm-ver-select {
  height: 31px;
  max-width: 376px;
  border: 1px solid var(--line);
  background: var(--soft);
  color: var(--ink);
  border-radius: 8px;
  padding: 0 10px;
  font-size: 12.5px;
  font-weight: 600;
  text-overflow: ellipsis;
}

.dm-ver-select:hover,
.dm-ver-select:focus {
  border-color: var(--accent);
  outline: none;
}

.cleanup-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 14px;
  padding-top: 12px;
  border-top: 1px solid var(--line);
}

.batch-toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 10px;
  padding: 8px 10px;
  border-radius: 8px;
  background: var(--soft);
  border: 1px solid var(--line);
}
</style>
