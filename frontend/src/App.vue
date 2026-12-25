<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from "vue";
import { api, ApiError, getStoredToken, setStoredToken, setUnauthorizedHandler } from "./api";
import { applyThemeToDom, getThemePreset, isValidThemeId, loadSavedTheme, type ThemeId } from "./themes";
import type {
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
import ColumnConfigModal from "./components/ColumnConfigModal.vue";
import GlobalFilterBar from "./components/GlobalFilterBar.vue";
import LoginView from "./components/LoginView.vue";
import NlViewBar from "./components/NlViewBar.vue";
import SavedViewsModal from "./components/SavedViewsModal.vue";
import StoreDetailDrawer from "./components/StoreDetailDrawer.vue";
import DataCenterView from "./views/DataCenterView.vue";
import AiBriefView from "./views/AiBriefView.vue";
import MemberAssetsPage from "./views/MemberAssetsPage.vue";
import MemberStructurePage from "./views/MemberStructurePage.vue";
import OnlineSalesPage from "./views/OnlineSalesPage.vue";
import OverviewPage from "./views/OverviewPage.vue";
import RuleWorkbenchView from "./views/RuleWorkbenchView.vue";

const PAGE_TITLES: Record<DashboardPageKey | "ai_brief", string> = {
  overview: "区域经营数据概览",
  online_sales: "线上销售与运营执行",
  member_structure: "全量会员结构分析",
  member_assets: "会员资产与礼品核销",
  ai_brief: "经营简报与重点关注清单"
};

const appVersion = ref("0.1.0");
const themeId = ref<ThemeId>(loadSavedTheme());
const themePreset = computed(() => getThemePreset(themeId.value));
applyThemeToDom(themeId.value);

const booting = ref(true);
const user = ref<UserProfile | null>(null);
const activePage = ref<PageKey>("overview");
const caliberOpen = ref(false);
const activeStoreDrawer = ref<string | null>(null);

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

// R07: 自然语言视角 + 行高亮 + TopN + 撤销栈 + 常用视角
interface ViewUndoEntry {
  page: DashboardPageKey;
  filters: FilterState;
  highlight: ViewHighlightRule | null;
  topN: number | null;
  explanation: string;
}

const nlBusy = ref(false);
const nlExplanation = ref("");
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

function handleLogout(): void {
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
  undoStack.value = [];
  activeHighlight.value = null;
  activeTopN.value = null;
  nlExplanation.value = "";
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

async function loadSnapshotsAndFilters(): Promise<void> {
  const snapRes = await api.listSnapshots(50);
  snapshots.value = snapRes.versions;
  if (snapshots.value.length === 0) {
    filterOptions.value = null;
    overviewData.value = null;
    onlineData.value = null;
    memberStructData.value = null;
    memberAssetsData.value = null;
    return;
  }
  if (!filterState.version_id || !snapshots.value.some((v) => v.version_id === filterState.version_id)) {
    const act = snapshots.value.find((v) => v.is_active) || snapshots.value[0];
    filterState.version_id = act.version_id;
  }
  filterOptions.value = await api.getDashboardFilters(filterState.version_id || undefined);
}

async function loadCurrentDashboardPage(): Promise<void> {
  if (!user.value || activePage.value === "data_center" || activePage.value === "rules" || activePage.value === "ai_brief") return;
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

async function refreshAll(): Promise<void> {
  if (!user.value) return;
  pageError.value = "";
  try {
    await loadSnapshotsAndFilters();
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

async function onLoggedIn(res: TokenResponse): Promise<void> {
  setStoredToken(res.access_token);
  user.value = res.user;
  try {
    const pref = await api.getPreferences();
    if (isValidThemeId(pref.preferences?.theme)) {
      themeId.value = pref.preferences.theme;
      applyThemeToDom(themeId.value);
    }
  } catch {
    // keep local theme
  }
  await refreshAll();
}

function selectPage(page: PageKey): void {
  if (page !== activePage.value) {
    activeHighlight.value = null;
    activeTopN.value = null;
    nlExplanation.value = "";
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
  nlExplanation.value = "";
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
    explanation: nlExplanation.value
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

    if (changed) {
      pushUndoSnapshot();
      activePage.value = nextPage;
      Object.assign(filterState, nextFilters);
      activeHighlight.value = nextHighlight;
      activeTopN.value = nextTopN;
      await loadCurrentDashboardPage();
    }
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
  if (activePage.value === "data_center" || activePage.value === "rules" || activePage.value === "ai_brief") return;
  exporting.value = true;
  try {
    await api.exportDashboardXlsx(activePage.value, { ...filterState });
  } catch (err) {
    pageError.value = err instanceof ApiError ? err.message : "导出 Excel 失败";
  } finally {
    exporting.value = false;
  }
}

watch(themeId, (val) => applyThemeToDom(val));

onMounted(async () => {
  try {
    const h = await api.health();
    if (h.version) appVersion.value = h.version;
  } catch {
    // ignore
  }
  const tok = getStoredToken();
  if (tok) {
    try {
      user.value = await api.getMe();
      try {
        const pref = await api.getPreferences();
        if (isValidThemeId(pref.preferences?.theme)) {
          themeId.value = pref.preferences.theme;
          applyThemeToDom(themeId.value);
        }
      } catch {
        // ignore
      }
      await refreshAll();
    } catch {
      setStoredToken("");
      user.value = null;
    }
  }
  booting.value = false;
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
      @select-page="selectPage"
      @select-theme="selectTheme"
      @open-caliber="caliberOpen = true"
      @logout="handleLogout"
    />

    <main class="main-wrap">
      <DataCenterView
        v-if="activePage === 'data_center'"
        :user="user"
        :snapshots="snapshots"
        @refresh-all="refreshAll"
        @back-dashboard="selectPage('overview')"
        @open-caliber="caliberOpen = true"
      />

      <RuleWorkbenchView
        v-else-if="activePage === 'rules'"
        :user="user"
        :version-id="filterState.version_id"
        @rules-applied="refreshAll"
        @back-dashboard="selectPage('overview')"
      />

      <template v-else>
        <GlobalFilterBar
          :title="PAGE_TITLES[activePage]"
          :filter-state="filterState"
          :options="filterOptions"
          :snapshots="snapshots"
          :matched-store-count="matchedStoreCount"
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
          @clear-banner="nlExplanation = ''"
        />

        <div v-if="pageError" class="banner err">{{ pageError }}</div>

        <div v-if="snapshots.length === 0" class="box empty-state">
          <h3 style="margin-top: 0">当前尚无可用数据快照</h3>
          <p>请前往「数据管理」一键同步行者采集（WebOperon）24 表或手动上传 ZIP/Excel 报表。</p>
          <button type="button" class="btn primary" @click="selectPage('data_center')">进入数据管理中心</button>
        </div>

        <AiBriefView
          v-else-if="activePage === 'ai_brief'"
          :user="user"
          :filter-state="filterState"
          @open-store="(s) => (activeStoreDrawer = s)"
          @open-rules="selectPage('rules')"
          @matched-count="(n) => (aiBriefMatchedCount = n)"
        />

        <div v-else-if="pageLoading && !overviewData && !onlineData && !memberStructData && !memberAssetsData" class="box empty-state">
          正在加载经营数据...
        </div>

        <OverviewPage
          v-else-if="activePage === 'overview' && overviewData"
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
          v-else-if="activePage === 'online_sales' && onlineData"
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
          v-else-if="activePage === 'member_structure' && memberStructData"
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
          v-else-if="activePage === 'member_assets' && memberAssetsData"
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
    </main>

    <StoreDetailDrawer
      :store-name="activeStoreDrawer"
      :version-id="filterState.version_id"
      :theme="themePreset"
      @close="activeStoreDrawer = null"
    />

    <CaliberModal :visible="caliberOpen" :options="filterOptions" @close="caliberOpen = false" />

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
