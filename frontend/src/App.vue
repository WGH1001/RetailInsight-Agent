<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from "vue";
import { api, ApiError, getStoredToken, setStoredToken, setUnauthorizedHandler } from "./api";
import { applyThemeToDom, getThemePreset, isValidThemeId, loadSavedTheme, type ThemeId } from "./themes";
import type {
  BatchSyncStatusResponse,
  DashboardPageKey,
  FilterOptionsResponse,
  FilterState,
  MemberAssetsResponse,
  MemberStructureResponse,
  OnlineSalesResponse,
  OverviewResponse,
  PageKey,
  ReportLayoutPayload,
  SavedViewRecord,
  SavedViewSpec,
  SnapshotVersion,
  TokenResponse,
  UserProfile,
  ViewHighlightRule
} from "./types";
import { applyTopN, countHighlightedRows } from "./utils/highlight";
import AppHeader from "./components/AppHeader.vue";
import CaliberModal from "./components/CaliberModal.vue";
import ChangePasswordModal from "./components/ChangePasswordModal.vue";
import ColumnConfigModal from "./components/ColumnConfigModal.vue";
import GlobalFilterBar from "./components/GlobalFilterBar.vue";
import LoginView from "./components/LoginView.vue";
import ModelConfigModal from "./components/ModelConfigModal.vue";
import NlViewBar from "./components/NlViewBar.vue";
import SavedViewsModal from "./components/SavedViewsModal.vue";
import StoreDetailDrawer from "./components/StoreDetailDrawer.vue";
import UserAccessModal from "./components/UserAccessModal.vue";
import DataCenterView from "./views/DataCenterView.vue";
import AiBriefView from "./views/AiBriefView.vue";
import MemberAssetsPage from "./views/MemberAssetsPage.vue";
import MemberStructurePage from "./views/MemberStructurePage.vue";
import MultiMonthTrendPage from "./views/MultiMonthTrendPage.vue";
import OnlineSalesPage from "./views/OnlineSalesPage.vue";
import OverviewPage from "./views/OverviewPage.vue";
import RuleWorkbenchView from "./views/RuleWorkbenchView.vue";

const PAGE_TITLES: Record<DashboardPageKey | "ai_brief" | "multi_month", string> = {
  overview: "区域经营数据概览",
  online_sales: "线上销售与运营执行",
  member_structure: "全量会员结构分析",
  member_assets: "会员资产与礼品核销",
  multi_month: "多月历史趋势对比",
  ai_brief: "经营简报与重点关注清单"
};

const appVersion = ref("1.0.3");
const themeId = ref<ThemeId>(loadSavedTheme());
const themePreset = computed(() => getThemePreset(themeId.value));
applyThemeToDom(themeId.value);

const booting = ref(true);
const user = ref<UserProfile | null>(null);
const activePage = ref<PageKey>("overview");
const caliberOpen = ref(false);
const modelConfigOpen = ref(false);
const modelConfigVersion = ref(0);
const userAccessOpen = ref(false);
const changePasswordOpen = ref(false);
const activeStoreDrawer = ref<string | null>(null);
const dataSyncVersion = ref(0);

// R10.7: 跨 Worker 后台批量同步全局状态与轮询（仅运行中开启轮询，允许切页自由看数）
const batchSyncStatus = ref<BatchSyncStatusResponse | null>(null);
const batchDoneBanner = ref<{ kind: "ok" | "warn" | "err"; text: string } | null>(null);
const openBatchModalNonce = ref(0);
let batchPollTimer: number | null = null;

function stopBatchSyncPolling(): void {
  if (batchPollTimer !== null) {
    window.clearTimeout(batchPollTimer);
    batchPollTimer = null;
  }
}

async function pollBatchSyncOnce(): Promise<void> {
  if (!user.value) {
    stopBatchSyncPolling();
    return;
  }
  const prevStatus = batchSyncStatus.value?.status || "idle";
  try {
    const next = await api.getBatchSyncStatus();
    batchSyncStatus.value = next;
    if (prevStatus === "running" && next.status !== "running") {
      stopBatchSyncPolling();
      const kind: "ok" | "warn" | "err" =
        next.status === "failed" ? "err" : next.failed_count > 0 ? "warn" : "ok";
      batchDoneBanner.value = {
        kind,
        text: next.summary_text || "后台批量同步历史月已完成，已自动刷新最新数据。"
      };
      void refreshAll(false);
      return;
    }
    if (next.status === "running") {
      scheduleNextBatchPoll();
    } else {
      stopBatchSyncPolling();
    }
  } catch {
    if (batchSyncStatus.value?.status === "running") {
      scheduleNextBatchPoll();
    }
  }
}

function scheduleNextBatchPoll(): void {
  stopBatchSyncPolling();
  batchPollTimer = window.setTimeout(() => {
    void pollBatchSyncOnce();
  }, 2500);
}

function applyBatchSyncStatus(st: BatchSyncStatusResponse | null): void {
  batchSyncStatus.value = st;
  if (st?.status === "running") {
    scheduleNextBatchPoll();
  } else {
    stopBatchSyncPolling();
  }
}

function handleBatchSyncStarted(st: BatchSyncStatusResponse): void {
  batchDoneBanner.value = null;
  applyBatchSyncStatus(st);
}

function handleOpenBatchSyncFromHeader(): void {
  activePage.value = "data_center";
  openBatchModalNonce.value += 1;
}

// R08.1: 视图实例保活（懒挂载 + v-show），通过 userSessionKey 在登录/退出时彻底隔离重置
const userSessionKey = ref(0);
const visitedPages = reactive<Record<PageKey, boolean>>({
  overview: true,
  online_sales: false,
  member_structure: false,
  member_assets: false,
  multi_month: false,
  ai_brief: false,
  data_center: false,
  rules: false
});

function resetVisitedPages(): void {
  visitedPages.overview = true;
  visitedPages.online_sales = false;
  visitedPages.member_structure = false;
  visitedPages.member_assets = false;
  visitedPages.multi_month = false;
  visitedPages.ai_brief = false;
  visitedPages.data_center = false;
  visitedPages.rules = false;
}

watch(
  activePage,
  (page) => {
    visitedPages[page] = true;
  },
  { immediate: true }
);

const activeHeaderTitle = computed(() =>
  activePage.value in PAGE_TITLES
    ? PAGE_TITLES[activePage.value as keyof typeof PAGE_TITLES]
    : PAGE_TITLES.overview
);

const activeDashboardHasData = computed(() => {
  if (activePage.value === "overview") return Boolean(overviewData.value);
  if (activePage.value === "online_sales") return Boolean(onlineData.value);
  if (activePage.value === "member_structure") return Boolean(memberStructData.value);
  if (activePage.value === "member_assets") return Boolean(memberAssetsData.value);
  return true;
});

const snapshots = ref<SnapshotVersion[]>([]);
const filterOptions = ref<FilterOptionsResponse | null>(null);
const overviewData = ref<OverviewResponse | null>(null);
const onlineData = ref<OnlineSalesResponse | null>(null);
const memberStructData = ref<MemberStructureResponse | null>(null);
const memberAssetsData = ref<MemberAssetsResponse | null>(null);

const pageLoading = ref(false);
const pageError = ref("");
const exporting = ref(false);
const aiBriefMatchedCount = ref<number | null>(null);
const multiMonthMatchedCount = ref<number | null>(null);
const multiMonthSelectedMonths = ref<string[]>([]);

const multiMonthPeriodLabel = computed(() => {
  const months =
    multiMonthSelectedMonths.value.length > 0
      ? [...multiMonthSelectedMonths.value].sort()
      : Array.from(
          new Set(
            snapshots.value
              .map((v) => v.target_month || (v.period_start ? v.period_start.slice(0, 7) : ""))
              .filter(Boolean)
          )
        ).sort();
  if (months.length >= 2) {
    return `跨月对比（${months[0]} ～ ${months[months.length - 1]}）`;
  }
  if (months.length === 1) {
    return `跨月对比（${months[0]}）`;
  }
  return "跨月对比";
});

// R07: 自然语言视角 + 行高亮 + TopN + 撤销栈 + 常用视角
interface ViewUndoEntry {
  page: DashboardPageKey;
  filters: FilterState;
  highlight: ViewHighlightRule | null;
  topN: number | null;
  explanation: string;
  parseMode: string;
}

const nlBusy = ref(false);
const nlExplanation = ref("");
const nlParseMode = ref("");
const nlWarnings = ref<string[]>([]);
const nlError = ref("");
const activeHighlight = ref<ViewHighlightRule | null>(null);
const activeTopN = ref<number | null>(null);
const undoStack = ref<ViewUndoEntry[]>([]);
const savedViews = ref<SavedViewRecord[]>([]);
const savedViewsModalOpen = ref(false);
const savedViewsModalMode = ref<"list" | "save">("list");

// R08: 自助报表列设置与安全派生列
const reportLayout = ref<ReportLayoutPayload | null>(null);
const columnConfigOpen = ref(false);

const isDashboardPage = computed<boolean>(
  () =>
    activePage.value === "overview" ||
    activePage.value === "online_sales" ||
    activePage.value === "member_structure" ||
    activePage.value === "member_assets"
);

const currentDashPage = computed<DashboardPageKey>(() =>
  isDashboardPage.value ? (activePage.value as DashboardPageKey) : "overview"
);

const currentPageLayout = computed(() => reportLayout.value?.personal?.[currentDashPage.value] || null);
const currentPageDerived = computed(() => reportLayout.value?.effective_derived?.[currentDashPage.value] || null);

const currentStoreRows = computed<object[]>(() => {
  if (activePage.value === "overview" && overviewData.value) return overviewData.value.store_rows;
  if (activePage.value === "online_sales" && onlineData.value) return onlineData.value.store_rows;
  if (activePage.value === "member_structure" && memberStructData.value) return memberStructData.value.store_rows;
  if (activePage.value === "member_assets" && memberAssetsData.value) return memberAssetsData.value.store_rows;
  return [];
});

const highlightHitCount = computed(() => countHighlightedRows(currentStoreRows.value, activeHighlight.value));
const visibleHighlightHitCount = computed(() =>
  countHighlightedRows(applyTopN(currentStoreRows.value, activeTopN.value), activeHighlight.value)
);

const currentSavedViewSpec = computed<SavedViewSpec>(() => ({
  line: filterState.line,
  supervisor: filterState.supervisor,
  brand: filterState.brand,
  biz_type: filterState.biz_type,
  hide_closed_zero: filterState.hide_closed_zero,
  keyword: filterState.keyword,
  sort_by: filterState.sort_by,
  sort_asc: filterState.sort_asc,
  highlight: activeHighlight.value,
  top_n: activeTopN.value,
  description: nlExplanation.value.slice(0, 240)
}));

const filterState = reactive<FilterState>({
  version_id: "",
  line: "",
  supervisor: "",
  brand: "",
  biz_type: "",
  hide_closed_zero: true,
  keyword: "",
  sort_by: "",
  sort_asc: false
});

const matchedStoreCount = computed(() => {
  if (activePage.value === "overview" && overviewData.value) return overviewData.value.meta.matched_store_count;
  if (activePage.value === "online_sales" && onlineData.value) return onlineData.value.meta.matched_store_count;
  if (activePage.value === "member_structure" && memberStructData.value) return memberStructData.value.meta.matched_store_count;
  if (activePage.value === "member_assets" && memberAssetsData.value) return memberAssetsData.value.meta.matched_store_count;
  if (activePage.value === "multi_month" && multiMonthMatchedCount.value !== null) return multiMonthMatchedCount.value;
  if (activePage.value === "ai_brief" && aiBriefMatchedCount.value !== null) return aiBriefMatchedCount.value;
  return filterOptions.value?.total_store_count || 0;
});

function selectTheme(id: ThemeId): void {
  themeId.value = id;
  applyThemeToDom(id);
  if (user.value) {
    void api.saveThemePreference(id).catch(() => {});
  }
}

function resetFilterState(): void {
  filterState.version_id = "";
  filterState.line = "";
  filterState.supervisor = "";
  filterState.brand = "";
  filterState.biz_type = "";
  filterState.hide_closed_zero = true;
  filterState.keyword = "";
  filterState.sort_by = "";
  filterState.sort_asc = false;
}

function handleLogout(): void {
  stopBatchSyncPolling();
  batchSyncStatus.value = null;
  batchDoneBanner.value = null;
  setStoredToken("");
  user.value = null;
  snapshots.value = [];
  filterOptions.value = null;
  overviewData.value = null;
  onlineData.value = null;
  memberStructData.value = null;
  memberAssetsData.value = null;
  activeStoreDrawer.value = null;
  savedViews.value = [];
  reportLayout.value = null;
  columnConfigOpen.value = false;
  modelConfigOpen.value = false;
  userAccessOpen.value = false;
  changePasswordOpen.value = false;
  activePage.value = "overview";
  multiMonthSelectedMonths.value = [];
  resetFilterState();
  resetVisitedPages();
  userSessionKey.value += 1;
  undoStack.value = [];
  activeHighlight.value = null;
  activeTopN.value = null;
  nlExplanation.value = "";
  nlParseMode.value = "";
  nlWarnings.value = [];
  nlError.value = "";
}

async function loadSavedViews(): Promise<void> {
  if (!user.value) return;
  try {
    const res = await api.listSavedViews();
    savedViews.value = res.views;
  } catch {
    // ignore background refresh error
  }
}

async function loadReportLayout(): Promise<void> {
  if (!user.value) return;
  try {
    reportLayout.value = await api.getReportLayout();
  } catch {
    // ignore background refresh error
  }
}

function handleModelConfigUpdated(): void {
  modelConfigVersion.value += 1;
}

function handleReportLayoutUpdated(payload: ReportLayoutPayload): void {
  reportLayout.value = payload;
  if (filterState.sort_by && isDashboardPage.value) {
    const p = currentDashPage.value;
    const builtins = new Set((payload.builtin_columns?.[p] || []).map((b) => b.key));
    const derived = new Set((payload.effective_derived?.[p] || []).map((d) => d.key));
    const hidden = new Set(payload.personal?.[p]?.hidden_columns || []);
    if (
      (!builtins.has(filterState.sort_by) && !derived.has(filterState.sort_by)) ||
      hidden.has(filterState.sort_by)
    ) {
      filterState.sort_by = "";
      filterState.sort_asc = false;
    }
  }
  void loadCurrentDashboardPage();
}

setUnauthorizedHandler(() => {
  handleLogout();
});

async function loadSnapshotsAndFilters(preferActive = false): Promise<void> {
  const snapRes = await api.listSnapshots(50);
  snapshots.value = snapRes.versions;
  if (snapshots.value.length === 0) {
    filterState.version_id = "";
    filterOptions.value = null;
    overviewData.value = null;
    onlineData.value = null;
    memberStructData.value = null;
    memberAssetsData.value = null;
    return;
  }
  const activeSnap = snapshots.value.find((v) => v.is_active) || snapshots.value[0];
  if (preferActive || !filterState.version_id || !snapshots.value.some((v) => v.version_id === filterState.version_id)) {
    filterState.version_id = activeSnap.version_id;
  }
  filterOptions.value = await api.getDashboardFilters(filterState.version_id || undefined);
}

async function loadCurrentDashboardPage(): Promise<void> {
  if (!user.value || !isDashboardPage.value) return;
  if (snapshots.value.length === 0) return;
  pageLoading.value = true;
  pageError.value = "";
  try {
    if (activePage.value === "overview") {
      overviewData.value = await api.getOverview({ ...filterState });
    } else if (activePage.value === "online_sales") {
      onlineData.value = await api.getOnlineSales({ ...filterState });
    } else if (activePage.value === "member_structure") {
      memberStructData.value = await api.getMemberStructure({ ...filterState });
    } else if (activePage.value === "member_assets") {
      memberAssetsData.value = await api.getMemberAssets({ ...filterState });
    }
  } catch (err) {
    pageError.value = err instanceof ApiError ? err.message : "加载看板数据失败";
  } finally {
    pageLoading.value = false;
  }
}

async function refreshAll(preferActive = false): Promise<void> {
  if (!user.value) return;
  pageError.value = "";
  try {
    await loadSnapshotsAndFilters(preferActive);
    dataSyncVersion.value += 1;
    void loadSavedViews();
    void loadReportLayout();
    if (snapshots.value.length === 0 && activePage.value !== "data_center") {
      activePage.value = "data_center";
      return;
    }
    await loadCurrentDashboardPage();
  } catch (err) {
    pageError.value = err instanceof ApiError ? err.message : "加载数据失败";
  }
}

async function bootstrapAuthenticatedSession(preferActive = false): Promise<void> {
  if (!user.value) return;
  pageError.value = "";
  const [prefRes, snapRes, layoutRes, viewsRes, batchRes] = await Promise.allSettled([
    api.getPreferences(),
    api.listSnapshots(50),
    api.getReportLayout(),
    api.listSavedViews(),
    api.getBatchSyncStatus()
  ]);

  if (prefRes.status === "fulfilled" && isValidThemeId(prefRes.value.preferences?.theme)) {
    themeId.value = prefRes.value.preferences.theme;
    applyThemeToDom(themeId.value);
  }
  if (layoutRes.status === "fulfilled") {
    reportLayout.value = layoutRes.value;
  }
  if (viewsRes.status === "fulfilled") {
    savedViews.value = viewsRes.value.views;
  }
  if (batchRes.status === "fulfilled") {
    applyBatchSyncStatus(batchRes.value);
  }

  if (snapRes.status !== "fulfilled") {
    pageError.value = snapRes.reason instanceof ApiError ? snapRes.reason.message : "加载数据失败";
    return;
  }

  snapshots.value = snapRes.value.versions;
  if (snapshots.value.length === 0) {
    filterState.version_id = "";
    filterOptions.value = null;
    overviewData.value = null;
    onlineData.value = null;
    memberStructData.value = null;
    memberAssetsData.value = null;
    if (activePage.value !== "data_center") {
      activePage.value = "data_center";
    }
    return;
  }

  const activeSnap = snapshots.value.find((v) => v.is_active) || snapshots.value[0];
  if (preferActive || !filterState.version_id || !snapshots.value.some((v) => v.version_id === filterState.version_id)) {
    filterState.version_id = activeSnap.version_id;
  }

  // R10.7: 并行拉取筛选候选与默认看板页，缩短首屏白屏时间
  const [fltRes] = await Promise.allSettled([
    api.getDashboardFilters(filterState.version_id || undefined),
    loadCurrentDashboardPage()
  ]);
  if (fltRes.status === "fulfilled") {
    filterOptions.value = fltRes.value;
  }
  dataSyncVersion.value += 1;
}

async function onLoggedIn(res: TokenResponse): Promise<void> {
  setStoredToken(res.access_token);
  user.value = res.user;
  activePage.value = "overview";
  multiMonthSelectedMonths.value = [];
  resetFilterState();
  resetVisitedPages();
  userSessionKey.value += 1;
  undoStack.value = [];
  activeHighlight.value = null;
  activeTopN.value = null;
  nlExplanation.value = "";
  nlParseMode.value = "";
  nlWarnings.value = [];
  nlError.value = "";
  batchDoneBanner.value = null;
  await bootstrapAuthenticatedSession(true);
}

function selectPage(page: PageKey): void {
  if (page !== activePage.value) {
    activeHighlight.value = null;
    activeTopN.value = null;
    nlExplanation.value = "";
    nlParseMode.value = "";
    nlWarnings.value = [];
    nlError.value = "";
  }
  activePage.value = page;
  filterState.sort_by = "";
  filterState.sort_asc = false;
  filterState.keyword = "";
  window.scrollTo(0, 0);
  if (page !== "data_center" && page !== "rules") {
    void loadCurrentDashboardPage();
  }
}

function updateFilter(patch: Partial<FilterState>): void {
  const versionChanged = patch.version_id !== undefined && patch.version_id !== filterState.version_id;
  Object.assign(filterState, patch);
  if (versionChanged) {
    void api
      .getDashboardFilters(filterState.version_id || undefined)
      .then((res) => {
        filterOptions.value = res;
      })
      .catch(() => {});
  }
  void loadCurrentDashboardPage();
}

function toggleDim(dim: "line" | "supervisor" | "brand" | "biz_type", key: string): void {
  updateFilter({ [dim]: filterState[dim] === key ? "" : key, sort_by: "" });
}

function toggleSort(col: string): void {
  const textDefaultAsc = col === "store_name" || col === "supervisor";
  if (filterState.sort_by !== col) {
    filterState.sort_by = col;
    filterState.sort_asc = textDefaultAsc;
  } else if (filterState.sort_asc === textDefaultAsc) {
    filterState.sort_asc = !textDefaultAsc;
  } else {
    filterState.sort_by = "";
    filterState.sort_asc = false;
  }
  void loadCurrentDashboardPage();
}

function resetSort(): void {
  if (!filterState.sort_by) return;
  filterState.sort_by = "";
  filterState.sort_asc = false;
  void loadCurrentDashboardPage();
}

function resetFilters(): void {
  filterState.line = "";
  filterState.supervisor = "";
  filterState.brand = "";
  filterState.biz_type = "";
  filterState.keyword = "";
  filterState.sort_by = "";
  filterState.sort_asc = false;
  filterState.hide_closed_zero = true;
  activeHighlight.value = null;
  activeTopN.value = null;
  undoStack.value = [];
  nlExplanation.value = "";
  nlParseMode.value = "";
  nlWarnings.value = [];
  nlError.value = "";
  void loadCurrentDashboardPage();
}

function pushUndoSnapshot(): void {
  if (!isDashboardPage.value) return;
  undoStack.value.push({
    page: activePage.value as DashboardPageKey,
    filters: { ...filterState },
    highlight: activeHighlight.value ? { ...activeHighlight.value } : null,
    topN: activeTopN.value,
    explanation: nlExplanation.value,
    parseMode: nlParseMode.value
  });
  if (undoStack.value.length > 10) {
    undoStack.value.shift();
  }
}

async function handleNlQuery(query: string): Promise<void> {
  if (!isDashboardPage.value) return;
  nlBusy.value = true;
  nlError.value = "";
  nlWarnings.value = [];
  try {
    const res = await api.parseNlViewPatch({
      query,
      current_page: currentDashPage.value,
      version_id: filterState.version_id || null
    });
    const p = res.patch;
    const prevPage = activePage.value as DashboardPageKey;
    const nextPage = res.effective_page;
    const shouldReset = Boolean(p.reset_filters || nextPage !== prevPage);

    const nextFilters: FilterState = shouldReset
      ? {
          version_id: filterState.version_id,
          line: "",
          supervisor: "",
          brand: "",
          biz_type: "",
          hide_closed_zero: true,
          keyword: "",
          sort_by: "",
          sort_asc: false
        }
      : { ...filterState };

    if (p.line !== null) nextFilters.line = p.line;
    if (p.supervisor !== null) nextFilters.supervisor = p.supervisor;
    if (p.brand !== null) nextFilters.brand = p.brand;
    if (p.biz_type !== null) nextFilters.biz_type = p.biz_type;
    if (p.hide_closed_zero !== null) nextFilters.hide_closed_zero = p.hide_closed_zero;
    if (p.keyword !== null) nextFilters.keyword = p.keyword;
    if (p.sort_by !== null) {
      nextFilters.sort_by = p.sort_by;
      nextFilters.sort_asc = Boolean(p.sort_asc);
    }

    const nextHighlight: ViewHighlightRule | null = shouldReset
      ? p.highlight
      : p.highlight !== null
        ? p.highlight
        : activeHighlight.value;
    const nextTopN: number | null = shouldReset
      ? p.top_n
      : p.top_n !== null
        ? p.top_n
        : activeTopN.value;

    const changed =
      nextPage !== prevPage ||
      JSON.stringify(nextFilters) !== JSON.stringify({ ...filterState }) ||
      JSON.stringify(nextHighlight) !== JSON.stringify(activeHighlight.value) ||
      nextTopN !== activeTopN.value;

    const isPureReset =
      Boolean(p.reset_filters) &&
      p.line === null &&
      p.supervisor === null &&
      p.brand === null &&
      p.biz_type === null &&
      p.keyword === null &&
      p.sort_by === null &&
      p.highlight === null &&
      p.top_n === null;

    if (changed) {
      if (isPureReset) {
        undoStack.value = [];
      } else {
        pushUndoSnapshot();
      }
      activePage.value = nextPage;
      Object.assign(filterState, nextFilters);
      activeHighlight.value = nextHighlight;
      activeTopN.value = nextTopN;
      await loadCurrentDashboardPage();
    } else if (isPureReset) {
      undoStack.value = [];
    }
    nlParseMode.value = res.parse_mode || "";
    nlExplanation.value = res.explanation || (changed ? "已更新分析视角。" : "未识别到视角变化，保持当前状态。");
    nlWarnings.value = res.warnings || [];
  } catch (err) {
    nlError.value = err instanceof ApiError ? err.message : "解析自然语言视角失败，请稍后重试";
  } finally {
    nlBusy.value = false;
  }
}

function handleUndoView(): void {
  const prev = undoStack.value.pop();
  if (!prev) return;
  activePage.value = prev.page;
  Object.assign(filterState, prev.filters);
  activeHighlight.value = prev.highlight;
  activeTopN.value = prev.topN;
  nlExplanation.value = prev.explanation;
  nlParseMode.value = prev.parseMode;
  nlWarnings.value = [];
  nlError.value = "";
  void loadCurrentDashboardPage();
}

function handleApplySavedView(view: SavedViewRecord): void {
  pushUndoSnapshot();
  const s = view.view_spec;
  activePage.value = view.page_key;
  filterState.line = s.line || "";
  filterState.supervisor = s.supervisor || "";
  filterState.brand = s.brand || "";
  filterState.biz_type = s.biz_type || "";
  filterState.hide_closed_zero = s.hide_closed_zero ?? true;
  filterState.keyword = s.keyword || "";
  filterState.sort_by = s.sort_by || "";
  filterState.sort_asc = Boolean(s.sort_asc);
  activeHighlight.value = s.highlight || null;
  activeTopN.value = s.top_n || null;
  nlExplanation.value = `已切换至常用视角「${view.name}」`;
  nlParseMode.value = "";
  nlWarnings.value = [];
  nlError.value = "";
  void loadCurrentDashboardPage();
}

function openSavedViewsModal(mode: "list" | "save"): void {
  savedViewsModalMode.value = mode;
  savedViewsModalOpen.value = true;
  void loadSavedViews();
}

async function handleExportXlsx(): Promise<void> {
  if (!isDashboardPage.value) return;
  exporting.value = true;
  try {
    await api.exportDashboardXlsx(activePage.value as DashboardPageKey, { ...filterState });
  } catch (err) {
    pageError.value = err instanceof ApiError ? err.message : "导出 Excel 失败";
  } finally {
    exporting.value = false;
  }
}

watch(themeId, (val) => applyThemeToDom(val));

onMounted(async () => {
  const tok = getStoredToken();
  if (tok) {
    const [healthRes, meRes] = await Promise.allSettled([api.health(), api.getMe()]);
    if (healthRes.status === "fulfilled" && healthRes.value.version) {
      appVersion.value = healthRes.value.version;
    }
    if (meRes.status === "fulfilled") {
      user.value = meRes.value;
      await bootstrapAuthenticatedSession(false);
    } else {
      setStoredToken("");
      user.value = null;
    }
  } else {
    try {
      const h = await api.health();
      if (h.version) appVersion.value = h.version;
    } catch {
      // ignore
    }
  }
  booting.value = false;
});

onBeforeUnmount(() => {
  stopBatchSyncPolling();
});
</script>

<template>
  <div v-if="booting" class="empty-state" style="padding-top: 22vh">正在加载零售经营看板...</div>

  <LoginView v-else-if="!user" :app-version="appVersion" @logged-in="onLoggedIn" />

  <template v-else>
    <AppHeader
      :active-page="activePage"
      :theme-id="themeId"
      :user="user"
      :app-version="appVersion"
      :batch-sync-status="batchSyncStatus"
      @select-page="selectPage"
      @select-theme="selectTheme"
      @open-caliber="caliberOpen = true"
      @open-model-config="modelConfigOpen = true"
      @open-user-access="userAccessOpen = true"
      @open-change-password="changePasswordOpen = true"
      @open-batch-sync="handleOpenBatchSyncFromHeader"
      @logout="handleLogout"
    />

    <main :key="userSessionKey" class="main-wrap">
      <div
        v-if="batchDoneBanner"
        class="banner"
        :class="batchDoneBanner.kind"
        style="display: flex; justify-content: space-between; align-items: center; gap: 10px"
      >
        <span>{{ batchDoneBanner.text }}</span>
        <button
          type="button"
          class="btn"
          style="height: 24px; padding: 0 8px; font-size: 12px"
          @click="batchDoneBanner = null"
        >
          关闭
        </button>
      </div>

      <DataCenterView
        v-if="visitedPages.data_center"
        v-show="activePage === 'data_center'"
        :user="user"
        :snapshots="snapshots"
        :active="activePage === 'data_center'"
        :data-sync-version="dataSyncVersion"
        :batch-sync-status="batchSyncStatus"
        :open-batch-nonce="openBatchModalNonce"
        @refresh-all="refreshAll(true)"
        @batch-sync-started="handleBatchSyncStarted"
        @back-dashboard="selectPage('overview')"
        @open-caliber="caliberOpen = true"
      />

      <RuleWorkbenchView
        v-if="visitedPages.rules"
        v-show="activePage === 'rules'"
        :user="user"
        :version-id="filterState.version_id"
        @rules-applied="refreshAll(false)"
        @back-dashboard="selectPage('overview')"
      />

      <div v-show="activePage !== 'data_center' && activePage !== 'rules'">
        <GlobalFilterBar
          :title="activeHeaderTitle"
          :filter-state="filterState"
          :options="filterOptions"
          :snapshots="snapshots"
          :matched-store-count="matchedStoreCount"
          :hide-version-select="activePage === 'multi_month'"
          :period-override="activePage === 'multi_month' ? multiMonthPeriodLabel : ''"
          @update-filter="updateFilter"
          @reset="resetFilters"
        />

        <NlViewBar
          v-if="isDashboardPage && snapshots.length > 0"
          :current-page="currentDashPage"
          :busy="nlBusy"
          :can-undo="undoStack.length > 0"
          :saved-view-count="savedViews.length"
          :active-explanation="nlExplanation"
          :parse-mode="nlParseMode"
          :active-warnings="nlWarnings"
          :active-error="nlError"
          :active-highlight="activeHighlight"
          :highlight-hit-count="highlightHitCount"
          :visible-highlight-hit-count="visibleHighlightHitCount"
          :active-top-n="activeTopN"
          @submit-query="handleNlQuery"
          @undo="handleUndoView"
          @open-save="openSavedViewsModal('save')"
          @open-saved-views="openSavedViewsModal('list')"
          @clear-highlight="activeHighlight = null"
          @clear-top-n="activeTopN = null"
          @clear-banner="
            nlExplanation = '';
            nlParseMode = '';
          "
        />

        <div v-if="pageError" class="banner err">{{ pageError }}</div>

        <div v-if="snapshots.length === 0" class="box empty-state">
          <h3 style="margin-top: 0">当前尚无可用数据快照</h3>
          <p>请前往「数据管理」一键同步行者采集（WebOperon）24 表或手动上传 ZIP/Excel 报表。</p>
          <button type="button" class="btn primary" @click="selectPage('data_center')">进入数据管理中心</button>
        </div>

        <template v-else>
          <MultiMonthTrendPage
            v-if="visitedPages.multi_month"
            v-show="activePage === 'multi_month'"
            :filter-state="filterState"
            :theme="themePreset"
            :active="activePage === 'multi_month'"
            :data-sync-version="dataSyncVersion"
            @matched-count="(n) => (multiMonthMatchedCount = n)"
            @months-changed="(ms) => (multiMonthSelectedMonths = ms)"
            @open-caliber="caliberOpen = true"
          />

          <AiBriefView
            v-if="visitedPages.ai_brief"
            v-show="activePage === 'ai_brief'"
            :user="user"
            :filter-state="filterState"
            :active="activePage === 'ai_brief'"
            :model-config-version="modelConfigVersion"
            :data-sync-version="dataSyncVersion"
            @open-store="(s) => (activeStoreDrawer = s)"
            @open-rules="selectPage('rules')"
            @open-model-config="modelConfigOpen = true"
            @matched-count="(n) => (aiBriefMatchedCount = n)"
          />

          <div v-if="isDashboardPage && pageLoading && !activeDashboardHasData" class="box empty-state">
            正在加载经营数据...
          </div>

          <OverviewPage
            v-if="overviewData"
            v-show="activePage === 'overview'"
            :data="overviewData"
            :filter-state="filterState"
            :theme="themePreset"
            :thresholds="filterOptions?.rule.thresholds"
            :highlight-rule="activeHighlight"
            :top-n="activeTopN"
            :page-layout="currentPageLayout"
            :derived-columns="currentPageDerived"
            :exporting="exporting"
            @toggle-dim="toggleDim"
            @update-filter="updateFilter"
            @toggle-sort="toggleSort"
            @reset-sort="resetSort"
            @open-store="(s) => (activeStoreDrawer = s)"
            @open-caliber="caliberOpen = true"
            @open-column-config="columnConfigOpen = true"
            @export-xlsx="handleExportXlsx"
          />

          <OnlineSalesPage
            v-if="onlineData"
            v-show="activePage === 'online_sales'"
            :data="onlineData"
            :filter-state="filterState"
            :theme="themePreset"
            :thresholds="filterOptions?.rule.thresholds"
            :highlight-rule="activeHighlight"
            :top-n="activeTopN"
            :page-layout="currentPageLayout"
            :derived-columns="currentPageDerived"
            :exporting="exporting"
            @update-filter="updateFilter"
            @toggle-sort="toggleSort"
            @reset-sort="resetSort"
            @open-store="(s) => (activeStoreDrawer = s)"
            @open-caliber="caliberOpen = true"
            @open-column-config="columnConfigOpen = true"
            @export-xlsx="handleExportXlsx"
          />

          <MemberStructurePage
            v-if="memberStructData"
            v-show="activePage === 'member_structure'"
            :data="memberStructData"
            :filter-state="filterState"
            :theme="themePreset"
            :highlight-rule="activeHighlight"
            :top-n="activeTopN"
            :page-layout="currentPageLayout"
            :derived-columns="currentPageDerived"
            :exporting="exporting"
            @update-filter="updateFilter"
            @toggle-sort="toggleSort"
            @reset-sort="resetSort"
            @open-store="(s) => (activeStoreDrawer = s)"
            @open-caliber="caliberOpen = true"
            @open-column-config="columnConfigOpen = true"
            @export-xlsx="handleExportXlsx"
          />

          <MemberAssetsPage
            v-if="memberAssetsData"
            v-show="activePage === 'member_assets'"
            :data="memberAssetsData"
            :filter-state="filterState"
            :theme="themePreset"
            :highlight-rule="activeHighlight"
            :top-n="activeTopN"
            :page-layout="currentPageLayout"
            :derived-columns="currentPageDerived"
            :exporting="exporting"
            @update-filter="updateFilter"
            @toggle-sort="toggleSort"
            @reset-sort="resetSort"
            @open-store="(s) => (activeStoreDrawer = s)"
            @open-caliber="caliberOpen = true"
            @open-column-config="columnConfigOpen = true"
            @export-xlsx="handleExportXlsx"
          />
        </template>
      </div>
    </main>

    <StoreDetailDrawer
      :store-name="activeStoreDrawer"
      :version-id="filterState.version_id"
      :theme="themePreset"
      @close="activeStoreDrawer = null"
    />

    <CaliberModal :visible="caliberOpen" :options="filterOptions" @close="caliberOpen = false" />

    <ModelConfigModal
      :visible="modelConfigOpen"
      @close="modelConfigOpen = false"
      @updated="handleModelConfigUpdated"
    />

    <UserAccessModal
      v-if="user.role === 'ADMIN'"
      :visible="userAccessOpen"
      @close="userAccessOpen = false"
    />

    <ChangePasswordModal
      :visible="changePasswordOpen"
      :username="user.username"
      @close="changePasswordOpen = false"
    />

    <ColumnConfigModal
      :visible="columnConfigOpen"
      :page="currentDashPage"
      :version-id="filterState.version_id"
      :layout-payload="reportLayout"
      @close="columnConfigOpen = false"
      @updated="handleReportLayoutUpdated"
    />

    <SavedViewsModal
      :visible="savedViewsModalOpen"
      :mode="savedViewsModalMode"
      :user="user"
      :current-page="currentDashPage"
      :current-spec="currentSavedViewSpec"
      :views="savedViews"
      @close="savedViewsModalOpen = false"
      @apply-view="handleApplySavedView"
      @refresh-views="loadSavedViews"
    />
  </template>
</template>
