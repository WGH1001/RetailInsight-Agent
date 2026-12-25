<script setup lang="ts">
import { computed } from "vue";
import type { EChartsCoreOption } from "echarts";
import type { ThemePreset } from "../themes";
import type { FilterState, OverviewResponse, RankingItem, RuleAlertThresholds, ViewHighlightRule } from "../types";
import { clampPct, fmtNum, fmtPct, fmtSignedPct, fmtSignedWan, fmtWan, rateBarColor, yoyClass } from "../utils/format";
import { applyTopN, rowHighlightClass } from "../utils/highlight";
import EChartBox from "../components/EChartBox.vue";

const props = defineProps<{
  data: OverviewResponse;
  filterState: FilterState;
  theme: ThemePreset;
  thresholds?: RuleAlertThresholds | null;
  highlightRule?: ViewHighlightRule | null;
  topN?: number | null;
  exporting: boolean;
}>();

const visibleRows = computed(() => applyTopN(props.data.store_rows, props.topN));

const goodPct = computed(() => Number(props.thresholds?.completion_good_pct ?? 100));
const warnPct = computed(() => Number(props.thresholds?.completion_warn_pct ?? 90));

const emit = defineEmits<{
  (e: "toggle-dim", dim: "line" | "supervisor" | "brand" | "biz_type", key: string): void;
  (e: "update-filter", patch: Partial<FilterState>): void;
  (e: "toggle-sort", col: string): void;
  (e: "reset-sort"): void;
  (e: "open-store", storeName: string): void;
  (e: "open-caliber"): void;
  (e: "export-xlsx"): void;
}>();

const RANK_CARDS: { dim: "line" | "supervisor" | "brand" | "biz_type"; title: string }[] = [
  { dim: "line", title: "条线排名" },
  { dim: "supervisor", title: "运营负责人排名" },
  { dim: "brand", title: "品牌排名（L并入N）" },
  { dim: "biz_type", title: "业态排名" }
];

function rankItemsOf(dim: "line" | "supervisor" | "brand" | "biz_type"): RankingItem[] {
  return props.data.rankings[dim] || [];
}

function isRankActive(dim: "line" | "supervisor" | "brand" | "biz_type", key: string): boolean {
  return props.filterState[dim] === key;
}

const trendOption = computed<EChartsCoreOption>(() => {
  const pts = props.data.daily_trend || [];
  const t = props.theme;
  let peakIdx = -1;
  let peakVal = -Infinity;
  pts.forEach((p, idx) => {
    if (p.sales_wan > peakVal) {
      peakVal = p.sales_wan;
      peakIdx = idx;
    }
  });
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
          `<b>${p.sale_date || p.day_label} 全渠道总业绩</b>`,
          `本期全渠道：<b>${fmtWan(p.sales_wan)} 万元</b>（双商城 ${fmtWan(p.mall_sales_wan)} 万元）`,
          `去年同期：<b>${fmtWan(p.prior_sales_wan)} 万元</b>`,
          `同比变化：<b>${fmtSignedPct(p.yoy_pct)}</b>`
        ].join("<br/>");
      }
    },
    legend: {
      right: 12,
      top: 0,
      textStyle: { color: t.axisText, fontSize: 12 },
      data: ["本期全渠道（2106）", "去年同期（2106同期）"]
    },
    grid: { left: 50, right: 20, top: 38, bottom: 28 },
    xAxis: {
      type: "category",
      boundaryGap: false,
      data: pts.map((p) => p.day_label),
      axisLabel: { color: t.axisText, fontSize: 11.5 },
      axisLine: { lineStyle: { color: t.gridLine } }
    },
    yAxis: {
      type: "value",
      name: "万元",
      nameTextStyle: { color: t.axisText, fontSize: 11.5 },
      axisLabel: { color: t.axisText, fontSize: 11.5 },
      splitLine: { lineStyle: { color: t.gridLine, type: "dashed" } }
    },
    series: [
      {
        name: "本期全渠道（2106）",
        type: "line",
        smooth: 0.22,
        symbol: "circle",
        symbolSize: 6,
        data: pts.map((p) => p.sales_wan),
        itemStyle: { color: t.primary },
        lineStyle: { width: 3, color: t.primary },
        areaStyle: {
          color: {
            type: "linear",
            x: 0,
            y: 0,
            x2: 0,
            y2: 1,
            colorStops: [
              { offset: 0, color: t.areaTop },
              { offset: 1, color: t.areaBottom }
            ]
          }
        },
        markPoint:
          peakIdx >= 0
            ? {
                symbol: "pin",
                symbolSize: 44,
                itemStyle: { color: t.deep },
                label: { color: "#fff", fontSize: 10.5, formatter: () => `${fmtWan(peakVal, 1)}万` },
                data: [{ name: "峰值", coord: [peakIdx, peakVal] }]
              }
            : undefined
      },
      {
        name: "去年同期（2106同期）",
        type: "line",
        smooth: 0.22,
        symbol: "none",
        data: pts.map((p) => p.prior_sales_wan),
        itemStyle: { color: t.priorLine },
        lineStyle: { width: 2, type: "dashed", color: t.priorLine }
      }
    ]
  };
});

function sortArrow(col: string): string {
  if (props.filterState.sort_by !== col) return "";
  return props.filterState.sort_asc ? " ↑" : " ↓";
}

function printPage(): void {
  window.print();
}
</script>

<template>
  <div>
    <!-- 顶部 7 张 KPI 卡 -->
    <div class="kpis k7">
      <div class="box kpi hero">
        <div class="k-lbl">
          <span>销售达成</span>
          <span>{{ props.data.kpis.sales.four_way_reconciled ? "四方核对一致" : "高精度核算" }}</span>
        </div>
        <div class="k-val" :title="`精确值：${props.data.kpis.sales.achieved_wan_exact} 万元`">
          {{ fmtWan(props.data.kpis.sales.achieved_wan) }}<span class="k-unit">万元</span>
        </div>
        <div class="k-sub">
          <span>同比</span>
          <span :class="yoyClass(props.data.kpis.sales.yoy_pct)">{{ fmtSignedPct(props.data.kpis.sales.yoy_pct) }}</span>
        </div>
      </div>

      <div class="box kpi">
        <div class="k-lbl"><span>目标完成率</span></div>
        <div class="k-val">{{ fmtPct(props.data.kpis.completion.rate_pct) }}</div>
        <div class="track"><i :style="{ width: `${clampPct(props.data.kpis.completion.rate_pct)}%` }" /></div>
        <div class="k-sub">
          <span>销售目标</span>
          <b>{{ fmtWan(props.data.kpis.completion.target_wan, 0) }} 万元</b>
        </div>
      </div>

      <div class="box kpi">
        <div class="k-lbl">
          <span>同期销售</span>
          <span>{{ props.data.kpis.prior_sales.source }}口径</span>
        </div>
        <div class="k-val">{{ fmtWan(props.data.kpis.prior_sales.prior_wan) }}<span class="k-unit">万元</span></div>
        <div class="k-sub">
          <span>同比增减</span>
          <b :class="yoyClass(props.data.kpis.prior_sales.delta_wan)">
            {{ fmtSignedWan(props.data.kpis.prior_sales.delta_wan) }} 万元
          </b>
        </div>
      </div>

      <div class="box kpi">
        <div class="k-lbl"><span>客单价 / 客单件</span></div>
        <div class="k-dual">
          <div class="k-dual-row">
            <span>客单价</span>
            <span>
              <strong>{{ fmtNum(props.data.kpis.basket.atv_yuan, 0) }}</strong>
              <span class="sub-num">元</span>
              <span :class="yoyClass(props.data.kpis.basket.atv_yoy_pct)">
                {{ fmtSignedPct(props.data.kpis.basket.atv_yoy_pct) }}
              </span>
            </span>
          </div>
          <div class="k-dual-row">
            <span>客单件</span>
            <span>
              <strong>{{ fmtNum(props.data.kpis.basket.upt, 2) }}</strong>
              <span class="sub-num">件</span>
              <span :class="yoyClass(props.data.kpis.basket.upt_yoy_pct)">
                {{ fmtSignedPct(props.data.kpis.basket.upt_yoy_pct) }}
              </span>
            </span>
          </div>
        </div>
      </div>

      <div class="box kpi">
        <div class="k-lbl"><span>大单 / 一单四</span></div>
        <div class="k-dual">
          <div class="k-dual-row">
            <span>5千+大单</span>
            <span>
              <strong>{{ fmtNum(props.data.kpis.orders_quality.big_order_cnt) }}</strong>
              <span class="sub-num">笔</span>
              <span :class="yoyClass(props.data.kpis.orders_quality.big_order_yoy_pct)">
                {{ fmtSignedPct(props.data.kpis.orders_quality.big_order_yoy_pct) }}
              </span>
            </span>
          </div>
          <div class="k-dual-row">
            <span>一单四+</span>
            <span>
              <strong>{{ fmtPct(props.data.kpis.orders_quality.four_plus_rate_pct) }}</strong>
              <span :class="yoyClass(props.data.kpis.orders_quality.four_plus_yoy_pct)">
                {{ fmtSignedPct(props.data.kpis.orders_quality.four_plus_yoy_pct) }}
              </span>
            </span>
          </div>
        </div>
      </div>

      <div class="box kpi">
        <div class="k-lbl"><span>新顾客业绩</span></div>
        <div class="k-val">{{ fmtWan(props.data.kpis.new_customer.sales_wan) }}<span class="k-unit">万元</span></div>
        <div class="k-sub">
          <span>
            同比
            <span :class="yoyClass(props.data.kpis.new_customer.yoy_pct)">
              {{ fmtSignedPct(props.data.kpis.new_customer.yoy_pct) }}
            </span>
          </span>
          <span>占比 <b>{{ fmtPct(props.data.kpis.new_customer.share_pct) }}</b></span>
        </div>
      </div>

      <div class="box kpi">
        <div class="k-lbl"><span>老顾客业绩</span></div>
        <div class="k-val">{{ fmtWan(props.data.kpis.old_customer.sales_wan) }}<span class="k-unit">万元</span></div>
        <div class="k-sub">
          <span>
            同比
            <span :class="yoyClass(props.data.kpis.old_customer.yoy_pct)">
              {{ fmtSignedPct(props.data.kpis.old_customer.yoy_pct) }}
            </span>
          </span>
          <span>占比 <b>{{ fmtPct(props.data.kpis.old_customer.share_pct) }}</b></span>
        </div>
      </div>
    </div>

    <!-- 中部 4 列平铺排名卡 -->
    <div class="rank-grid">
      <div v-for="card in RANK_CARDS" :key="card.dim" class="box">
        <div class="card-h">
          <h2>{{ card.title }}</h2>
          <small>按完成率降序</small>
        </div>
        <div class="rank-list">
          <button
            v-for="item in rankItemsOf(card.dim)"
            :key="item.key"
            type="button"
            class="rank-item"
            :class="{ active: isRankActive(card.dim, item.key) }"
            @click="emit('toggle-dim', card.dim, item.key)"
          >
            <div class="ri-top">
              <span class="ri-name">
                <span class="ri-idx">{{ item.rank }}</span>
                {{ item.label }}
              </span>
              <span :style="{ fontWeight: 700, color: rateBarColor(item.completion_rate_pct, goodPct, warnPct) }">
                {{ fmtPct(item.completion_rate_pct) }}
              </span>
            </div>
            <div class="track">
              <i
                :style="{
                  width: `${clampPct(item.completion_rate_pct)}%`,
                  background: rateBarColor(item.completion_rate_pct, goodPct, warnPct)
                }"
              />
            </div>
            <div class="ri-meta">
              <span>达成 <b>{{ fmtWan(item.sales_wan) }}万</b></span>
              <span>占比 <b>{{ fmtPct(item.sales_share_pct, 1) }}</b></span>
              <span>
                同比 <span :class="yoyClass(item.yoy_pct)">{{ fmtSignedPct(item.yoy_pct) }}</span>
              </span>
            </div>
          </button>
          <div v-if="rankItemsOf(card.dim).length === 0" class="empty-state" style="padding: 18px">暂无数据</div>
        </div>
      </div>
    </div>

    <!-- 每日销售趋势（ECharts） -->
    <div class="box" style="margin-bottom: 14px">
      <div class="card-h">
        <h2>
          每日销售趋势 · 全量整体业绩额
          <small>（单位：万元 · {{ props.data.meta.period_start }} ～ {{ props.data.meta.period_end }}）</small>
        </h2>
        <small>含去年同期（2106同期）对照线与双商城占比提示</small>
      </div>
      <div class="chart-body">
        <EChartBox :option="trendOption" height="255px" />
      </div>
    </div>

    <!-- 13 列单店明细 -->
    <div class="box tbl-box">
      <div class="card-h">
        <h2>
          单店明细（13 列）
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
          <button type="button" class="btn" @click="printPage">打印</button>
          <button type="button" class="btn primary" :disabled="props.exporting" @click="emit('export-xlsx')">
            {{ props.exporting ? "导出中..." : "导出 Excel" }}
          </button>
        </div>
      </div>

      <div class="scroll">
        <table>
          <thead>
            <tr>
              <th class="sortable" @click="emit('toggle-sort', 'store_name')">店铺{{ sortArrow("store_name") }}</th>
              <th class="sortable" @click="emit('toggle-sort', 'supervisor')">运营负责人{{ sortArrow("supervisor") }}</th>
              <th class="sortable" @click="emit('toggle-sort', 'brand')">品牌{{ sortArrow("brand") }}</th>
              <th class="sortable" @click="emit('toggle-sort', 'biz_type')">业态{{ sortArrow("biz_type") }}</th>
              <th class="sortable" @click="emit('toggle-sort', 'target_wan')">目标 / 万{{ sortArrow("target_wan") }}</th>
              <th class="sortable" @click="emit('toggle-sort', 'sales_wan')">达成 / 万{{ sortArrow("sales_wan") }}</th>
              <th class="sortable" @click="emit('toggle-sort', 'completion_rate_pct')">完成率{{ sortArrow("completion_rate_pct") }}</th>
              <th class="sortable" @click="emit('toggle-sort', 'prior_wan')">同期 / 万{{ sortArrow("prior_wan") }}</th>
              <th class="sortable" @click="emit('toggle-sort', 'yoy_pct')">同比{{ sortArrow("yoy_pct") }}</th>
              <th class="sortable" @click="emit('toggle-sort', 'atv_yuan')">客单价 / 同比{{ sortArrow("atv_yuan") }}</th>
              <th class="sortable" @click="emit('toggle-sort', 'upt')">客单件 / 同比{{ sortArrow("upt") }}</th>
              <th class="sortable" @click="emit('toggle-sort', 'big_order_cnt')">大单 / 同比{{ sortArrow("big_order_cnt") }}</th>
              <th class="sortable" @click="emit('toggle-sort', 'four_plus_rate_pct')">一单四 / 同比{{ sortArrow("four_plus_rate_pct") }}</th>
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
              <td>
                <button type="button" class="shop-btn" @click.stop="emit('open-store', r.store_name)">
                  {{ r.store_name }}
                </button>
              </td>
              <td>{{ r.supervisor }}</td>
              <td>{{ r.brand }}</td>
              <td>{{ r.biz_type }}</td>
              <td>{{ fmtWan(r.target_wan) }}</td>
              <td><b>{{ fmtWan(r.sales_wan) }}</b></td>
              <td>
                <span v-if="r.completion_rate_pct !== null" class="mini-bar">
                  <span class="track">
                    <i :style="{ width: `${clampPct(r.completion_rate_pct)}%`, background: rateBarColor(r.completion_rate_pct, goodPct, warnPct) }" />
                  </span>
                  <b>{{ fmtPct(r.completion_rate_pct) }}</b>
                </span>
                <span v-else>—</span>
              </td>
              <td>{{ fmtWan(r.prior_wan) }}</td>
              <td><span :class="yoyClass(r.yoy_pct)">{{ fmtSignedPct(r.yoy_pct) }}</span></td>
              <td>
                {{ fmtNum(r.atv_yuan, 0) }}
                <span class="sub-num" :class="yoyClass(r.atv_yoy_pct)">{{ fmtSignedPct(r.atv_yoy_pct) }}</span>
              </td>
              <td>
                {{ fmtNum(r.upt, 2) }}
                <span class="sub-num" :class="yoyClass(r.upt_yoy_pct)">{{ fmtSignedPct(r.upt_yoy_pct) }}</span>
              </td>
              <td>
                {{ fmtNum(r.big_order_cnt) }}
                <span class="sub-num" :class="yoyClass(r.big_order_yoy_pct)">{{ fmtSignedPct(r.big_order_yoy_pct) }}</span>
              </td>
              <td>
                {{ fmtPct(r.four_plus_rate_pct, 1) }}
                <span class="sub-num" :class="yoyClass(r.four_plus_yoy_pct)">{{ fmtSignedPct(r.four_plus_yoy_pct) }}</span>
              </td>
            </tr>
            <tr v-if="props.data.store_rows.length === 0">
              <td colspan="13" style="text-align: center; padding: 24px; color: var(--muted)">无匹配门店</td>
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
