<script setup lang="ts">
import { computed, ref } from "vue";
import type { EChartsCoreOption } from "echarts";
import type { ThemePreset } from "../themes";
import type {
  DerivedColumnSpec,
  FilterState,
  MemberAssetsResponse,
  PageReportLayout,
  ViewHighlightRule
} from "../types";
import { fmtNum, fmtPct, fmtSignedPct, fmtSignedWan, fmtWan, yoyClass } from "../utils/format";
import { applyTopN, rowHighlightClass } from "../utils/highlight";
import { formatDerivedCell, layoutCustomBadge, resolveVisibleColumns, type BuiltinColDef } from "../utils/tableLayout";
import EChartBox from "../components/EChartBox.vue";

const BUILTIN_COLS: BuiltinColDef[] = [
  { key: "store_name", label: "店铺" },
  { key: "supervisor", label: "运营负责人" },
  { key: "recharge_wan", label: "储值金额 / 万" },
  { key: "pickup_wan", label: "提货金额 / 万" },
  { key: "stored_balance_wan", label: "储值余额 / 万" },
  { key: "points_gain_wan", label: "新增积分 / 万分" },
  { key: "points_used_wan", label: "消化积分 / 万分" },
  { key: "points_digestion_rate_pct", label: "积分消化率" },
  { key: "gift_closing_stock", label: "礼品数量(期初/期末)" },
  { key: "gift_redeemed_cnt", label: "发放数量(核销)" },
  { key: "gift_usage_rate_pct", label: "使用率(有礼订单占比)" },
  { key: "gift_driven_sales_wan", label: "带动金额 / 万" }
];

const props = defineProps<{
  data: MemberAssetsResponse;
  filterState: FilterState;
  theme: ThemePreset;
  highlightRule?: ViewHighlightRule | null;
  topN?: number | null;
  pageLayout?: PageReportLayout | null;
  derivedColumns?: DerivedColumnSpec[] | null;
  exporting: boolean;
}>();

const couponExpanded = ref(true);
const issuanceExpanded = ref(true);
const visibleRows = computed(() => applyTopN(props.data.store_rows, props.topN));
const effectiveDerived = computed(() => props.derivedColumns || props.data.derived_columns || []);
const visibleCols = computed(() => resolveVisibleColumns(BUILTIN_COLS, props.pageLayout, effectiveDerived.value));
const customBadge = computed(() => layoutCustomBadge(props.pageLayout, effectiveDerived.value));

const emit = defineEmits<{
  (e: "update-filter", patch: Partial<FilterState>): void;
  (e: "toggle-sort", col: string): void;
  (e: "reset-sort"): void;
  (e: "open-store", storeName: string): void;
  (e: "open-caliber"): void;
  (e: "open-column-config"): void;
  (e: "export-xlsx"): void;
}>();

function buildConversionDonut(
  buyer: number,
  total: number,
  ratePct: number | null,
  label: string,
  color: string
): EChartsCoreOption {
  const t = props.theme;
  return {
    tooltip: {
      trigger: "item",
      backgroundColor: t.tooltipBg,
      borderWidth: 0,
      textStyle: { color: t.tooltipText, fontSize: 12 },
      formatter: "{b}：{c} 人次 ({d}%)"
    },
    series: [
      {
        type: "pie",
        radius: ["60%", "84%"],
        center: ["50%", "50%"],
        label: {
          show: true,
          position: "center",
          formatter: () => `{v|${fmtPct(ratePct)}}\n{s|${label}}`,
          rich: {
            v: { fontSize: 17.5, fontWeight: 700, color: t.isDark ? "#e5eef9" : "#152e43", lineHeight: 24 },
            s: { fontSize: 11.5, color: t.axisText }
          }
        },
        labelLine: { show: false },
        data: [
          { name: "领礼有购买", value: Math.max(0, buyer), itemStyle: { color } },
          { name: "仅领礼未购", value: Math.max(0, total - buyer), itemStyle: { color: t.trackBg } }
        ]
      }
    ]
  };
}

const giftAllOption = computed(() =>
  buildConversionDonut(
    props.data.gift_redemption.buyer_cnt,
    props.data.gift_redemption.recipient_cnt,
    props.data.gift_redemption.conversion_rate_pct,
    "领礼购买占比",
    props.theme.series[0]
  )
);

const giftGoldOption = computed(() =>
  buildConversionDonut(
    props.data.gold_birthday_gift.buyer_cnt,
    props.data.gold_birthday_gift.recipient_cnt,
    props.data.gold_birthday_gift.conversion_rate_pct,
    "金卡+购买占比",
    props.theme.series[1]
  )
);

const couponBarOption = computed<EChartsCoreOption>(() => {
  const t = props.theme;
  const cats = (props.data.coupon_redemption?.categories || [])
    .map((c, origIdx) => ({ ...c, origIdx }))
    .reverse();
  const vals = cats.map((c) => Number(c.driven_sales_wan || 0));
  const maxVal = Math.max(0, ...vals);
  const minVal = Math.min(0, ...vals);
  let xMin: number | undefined = 0;
  if (minVal < 0) {
    if (maxVal > 0 && Math.abs(minVal) < maxVal * 0.08) {
      xMin = -Math.ceil(Math.max(Math.abs(minVal) * 1.6, maxVal * 0.03));
    } else {
      xMin = undefined;
    }
  }
  return {
    tooltip: {
      trigger: "axis",
      axisPointer: { type: "shadow" },
      backgroundColor: t.tooltipBg,
      borderWidth: 0,
      textStyle: { color: t.tooltipText, fontSize: 12 },
      formatter: (params: unknown) => {
        const list = Array.isArray(params) ? params : [];
        const idx = list[0]?.dataIndex ?? 0;
        const c = cats[idx];
        if (!c) return "";
        return [
          `<b>${c.category}</b>`,
          `带动销售额：<b>${fmtWan(c.driven_sales_wan)} 万元</b>（同比 ${fmtSignedPct(c.driven_yoy_pct)}）`,
          `核销张数：<b>${fmtNum(c.redeemed_cnt)} 张</b>（占比 ${fmtPct(c.redeemed_share_pct)}）`,
          `用券金额：<b>${fmtWan(c.coupon_amount_wan)} 万元</b> · 撬动 ${c.leverage_ratio ?? "—"} 倍`
        ].join("<br/>");
      }
    },
    grid: { left: 90, right: 56, top: 14, bottom: 26 },
    xAxis: {
      type: "value",
      name: "万元",
      nameLocation: "end",
      nameGap: 8,
      nameTextStyle: { color: t.axisText, fontSize: 11 },
      min: xMin,
      axisLabel: { color: t.axisText, fontSize: 11 },
      splitLine: { lineStyle: { color: t.gridLine, type: "dashed" } }
    },
    yAxis: {
      type: "category",
      data: cats.map((c) => c.category),
      axisLabel: { color: t.axisText, fontSize: 11.5 },
      axisLine: { lineStyle: { color: t.gridLine } }
    },
    series: [
      {
        name: "带动销售额(万)",
        type: "bar",
        barMaxWidth: 20,
        label: {
          show: true,
          position: "right",
          distance: 5,
          color: t.axisText,
          fontSize: 11,
          formatter: (p: { value?: unknown }) => fmtWan(Number(p.value ?? 0))
        },
        data: cats.map((c) => ({
          value: c.driven_sales_wan,
          itemStyle: {
            color: t.series[c.origIdx % t.series.length],
            borderRadius: c.driven_sales_wan < 0 ? [5, 0, 0, 5] : [0, 5, 5, 0]
          }
        }))
      }
    ]
  };
});

function sortArrow(col: string): string {
  if (props.filterState.sort_by !== col) return "";
  return props.filterState.sort_asc ? " ↑" : " ↓";
}

function fmtSignedPp(val: number | null | undefined): string {
  if (val === null || val === undefined || Number.isNaN(val)) return "—";
  const sign = val > 0 ? "+" : "";
  return `${sign}${val.toFixed(2)} 个百分点`;
}
</script>

<template>
  <div>
    <!-- 顶部 6 张 KPI 卡 -->
    <div class="kpis k6">
      <div class="box kpi hero">
        <div class="k-lbl">
          <span>储值充值金额</span>
          <span>4404本金</span>
        </div>
        <div class="k-val">{{ fmtWan(props.data.kpis.recharge.amount_wan) }}<span class="k-unit">万元</span></div>
        <div class="k-sub">
          <span>
            同比
            <span :class="yoyClass(props.data.kpis.recharge.yoy_pct)">
              {{ fmtSignedPct(props.data.kpis.recharge.yoy_pct) }}
            </span>
          </span>
          <span
            v-if="props.data.kpis.recharge.ytd_wan !== undefined"
            style="width: 100%; font-size: 12px; opacity: 0.92"
            :title="
              props.data.kpis.recharge.ytd_months?.length
                ? `年度累计已含月份：${props.data.kpis.recharge.ytd_months.join('、')}`
                : ''
            "
          >
            年度累计 <b>{{ fmtWan(props.data.kpis.recharge.ytd_wan) }}</b> 万元（含
            {{ props.data.kpis.recharge.ytd_month_count ?? 1 }} 个月）
          </span>
        </div>
      </div>

      <div class="box kpi">
        <div class="k-lbl">
          <span>提货消费金额</span>
          <span>{{ props.data.kpis.pickup.source === "cs_card" ? "CS卡消费" : "POS本金" }}</span>
        </div>
        <div class="k-val">{{ fmtWan(props.data.kpis.pickup.amount_wan) }}<span class="k-unit">万元</span></div>
        <div class="k-sub">
          <span>占充值 <b>{{ fmtPct(props.data.kpis.pickup.ratio_to_recharge_pct) }}</b></span>
          <span
            v-if="props.data.kpis.pickup.ytd_wan !== undefined"
            style="width: 100%; font-size: 12px"
            :title="
              props.data.kpis.pickup.ytd_months?.length
                ? `年度累计已含月份：${props.data.kpis.pickup.ytd_months.join('、')}`
                : ''
            "
          >
            年度累计 <b>{{ fmtWan(props.data.kpis.pickup.ytd_wan) }}</b> 万元（含
            {{ props.data.kpis.pickup.ytd_month_count ?? 1 }} 个月）
          </span>
        </div>
      </div>

      <div class="box kpi">
        <div class="k-lbl">
          <span>储值余额</span>
          <span>4404本金</span>
        </div>
        <div class="k-val">{{ fmtWan(props.data.kpis.stored_balance.amount_wan) }}<span class="k-unit">万元</span></div>
        <div class="k-sub">
          <span>
            充值减提货
            <b :class="yoyClass(props.data.kpis.stored_balance.net_recharge_minus_pickup_wan)">
              {{ fmtSignedWan(props.data.kpis.stored_balance.net_recharge_minus_pickup_wan) }} 万
            </b>
          </span>
        </div>
      </div>

      <div class="box kpi">
        <div class="k-lbl">
          <span>新增积分</span>
          <span>4115本月</span>
        </div>
        <div class="k-val">{{ fmtNum(props.data.kpis.points_gain.points_wan, 2) }}<span class="k-unit">万分</span></div>
        <div class="k-sub"><span>主维护门店合计</span></div>
      </div>

      <div class="box kpi">
        <div class="k-lbl">
          <span>消化积分</span>
          <span>下单/兑券/兑换</span>
        </div>
        <div class="k-val">{{ fmtNum(props.data.kpis.points_used.points_wan, 2) }}<span class="k-unit">万分</span></div>
        <div class="k-sub">
          <span>全扣减 <b>{{ fmtNum(props.data.kpis.points_used.total_deduct_wan, 2) }} 万分</b></span>
        </div>
      </div>

      <div class="box kpi">
        <div class="k-lbl">
          <span>积分消化率</span>
          <span class="pill">消化÷新增</span>
        </div>
        <div class="k-val">{{ fmtPct(props.data.kpis.points_digestion.rate_pct) }}</div>
        <div class="k-sub"><span>已取消期初积分口径</span></div>
      </div>
    </div>

    <!-- R10.5 常驻核心模块：券发放与核销效率（4409） -->
    <div class="box" style="margin-bottom: 14px">
      <div class="card-h">
        <h2>
          券发放与核销效率（4409）
          <span v-if="props.data.coupon_issuance?.has_data" class="pill">
            开发门店 {{ fmtNum(props.data.coupon_issuance.active_store_cnt) }} 家
          </span>
        </h2>
        <div style="display: flex; align-items: center; gap: 8px">
          <small>开发门店发券数量、核销数量、核销率（核销÷发券）与带动销售额</small>
          <button
            v-if="props.data.coupon_issuance?.has_data && props.data.coupon_issuance.categories.length > 0"
            type="button"
            class="btn"
            style="padding: 3px 10px; font-size: 12px"
            @click="issuanceExpanded = !issuanceExpanded"
          >
            {{ issuanceExpanded ? "收起明细" : "展开明细" }}
          </button>
        </div>
      </div>

      <div v-if="props.data.coupon_issuance?.has_data" class="chart-body">
        <div class="ext-kpi-strip">
          <div class="ext-kpi-tile">
            <small>发券数量</small>
            <strong>{{ fmtNum(props.data.coupon_issuance.issued_cnt) }} 张</strong>
            <div class="ext-sub">
              <span>同期 {{ fmtNum(props.data.coupon_issuance.prior_issued_cnt) }} 张</span>
              <span>发券额 {{ fmtWan(props.data.coupon_issuance.issued_amount_wan) }} 万</span>
            </div>
          </div>

          <div class="ext-kpi-tile">
            <small>核销数量</small>
            <strong>{{ fmtNum(props.data.coupon_issuance.redeemed_cnt) }} 张</strong>
            <div class="ext-sub">
              <span>同期 {{ fmtNum(props.data.coupon_issuance.prior_redeemed_cnt) }} 张</span>
              <span>用券额 {{ fmtWan(props.data.coupon_issuance.coupon_amount_wan) }} 万</span>
            </div>
          </div>

          <div class="ext-kpi-tile">
            <small>核销率（核销 ÷ 发券）</small>
            <strong>{{ fmtPct(props.data.coupon_issuance.redemption_rate_pct) }}</strong>
            <div class="ext-sub">
              <span>同期 {{ fmtPct(props.data.coupon_issuance.prior_redemption_rate_pct) }}</span>
              <span v-if="props.data.coupon_issuance.redemption_rate_diff_pp !== null">
                较同期
                <b :class="yoyClass(props.data.coupon_issuance.redemption_rate_diff_pp)">
                  {{ fmtSignedPp(props.data.coupon_issuance.redemption_rate_diff_pp) }}
                </b>
              </span>
            </div>
          </div>

          <div class="ext-kpi-tile">
            <small>带动金额（万元）</small>
            <strong>{{ fmtWan(props.data.coupon_issuance.driven_sales_wan) }} 万元</strong>
            <div class="ext-sub">
              <span>同期 {{ fmtWan(props.data.coupon_issuance.prior_driven_sales_wan) }} 万</span>
              <span>
                同比
                <b :class="yoyClass(props.data.coupon_issuance.driven_yoy_pct)">
                  {{ fmtSignedPct(props.data.coupon_issuance.driven_yoy_pct) }}
                </b>
              </span>
            </div>
          </div>
        </div>

        <div v-if="issuanceExpanded" style="overflow-x: auto; margin-top: 10px">
          <table>
            <thead>
              <tr>
                <th>券类别</th>
                <th>发券数量</th>
                <th>发券金额 / 万</th>
                <th>核销数量</th>
                <th>核销率</th>
                <th>用券金额 / 万</th>
                <th>带动金额 / 万</th>
                <th>带动同比</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(c, idx) in props.data.coupon_issuance.categories" :key="c.category">
                <td>
                  <i class="dot" :style="{ background: props.theme.series[idx % props.theme.series.length], marginRight: '6px' }" />
                  {{ c.category }}
                </td>
                <td>{{ fmtNum(c.issued_cnt) }}</td>
                <td>{{ fmtWan(c.issued_amount_wan) }}</td>
                <td>{{ fmtNum(c.redeemed_cnt) }}</td>
                <td><b>{{ fmtPct(c.redemption_rate_pct) }}</b></td>
                <td>{{ fmtWan(c.coupon_amount_wan) }}</td>
                <td><b>{{ fmtWan(c.driven_sales_wan) }}</b></td>
                <td><span :class="yoyClass(c.driven_yoy_pct)">{{ fmtSignedPct(c.driven_yoy_pct) }}</span></td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <div
        v-else
        class="chart-body"
        style="padding: 16px 18px; color: var(--muted); font-size: 13px; background: var(--soft)"
      >
        当前历史快照未包含 4409 券发放报表，重新采集或切换最新月份即可展示。
      </div>
    </div>

    <!-- 中部两板块：礼品核销（4406/4407） + 金卡+礼品参考 -->
    <div class="two-col eq">
      <div class="box">
        <div class="card-h">
          <h2>礼品核销使用率（4406 / 4407）</h2>
          <small>
            核销量 {{ fmtNum(props.data.gift_redemption.redeemed_cnt) }} 件 ·
            有礼订单 {{ fmtNum(props.data.gift_redemption.gift_order_cnt) }} 笔
          </small>
        </div>
        <div class="chart-body donut-wrap">
          <div style="width: 175px; flex: none">
            <EChartBox :option="giftAllOption" height="172px" />
          </div>
          <div class="gift-stats">
            <div class="gift-cell">
              <small>领取人次（4407 领礼行）</small>
              <strong>{{ fmtNum(props.data.gift_redemption.recipient_cnt) }}</strong>
            </div>
            <div class="gift-cell">
              <small>有购买人次</small>
              <strong style="color: var(--good)">{{ fmtNum(props.data.gift_redemption.buyer_cnt) }}</strong>
            </div>
            <div class="gift-cell">
              <small>有购买占比</small>
              <strong>{{ fmtPct(props.data.gift_redemption.conversion_rate_pct) }}</strong>
            </div>
            <div class="gift-cell">
              <small>带动业绩</small>
              <strong>
                {{ fmtWan(props.data.gift_redemption.driven_sales_wan) }}
                <span style="font-size: 12px; font-weight: 400">万元</span>
              </strong>
            </div>
          </div>
        </div>
      </div>

      <div class="box">
        <div class="card-h">
          <h2>金卡生日礼品使用率</h2>
          <span class="pill warn">{{ props.data.gold_birthday_gift.reference_label }}</span>
        </div>
        <div class="chart-body donut-wrap">
          <div style="width: 175px; flex: none">
            <EChartBox :option="giftGoldOption" height="172px" />
          </div>
          <div class="gift-stats">
            <div class="gift-cell">
              <small>金卡/黑金卡领礼人次</small>
              <strong>{{ fmtNum(props.data.gold_birthday_gift.recipient_cnt) }}</strong>
            </div>
            <div class="gift-cell">
              <small>金卡/黑金卡有购买</small>
              <strong style="color: var(--blue)">{{ fmtNum(props.data.gold_birthday_gift.buyer_cnt) }}</strong>
            </div>
            <div class="gift-cell">
              <small>有购买占比</small>
              <strong>{{ fmtPct(props.data.gold_birthday_gift.conversion_rate_pct) }}</strong>
            </div>
            <div class="gift-cell">
              <small>金卡+带动业绩</small>
              <strong>
                {{ fmtWan(props.data.gold_birthday_gift.driven_sales_wan) }}
                <span style="font-size: 12px; font-weight: 400">万元</span>
              </strong>
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- R08 扩展卡片：4411 券核销统计与券类别分布（可折叠，严格受全局筛选与行级隔离约束） -->
    <div v-if="props.data.coupon_redemption?.has_data" class="box" style="margin-bottom: 14px">
      <div class="card-h">
        <h2>
          券核销统计（4411）
          <span class="pill">参与门店 {{ fmtNum(props.data.coupon_redemption.active_store_cnt) }} 家</span>
        </h2>
        <div style="display: flex; align-items: center; gap: 8px">
          <small>券类别核销张数、带动业绩（单位：万元）与撬动倍数</small>
          <button
            type="button"
            class="btn"
            style="padding: 3px 10px; font-size: 12px"
            @click="couponExpanded = !couponExpanded"
          >
            {{ couponExpanded ? "收起" : "展开" }}
          </button>
        </div>
      </div>

      <div v-if="couponExpanded" class="chart-body">
        <div class="ext-kpi-strip">
          <div class="ext-kpi-tile">
            <small>核销总张数</small>
            <strong>{{ fmtNum(props.data.coupon_redemption.total_redeemed_cnt) }} 张</strong>
            <div class="ext-sub">
              <span>同期 {{ fmtNum(props.data.coupon_redemption.prior_total_redeemed_cnt) }} 张</span>
              <span>
                同比
                <b :class="yoyClass(props.data.coupon_redemption.redeemed_yoy_pct)">
                  {{ fmtSignedPct(props.data.coupon_redemption.redeemed_yoy_pct) }}
                </b>
              </span>
            </div>
          </div>

          <div class="ext-kpi-tile">
            <small>用券总金额</small>
            <strong>{{ fmtWan(props.data.coupon_redemption.total_coupon_amount_wan) }} 万元</strong>
            <div class="ext-sub">
              <span>同期 {{ fmtWan(props.data.coupon_redemption.prior_coupon_amount_wan) }} 万元</span>
            </div>
          </div>

          <div class="ext-kpi-tile">
            <small>券带动销售额</small>
            <strong>{{ fmtWan(props.data.coupon_redemption.total_driven_sales_wan) }} 万元</strong>
            <div class="ext-sub">
              <span>同期 {{ fmtWan(props.data.coupon_redemption.prior_driven_sales_wan) }} 万</span>
              <span>
                同比
                <b :class="yoyClass(props.data.coupon_redemption.driven_sales_yoy_pct)">
                  {{ fmtSignedPct(props.data.coupon_redemption.driven_sales_yoy_pct) }}
                </b>
              </span>
            </div>
          </div>

          <div class="ext-kpi-tile">
            <small>综合撬动倍数</small>
            <strong>
              {{ props.data.coupon_redemption.leverage_ratio !== null ? `${fmtNum(props.data.coupon_redemption.leverage_ratio, 2)} 倍` : "—" }}
            </strong>
            <div class="ext-sub"><span>带动销售额 ÷ 用券金额</span></div>
          </div>
        </div>

        <div class="two-col" style="margin-bottom: 0">
          <div>
            <EChartBox :option="couponBarOption" height="230px" />
          </div>
          <div style="overflow-x: auto">
            <table>
              <thead>
                <tr>
                  <th>券类别</th>
                  <th>核销张数</th>
                  <th>张数占比</th>
                  <th>用券金额 / 万</th>
                  <th>带动销售 / 万</th>
                  <th>带动同比</th>
                  <th>撬动倍数</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(c, idx) in props.data.coupon_redemption.categories" :key="c.category">
                  <td>
                    <i class="dot" :style="{ background: props.theme.series[idx % props.theme.series.length], marginRight: '6px' }" />
                    {{ c.category }}
                  </td>
                  <td>{{ fmtNum(c.redeemed_cnt) }}</td>
                  <td>{{ fmtPct(c.redeemed_share_pct) }}</td>
                  <td>{{ fmtWan(c.coupon_amount_wan) }}</td>
                  <td><b>{{ fmtWan(c.driven_sales_wan) }}</b></td>
                  <td><span :class="yoyClass(c.driven_yoy_pct)">{{ fmtSignedPct(c.driven_yoy_pct) }}</span></td>
                  <td>{{ c.leverage_ratio !== null ? `${fmtNum(c.leverage_ratio, 2)}x` : "—" }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </div>

    <!-- 动态列单店明细 -->
    <div class="box tbl-box">
      <div class="card-h">
        <h2>
          单店明细（{{ visibleCols.length }} 列）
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
                <template v-else-if="col.key === 'recharge_wan'"><b>{{ fmtWan(r.recharge_wan) }}</b></template>
                <template v-else-if="col.key === 'pickup_wan'">{{ fmtWan(r.pickup_wan) }}</template>
                <template v-else-if="col.key === 'stored_balance_wan'">{{ fmtWan(r.stored_balance_wan) }}</template>
                <template v-else-if="col.key === 'points_gain_wan'">{{ fmtNum(r.points_gain_wan, 2) }}</template>
                <template v-else-if="col.key === 'points_used_wan'">{{ fmtNum(r.points_used_wan, 2) }}</template>
                <template v-else-if="col.key === 'points_digestion_rate_pct'">{{ fmtPct(r.points_digestion_rate_pct) }}</template>
                <template v-else-if="col.key === 'gift_closing_stock'">
                  {{ fmtNum(r.gift_opening_stock) }} / {{ fmtNum(r.gift_closing_stock) }}
                </template>
                <template v-else-if="col.key === 'gift_redeemed_cnt'">{{ fmtNum(r.gift_redeemed_cnt) }}</template>
                <template v-else-if="col.key === 'gift_usage_rate_pct'">{{ fmtPct(r.gift_usage_rate_pct) }}</template>
                <template v-else-if="col.key === 'gift_driven_sales_wan'"><b>{{ fmtWan(r.gift_driven_sales_wan) }}</b></template>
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
        <span>{{ props.data.caliber_notes[1] }}</span>
        <button type="button" class="btn" @click="emit('open-caliber')">查看完整口径说明 ↗</button>
      </div>
    </div>
  </div>
</template>
