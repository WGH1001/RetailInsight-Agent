<script setup lang="ts">
import { computed } from "vue";
import type { EChartsCoreOption } from "echarts";
import type { ThemePreset } from "../themes";
import type { FilterState, MemberStructureResponse, ViewHighlightRule } from "../types";
import { fmtNum, fmtPct, fmtSignedPct, fmtWan, yoyClass } from "../utils/format";
import { applyTopN, rowHighlightClass } from "../utils/highlight";
import EChartBox from "../components/EChartBox.vue";

const props = defineProps<{
  data: MemberStructureResponse;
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

const tierDonutOption = computed<EChartsCoreOption>(() => {
  const t = props.theme;
  return {
    tooltip: {
      trigger: "item",
      backgroundColor: t.tooltipBg,
      borderWidth: 0,
      textStyle: { color: t.tooltipText, fontSize: 12 },
      formatter: "{b}：{c} 人 ({d}%)"
    },
    series: [
      {
        type: "pie",
        radius: ["58%", "82%"],
        center: ["50%", "50%"],
        label: {
          show: true,
          position: "center",
          formatter: () => `{v|${fmtNum(props.data.kpis.total_members.count)}}\n{s|全量会员}`,
          rich: {
            v: { fontSize: 16.5, fontWeight: 700, color: t.isDark ? "#e5eef9" : "#152e43", lineHeight: 22 },
            s: { fontSize: 11.5, color: t.axisText }
          }
        },
        labelLine: { show: false },
        data: props.data.tier_distribution.map((x, idx) => ({
          name: x.tier,
          value: x.member_cnt,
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
    <!-- 顶部 5 张 KPI 卡 -->
    <div class="kpis k5">
      <div class="box kpi hero">
        <div class="k-lbl">
          <span>会员总量（全量）</span>
          <span>4104主维护</span>
        </div>
        <div class="k-val">{{ fmtNum(props.data.kpis.total_members.count) }}<span class="k-unit">人</span></div>
        <div class="k-sub">
          <span>本月消费占比 <b>{{ fmtPct(props.data.kpis.total_members.buyer_ratio_pct) }}</b></span>
        </div>
      </div>

      <div class="box kpi">
        <div class="k-lbl">
          <span>有消费会员</span>
          <span>4113全渠道</span>
        </div>
        <div class="k-val">{{ fmtNum(props.data.kpis.purchasing_members.count) }}<span class="k-unit">人</span></div>
        <div class="k-sub">
          <span>
            同比
            <span :class="yoyClass(props.data.kpis.purchasing_members.yoy_pct)">
              {{ fmtSignedPct(props.data.kpis.purchasing_members.yoy_pct) }}
            </span>
          </span>
        </div>
      </div>

      <div class="box kpi">
        <div class="k-lbl">
          <span>贡献销售额</span>
          <span>4113当/同期</span>
        </div>
        <div class="k-val">{{ fmtWan(props.data.kpis.member_sales.sales_wan) }}<span class="k-unit">万元</span></div>
        <div class="k-sub">
          <span>
            同比
            <span :class="yoyClass(props.data.kpis.member_sales.yoy_pct)">
              {{ fmtSignedPct(props.data.kpis.member_sales.yoy_pct) }}
            </span>
          </span>
        </div>
      </div>

      <div class="box kpi">
        <div class="k-lbl"><span>人均贡献金额</span></div>
        <div class="k-val">{{ fmtNum(props.data.kpis.avg_contrib.per_buyer_yuan, 0) }}<span class="k-unit">元</span></div>
        <div class="k-sub">
          <span>同期人均 <b>{{ fmtNum(props.data.kpis.avg_contrib.prior_per_buyer_yuan, 0) }} 元</b></span>
        </div>
      </div>

      <div class="box kpi">
        <div class="k-lbl">
          <span>本月生日顾客</span>
          <span class="pill">{{ props.data.kpis.birthday.source === "4104_all" ? "4104全量" : "4302有效休眠" }}</span>
        </div>
        <div class="k-val">{{ fmtNum(props.data.kpis.birthday.count) }}<span class="k-unit">人</span></div>
        <div class="k-sub">
          <span>
            有效回购率 <b>{{ fmtPct(props.data.kpis.birthday.repurchase_rate_pct) }}</b>
            <span :class="yoyClass(props.data.kpis.birthday.repurchase_rate_yoy_pct)">
              {{ fmtSignedPct(props.data.kpis.birthday.repurchase_rate_yoy_pct) }}
            </span>
          </span>
          <span :title="props.data.kpis.birthday.gold_birthday_note">
            金卡生日：<b>{{ props.data.kpis.birthday.gold_birthday_count ?? "—" }}</b>
          </span>
        </div>
      </div>
    </div>

    <!-- 中部双栏：会员等级 4×6 + 消费时长 4×6 -->
    <div class="two-col eq">
      <div class="box">
        <div class="card-h">
          <h2>会员等级分布（全量会员）</h2>
          <small>人数取 4104 · 消费与同比取 4113 当/同期</small>
        </div>
        <div class="chart-body donut-wrap">
          <div style="width: 176px; flex: none">
            <EChartBox :option="tierDonutOption" height="175px" />
          </div>
          <div style="flex: 1; overflow-x: auto">
            <table>
              <thead>
                <tr>
                  <th>会员等级</th>
                  <th>人数</th>
                  <th>占比</th>
                  <th>消费人数</th>
                  <th>贡献 / 万</th>
                  <th>同比</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(tr, idx) in props.data.tier_distribution" :key="tr.tier">
                  <td>
                    <i class="dot" :style="{ background: props.theme.series[idx % props.theme.series.length], marginRight: '6px' }" />
                    {{ tr.tier }}
                  </td>
                  <td>{{ fmtNum(tr.member_cnt) }}</td>
                  <td>{{ fmtPct(tr.member_share_pct) }}</td>
                  <td>{{ fmtNum(tr.buyer_cnt) }}</td>
                  <td><b>{{ fmtWan(tr.contrib_wan) }}</b></td>
                  <td><span :class="yoyClass(tr.yoy_pct)">{{ fmtSignedPct(tr.yoy_pct) }}</span></td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      </div>

      <div class="box">
        <div class="card-h">
          <h2>消费时长分布（4 档合并）</h2>
          <small>400 天以上合并为无效顾客 · 取 4302 同源</small>
        </div>
        <div class="chart-body">
          <div style="overflow-x: auto">
            <table>
              <thead>
                <tr>
                  <th>消费时长</th>
                  <th>人数</th>
                  <th>占比</th>
                  <th>消费人数</th>
                  <th>贡献 / 万</th>
                  <th>同比</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(dr, idx) in props.data.duration_distribution" :key="dr.bucket">
                  <td>
                    <i class="dot" :style="{ background: props.theme.series[idx % props.theme.series.length], marginRight: '6px' }" />
                    {{ dr.label }}
                  </td>
                  <td>{{ fmtNum(dr.member_cnt) }}</td>
                  <td>{{ fmtPct(dr.member_share_pct) }}</td>
                  <td>{{ fmtNum(dr.buyer_cnt) }}</td>
                  <td><b>{{ fmtWan(dr.contrib_wan) }}</b></td>
                  <td><span :class="yoyClass(dr.yoy_pct)">{{ fmtSignedPct(dr.yoy_pct) }}</span></td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </div>

    <!-- 19 列二级分组表头单店明细 -->
    <div class="box tbl-box">
      <div class="card-h">
        <h2>
          单店明细（19 列二级分组）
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
              <th rowspan="2" class="sortable" @click="emit('toggle-sort', 'store_name')">店铺{{ sortArrow("store_name") }}</th>
              <th rowspan="2" class="sortable" @click="emit('toggle-sort', 'supervisor')">运营负责人{{ sortArrow("supervisor") }}</th>
              <th colspan="5" class="grp">会员构成（4104 全量）</th>
              <th colspan="4" class="grp">金卡+顾客（4302）</th>
              <th colspan="4" class="grp">生日顾客（4302 有效休眠）</th>
              <th colspan="4" class="grp">6A 顾客（4302）</th>
            </tr>
            <tr>
              <th class="sortable" @click="emit('toggle-sort', 'member_total')">会员总人数{{ sortArrow("member_total") }}</th>
              <th class="sortable" @click="emit('toggle-sort', 'tier_black_gold')">黑金卡{{ sortArrow("tier_black_gold") }}</th>
              <th class="sortable" @click="emit('toggle-sort', 'tier_gold')">金卡{{ sortArrow("tier_gold") }}</th>
              <th class="sortable" @click="emit('toggle-sort', 'tier_silver')">银卡{{ sortArrow("tier_silver") }}</th>
              <th class="sortable" @click="emit('toggle-sort', 'tier_points')">积分卡{{ sortArrow("tier_points") }}</th>
              <th class="sortable" @click="emit('toggle-sort', 'gold_plus_cnt')">人数{{ sortArrow("gold_plus_cnt") }}</th>
              <th class="sortable" @click="emit('toggle-sort', 'gold_plus_buy_cnt')">回购人数{{ sortArrow("gold_plus_buy_cnt") }}</th>
              <th class="sortable" @click="emit('toggle-sort', 'gold_plus_repurchase_rate_pct')">回购率{{ sortArrow("gold_plus_repurchase_rate_pct") }}</th>
              <th class="sortable" @click="emit('toggle-sort', 'gold_plus_contrib_wan')">贡献/万{{ sortArrow("gold_plus_contrib_wan") }}</th>
              <th class="sortable" @click="emit('toggle-sort', 'birthday_cnt')">人数{{ sortArrow("birthday_cnt") }}</th>
              <th class="sortable" @click="emit('toggle-sort', 'birthday_buy_cnt')">回购人数{{ sortArrow("birthday_buy_cnt") }}</th>
              <th class="sortable" @click="emit('toggle-sort', 'birthday_repurchase_rate_pct')">回购率{{ sortArrow("birthday_repurchase_rate_pct") }}</th>
              <th class="sortable" @click="emit('toggle-sort', 'birthday_contrib_wan')">贡献/万{{ sortArrow("birthday_contrib_wan") }}</th>
              <th class="sortable" @click="emit('toggle-sort', 'seg_6a_cnt')">人数{{ sortArrow("seg_6a_cnt") }}</th>
              <th class="sortable" @click="emit('toggle-sort', 'seg_6a_buy_cnt')">回购人数{{ sortArrow("seg_6a_buy_cnt") }}</th>
              <th class="sortable" @click="emit('toggle-sort', 'seg_6a_repurchase_rate_pct')">回购率{{ sortArrow("seg_6a_repurchase_rate_pct") }}</th>
              <th class="sortable" @click="emit('toggle-sort', 'seg_6a_contrib_wan')">贡献/万{{ sortArrow("seg_6a_contrib_wan") }}</th>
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
              <td><b>{{ fmtNum(r.member_total) }}</b></td>
              <td>{{ fmtNum(r.tier_black_gold) }}</td>
              <td>{{ fmtNum(r.tier_gold) }}</td>
              <td>{{ fmtNum(r.tier_silver) }}</td>
              <td>{{ fmtNum(r.tier_points) }}</td>
              <td>{{ fmtNum(r.gold_plus_cnt) }}</td>
              <td>{{ fmtNum(r.gold_plus_buy_cnt) }}</td>
              <td>{{ fmtPct(r.gold_plus_repurchase_rate_pct) }}</td>
              <td><b>{{ fmtWan(r.gold_plus_contrib_wan) }}</b></td>
              <td>{{ fmtNum(r.birthday_cnt) }}</td>
              <td>{{ fmtNum(r.birthday_buy_cnt) }}</td>
              <td>{{ fmtPct(r.birthday_repurchase_rate_pct) }}</td>
              <td><b>{{ fmtWan(r.birthday_contrib_wan) }}</b></td>
              <td>{{ fmtNum(r.seg_6a_cnt) }}</td>
              <td>{{ fmtNum(r.seg_6a_buy_cnt) }}</td>
              <td>{{ fmtPct(r.seg_6a_repurchase_rate_pct) }}</td>
              <td><b>{{ fmtWan(r.seg_6a_contrib_wan) }}</b></td>
            </tr>
            <tr v-if="props.data.store_rows.length === 0">
              <td colspan="19" style="text-align: center; padding: 24px; color: var(--muted)">无匹配门店</td>
            </tr>
          </tbody>
        </table>
      </div>

      <div class="foot-note">
        <span>{{ props.data.caliber_notes[2] }}</span>
        <button type="button" class="btn" @click="emit('open-caliber')">查看完整口径说明 ↗</button>
      </div>
    </div>
  </div>
</template>
