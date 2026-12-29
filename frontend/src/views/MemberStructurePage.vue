<script setup lang="ts">
import { computed } from "vue";
import type { EChartsCoreOption } from "echarts";
import type { ThemePreset } from "../themes";
import type {
  DerivedColumnSpec,
  FilterState,
  MemberStructureResponse,
  PageReportLayout,
  ViewHighlightRule
} from "../types";
import { fmtNum, fmtPct, fmtSignedPct, fmtWan, yoyClass } from "../utils/format";
import { applyTopN, rowHighlightClass } from "../utils/highlight";
import {
  formatDerivedCell,
  layoutCustomBadge,
  resolveVisibleColumns,
  type BuiltinColDef,
  type ResolvedTableCol
} from "../utils/tableLayout";
import EChartBox from "../components/EChartBox.vue";

const BUILTIN_COLS: BuiltinColDef[] = [
  { key: "store_name", label: "店铺" },
  { key: "supervisor", label: "运营负责人" },
  { key: "member_total", label: "会员总人数", group: "会员构成（4104 全量）" },
  { key: "tier_black_gold", label: "黑金卡", group: "会员构成（4104 全量）" },
  { key: "tier_gold", label: "金卡", group: "会员构成（4104 全量）" },
  { key: "tier_silver", label: "银卡", group: "会员构成（4104 全量）" },
  { key: "tier_points", label: "积分卡", group: "会员构成（4104 全量）" },
  { key: "gold_plus_cnt", label: "人数", group: "金卡+顾客（4302）" },
  { key: "gold_plus_buy_cnt", label: "回购人数", group: "金卡+顾客（4302）" },
  { key: "gold_plus_repurchase_rate_pct", label: "回购率", group: "金卡+顾客（4302）" },
  { key: "gold_plus_contrib_wan", label: "贡献/万", group: "金卡+顾客（4302）" },
  { key: "birthday_cnt", label: "人数", group: "生日顾客（4302 有效休眠）" },
  { key: "birthday_buy_cnt", label: "回购人数", group: "生日顾客（4302 有效休眠）" },
  { key: "birthday_repurchase_rate_pct", label: "回购率", group: "生日顾客（4302 有效休眠）" },
  { key: "birthday_contrib_wan", label: "贡献/万", group: "生日顾客（4302 有效休眠）" },
  { key: "seg_6a_cnt", label: "人数", group: "6A 顾客（4302）" },
  { key: "seg_6a_buy_cnt", label: "回购人数", group: "6A 顾客（4302）" },
  { key: "seg_6a_repurchase_rate_pct", label: "回购率", group: "6A 顾客（4302）" },
  { key: "seg_6a_contrib_wan", label: "贡献/万", group: "6A 顾客（4302）" }
];

const FLAT_COL_LABELS: Record<string, string> = {
  gold_plus_cnt: "金卡+人数",
  gold_plus_buy_cnt: "金卡+回购人数",
  gold_plus_repurchase_rate_pct: "金卡+回购率",
  gold_plus_contrib_wan: "金卡+贡献/万",
  birthday_cnt: "生日人数",
  birthday_buy_cnt: "生日回购人数",
  birthday_repurchase_rate_pct: "生日回购率",
  birthday_contrib_wan: "生日贡献/万",
  seg_6a_cnt: "6A人数",
  seg_6a_buy_cnt: "6A回购人数",
  seg_6a_repurchase_rate_pct: "6A回购率",
  seg_6a_contrib_wan: "6A贡献/万"
};

const props = defineProps<{
  data: MemberStructureResponse;
  filterState: FilterState;
  theme: ThemePreset;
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

// 仅当列未跨分组重排时保留二级分组表头
const useGroupedHeader = computed(() => {
  const custom = props.pageLayout?.column_order || [];
  if (custom.length === 0) return true;
  const defaultKeys = [...BUILTIN_COLS.map((c) => c.key), ...effectiveDerived.value.map((d) => d.key)];
  const visKeys = visibleCols.value.map((c) => c.key);
  const expected = defaultKeys.filter((k) => visKeys.includes(k));
  return visKeys.length === expected.length && visKeys.every((k, i) => k === expected[i]);
});

const groupedHeaderRow1 = computed(() => {
  const out: { type: "single" | "group"; key: string; label: string; colspan: number; col?: ResolvedTableCol }[] = [];
  for (const col of visibleCols.value) {
    if (!col.group) {
      out.push({ type: "single", key: col.key, label: col.label, colspan: 1, col });
    } else {
      const last = out[out.length - 1];
      if (last && last.type === "group" && last.label === col.group) {
        last.colspan += 1;
      } else {
        out.push({ type: "group", key: `grp_${col.group}`, label: col.group, colspan: 1 });
      }
    }
  }
  return out;
});

const groupedHeaderRow2 = computed(() => visibleCols.value.filter((c) => Boolean(c.group)));

const emit = defineEmits<{
  (e: "update-filter", patch: Partial<FilterState>): void;
  (e: "toggle-sort", col: string): void;
  (e: "reset-sort"): void;
  (e: "open-store", storeName: string): void;
  (e: "open-caliber"): void;
  (e: "open-column-config"): void;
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
            <span class="yoy-gap" :class="yoyClass(props.data.kpis.birthday.repurchase_rate_yoy_pct)">
              {{ fmtSignedPct(props.data.kpis.birthday.repurchase_rate_yoy_pct) }}
            </span>
          </span>
          <span :title="props.data.kpis.birthday.gold_birthday_note">
            金卡生日：<b>{{
              props.data.kpis.birthday.gold_birthday_count !== null &&
              props.data.kpis.birthday.gold_birthday_count !== undefined
                ? fmtNum(props.data.kpis.birthday.gold_birthday_count)
                : "—"
            }}</b>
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

    <!-- 动态列单店明细 -->
    <div class="box tbl-box">
      <div class="card-h">
        <h2>
          单店明细（{{ visibleCols.length }} 列{{ useGroupedHeader ? "二级分组" : "自定义列序" }}）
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
          <thead v-if="useGroupedHeader">
            <tr>
              <template v-for="hdr in groupedHeaderRow1" :key="hdr.key">
                <th
                  v-if="hdr.type === 'single'"
                  rowspan="2"
                  class="sortable"
                  @click="emit('toggle-sort', hdr.key)"
                >
                  {{ hdr.label }}{{ sortArrow(hdr.key) }}
                </th>
                <th v-else :colspan="hdr.colspan" class="grp">{{ hdr.label }}</th>
              </template>
            </tr>
            <tr v-if="groupedHeaderRow2.length > 0">
              <th
                v-for="col in groupedHeaderRow2"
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
          <thead v-else>
            <tr>
              <th
                v-for="col in visibleCols"
                :key="col.key"
                class="sortable"
                :class="{ 'derived-col': col.isDerived }"
                :title="col.derived ? `派生公式：${col.derived.expression}` : undefined"
                @click="emit('toggle-sort', col.key)"
              >
                {{ FLAT_COL_LABELS[col.key] || col.label }}{{ sortArrow(col.key) }}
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
                <template v-else-if="col.key === 'member_total'"><b>{{ fmtNum(r.member_total) }}</b></template>
                <template v-else-if="col.key === 'tier_black_gold'">{{ fmtNum(r.tier_black_gold) }}</template>
                <template v-else-if="col.key === 'tier_gold'">{{ fmtNum(r.tier_gold) }}</template>
                <template v-else-if="col.key === 'tier_silver'">{{ fmtNum(r.tier_silver) }}</template>
                <template v-else-if="col.key === 'tier_points'">{{ fmtNum(r.tier_points) }}</template>
                <template v-else-if="col.key === 'gold_plus_cnt'">{{ fmtNum(r.gold_plus_cnt) }}</template>
                <template v-else-if="col.key === 'gold_plus_buy_cnt'">{{ fmtNum(r.gold_plus_buy_cnt) }}</template>
                <template v-else-if="col.key === 'gold_plus_repurchase_rate_pct'">{{ fmtPct(r.gold_plus_repurchase_rate_pct) }}</template>
                <template v-else-if="col.key === 'gold_plus_contrib_wan'"><b>{{ fmtWan(r.gold_plus_contrib_wan) }}</b></template>
                <template v-else-if="col.key === 'birthday_cnt'">{{ fmtNum(r.birthday_cnt) }}</template>
                <template v-else-if="col.key === 'birthday_buy_cnt'">{{ fmtNum(r.birthday_buy_cnt) }}</template>
                <template v-else-if="col.key === 'birthday_repurchase_rate_pct'">{{ fmtPct(r.birthday_repurchase_rate_pct) }}</template>
                <template v-else-if="col.key === 'birthday_contrib_wan'"><b>{{ fmtWan(r.birthday_contrib_wan) }}</b></template>
                <template v-else-if="col.key === 'seg_6a_cnt'">{{ fmtNum(r.seg_6a_cnt) }}</template>
                <template v-else-if="col.key === 'seg_6a_buy_cnt'">{{ fmtNum(r.seg_6a_buy_cnt) }}</template>
                <template v-else-if="col.key === 'seg_6a_repurchase_rate_pct'">{{ fmtPct(r.seg_6a_repurchase_rate_pct) }}</template>
                <template v-else-if="col.key === 'seg_6a_contrib_wan'"><b>{{ fmtWan(r.seg_6a_contrib_wan) }}</b></template>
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
        <span>{{ props.data.caliber_notes[2] }}</span>
        <button type="button" class="btn" @click="emit('open-caliber')">查看完整口径说明 ↗</button>
      </div>
    </div>
  </div>
</template>
