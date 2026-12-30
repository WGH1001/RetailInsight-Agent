<script setup lang="ts">
import type { FilterOptionsResponse } from "../types";
import { useEscapeClose } from "../utils/useEscapeClose";

const props = defineProps<{
  visible: boolean;
  options: FilterOptionsResponse | null;
}>();

const emit = defineEmits<{
  (e: "close"): void;
}>();

useEscapeClose(
  () => props.visible,
  () => emit("close")
);
</script>

<template>
  <div v-if="props.visible" class="modal-mask" @click.self="emit('close')">
    <div class="modal-card">
      <div class="dlg-h">
        <h3>指标口径与多源核对说明</h3>
        <button type="button" class="btn" @click="emit('close')">关闭</button>
      </div>
      <div class="dlg-b">
        <p v-if="props.options">
          <b>当前版本</b>：<code>{{ props.options.version.version_id }}</code>
          （上游采集批次 <code>{{ props.options.version.upstream_job_id || "手工上传" }}</code>，
          周期 <b>{{ props.options.version.period_start }} ～ {{ props.options.version.period_end }}</b>，
          规则方案：<b>{{ props.options.rule.name }}</b>）。
        </p>
        <p v-if="props.options?.version.four_way_sales_wan">
          <b>核心四方销售核对</b>：<code>2106</code> 全渠道总销售 = <code>4203</code> 区域 =
          <code>2101</code> 区域 = <code>2101</code> 店铺明细汇总 =
          <b>{{ props.options.version.four_way_sales_wan }} 万元</b>（高精度核对零误差；<code>4406</code>
          礼品表附带的门店总销售额作为参考对照项单独展示，避免 BI 主题表刷新时差影响整批状态）。
        </p>
        <ul>
          <li>
            <b>数据概览</b>：门店同期默认取 <code>2101</code> 店铺明细（确认为撤店差异，规则配置支持切
            <code>4204</code>）；目标完成率附当月「序时时间进度（已过天数 ÷ 当月自然总天数）」参考，可在规则工作台切换按月度全额目标或按序时进度触发红黄绿预警；品牌 <code>L</code> 自动并入 <code>N</code>，条线统一
            <code>KR / N / XCEM</code>，全站统一称谓「运营负责人」；每日趋势取
            <code>2106</code> 全渠道整体业绩并对照去年同期（<code>2106同期</code>）。
          </li>
          <li>
            <b>线上销售</b>：拆分「EEKA 商城」与「品牌商城小程序」业绩并展示占比总业绩，同比对照去年同期（<code>2106同期</code>）；企微添加同时保留「累计已加」与「期间新加」；EC 朋友圈/群发已剔除「无需发送」与「创建失败」；邀约维护默认统计核心 6 类（金卡/黑金卡常规及 30 天降级 + 即将升级准黑金卡 + 有效休眠生日维护）。
          </li>
          <li>
            <b>会员结构</b>：全量会员数取 <code>4104</code>（已剔除合计行防双算），消费与卡级同比取
            <code>4113</code> 当/同期；本月生日顾客人数默认取 <code>4302</code> 有效休眠生日（规则配置支持切
            <code>4104</code> 全量）；消费时长 400 天以上合并为「无效 (400天以上)」（<code>4302</code>
            同源）；「金卡生日顾客人数」当前 BI 暂无独立交叉数据源，以 <code>—</code> 展示，不做估算推演。
          </li>
          <li>
            <b>会员资产</b>：储值充值取 <code>4404</code> 本金、提货取 <code>POS</code> 本金消费、储值余额取
            <code>4404</code> 余额表；充值与提货「年度累计」按库内同年 01 月至当前月各月代表完整快照精确累加（受筛选与行级权限隔离）；取消期初积分，统一按 <code>消化积分 ÷ 新增积分</code>
            计算积分消化率；券发放与核销效率取可选扩展表 <code>4409</code>（核销率 = 核销数量 ÷ 发券数量），券核销统计取 <code>4411</code>；礼品核销取 <code>4406/4407</code>（已剔除「整体 - 汇总」末行），金卡生日礼品板块明确标注为「金卡+礼品参考（BI 暂无单独生日礼品维度）」。
          </li>
          <li>
            <b>同比与环比口径</b>：全站所有「同比」均为与去年同月同日区间对比的增长率（<code>(当期−同期)÷同期×100%</code>），比率类指标变化以「百分点」展示；当同期为 <code>0</code> 或无基数时统一显示 <code>—</code>。
          </li>
          <li>
            <b>自然周总环比与日均环比</b>：当相邻两周覆盖天数不同（如月初第 1 周仅 6 天、月末残周不足 7 天）时，「周总环比」含天数差异，「日均环比」按各自覆盖天数折算日均后再比较，更能反映真实日均销售增速。
          </li>
          <li>
            <b>准确与隐私保障</b>：全部数值由服务端高精度聚合后现算比率，分母为 0 统一展示 <code>—</code>；
            <code>4113/4407/4404/POS/2106</code> 含客资报表入库即执行隐私加密脱敏，原始文件落盘只读保护。
          </li>
        </ul>
      </div>
    </div>
  </div>
</template>
