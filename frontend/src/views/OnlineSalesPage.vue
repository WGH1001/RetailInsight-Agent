<script setup lang="ts">
import { computed } from "vue";
import type { EChartsCoreOption } from "echarts";
import type { ThemePreset } from "../themes";
import type {
  DerivedColumnSpec,
  FilterState,
  OnlineSalesResponse,
  PageReportLayout,
  RuleAlertThresholds,
  ViewHighlightRule
} from "../types";
import { clampPct, fmtNum, fmtPct, fmtSignedPct, fmtWan, rateBarColor, yoyClass } from "../utils/format";
import { applyTopN, rowHighlightClass } from "../utils/highlight";
import { formatDerivedCell, layoutCustomBadge, resolveVisibleColumns, type BuiltinColDef } from "../utils/tableLayout";
import EChartBox from "../components/EChartBox.vue";

const BUILTIN_COLS: BuiltinColDef[] = [
  { key: "store_name", label: "店铺" },
  { key: "supervisor", label: "运营负责人" },
  { key: "total_sales_wan", label: "总销售 / 万" },
  { key: "eeka_mall_sales_wan", label: "EEKA商城 件数 / 业绩(万)" },
  { key: "eeka_mall_share_pct", label: "占比总销售" },
  { key: "brand_mall_sales_wan", label: "品牌商城小程序 件数 / 业绩(万)" },
  { key: "brand_mall_share_pct", label: "占比总销售" },
  { key: "new_member_paid_cnt", label: "新增有消费" },
  { key: "wecom_added_cum_cnt", label: "企微添加(累计/期间)" },
  { key: "wecom_rate_pct", label: "添加率" },
  { key: "exec_target_cnt", label: "应执行" },
  { key: "exec_done_cnt", label: "已执行" },
  { key: "exec_rate_pct", label: "执行率" }
];

const props = defineProps<{
  data: OnlineSalesResponse;
  filterState: FilterState;
  theme: ThemePreset;
  thresholds?: RuleAlertThresholds | null;
  highlightRule?: ViewHighlightRule | null;
  topN?: number | null;
  pageLayout?: PageReportLayout | null;
  derivedColumns?: DerivedColumnSpec[] | null;
  exporting: boolean;
}>();

const visibleRows = computed(() => applyTopN(props.data.store_rows, props.topN));
const effectiveDerived = computed(() => props.derivedColumns || props.data.derived_columns || []);
const visibleCols = computed(() => resolveVisibleColumns(BUILTIN_COLS, props.pageLayout, effectiveDerived.value));
const customBadge = computed(() => layoutCustomBadge(props.pageLayout, effectiveDerived.value));

function taskBarColor(taskKey: string, ratePct: number | null): string {
  const warn = taskKey === "invite" ? Number(props.thresholds?.invite_warn_pct ?? 70) : Number(props.thresholds?.task_exec_warn_pct ?? 80);
  const good = Math.min(100, warn + 15);
  return rateBarColor(ratePct, good, warn);
}

const emit = defineEmits<{
  (e: "update-filter", patch: Partial<FilterState>): void;
  (e: "toggle-sort", col: string): void;
  (e: "reset-sort"): void;
  (e: "open-store", storeName: string): void;
  (e: "open-caliber"): void;
  (e: "open-column-config"): void;
  (e: "export-xlsx"): void;
}>();

const mallDonutOption = computed<EChartsCoreOption>(() => {
  const t = props.theme;
  const ch = props.data.mall_breakdown.channels;
  return {
    tooltip: {
      trigger: "item",
      backgroundColor: t.tooltipBg,
      borderWidth: 0,
      textStyle: { color: t.tooltipText, fontSize: 12 },
      formatter: "{b}：{c} 万元 ({d}%)"
    },
    series: [
      {
        type: "pie",
        radius: ["58%", "82%"],
        center: ["50%", "50%"],
        label: {
          show: true,
          position: "center",
          formatter: () => `{v|${fmtWan(props.data.kpis.mall_sales.total_wan)}万}\n{s|双商城总额}`,
          rich: {
            v: { fontSize: 18, fontWeight: 700, color: t.isDark ? "#e5eef9" : "#152e43", lineHeight: 24 },
            s: { fontSize: 11.5, color: t.axisText }
          }
        },
        labelLine: { show: false },
        data: ch.map((c, idx) => ({
          name: c.label,
          value: Math.max(0, c.sales_wan),
          itemStyle: { color: t.series[idx % t.series.length] }
        }))
      }
    ]
  };
});

function sortArrow(col: string): string {
  if (props.filterState.sort_by !== col) return "";
  return props.filterState.sort_asc ? " ↑" : " ↓";
}
</script>

<template>
  <div>
    <!-- 顶部 4 张 KPI 卡 -->
    <div class="kpis k4">
      <div class="box kpi hero">
        <div class="k-lbl">
          <span>商城销售额</span>
          <span>累计 {{ fmtNum(props.data.kpis.mall_sales.total_qty) }} 件</span>
        </div>
        <div class="k-val">{{ fmtWan(props.data.kpis.mall_sales.total_wan) }}<span class="k-unit">万元</span></div>
        <div class="k-sub">
          <span>占总业绩 <b>{{ fmtPct(props.data.kpis.mall_sales.share_of_total_sales_pct) }}</b></span>
          <span>
            同比
            <span :class="yoyClass(props.data.kpis.mall_sales.yoy_pct)">
              {{ fmtSignedPct(props.data.kpis.mall_sales.yoy_pct) }}
            </span>
          </span>
        </div>
      </div>

      <div class="box kpi">
        <div class="k-lbl">
          <span>企微添加率（{{ props.data.kpis.wecom.active_mode === "period_new" ? "期间新加" : "累计已加" }}）</span>
          <span class="pill">
            {{
              props.data.kpis.wecom.active_mode === "period_new"
                ? `累计 ${fmtPct(props.data.kpis.wecom.cumulative_rate_pct)}`
                : `期间 ${fmtPct(props.data.kpis.wecom.period_rate_pct)}`
            }}
          </span>
        </div>
        <div class="k-val">{{ fmtPct(props.data.kpis.wecom.active_rate_pct) }}</div>
        <div class="k-sub">
          <span>新增有消费 <b>{{ fmtNum(props.data.kpis.wecom.new_member_paid_cnt) }}</b></span>
          <span>
            {{ props.data.kpis.wecom.active_mode === "period_new" ? "期间未添加" : "未添加" }}
            <b>
              {{
                fmtNum(
                  props.data.kpis.wecom.active_mode === "period_new"
                    ? props.data.kpis.wecom.unadded_period_cnt
                    : props.data.kpis.wecom.unadded_cum_cnt
                )
              }}
            </b>
          </span>
        </div>
      </div>

      <div class="box kpi">
        <div class="k-lbl"><span>任务执行率（朋友圈+群发）</span></div>
        <div class="k-val">{{ fmtPct(props.data.kpis.task_exec.rate_pct) }}</div>
        <div class="k-sub">
          <span>已执行 <b>{{ fmtNum(props.data.kpis.task_exec.done_cnt) }}</b></span>
          <span>待执行 <b>{{ fmtNum(props.data.kpis.task_exec.pending_cnt) }}</b></span>
        </div>
      </div>

      <div class="box kpi">
        <div class="k-lbl">
          <span>邀约维护率</span>
          <span class="pill">{{ props.data.kpis.invite_maintenance.task_scope_label }}</span>
        </div>
        <div class="k-val">{{ fmtPct(props.data.kpis.invite_maintenance.rate_pct) }}</div>
        <div class="k-sub">
          <span>已维护 <b>{{ fmtNum(props.data.kpis.invite_maintenance.done_cnt) }}</b></span>
          <span>未维护 <b>{{ fmtNum(props.data.kpis.invite_maintenance.pending_cnt) }}</b></span>
        </div>
      </div>
    </div>

    <!-- 中部双栏：双商城业绩构成 + 任务执行进度 -->
    <div class="two-col">
      <div class="box">
        <div class="card-h">
          <h2>商城业绩构成</h2>
          <small>
            总额 {{ fmtWan(props.data.kpis.mall_sales.total_wan) }} 万元 ·
            占总销售 {{ fmtPct(props.data.kpis.mall_sales.share_of_total_sales_pct) }}
          </small>
        </div>
        <div class="chart-body donut-wrap">
          <div style="width: 180px; flex: none">
            <EChartBox :option="mallDonutOption" height="175px" />
          </div>
          <div style="flex: 1; overflow-x: auto">
            <table>
              <thead>
                <tr>
                  <th>渠道</th>
                  <th>件数</th>
                  <th>销售额 / 万</th>
                  <th>商城占比</th>
                  <th>占总销售</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(c, idx) in props.data.mall_breakdown.channels" :key="c.key">
                  <td>
                    <i class="dot" :style="{ background: props.theme.series[idx % props.theme.series.length], marginRight: '6px' }" />
                    {{ c.label }}
                  </td>
                  <td>{{ fmtNum(c.qty) }}</td>
                  <td><b>{{ fmtWan(c.sales_wan) }}</b></td>
                  <td>{{ fmtPct(c.mall_share_pct) }}</td>
                  <td>{{ fmtPct(c.total_sales_share_pct) }}</td>
                </tr>
                <tr style="background: var(--soft); font-weight: 700">
                  <td>合计</td>
                  <td>{{ fmtNum(props.data.mall_breakdown.total.qty) }}</td>
                  <td>{{ fmtWan(props.data.mall_breakdown.total.sales_wan) }}</td>
                  <td>{{ fmtPct(props.data.mall_breakdown.total.mall_share_pct) }}</td>
                  <td>{{ fmtPct(props.data.mall_breakdown.total.total_sales_share_pct) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      </div>

      <div class="box">
        <div class="card-h">
          <h2>任务执行进度</h2>
          <small>EC 朋友圈 / 群发 / 邀约维护</small>
        </div>
        <div class="chart-body">
          <table>
            <thead>
              <tr>
                <th>任务类型</th>
                <th>应执行 / 目标</th>
                <th>已执行 / 维护</th>
                <th>执行 / 维护率</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="tp in props.data.task_progress" :key="tp.key">
                <td>{{ tp.label }}</td>
                <td>{{ fmtNum(tp.target_cnt) }}</td>
                <td>{{ fmtNum(tp.done_cnt) }}</td>
                <td>
                  <span v-if="tp.rate_pct !== null" class="mini-bar">
                    <span class="track">
                      <i :style="{ width: `${clampPct(tp.rate_pct)}%`, background: taskBarColor(tp.key, tp.rate_pct) }" />
                    </span>
                    <b>{{ fmtPct(tp.rate_pct) }}</b>
                  </span>
                  <span v-else>—</span>
                </td>
              </tr>
            </tbody>
          </table>
          <div style="margin-top: 10px; font-size: 12px; color: var(--muted)">
            企微双口径核对：新增有消费 {{ fmtNum(props.data.kpis.wecom.new_member_paid_cnt) }} 人，累计已加
            {{ fmtNum(props.data.kpis.wecom.added_cum_cnt) }} 人（{{ fmtPct(props.data.kpis.wecom.cumulative_rate_pct) }}），
            期间新加 {{ fmtNum(props.data.kpis.wecom.added_period_cnt) }} 人（{{ fmtPct(props.data.kpis.wecom.period_rate_pct) }}）。
          </div>
        </div>
      </div>
    </div>

    <!-- 动态列单店明细 -->
    <div class="box tbl-box">
      <div class="card-h">
        <h2>
          单店明细（{{ visibleCols.length }} 列 · 双商城拆分）
          <span class="pill">
            {{ props.topN && props.topN < props.data.store_rows.length ? `前 ${visibleRows.length} / ${props.data.store_rows.length} 家` : `${props.data.store_rows.length} 家` }}
          </span>
        </h2>
        <div class="tbl-tools">
          <input
            class="search"
            placeholder="搜索店铺 / 运营负责人"
            :value="props.filterState.keyword"
            @input="emit('update-filter', { keyword: ($event.target as HTMLInputElement).value })"
          />
          <label style="font-size: 12.5px; color: var(--muted); display: flex; align-items: center; gap: 4px">
            <input
              type="checkbox"
              :checked="props.filterState.hide_closed_zero"
              @change="emit('update-filter', { hide_closed_zero: ($event.target as HTMLInputElement).checked })"
            />
            隐藏零业绩撤店
          </label>
          <button
            v-if="props.filterState.sort_by"
            type="button"
            class="btn"
            @click="emit('reset-sort')"
          >
            恢复默认排序
          </button>
          <button type="button" class="btn" @click="emit('open-column-config')">
            列设置 / 派生指标
            <span v-if="customBadge" class="pill" style="margin-left: 4px">{{ customBadge }}</span>
          </button>
          <button type="button" class="btn primary" :disabled="props.exporting" @click="emit('export-xlsx')">
            {{ props.exporting ? "导出中..." : "导出 Excel" }}
          </button>
        </div>
      </div>

      <div class="scroll">
        <table>
          <thead>
            <tr>
              <th
                v-for="col in visibleCols"
                :key="col.key"
                class="sortable"
                :class="{ 'derived-col': col.isDerived }"
                :title="col.derived ? `派生公式：${col.derived.expression}` : undefined"
                @click="emit('toggle-sort', col.key)"
              >
                {{ col.label }}{{ sortArrow(col.key) }}
              </th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="r in visibleRows"
              :key="r.store_name"
              :class="rowHighlightClass(r, props.highlightRule)"
              style="cursor: pointer"
              @click="emit('open-store', r.store_name)"
            >
              <td v-for="col in visibleCols" :key="col.key" :class="{ 'derived-cell': col.isDerived }">
                <template v-if="col.key === 'store_name'">
                  <button type="button" class="shop-btn" @click.stop="emit('open-store', r.store_name)">
                    {{ r.store_name }}
                  </button>
                </template>
                <template v-else-if="col.key === 'supervisor'">{{ r.supervisor }}</template>
                <template v-else-if="col.key === 'total_sales_wan'"><b>{{ fmtWan(r.total_sales_wan) }}</b></template>
                <template v-else-if="col.key === 'eeka_mall_sales_wan'">
                  {{ fmtNum(r.eeka_mall_qty) }} 件 / <b>{{ fmtWan(r.eeka_mall_sales_wan) }}</b>
                </template>
                <template v-else-if="col.key === 'eeka_mall_share_pct'">{{ fmtPct(r.eeka_mall_share_pct) }}</template>
                <template v-else-if="col.key === 'brand_mall_sales_wan'">
                  {{ fmtNum(r.brand_mall_qty) }} 件 / <b>{{ fmtWan(r.brand_mall_sales_wan) }}</b>
                </template>
                <template v-else-if="col.key === 'brand_mall_share_pct'">{{ fmtPct(r.brand_mall_share_pct) }}</template>
                <template v-else-if="col.key === 'new_member_paid_cnt'">{{ fmtNum(r.new_member_paid_cnt) }}</template>
                <template v-else-if="col.key === 'wecom_added_cum_cnt'">
                  {{ fmtNum(r.wecom_added_cum_cnt) }} <span class="sub-num">/ {{ fmtNum(r.wecom_added_period_cnt) }}</span>
                </template>
                <template v-else-if="col.key === 'wecom_rate_pct'">{{ fmtPct(r.wecom_rate_pct) }}</template>
                <template v-else-if="col.key === 'exec_target_cnt'">{{ fmtNum(r.exec_target_cnt) }}</template>
                <template v-else-if="col.key === 'exec_done_cnt'">{{ fmtNum(r.exec_done_cnt) }}</template>
                <template v-else-if="col.key === 'exec_rate_pct'">{{ fmtPct(r.exec_rate_pct) }}</template>
                <template v-else-if="col.isDerived">{{ formatDerivedCell(r, col.derived) }}</template>
              </td>
            </tr>
            <tr v-if="props.data.store_rows.length === 0">
              <td :colspan="visibleCols.length" style="text-align: center; padding: 24px; color: var(--muted)">无匹配门店</td>
            </tr>
          </tbody>
        </table>
      </div>

      <div class="foot-note">
        <span>{{ props.data.caliber_notes[0] }}</span>
        <button type="button" class="btn" @click="emit('open-caliber')">查看完整口径说明 ↗</button>
      </div>
    </div>
  </div>
</template>
