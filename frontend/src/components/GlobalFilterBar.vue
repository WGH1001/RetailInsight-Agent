<script setup lang="ts">
import { computed } from "vue";
import type { FilterOptionsResponse, FilterState, SnapshotVersion } from "../types";
import { fmtShortTimeCn } from "../utils/format";

const props = defineProps<{
  title: string;
  filterState: FilterState;
  options: FilterOptionsResponse | null;
  snapshots: SnapshotVersion[];
  matchedStoreCount: number;
  hideVersionSelect?: boolean;
  periodOverride?: string;
}>();

const emit = defineEmits<{
  (e: "update-filter", patch: Partial<FilterState>): void;
  (e: "reset"): void;
}>();

function onSelect(field: keyof FilterState, ev: Event): void {
  const val = (ev.target as HTMLSelectElement).value;
  emit("update-filter", { [field]: val, sort_by: "" });
}

function formatVersionLabel(v: SnapshotVersion): string {
  const month = v.target_month || (v.period_start ? v.period_start.slice(0, 7) : "未标月");
  const period =
    v.period_start && v.period_end && v.period_start.length >= 10 && v.period_end.length >= 10
      ? `${v.period_start.slice(5).replace("-", ".")}~${v.period_end.slice(5).replace("-", ".")}`
      : "";
  const stamp = fmtShortTimeCn(v.created_at);
  const srcPrefix = v.source_type === "weboperon" ? "" : "手工 ";
  const innerParts = [period, stamp ? `${srcPrefix}${stamp}` : srcPrefix.trim()].filter(Boolean);
  const suffix = v.is_active ? " · 当前" : "";
  return innerParts.length > 0 ? `${month}（${innerParts.join(" · ")}）${suffix}` : `${month}${suffix}`;
}

const currentVersionTooltip = computed(() => {
  const id = props.filterState.version_id || props.options?.version.version_id || "";
  const v = props.snapshots.find((x) => x.version_id === id);
  if (!v) return "";
  const batch = v.upstream_job_id ? ` | 上游批次：${v.upstream_job_id}` : " | 来源：手工上传";
  return `版本编号：${v.version_id}${batch}`;
});
const currentBrandTooltip = computed(() => {
  if (!props.filterState.brand) return "全部品牌";
  const matched = props.options?.options.brands.find((b) => b.code === props.filterState.brand);
  return matched ? matched.label : props.filterState.brand;
});
</script>

<template>
  <div class="topbar">
    <div class="title-wrap">
      <h1>{{ props.title }}</h1>
      <span v-if="props.options" class="submeta">
        {{ props.options.version.region }} ·
        <template v-if="props.periodOverride">{{ props.periodOverride }}</template>
        <template v-else>
          {{ props.options.version.period_start || props.options.version.target_month }}
          <template v-if="props.options.version.period_end">～{{ props.options.version.period_end }}</template>
        </template>
        · 筛选命中 {{ props.matchedStoreCount }} 家门店
      </span>
    </div>

    <div class="filters">
      <select
        v-if="!props.hideVersionSelect && props.snapshots.length > 0"
        class="flt-ver"
        aria-label="数据版本"
        :title="currentVersionTooltip"
        :value="props.filterState.version_id || props.options?.version.version_id || ''"
        @change="onSelect('version_id', $event)"
      >
        <option v-for="v in props.snapshots" :key="v.version_id" :value="v.version_id">
          {{ formatVersionLabel(v) }}
        </option>
      </select>

      <select
        class="flt-line"
        aria-label="管理条线"
        :class="{ sel: !!props.filterState.line }"
        :value="props.filterState.line"
        @change="onSelect('line', $event)"
      >
        <option value="">全部管理条线</option>
        <option v-for="ln in props.options?.options.lines || []" :key="ln" :value="ln">{{ ln }} 组</option>
      </select>

      <select
        class="flt-sup"
        aria-label="运营负责人"
        :class="{ sel: !!props.filterState.supervisor }"
        :value="props.filterState.supervisor"
        @change="onSelect('supervisor', $event)"
      >
        <option value="">全部运营负责人</option>
        <option v-for="sup in props.options?.options.supervisors || []" :key="sup" :value="sup">
          {{ sup }}
        </option>
      </select>

      <select
        class="flt-brand"
        aria-label="品牌"
        :title="currentBrandTooltip"
        :class="{ sel: !!props.filterState.brand }"
        :value="props.filterState.brand"
        @change="onSelect('brand', $event)"
      >
        <option value="">全部品牌</option>
        <option v-for="b in props.options?.options.brands || []" :key="b.code" :value="b.code">
          {{ b.label }}
        </option>
      </select>

      <select
        class="flt-biz"
        aria-label="业态"
        :class="{ sel: !!props.filterState.biz_type }"
        :value="props.filterState.biz_type"
        @change="onSelect('biz_type', $event)"
      >
        <option value="">全部业态</option>
        <option v-for="bt in props.options?.options.biz_types || []" :key="bt" :value="bt">{{ bt }}</option>
      </select>

      <button type="button" class="btn" @click="emit('reset')">重置</button>
    </div>
  </div>
</template>
