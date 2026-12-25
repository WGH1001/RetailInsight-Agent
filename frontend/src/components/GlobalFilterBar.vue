<script setup lang="ts">
import type { FilterOptionsResponse, FilterState, SnapshotVersion } from "../types";

const props = defineProps<{
  title: string;
  filterState: FilterState;
  options: FilterOptionsResponse | null;
  snapshots: SnapshotVersion[];
  matchedStoreCount: number;
}>();

const emit = defineEmits<{
  (e: "update-filter", patch: Partial<FilterState>): void;
  (e: "reset"): void;
}>();

function onSelect(field: keyof FilterState, ev: Event): void {
  const val = (ev.target as HTMLSelectElement).value;
  emit("update-filter", { [field]: val, sort_by: "" });
}
</script>

<template>
  <div class="topbar">
    <div class="title-wrap">
      <h1>{{ props.title }}</h1>
      <span v-if="props.options" class="submeta">
        {{ props.options.version.region }} ·
        {{ props.options.version.period_start || props.options.version.target_month }}
        <template v-if="props.options.version.period_end">～{{ props.options.version.period_end }}</template>
        · 筛选命中 {{ props.matchedStoreCount }} 家门店
      </span>
    </div>

    <div class="filters">
      <select
        v-if="props.snapshots.length > 0"
        aria-label="数据版本"
        :value="props.filterState.version_id || props.options?.version.version_id || ''"
        @change="onSelect('version_id', $event)"
      >
        <option v-for="v in props.snapshots" :key="v.version_id" :value="v.version_id">
          {{ v.target_month || "未知月" }} · {{ v.title }}{{ v.is_active ? "（激活）" : "" }}
        </option>
      </select>

      <select
        aria-label="管理条线"
        :class="{ sel: !!props.filterState.line }"
        :value="props.filterState.line"
        @change="onSelect('line', $event)"
      >
        <option value="">全部管理条线</option>
        <option v-for="ln in props.options?.options.lines || []" :key="ln" :value="ln">{{ ln }} 组</option>
      </select>

      <select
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
        aria-label="品牌"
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
