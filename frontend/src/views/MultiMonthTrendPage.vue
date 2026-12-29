<script setup lang="ts">
import { computed, ref, watch } from "vue";
import type { EChartsCoreOption } from "echarts";
import { api, ApiError } from "../api";
import type { ThemePreset } from "../themes";
import type { FilterState, MultiMonthTrendResponse } from "../types";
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
const data = ref<MultiMonthTrendResponse | null>(null);
const selectedMonths = ref<string[]>([]);
const knownAvailableMonths = ref<string[]>([]);
const pendingReload = ref(false);

async function loadTrend(syncSelection = false): Promise<void> {
  loading.value = true;
  errorMsg.value = "";
  try {
    const hadAllSelected =
      selectedMonths.value.length === 0 ||
      (knownAvailableMonths.value.length > 0 &&
        knownAvailableMonths.value.every((m) => selectedMonths.value.includes(m)));
    const reqMonths = syncSelection && hadAllSelected ? [] : selectedMonths.value;
    const res = await api.getMultiMonthTrend({ ...props.filterState }, reqMonths);
    const availList = (res.available_months || []).map((m) => m.month);
    const availSet = new Set(availList);
    knownAvailableMonths.value = availList;

    if (syncSelection && hadAllSelected) {
      selectedMonths.value = [...(res.meta.selected_months || availList)];
    } else if (selectedMonths.value.length === 0 && res.meta.selected_months.length > 0) {
      selectedMonths.value = [...res.meta.selected_months];
    } else if (selectedMonths.value.length > 0) {
      const pruned = selectedMonths.value.filter((m) => availSet.has(m));
      if (pruned.length !== selectedMonths.value.length) {
        selectedMonths.value = pruned.length > 0 ? pruned : [...(res.meta.selected_months || availList)];
      }
    }

    data.value = res;
    emit("matched-count", res.meta.matched_store_count);
    emit("months-changed", res.meta.selected_months || []);
  } catch (err) {
    errorMsg.value = err instanceof ApiError ? err.message : "加载多月历史趋势失败";
  } finally {
    loading.value = false;
  }
}

async function handleExportXlsx(): Promise<void> {
  if (!data.value) return;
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
    if (isNowActive && (pendingReload.value || !data.value)) {
      pendingReload.value = false;
      void loadTrend(true);
    }
  }
);

function toggleMonth(month: string): void {
  const cur = [...selectedMonths.value];
  if (cur.includes(month)) {
    if (cur.length <= 1) return; // 至少保留 1 个月份
    selectedMonths.value = cur.filter((m) => m !== month);
  } else {
    selectedMonths.value = [...cur, month].sort();
  }
  void loadTrend();
}

function selectAllMonths(): void {
  if (!data.value) return;
  selectedMonths.value = data.value.available_months.map((m) => m.month);
  void loadTrend();
}

function fmtSignedPp(val: number | null): string {
  if (val === null || val === undefined) return "—";
  const sign = val > 0 ? "+" : "";
  return `${sign}${val.toFixed(2)} 个百分点`;
}

const salesComboOption = computed<EChartsCoreOption>(() => {
  const pts = data.value?.series || [];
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
  const pts = data.value?.series || [];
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

    <div v-if="loading && !data" class="box empty-state">正在聚合跨月经营快照数据...</div>

    <template v-else-if="data">
      <!-- 单月基线友好提示 -->
      <div v-if="data.summary.is_single_month && data.summary.single_month_hint" class="banner">
        {{ data.summary.single_month_hint }}
      </div>

      <!-- 对比月份勾选条 -->
      <div class="box mm-picker">
        <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
          <b style="font-size: 13px">对比月份：</b>
          <label
            v-for="m in data.available_months"
            :key="m.month"
            class="mm-chip"
            :class="{ on: selectedMonths.includes(m.month) }"
            :title="`代表版本：${m.title || m.version_id}（${m.period_start}～${m.period_end}）`"
          >
            <input
              type="checkbox"
              :checked="selectedMonths.includes(m.month)"
              @change="toggleMonth(m.month)"
            />
            <span>{{ m.month }}</span>
            <small v-if="m.is_active">当前</small>
          </label>
          <button
            v-if="data.available_months.length > selectedMonths.length"
            type="button"
            class="btn"
            style="height: 26px; padding: 0 10px; font-size: 12px"
            @click="selectAllMonths"
          >
            全选月份
          </button>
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
            :disabled="exporting || loading || data.series.length === 0"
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
            <span>{{ data.summary.latest_month }}</span>
          </div>
          <div class="k-val">{{ fmtWan(data.summary.latest_sales_wan) }}<span class="k-unit">万元</span></div>
          <div class="k-sub">
            <span>
              月环比
              <b :class="yoyClass(data.summary.latest_sales_mom_pct)">
                {{ fmtSignedPct(data.summary.latest_sales_mom_pct) }}
              </b>
            </span>
            <span>
              同比
              <b :class="yoyClass(data.summary.latest_sales_yoy_pct)">
                {{ fmtSignedPct(data.summary.latest_sales_yoy_pct) }}
              </b>
            </span>
          </div>
        </div>

        <div class="box kpi">
          <div class="k-lbl">
            <span>最新月目标完成率</span>
            <span>{{ data.summary.latest_month }}</span>
          </div>
          <div class="k-val">{{ fmtPct(data.summary.latest_completion_rate_pct) }}</div>
          <div class="k-sub">
            <span>
              较上月
              <b :class="yoyClass(data.summary.latest_completion_mom_pp)">
                {{ fmtSignedPp(data.summary.latest_completion_mom_pp) }}
              </b>
            </span>
          </div>
        </div>

        <div class="box kpi">
          <div class="k-lbl">
            <span>最新月双商城业绩</span>
            <span>占总业绩 {{ fmtPct(data.summary.latest_mall_share_pct) }}</span>
          </div>
          <div class="k-val">{{ fmtWan(data.summary.latest_mall_wan) }}<span class="k-unit">万元</span></div>
          <div class="k-sub">
            <span>
              月环比
              <b :class="yoyClass(data.summary.latest_mall_mom_pct)">
                {{ fmtSignedPct(data.summary.latest_mall_mom_pct) }}
              </b>
            </span>
          </div>
        </div>

        <div class="box kpi">
          <div class="k-lbl">
            <span>已选月份累计销售</span>
            <span class="pill">共 {{ data.summary.month_count }} 个月</span>
          </div>
          <div class="k-val">{{ fmtWan(data.summary.cumulative_sales_wan) }}<span class="k-unit">万元</span></div>
          <div class="k-sub">
            <span>月均达成 <b>{{ fmtWan(data.summary.avg_monthly_sales_wan) }} 万元</b></span>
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
          <h2>月度经营对比明细表 <span class="pill">{{ data.series.length }} 个月</span></h2>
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
              <tr v-for="row in data.series" :key="row.month">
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
          <span>{{ data.caliber_notes[0] }}</span>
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
}

.mm-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 10px;
  border-radius: 999px;
  border: 1px solid var(--line);
  background: var(--panel);
  font-size: 12.5px;
  cursor: pointer;
}

.mm-chip.on {
  background: var(--tint);
  border-color: var(--accent);
  color: var(--accent);
  font-weight: 600;
}

.mm-chip small {
  font-size: 10.5px;
  opacity: 0.8;
}
</style>
