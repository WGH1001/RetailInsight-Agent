<script setup lang="ts">
import { computed } from "vue";
import type { EChartsCoreOption } from "echarts";
import type { ThemePreset } from "../themes";
import type { FilterState, MemberAssetsResponse, ViewHighlightRule } from "../types";
import { fmtNum, fmtPct, fmtSignedPct, fmtSignedWan, fmtWan, yoyClass } from "../utils/format";
import { applyTopN, rowHighlightClass } from "../utils/highlight";
import EChartBox from "../components/EChartBox.vue";

const props = defineProps<{
  data: MemberAssetsResponse;
  filterState: FilterState;
  theme: ThemePreset;
  highlightRule?: ViewHighlightRule | null;
  topN?: number | null;
  exporting: boolean;
}>();

const visibleRows = computed(() => applyTopN(props.data.store_rows, props.topN));

const emit = defineEmits<{
  (e: "update-filter", patch: Partial<FilterState>): void;
  (e: "toggle-sort", col: string): void;
  (e: "reset-sort"): void;
  (e: "open-store", storeName: string): void;
  (e: "open-caliber"): void;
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

function sortArrow(col: string): string {
  if (props.filterState.sort_by !== col) return "";
  return props.filterState.sort_asc ? " ↑" : " ↓";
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

    <!-- 12 列单店明细 -->
    <div class="box tbl-box">
      <div class="card-h">
        <h2>
          单店明细（12 列）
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
              <th class="sortable" @click="emit('toggle-sort', 'recharge_wan')">储值金额 / 万{{ sortArrow("recharge_wan") }}</th>
              <th class="sortable" @click="emit('toggle-sort', 'pickup_wan')">提货金额 / 万{{ sortArrow("pickup_wan") }}</th>
              <th class="sortable" @click="emit('toggle-sort', 'stored_balance_wan')">储值余额 / 万{{ sortArrow("stored_balance_wan") }}</th>
              <th class="sortable" @click="emit('toggle-sort', 'points_gain_wan')">新增积分 / 万分{{ sortArrow("points_gain_wan") }}</th>
              <th class="sortable" @click="emit('toggle-sort', 'points_used_wan')">消化积分 / 万分{{ sortArrow("points_used_wan") }}</th>
              <th class="sortable" @click="emit('toggle-sort', 'points_digestion_rate_pct')">积分消化率{{ sortArrow("points_digestion_rate_pct") }}</th>
              <th class="sortable" @click="emit('toggle-sort', 'gift_closing_stock')">礼品数量(期初/期末){{ sortArrow("gift_closing_stock") }}</th>
              <th class="sortable" @click="emit('toggle-sort', 'gift_redeemed_cnt')">发放数量(核销){{ sortArrow("gift_redeemed_cnt") }}</th>
              <th class="sortable" @click="emit('toggle-sort', 'gift_usage_rate_pct')">使用率(有礼订单占比){{ sortArrow("gift_usage_rate_pct") }}</th>
              <th class="sortable" @click="emit('toggle-sort', 'gift_driven_sales_wan')">带动金额 / 万{{ sortArrow("gift_driven_sales_wan") }}</th>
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
              <td><b>{{ fmtWan(r.recharge_wan) }}</b></td>
              <td>{{ fmtWan(r.pickup_wan) }}</td>
              <td>{{ fmtWan(r.stored_balance_wan) }}</td>
              <td>{{ fmtNum(r.points_gain_wan, 2) }}</td>
              <td>{{ fmtNum(r.points_used_wan, 2) }}</td>
              <td>{{ fmtPct(r.points_digestion_rate_pct) }}</td>
              <td>{{ fmtNum(r.gift_opening_stock) }} / {{ fmtNum(r.gift_closing_stock) }}</td>
              <td>{{ fmtNum(r.gift_redeemed_cnt) }}</td>
              <td>{{ fmtPct(r.gift_usage_rate_pct) }}</td>
              <td><b>{{ fmtWan(r.gift_driven_sales_wan) }}</b></td>
            </tr>
            <tr v-if="props.data.store_rows.length === 0">
              <td colspan="12" style="text-align: center; padding: 24px; color: var(--muted)">无匹配门店</td>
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
