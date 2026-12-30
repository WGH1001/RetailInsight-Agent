<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import type { EChartsCoreOption } from "echarts";
import { api, ApiError } from "../api";
import type { ThemePreset } from "../themes";
import type { FilterState, MultiMonthOption, MultiMonthPoint, MultiMonthTrendResponse } from "../types";
import { fmtNum, fmtPct, fmtSignedPct, fmtWan, yoyClass } from "../utils/format";
import EChartBox from "../components/EChartBox.vue";

const props = defineProps<{
  filterState: FilterState;
  theme: ThemePreset;
  active?: boolean;
  dataSyncVersion?: number;
}>();

const emit = defineEmits<{
  (e: "matched-count", count: number): void;
  (e: "months-changed", months: string[]): void;
  (e: "open-caliber"): void;
}>();

const loading = ref(false);
const exporting = ref(false);
const errorMsg = ref("");
const rawData = ref<MultiMonthTrendResponse | null>(null);
const selectedMonths = ref<string[]>([]);
const knownAvailableMonths = ref<string[]>([]);
const pendingReload = ref(false);

// R10.7: Excel / WPS 风格竖排筛选弹层（草稿态勾选 + 搜索过滤 + 确定生效）
const dropdownOpen = ref(false);
const draftSelectedMonths = ref<string[]>([]);
const monthSearchQuery = ref("");
const pickerWrapRef = ref<HTMLDivElement | null>(null);

function isNextCalendarMonth(prevYm: string, currYm: string): boolean {
  if (!prevYm || !currYm || prevYm.length < 7 || currYm.length < 7) return false;
  const py = Number(prevYm.slice(0, 4));
  const pm = Number(prevYm.slice(5, 7));
  const cy = Number(currYm.slice(0, 4));
  const cm = Number(currYm.slice(5, 7));
  if (!Number.isFinite(py) || !Number.isFinite(pm) || !Number.isFinite(cy) || !Number.isFinite(cm)) return false;
  return (cy === py && cm === pm + 1) || (cy === py + 1 && pm === 12 && cm === 1);
}

function sameMonthSet(a: string[], b: string[]): boolean {
  if (a.length !== b.length) return false;
  const setB = new Set(b);
  return a.every((m) => setB.has(m));
}

const availableMonths = computed<MultiMonthOption[]>(() => rawData.value?.available_months || []);
const availableMonthKeys = computed<string[]>(() => availableMonths.value.map((m) => m.month));

interface YearMonthGroup {
  year: string;
  months: MultiMonthOption[];
  selectedCount: number;
  allSelected: boolean;
  someSelected: boolean;
}

const draftSet = computed<Set<string>>(() => new Set(draftSelectedMonths.value));

const yearGroups = computed<YearMonthGroup[]>(() => {
  const byYear = new Map<string, MultiMonthOption[]>();
  const selSet = draftSet.value;
  for (const opt of availableMonths.value) {
    const yr = /^\d{4}/.test(opt.month) ? opt.month.slice(0, 4) : "其他";
    const list = byYear.get(yr);
    if (list) list.push(opt);
    else byYear.set(yr, [opt]);
  }
  return Array.from(byYear.entries())
    .sort((a, b) => b[0].localeCompare(a[0]))
    .map(([year, months]) => {
      const sorted = [...months].sort((x, y) => y.month.localeCompare(x.month));
      const selectedCount = sorted.filter((m) => selSet.has(m.month)).length;
      return {
        year,
        months: sorted,
        selectedCount,
        allSelected: sorted.length > 0 && selectedCount === sorted.length,
        someSelected: selectedCount > 0 && selectedCount < sorted.length
      };
    });
});

const filteredYearGroups = computed<YearMonthGroup[]>(() => {
  const kw = monthSearchQuery.value.trim().toLowerCase();
  if (!kw) return yearGroups.value;
  const selSet = draftSet.value;
  const out: YearMonthGroup[] = [];
  for (const grp of yearGroups.value) {
    const yrHit = grp.year.toLowerCase().includes(kw) || `${grp.year}年`.toLowerCase().includes(kw);
    const matched = yrHit
      ? grp.months
      : grp.months.filter((m) => {
          const period = formatPeriodShort(m.period_start, m.period_end).toLowerCase();
          return m.month.toLowerCase().includes(kw) || period.includes(kw);
        });
    if (!matched.length) continue;
    const selectedCount = matched.filter((m) => selSet.has(m.month)).length;
    out.push({
      year: grp.year,
      months: matched,
      selectedCount,
      allSelected: selectedCount === matched.length,
      someSelected: selectedCount > 0 && selectedCount < matched.length
    });
  }
  return out;
});

const visibleDraftMonthKeys = computed<string[]>(() =>
  filteredYearGroups.value.flatMap((g) => g.months.map((m) => m.month))
);

const allVisibleDraftSelected = computed<boolean>(
  () =>
    visibleDraftMonthKeys.value.length > 0 &&
    visibleDraftMonthKeys.value.every((m) => draftSet.value.has(m))
);

const someVisibleDraftSelected = computed<boolean>(
  () =>
    visibleDraftMonthKeys.value.some((m) => draftSet.value.has(m)) && !allVisibleDraftSelected.value
);

const latestYearKey = computed<string>(() => (yearGroups.value.length > 0 ? yearGroups.value[0].year : ""));

const presetMonths = computed(() => {
  const all = availableMonthKeys.value;
  const last3 = all.slice(-3);
  const last6 = all.slice(-6);
  const yr = latestYearKey.value;
  const fullYear = yr ? all.filter((m) => m.startsWith(`${yr}-`)) : [...all];
  return { last3, last6, fullYear, all };
});

const activePresetKey = computed<"" | "3m" | "6m" | "year" | "all">(() => {
  const cur = selectedMonths.value;
  if (!cur.length) return "";
  if (yearGroups.value.length > 1 && sameMonthSet(cur, presetMonths.value.all)) return "all";
  if (sameMonthSet(cur, presetMonths.value.fullYear)) return "year";
  if (presetMonths.value.last6.length >= 4 && sameMonthSet(cur, presetMonths.value.last6)) return "6m";
  if (presetMonths.value.last3.length >= 1 && sameMonthSet(cur, presetMonths.value.last3)) return "3m";
  return "";
});

// R10.7: 前端纯本地即时裁剪与相邻月 MoM / 汇总重算（切换月份零网络等待）
const displaySeries = computed<MultiMonthPoint[]>(() => {
  const base = rawData.value?.series || [];
  if (!base.length) return [];
  const selSet = new Set(selectedMonths.value);
  const filtered = selSet.size > 0 ? base.filter((p) => selSet.has(p.month)) : [...base];
  return filtered.map((pt, idx) => {
    const prev = idx > 0 ? filtered[idx - 1] : null;
    const isAdj = prev !== null && isNextCalendarMonth(prev.month, pt.month);
    if (isAdj) {
      // rawData 拉取了全量可用月，相邻自然月直接复用后端 Decimal 精确 MoM，保证与后端零浮点偏差
      return { ...pt };
    }
    return {
      ...pt,
      sales_mom_pct: null,
      completion_mom_pp: null,
      mall_mom_pct: null,
      wecom_mom_pp: null,
      recharge_mom_pct: null,
      points_digestion_mom_pp: null
    };
  });
});

const displaySummary = computed(() => {
  const pts = displaySeries.value;
  const raw = rawData.value;
  if (!raw) return null;
  if (!pts.length) return raw.summary;
  const latest = pts[pts.length - 1];
  const prev = pts.length >= 2 ? pts[pts.length - 2] : null;
  const cumCents = pts.reduce((acc, p) => acc + Math.round((Number(p.sales_wan) || 0) * 100), 0);
  const cumWan = cumCents / 100;
  const avgWan = Number((cumWan / pts.length).toFixed(2));
  const isSingle = pts.length === 1;
  let singleHint = "";
  if (isSingle) {
    if ((raw.available_months?.length || 0) <= 1) {
      singleHint =
        raw.summary.single_month_hint ||
        `当前库内仅有 1 个月份快照（${latest.month}），已展示当月基线指标；后续同步更多月份快照后即可自动生成跨月环比趋势。`;
    } else {
      singleHint = `当前仅勾选了 1 个月份（${latest.month}），如需查看月环比趋势请在上方「对比月份」选择器中勾选多个月份。`;
    }
  }
  return {
    month_count: pts.length,
    is_single_month: isSingle,
    single_month_hint: singleHint,
    latest_month: latest.month,
    prev_month: prev ? prev.month : null,
    latest_sales_wan: latest.sales_wan,
    latest_sales_mom_pct: latest.sales_mom_pct,
    latest_sales_yoy_pct: latest.sales_yoy_pct,
    latest_completion_rate_pct: latest.completion_rate_pct,
    latest_completion_mom_pp: latest.completion_mom_pp,
    latest_mall_wan: latest.mall_sales_wan,
    latest_mall_mom_pct: latest.mall_mom_pct,
    latest_mall_share_pct: latest.mall_share_pct,
    cumulative_sales_wan: cumWan,
    avg_monthly_sales_wan: avgWan
  };
});

async function loadTrend(syncSelection = false): Promise<void> {
  loading.value = true;
  errorMsg.value = "";
  try {
    const hadAllSelected =
      selectedMonths.value.length === 0 ||
      (knownAvailableMonths.value.length > 0 &&
        knownAvailableMonths.value.every((m) => selectedMonths.value.includes(m)));
    // 一次性向后端获取当前全局筛选下的全部可用月聚合序列，后续增减月份全部纯前端即时计算
    const res = await api.getMultiMonthTrend({ ...props.filterState }, []);
    const availList = (res.available_months || []).map((m) => m.month);
    const availSet = new Set(availList);
    knownAvailableMonths.value = availList;

    if (syncSelection && hadAllSelected) {
      selectedMonths.value = [...availList];
    } else if (selectedMonths.value.length === 0 && availList.length > 0) {
      selectedMonths.value = [...availList];
    } else if (selectedMonths.value.length > 0) {
      const pruned = selectedMonths.value.filter((m) => availSet.has(m));
      selectedMonths.value = pruned.length > 0 ? pruned : [...availList];
    }

    rawData.value = res;
    emit("matched-count", res.meta.matched_store_count);
    emit("months-changed", [...selectedMonths.value]);
  } catch (err) {
    errorMsg.value = err instanceof ApiError ? err.message : "加载多月历史趋势失败";
  } finally {
    loading.value = false;
  }
}

async function handleExportXlsx(): Promise<void> {
  if (!rawData.value || displaySeries.value.length === 0) return;
  exporting.value = true;
  errorMsg.value = "";
  try {
    await api.exportMultiMonthTrendXlsx({ ...props.filterState }, selectedMonths.value);
  } catch (err) {
    errorMsg.value = err instanceof ApiError ? err.message : "导出多月历史趋势 Excel 失败";
  } finally {
    exporting.value = false;
  }
}

watch(
  selectedMonths,
  (ms) => {
    emit("months-changed", [...ms]);
  },
  { deep: true }
);

watch(
  () => [
    props.filterState.line,
    props.filterState.supervisor,
    props.filterState.brand,
    props.filterState.biz_type,
    props.filterState.hide_closed_zero
  ],
  () => {
    if (props.active === false) {
      pendingReload.value = true;
      return;
    }
    pendingReload.value = false;
    void loadTrend(false);
  },
  { immediate: true }
);

watch(
  () => props.dataSyncVersion,
  (nextV, prevV) => {
    if (nextV === undefined || nextV === prevV) return;
    if (props.active === false) {
      pendingReload.value = true;
      return;
    }
    pendingReload.value = false;
    void loadTrend(true);
  }
);

watch(
  () => props.active,
  (isNowActive) => {
    if (!isNowActive) {
      dropdownOpen.value = false;
      return;
    }
    if (pendingReload.value || !rawData.value) {
      pendingReload.value = false;
      void loadTrend(true);
    }
  }
);

function openDropdown(): void {
  draftSelectedMonths.value = [...selectedMonths.value];
  monthSearchQuery.value = "";
  dropdownOpen.value = true;
}

function cancelDropdown(): void {
  dropdownOpen.value = false;
  monthSearchQuery.value = "";
}

function toggleDropdown(): void {
  if (dropdownOpen.value) {
    cancelDropdown();
  } else {
    openDropdown();
  }
}

function applyPreset(kind: "3m" | "6m" | "year" | "all"): void {
  const p = presetMonths.value;
  if (kind === "3m" && p.last3.length) selectedMonths.value = [...p.last3];
  else if (kind === "6m" && p.last6.length) selectedMonths.value = [...p.last6];
  else if (kind === "year" && p.fullYear.length) selectedMonths.value = [...p.fullYear];
  else if (kind === "all" && p.all.length) selectedMonths.value = [...p.all];
  cancelDropdown();
}

function toggleDraftMonth(month: string): void {
  if (draftSet.value.has(month)) {
    draftSelectedMonths.value = draftSelectedMonths.value.filter((m) => m !== month);
  } else {
    draftSelectedMonths.value = [...draftSelectedMonths.value, month].sort();
  }
}

function toggleDraftYearGroup(group: YearMonthGroup): void {
  const groupKeys = group.months.map((m) => m.month);
  const groupSet = new Set(groupKeys);
  if (group.allSelected) {
    draftSelectedMonths.value = draftSelectedMonths.value.filter((m) => !groupSet.has(m));
  } else {
    const merged = new Set([...draftSelectedMonths.value, ...groupKeys]);
    draftSelectedMonths.value = Array.from(merged).sort();
  }
}

function toggleDraftSelectAll(): void {
  const visible = visibleDraftMonthKeys.value;
  if (!visible.length) return;
  if (allVisibleDraftSelected.value) {
    const visibleSet = new Set(visible);
    draftSelectedMonths.value = draftSelectedMonths.value.filter((m) => !visibleSet.has(m));
  } else {
    const merged = new Set([...draftSelectedMonths.value, ...visible]);
    draftSelectedMonths.value = Array.from(merged).sort();
  }
}

function invertDraftSelection(): void {
  const visible = visibleDraftMonthKeys.value;
  if (!visible.length) return;
  const next = new Set(draftSelectedMonths.value);
  for (const m of visible) {
    if (next.has(m)) next.delete(m);
    else next.add(m);
  }
  draftSelectedMonths.value = Array.from(next).sort();
}

function resetDraftToAll(): void {
  monthSearchQuery.value = "";
  draftSelectedMonths.value = [...availableMonthKeys.value];
}

function applyDraftSelection(): void {
  if (draftSelectedMonths.value.length === 0) return;
  selectedMonths.value = [...draftSelectedMonths.value].sort();
  cancelDropdown();
}

function formatPeriodShort(start: string | null | undefined, end: string | null | undefined): string {
  if (!start || !end || start.length < 10 || end.length < 10) return "";
  return `${start.slice(5, 10).replace("-", ".")}~${end.slice(5, 10).replace("-", ".")}`;
}

function onDocClick(ev: MouseEvent): void {
  if (!dropdownOpen.value) return;
  const target = ev.target as Node;
  if (pickerWrapRef.value?.contains(target)) return;
  cancelDropdown();
}

function onDocKeydown(ev: KeyboardEvent): void {
  if (ev.key === "Escape" && dropdownOpen.value) {
    cancelDropdown();
  }
}

onMounted(() => {
  document.addEventListener("click", onDocClick);
  document.addEventListener("keydown", onDocKeydown);
});

onBeforeUnmount(() => {
  document.removeEventListener("click", onDocClick);
  document.removeEventListener("keydown", onDocKeydown);
});

function fmtSignedPp(val: number | null): string {
  if (val === null || val === undefined) return "—";
  const sign = val > 0 ? "+" : "";
  return `${sign}${val.toFixed(2)} 个百分点`;
}

const salesComboOption = computed<EChartsCoreOption>(() => {
  const pts = displaySeries.value;
  const t = props.theme;
  return {
    tooltip: {
      trigger: "axis",
      backgroundColor: t.tooltipBg,
      borderWidth: 0,
      textStyle: { color: t.tooltipText, fontSize: 12 },
      formatter: (params: unknown) => {
        const list = Array.isArray(params) ? params : [];
        const idx = list[0]?.dataIndex ?? 0;
        const p = pts[idx];
        if (!p) return "";
        return [
          `<b>${p.month}（${p.period_start || ""} ～ ${p.period_end || ""}）</b>`,
          `全渠道达成：<b>${fmtWan(p.sales_wan)} 万元</b>（环比 ${fmtSignedPct(p.sales_mom_pct)} · 同比 ${fmtSignedPct(p.sales_yoy_pct)}）`,
          `销售目标：<b>${fmtWan(p.target_wan)} 万元</b> · 完成率 <b>${fmtPct(p.completion_rate_pct)}</b>`,
          `去年同期：<b>${fmtWan(p.prior_sales_wan)} 万元</b>`
        ].join("<br/>");
      }
    },
    legend: {
      left: "center",
      top: 0,
      textStyle: { color: t.axisText, fontSize: 12 },
      data: ["当期达成(万)", "去年同期(万)", "目标完成率(%)"]
    },
    grid: { left: 56, right: 56, top: 54, bottom: 28 },
    xAxis: {
      type: "category",
      data: pts.map((p) => p.month),
      axisLabel: { color: t.axisText, fontSize: 12 },
      axisLine: { lineStyle: { color: t.gridLine } }
    },
    yAxis: [
      {
        type: "value",
        name: "万元",
        nameGap: 12,
        nameTextStyle: { color: t.axisText, fontSize: 11.5 },
        axisLabel: { color: t.axisText, fontSize: 11.5 },
        splitLine: { lineStyle: { color: t.gridLine, type: "dashed" } }
      },
      {
        type: "value",
        name: "完成率%",
        nameGap: 12,
        nameTextStyle: { color: t.axisText, fontSize: 11.5 },
        axisLabel: { color: t.axisText, fontSize: 11.5, formatter: "{value}%" },
        splitLine: { show: false }
      }
    ],
    series: [
      {
        name: "当期达成(万)",
        type: "bar",
        barMaxWidth: 36,
        data: pts.map((p) => p.sales_wan),
        itemStyle: { color: t.primary, borderRadius: [6, 6, 0, 0] }
      },
      {
        name: "去年同期(万)",
        type: "bar",
        barMaxWidth: 28,
        data: pts.map((p) => p.prior_sales_wan),
        itemStyle: { color: t.priorLine, opacity: 0.6, borderRadius: [6, 6, 0, 0] }
      },
      {
        name: "目标完成率(%)",
        type: "line",
        yAxisIndex: 1,
        smooth: 0.2,
        symbol: "circle",
        symbolSize: 7,
        data: pts.map((p) => p.completion_rate_pct),
        itemStyle: { color: t.series[2] || t.deep },
        lineStyle: { width: 2.5, color: t.series[2] || t.deep }
      }
    ]
  };
});

const onlineAssetsOption = computed<EChartsCoreOption>(() => {
  const pts = displaySeries.value;
  const t = props.theme;
  return {
    tooltip: {
      trigger: "axis",
      backgroundColor: t.tooltipBg,
      borderWidth: 0,
      textStyle: { color: t.tooltipText, fontSize: 12 },
      formatter: (params: unknown) => {
        const list = Array.isArray(params) ? params : [];
        const idx = list[0]?.dataIndex ?? 0;
        const p = pts[idx];
        if (!p) return "";
        return [
          `<b>${p.month}（${p.period_start || ""} ～ ${p.period_end || ""}）</b>`,
          `双商城业绩：<b>${fmtWan(p.mall_sales_wan)} 万元</b>（环比 ${fmtSignedPct(p.mall_mom_pct)} · 占总业绩 ${fmtPct(p.mall_share_pct)}）`,
          `企微添加率：<b>${fmtPct(p.wecom_rate_pct)}</b>`,
          `积分消化率：<b>${fmtPct(p.points_digestion_rate_pct)}</b>`
        ].join("<br/>");
      }
    },
    legend: {
      left: "center",
      top: 0,
      textStyle: { color: t.axisText, fontSize: 12 },
      data: ["双商城业绩(万)", "企微添加率(%)", "积分消化率(%)"]
    },
    grid: { left: 54, right: 54, top: 54, bottom: 28 },
    xAxis: {
      type: "category",
      data: pts.map((p) => p.month),
      axisLabel: { color: t.axisText, fontSize: 12 },
      axisLine: { lineStyle: { color: t.gridLine } }
    },
    yAxis: [
      {
        type: "value",
        name: "万元",
        nameGap: 12,
        nameTextStyle: { color: t.axisText, fontSize: 11.5 },
        axisLabel: { color: t.axisText, fontSize: 11.5 },
        splitLine: { lineStyle: { color: t.gridLine, type: "dashed" } }
      },
      {
        type: "value",
        name: "%",
        nameGap: 12,
        nameTextStyle: { color: t.axisText, fontSize: 11.5 },
        axisLabel: { color: t.axisText, fontSize: 11.5, formatter: "{value}%" },
        splitLine: { show: false }
      }
    ],
    series: [
      {
        name: "双商城业绩(万)",
        type: "bar",
        barMaxWidth: 34,
        data: pts.map((p) => p.mall_sales_wan),
        itemStyle: { color: t.series[1] || t.primary, borderRadius: [6, 6, 0, 0] }
      },
      {
        name: "企微添加率(%)",
        type: "line",
        yAxisIndex: 1,
        smooth: 0.2,
        symbol: "circle",
        symbolSize: 6,
        data: pts.map((p) => p.wecom_rate_pct),
        itemStyle: { color: t.series[0] || t.primary },
        lineStyle: { width: 2.2, color: t.series[0] || t.primary }
      },
      {
        name: "积分消化率(%)",
        type: "line",
        yAxisIndex: 1,
        smooth: 0.2,
        symbol: "diamond",
        symbolSize: 7,
        data: pts.map((p) => p.points_digestion_rate_pct),
        itemStyle: { color: t.series[3] || t.deep },
        lineStyle: { width: 2.2, type: "dashed", color: t.series[3] || t.deep }
      }
    ]
  };
});
</script>

<template>
  <div>
    <div v-if="errorMsg" class="banner err">{{ errorMsg }}</div>

    <div v-if="loading && !rawData" class="box empty-state">正在聚合跨月经营快照数据...</div>

    <template v-else-if="rawData && displaySummary">
      <!-- 单月基线友好提示 -->
      <div v-if="displaySummary.is_single_month && displaySummary.single_month_hint" class="banner">
        {{ displaySummary.single_month_hint }}
      </div>

      <!-- R10.7 紧凑月份选择器：快捷胶囊 + 年份分组多选下拉 -->
      <div class="box mm-picker">
        <div class="mm-left">
          <div class="mm-presets" role="group" aria-label="快捷时间范围">
            <button
              type="button"
              class="mm-preset"
              :class="{ on: activePresetKey === '3m' }"
              :disabled="availableMonths.length === 0"
              @click="applyPreset('3m')"
            >
              近 3 月
            </button>
            <button
              type="button"
              class="mm-preset"
              :class="{ on: activePresetKey === '6m' }"
              :disabled="availableMonths.length === 0"
              @click="applyPreset('6m')"
            >
              近 6 月
            </button>
            <button
              type="button"
              class="mm-preset"
              :class="{ on: activePresetKey === 'year' }"
              :disabled="availableMonths.length === 0"
              :title="latestYearKey ? `选择 ${latestYearKey} 年全部可用月份` : '选择全年可用月份'"
              @click="applyPreset('year')"
            >
              全年
            </button>
            <button
              v-if="yearGroups.length > 1"
              type="button"
              class="mm-preset"
              :class="{ on: activePresetKey === 'all' }"
              @click="applyPreset('all')"
            >
              全部
            </button>
          </div>

          <div ref="pickerWrapRef" class="mm-drop-wrap">
            <button
              type="button"
              class="mm-drop-trigger"
              :class="{ open: dropdownOpen }"
              :aria-expanded="dropdownOpen"
              aria-haspopup="dialog"
              @click.stop="toggleDropdown"
            >
              <span>对比月份：已选 <b>{{ selectedMonths.length }}/{{ availableMonths.length }}</b> 个月</span>
              <span class="mm-caret" :class="{ flipped: dropdownOpen }">▼</span>
            </button>

            <div v-if="dropdownOpen" class="mm-popover" role="dialog" aria-label="筛选对比月份" @click.stop>
              <!-- 1. 顶部搜索栏 -->
              <div class="mm-pop-search">
                <input
                  v-model="monthSearchQuery"
                  type="text"
                  class="mm-search-input"
                  placeholder="搜索年份或月份（如 2026-05）"
                  aria-label="搜索年份或月份"
                />
                <button
                  v-if="monthSearchQuery"
                  type="button"
                  class="mm-search-clear"
                  aria-label="清空搜索"
                  @click="monthSearchQuery = ''"
                >
                  ×
                </button>
              </div>

              <!-- 2. 中部等高竖排滚动列表 -->
              <div class="mm-pop-list">
                <div v-if="filteredYearGroups.length === 0" class="mm-pop-empty">
                  未找到匹配「{{ monthSearchQuery }}」的月份
                </div>

                <div v-for="grp in filteredYearGroups" :key="grp.year" class="mm-yr-block">
                  <label class="mm-yr-row">
                    <span class="mm-row-left">
                      <input
                        type="checkbox"
                        :checked="grp.allSelected"
                        :indeterminate.prop="grp.someSelected"
                        @change="toggleDraftYearGroup(grp)"
                      />
                      <b>{{ grp.year }} 年</b>
                    </span>
                    <span class="mm-yr-cnt">{{ grp.selectedCount }}/{{ grp.months.length }}</span>
                  </label>

                  <label
                    v-for="m in grp.months"
                    :key="m.month"
                    class="mm-month-row"
                    :class="{ on: draftSet.has(m.month) }"
                    :title="`代表版本：${m.title || m.version_id}（${m.period_start}～${m.period_end}）`"
                  >
                    <span class="mm-row-left">
                      <input
                        type="checkbox"
                        :checked="draftSet.has(m.month)"
                        @change="toggleDraftMonth(m.month)"
                      />
                      <span class="mm-month-txt">{{ m.month }}</span>
                    </span>
                    <span class="mm-row-right">
                      <span v-if="formatPeriodShort(m.period_start, m.period_end)" class="mm-period-txt">
                        {{ formatPeriodShort(m.period_start, m.period_end) }}
                      </span>
                      <span v-if="m.is_active" class="mm-cur-badge">当前</span>
                    </span>
                  </label>
                </div>
              </div>

              <!-- 3. 底部操作栏（Excel 风格：全选/全不选 + 反选 + 重置/取消/确定） -->
              <div class="mm-pop-foot">
                <div class="mm-foot-top">
                  <label class="mm-all-chk">
                    <input
                      type="checkbox"
                      :checked="allVisibleDraftSelected"
                      :indeterminate.prop="someVisibleDraftSelected"
                      :disabled="visibleDraftMonthKeys.length === 0"
                      @change="toggleDraftSelectAll"
                    />
                    <span>全选</span>
                  </label>
                  <span class="mm-foot-cnt">已选 {{ draftSelectedMonths.length }}/{{ availableMonths.length }}</span>
                  <button
                    type="button"
                    class="mm-link-btn mm-invert-btn"
                    :disabled="visibleDraftMonthKeys.length === 0"
                    @click="invertDraftSelection"
                  >
                    反选
                  </button>
                </div>
                <div class="mm-foot-bot">
                  <span v-if="draftSelectedMonths.length === 0" class="mm-zero-tip">请至少选择 1 个月份</span>
                  <button v-else type="button" class="mm-link-btn" @click="resetDraftToAll">重置</button>
                  <div class="mm-foot-btns">
                    <button type="button" class="btn mm-foot-btn" @click="cancelDropdown">取消</button>
                    <button
                      type="button"
                      class="btn primary mm-foot-btn"
                      :disabled="draftSelectedMonths.length === 0"
                      @click="applyDraftSelection"
                    >
                      确定
                    </button>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>

        <div style="display: flex; align-items: center; gap: 8px">
          <button
            type="button"
            class="btn"
            style="height: 28px; padding: 0 10px; font-size: 12px"
            :disabled="loading"
            @click="loadTrend(true)"
          >
            {{ loading ? "刷新中..." : "刷新对比" }}
          </button>
          <button
            type="button"
            class="btn primary"
            style="height: 28px; padding: 0 10px; font-size: 12px"
            :disabled="exporting || loading || displaySeries.length === 0"
            @click="handleExportXlsx"
          >
            {{ exporting ? "导出中..." : "导出 Excel" }}
          </button>
        </div>
      </div>

      <!-- 顶部 4 张汇总卡 -->
      <div class="kpis k4">
        <div class="box kpi hero">
          <div class="k-lbl">
            <span>最新月销售达成</span>
            <span>{{ displaySummary.latest_month }}</span>
          </div>
          <div class="k-val">{{ fmtWan(displaySummary.latest_sales_wan) }}<span class="k-unit">万元</span></div>
          <div class="k-sub">
            <span>
              月环比
              <b :class="yoyClass(displaySummary.latest_sales_mom_pct)">
                {{ fmtSignedPct(displaySummary.latest_sales_mom_pct) }}
              </b>
            </span>
            <span>
              同比
              <b :class="yoyClass(displaySummary.latest_sales_yoy_pct)">
                {{ fmtSignedPct(displaySummary.latest_sales_yoy_pct) }}
              </b>
            </span>
          </div>
        </div>

        <div class="box kpi">
          <div class="k-lbl">
            <span>最新月目标完成率</span>
            <span>{{ displaySummary.latest_month }}</span>
          </div>
          <div class="k-val">{{ fmtPct(displaySummary.latest_completion_rate_pct) }}</div>
          <div class="k-sub">
            <span>
              较上月
              <b :class="yoyClass(displaySummary.latest_completion_mom_pp)">
                {{ fmtSignedPp(displaySummary.latest_completion_mom_pp) }}
              </b>
            </span>
          </div>
        </div>

        <div class="box kpi">
          <div class="k-lbl">
            <span>最新月双商城业绩</span>
            <span>占总业绩 {{ fmtPct(displaySummary.latest_mall_share_pct) }}</span>
          </div>
          <div class="k-val">{{ fmtWan(displaySummary.latest_mall_wan) }}<span class="k-unit">万元</span></div>
          <div class="k-sub">
            <span>
              月环比
              <b :class="yoyClass(displaySummary.latest_mall_mom_pct)">
                {{ fmtSignedPct(displaySummary.latest_mall_mom_pct) }}
              </b>
            </span>
          </div>
        </div>

        <div class="box kpi">
          <div class="k-lbl">
            <span>已选月份累计销售</span>
            <span class="pill">共 {{ displaySummary.month_count }} 个月</span>
          </div>
          <div class="k-val">{{ fmtWan(displaySummary.cumulative_sales_wan) }}<span class="k-unit">万元</span></div>
          <div class="k-sub">
            <span>月均达成 <b>{{ fmtWan(displaySummary.avg_monthly_sales_wan) }} 万元</b></span>
          </div>
        </div>
      </div>

      <!-- 双图表区 -->
      <div class="two-col eq">
        <div class="box">
          <div class="card-h">
            <h2>月度销售达成与完成率趋势</h2>
            <small>当期达成 vs 去年同期 · 右轴完成率</small>
          </div>
          <div class="chart-body">
            <EChartBox :option="salesComboOption" height="270px" />
          </div>
        </div>

        <div class="box">
          <div class="card-h">
            <h2>双商城业绩与会员运营效率趋势</h2>
            <small>双商城达成 · 企微添加率 · 积分消化率</small>
          </div>
          <div class="chart-body">
            <EChartBox :option="onlineAssetsOption" height="270px" />
          </div>
        </div>
      </div>

      <!-- 月度对比明细表 -->
      <div class="box tbl-box">
        <div class="card-h">
          <h2>月度经营对比明细表 <span class="pill">{{ displaySeries.length }} 个月</span></h2>
          <small>所有比率均为当月门店聚合后现算，支持顶栏筛选与运营负责人权限隔离</small>
        </div>
        <div class="scroll">
          <table>
            <thead>
              <tr>
                <th>月份</th>
                <th>统计周期</th>
                <th>全渠道达成 / 万</th>
                <th>月环比</th>
                <th>去年同比</th>
                <th>完成率</th>
                <th>双商城 / 万</th>
                <th>双商城环比</th>
                <th>企微添加率</th>
                <th>任务执行率</th>
                <th>邀约维护率</th>
                <th>全量会员</th>
                <th>储值充值 / 万</th>
                <th>积分消化率</th>
                <th>券带动 / 万</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="row in displaySeries" :key="row.month">
                <td><b>{{ row.month }}</b></td>
                <td style="font-size: 12px; color: var(--muted)">
                  {{ row.period_start && row.period_end ? `${row.period_start.slice(5)}~${row.period_end.slice(5)}` : "—" }}
                </td>
                <td><b>{{ fmtWan(row.sales_wan) }}</b></td>
                <td><span :class="yoyClass(row.sales_mom_pct)">{{ fmtSignedPct(row.sales_mom_pct) }}</span></td>
                <td><span :class="yoyClass(row.sales_yoy_pct)">{{ fmtSignedPct(row.sales_yoy_pct) }}</span></td>
                <td><b>{{ fmtPct(row.completion_rate_pct) }}</b></td>
                <td>{{ fmtWan(row.mall_sales_wan) }}</td>
                <td><span :class="yoyClass(row.mall_mom_pct)">{{ fmtSignedPct(row.mall_mom_pct) }}</span></td>
                <td>{{ fmtPct(row.wecom_rate_pct) }}</td>
                <td>{{ fmtPct(row.task_exec_rate_pct) }}</td>
                <td>{{ fmtPct(row.invite_rate_pct) }}</td>
                <td>{{ fmtNum(row.total_members) }}</td>
                <td>{{ fmtWan(row.recharge_wan) }}</td>
                <td>{{ fmtPct(row.points_digestion_rate_pct) }}</td>
                <td>{{ fmtWan(row.coupon_driven_sales_wan) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="foot-note">
          <span>{{ rawData.caliber_notes[0] }}</span>
          <button type="button" class="btn" @click="emit('open-caliber')">查看完整口径说明 ↗</button>
        </div>
      </div>
    </template>
  </div>
</template>

<style scoped>
.mm-picker {
  padding: 10px 14px;
  margin-bottom: 14px;
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  overflow: visible;
  position: relative;
  z-index: 25;
}

.mm-left {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.mm-presets {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}

.mm-preset {
  height: 28px;
  padding: 0 11px;
  border-radius: 999px;
  border: 1px solid var(--line);
  background: var(--panel);
  color: var(--ink);
  font-size: 12.5px;
  cursor: pointer;
  transition: all 0.14s ease;
}

.mm-preset:hover:not(:disabled) {
  border-color: var(--accent);
  color: var(--accent);
}

.mm-preset.on {
  background: var(--tint);
  border-color: var(--accent);
  color: var(--accent);
  font-weight: 600;
}

.mm-drop-wrap {
  position: relative;
}

.mm-drop-trigger {
  height: 28px;
  padding: 0 11px;
  border-radius: 8px;
  border: 1px solid var(--line);
  background: var(--soft);
  color: var(--ink);
  font-size: 12.5px;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  cursor: pointer;
}

.mm-drop-trigger:hover,
.mm-drop-trigger.open {
  border-color: var(--accent);
  color: var(--accent);
  background: var(--tint);
}

.mm-caret {
  display: inline-block;
  line-height: 1;
  font-size: 10px;
  opacity: 0.78;
  transition: transform 0.15s ease;
}

.mm-caret.flipped {
  transform: rotate(180deg);
}

.mm-popover {
  position: absolute;
  left: 0;
  top: calc(100% + 6px);
  width: 296px;
  max-width: calc(100vw - 32px);
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: 10px;
  box-shadow: 0 14px 36px rgba(16, 39, 61, 0.18);
  z-index: 40;
  overflow: hidden;
}

.mm-pop-search {
  position: relative;
  padding: 8px 10px;
  background: var(--soft);
  border-bottom: 1px solid var(--line);
}

.mm-search-input {
  width: 100%;
  height: 30px;
  padding: 0 26px 0 9px;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: var(--panel);
  color: var(--ink);
  font-size: 12px;
  box-sizing: border-box;
}

.mm-search-input:focus {
  outline: none;
  border-color: var(--accent);
}

.mm-search-clear {
  position: absolute;
  right: 15px;
  top: 50%;
  transform: translateY(-50%);
  border: 0;
  background: transparent;
  color: var(--muted);
  font-size: 15px;
  line-height: 1;
  padding: 2px 4px;
  cursor: pointer;
}

.mm-search-clear:hover {
  color: var(--ink);
}

.mm-pop-list {
  max-height: 280px;
  overflow-y: auto;
  padding: 4px 0;
}

.mm-pop-empty {
  padding: 20px 12px;
  text-align: center;
  font-size: 12px;
  color: var(--muted);
}

.mm-yr-block + .mm-yr-block {
  border-top: 1px solid var(--line);
  margin-top: 2px;
  padding-top: 2px;
}

.mm-yr-row,
.mm-month-row {
  height: 32px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  white-space: nowrap;
  cursor: pointer;
  user-select: none;
  transition: background 0.12s ease;
}

.mm-yr-row {
  padding: 0 12px;
  font-size: 12.5px;
  color: var(--ink);
}

.mm-month-row {
  padding: 0 12px 0 28px;
  font-size: 12.5px;
  color: var(--ink);
}

.mm-yr-row:hover,
.mm-month-row:hover {
  background: var(--soft);
}

.mm-month-row.on {
  background: var(--tint);
  color: var(--accent);
}

.mm-row-left {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  min-width: 0;
}

.mm-row-left input[type="checkbox"],
.mm-all-chk input[type="checkbox"] {
  width: 14px;
  height: 14px;
  margin: 0;
  accent-color: var(--accent);
  cursor: pointer;
  flex-shrink: 0;
}

.mm-month-txt {
  font-variant-numeric: tabular-nums;
  font-weight: 500;
}

.mm-month-row.on .mm-month-txt {
  font-weight: 600;
}

.mm-yr-cnt {
  font-size: 11.5px;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
}

.mm-row-right {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

.mm-period-txt {
  font-size: 11.5px;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
}

.mm-cur-badge {
  font-size: 10.5px;
  line-height: 1;
  padding: 2px 5px;
  border-radius: 999px;
  background: var(--tint);
  border: 1px solid var(--accent);
  color: var(--accent);
  font-weight: 600;
}

.mm-pop-foot {
  border-top: 1px solid var(--line);
  background: var(--soft);
  padding: 8px 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.mm-foot-top {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
}

.mm-all-chk {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-weight: 600;
  color: var(--ink);
  cursor: pointer;
  user-select: none;
}

.mm-foot-cnt {
  color: var(--muted);
  font-size: 11.5px;
  font-variant-numeric: tabular-nums;
}

.mm-invert-btn {
  margin-left: auto;
}

.mm-foot-bot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.mm-zero-tip {
  font-size: 11.5px;
  color: #b91c1c;
}

.mm-foot-btns {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.mm-foot-btn {
  height: 26px;
  padding: 0 11px;
  font-size: 12px;
}

.mm-link-btn {
  border: 0;
  background: transparent;
  color: var(--accent);
  font-size: 12px;
  cursor: pointer;
  padding: 0;
}

.mm-link-btn:disabled {
  color: var(--muted);
  opacity: 0.5;
  cursor: not-allowed;
}
</style>
