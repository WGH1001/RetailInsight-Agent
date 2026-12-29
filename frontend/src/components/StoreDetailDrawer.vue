<script setup lang="ts">
import { computed, ref, watch } from "vue";
import type { EChartsCoreOption } from "echarts";
import { api, ApiError } from "../api";
import type { ThemePreset } from "../themes";
import type { StoreDetailResponse } from "../types";
import { fmtNum, fmtPct, fmtSignedPct, fmtWan, yoyClass } from "../utils/format";
import { useEscapeClose } from "../utils/useEscapeClose";
import EChartBox from "./EChartBox.vue";

const props = defineProps<{
  storeName: string | null;
  versionId: string;
  theme: ThemePreset;
}>();

const emit = defineEmits<{
  (e: "close"): void;
}>();

useEscapeClose(
  () => Boolean(props.storeName),
  () => emit("close")
);

const loading = ref(false);
const errorMsg = ref("");
const detail = ref<StoreDetailResponse | null>(null);

async function loadDetail(): Promise<void> {
  if (!props.storeName) {
    detail.value = null;
    return;
  }
  loading.value = true;
  errorMsg.value = "";
  try {
    detail.value = await api.getStoreDetail(props.storeName, props.versionId || undefined);
  } catch (err) {
    errorMsg.value = err instanceof ApiError ? err.message : "加载单店详情失败";
  } finally {
    loading.value = false;
  }
}

watch(() => [props.storeName, props.versionId], () => {
  void loadDetail();
}, { immediate: true });

const trendOption = computed<EChartsCoreOption>(() => {
  const pts = detail.value?.daily_trend || [];
  const t = props.theme;
  return {
    tooltip: {
      trigger: "axis",
      backgroundColor: t.tooltipBg,
      borderWidth: 0,
      textStyle: { color: t.tooltipText, fontSize: 12 }
    },
    legend: {
      right: 6,
      top: 0,
      textStyle: { color: t.axisText, fontSize: 12 },
      data: ["本期全渠道", "去年同期"]
    },
    grid: { left: 46, right: 16, top: 34, bottom: 26 },
    xAxis: {
      type: "category",
      data: pts.map((p) => p.day_label),
      axisLabel: { color: t.axisText, fontSize: 11 },
      axisLine: { lineStyle: { color: t.gridLine } }
    },
    yAxis: {
      type: "value",
      name: "万元",
      nameTextStyle: { color: t.axisText, fontSize: 11 },
      axisLabel: { color: t.axisText, fontSize: 11 },
      splitLine: { lineStyle: { color: t.gridLine, type: "dashed" } }
    },
    series: [
      {
        name: "本期全渠道",
        type: "line",
        smooth: 0.25,
        data: pts.map((p) => p.sales_wan),
        itemStyle: { color: t.primary },
        lineStyle: { width: 2.5, color: t.primary },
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
        }
      },
      {
        name: "去年同期",
        type: "line",
        smooth: 0.25,
        data: pts.map((p) => p.prior_sales_wan),
        itemStyle: { color: t.priorLine },
        lineStyle: { width: 1.8, type: "dashed", color: t.priorLine },
        symbol: "none"
      }
    ]
  };
});
</script>

<template>
  <div v-if="props.storeName" class="drawer-mask" @click.self="emit('close')">
    <aside class="drawer-panel">
      <div class="dlg-h">
        <h3>{{ props.storeName }} · 单店四页综合详情</h3>
        <button type="button" class="btn" @click="emit('close')">关闭</button>
      </div>

      <div class="dlg-b">
        <div v-if="loading" class="empty-state">正在加载门店数据...</div>
        <div v-else-if="errorMsg" class="banner err">{{ errorMsg }}</div>
        <template v-else-if="detail">
          <div class="sub-tags">
            <span class="pill">{{ detail.profile.line }} 组</span>
            <span>运营负责人：<b>{{ detail.profile.supervisor }}</b></span>
            <span>品牌：<b>{{ detail.profile.brand_label }}</b></span>
            <span>业态：<b>{{ detail.profile.biz_type }}</b></span>
            <span v-if="detail.profile.store_level">店级：<b>{{ detail.profile.store_level }}</b></span>
          </div>

          <div class="dlg-grid">
            <div class="dlg-card">
              <small>当期达成 / 目标</small>
              <b>{{ fmtWan(detail.overview.sales_wan) }} / {{ fmtWan(detail.overview.target_wan) }} 万</b>
            </div>
            <div class="dlg-card">
              <small>完成率 / 同比</small>
              <b>
                {{ fmtPct(detail.overview.completion_rate_pct) }} ·
                <span :class="yoyClass(detail.overview.yoy_pct)">{{ fmtSignedPct(detail.overview.yoy_pct) }}</span>
              </b>
            </div>
            <div class="dlg-card">
              <small>双商城合计（占比）</small>
              <b>{{ fmtWan(detail.online.mall_total_wan) }} 万 ({{ fmtPct(detail.online.mall_share_pct) }})</b>
            </div>
            <div class="dlg-card">
              <small>企微添加率（{{ detail.online.wecom_mode === "period_new" ? "期间新加" : "累计已加" }}）</small>
              <b>
                {{ fmtPct(detail.online.wecom_active_rate_pct ?? detail.online.wecom_cum_rate_pct) }}
                ({{ detail.online.wecom_added_active_cnt ?? detail.online.wecom_added_cum_cnt }}/{{ detail.online.new_member_paid_cnt }})
              </b>
            </div>
            <div class="dlg-card">
              <small>全量会员总数</small>
              <b>{{ fmtNum(detail.members.total_members) }} 人</b>
            </div>
            <div class="dlg-card">
              <small>储值充值 / 提货</small>
              <b>{{ fmtWan(detail.assets.recharge_wan) }} / {{ fmtWan(detail.assets.pickup_wan) }} 万</b>
            </div>
            <div class="dlg-card">
              <small>
                积分新增 / 消化率（{{ detail.assets.points_digestion_mode === "total_deduct_over_gain" ? "全扣减" : "消费消化" }}）
              </small>
              <b>
                {{ fmtNum(detail.assets.points_gain_wan, 2) }} 万分 ·
                {{ fmtPct(detail.assets.points_digestion_rate_pct) }}
              </b>
            </div>
            <div class="dlg-card">
              <small>礼品核销 / 带动</small>
              <b>{{ fmtNum(detail.assets.gift_redeemed_cnt) }} 件 · {{ fmtWan(detail.assets.gift_driven_sales_wan) }} 万</b>
            </div>
          </div>

          <div class="box" style="margin-bottom: 14px">
            <div class="card-h">
              <h2>每日全渠道销售趋势（万元）</h2>
              <small>本期 vs 去年同期</small>
            </div>
            <div class="chart-body">
              <EChartBox :option="trendOption" height="210px" />
            </div>
          </div>

          <div class="two-col eq">
            <div class="box">
              <div class="card-h"><h2>会员等级贡献</h2></div>
              <div class="chart-body">
                <table>
                  <thead>
                    <tr>
                      <th>等级</th>
                      <th>全量人数</th>
                      <th>消费人数</th>
                      <th>贡献/万</th>
                      <th>同比</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr v-for="tr in detail.members.tiers" :key="tr.tier">
                      <td>{{ tr.tier }}</td>
                      <td>{{ fmtNum(tr.member_cnt) }}</td>
                      <td>{{ fmtNum(tr.buyer_cnt) }}</td>
                      <td><b>{{ fmtWan(tr.contrib_wan) }}</b></td>
                      <td><span :class="yoyClass(tr.yoy_pct)">{{ fmtSignedPct(tr.yoy_pct) }}</span></td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </div>

            <div class="box">
              <div class="card-h"><h2>消费时长分布（4302）</h2></div>
              <div class="chart-body">
                <table>
                  <thead>
                    <tr>
                      <th>消费时长</th>
                      <th>基数</th>
                      <th>回购人数</th>
                      <th>贡献/万</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr v-for="dr in detail.members.durations" :key="dr.bucket">
                      <td>{{ dr.label }}</td>
                      <td>{{ fmtNum(dr.member_cnt) }}</td>
                      <td>{{ fmtNum(dr.buyer_cnt) }}</td>
                      <td><b>{{ fmtWan(dr.contrib_wan) }}</b></td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </div>
          </div>
        </template>
      </div>
    </aside>
  </div>
</template>

<style scoped>
.sub-tags {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 14px;
  font-size: 13px;
  color: var(--muted);
  margin-bottom: 10px;
}
</style>
