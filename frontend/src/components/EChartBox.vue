<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from "vue";
import * as echarts from "echarts";
import type { ECharts, EChartsCoreOption } from "echarts";

const props = withDefaults(
  defineProps<{
    option: EChartsCoreOption;
    height?: string;
  }>(),
  { height: "240px" }
);

const rootEl = ref<HTMLDivElement | null>(null);
let chart: ECharts | null = null;
let ro: ResizeObserver | null = null;

function renderChart(): void {
  if (!rootEl.value) return;
  if (rootEl.value.clientWidth === 0 || rootEl.value.clientHeight === 0) return;
  if (!chart) {
    chart = echarts.init(rootEl.value);
  }
  chart.setOption(props.option, { notMerge: true });
}

onMounted(() => {
  renderChart();
  if (rootEl.value && typeof ResizeObserver !== "undefined") {
    ro = new ResizeObserver(() => {
      if (!rootEl.value || rootEl.value.clientWidth === 0 || rootEl.value.clientHeight === 0) return;
      if (!chart) {
        renderChart();
      } else {
        chart.resize();
      }
    });
    ro.observe(rootEl.value);
  }
});

watch(
  () => props.option,
  () => {
    renderChart();
  },
  { deep: true }
);

onBeforeUnmount(() => {
  if (ro) {
    ro.disconnect();
    ro = null;
  }
  if (chart) {
    chart.dispose();
    chart = null;
  }
});
</script>

<template>
  <div ref="rootEl" :style="{ width: '100%', height: props.height }" />
</template>
