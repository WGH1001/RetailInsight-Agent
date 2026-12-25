<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from "vue";
import { THEME_PRESETS, getThemePreset, type ThemeId } from "../themes";
import type { PageKey, UserProfile } from "../types";

const props = defineProps<{
  activePage: PageKey;
  themeId: ThemeId;
  user: UserProfile;
  appVersion: string;
}>();

const emit = defineEmits<{
  (e: "select-page", page: PageKey): void;
  (e: "select-theme", id: ThemeId): void;
  (e: "open-caliber"): void;
  (e: "open-model-config"): void;
  (e: "open-user-access"): void;
  (e: "logout"): void;
}>();

const DASH_TABS: { key: PageKey; label: string }[] = [
  { key: "overview", label: "数据概览" },
  { key: "online_sales", label: "线上销售" },
  { key: "member_structure", label: "会员结构" },
  { key: "member_assets", label: "会员资产" },
  { key: "multi_month", label: "多月趋势" },
  { key: "ai_brief", label: "经营简报" }
];

const ROLE_LABELS: Record<string, string> = {
  ADMIN: "管理员",
  ANALYST: "分析师",
  VIEWER: "只读"
};

function roleLabel(role: string): string {
  return ROLE_LABELS[role] || role;
}

const themeMenuOpen = ref(false);
const themeWrapRef = ref<HTMLDivElement | null>(null);

function onDocClick(ev: MouseEvent): void {
  if (themeMenuOpen.value && themeWrapRef.value && !themeWrapRef.value.contains(ev.target as Node)) {
    themeMenuOpen.value = false;
  }
}

function chooseTheme(id: ThemeId): void {
  themeMenuOpen.value = false;
  emit("select-theme", id);
}

onMounted(() => document.addEventListener("click", onDocClick));
onBeforeUnmount(() => document.removeEventListener("click", onDocClick));
</script>

<template>
  <header class="app-header">
    <div class="logo">
      <span class="logo-mark">RI</span>
      <span>零售经营看板</span>
      <span class="badge">V{{ props.appVersion }} · 24表精准核算</span>
    </div>

    <nav class="nav-tabs" aria-label="主导航">
      <button
        v-for="tab in DASH_TABS"
        :key="tab.key"
        type="button"
        :class="{ on: props.activePage === tab.key }"
        @click="emit('select-page', tab.key)"
      >
        {{ tab.label }}
      </button>
    </nav>

    <div class="tools">
      <button
        type="button"
        class="tbtn"
        :class="{ on: props.activePage === 'rules' }"
        @click="emit('select-page', 'rules')"
      >
        规则配置
      </button>

      <button
        type="button"
        class="tbtn"
        :class="{ on: props.activePage === 'data_center' }"
        @click="emit('select-page', 'data_center')"
      >
        数据管理
      </button>

      <button
        v-if="props.user.role === 'ADMIN'"
        type="button"
        class="tbtn"
        @click="emit('open-user-access')"
      >
        账号权限
      </button>

      <button type="button" class="tbtn" @click="emit('open-model-config')">模型配置</button>

      <button type="button" class="tbtn" @click="emit('open-caliber')">口径说明</button>

      <div ref="themeWrapRef" class="theme-wrap">
        <button type="button" class="tbtn" @click.stop="themeMenuOpen = !themeMenuOpen">
          <i class="swatch" :style="{ background: getThemePreset(props.themeId).primary }" />
          <span>换肤 · {{ getThemePreset(props.themeId).name }}</span>
        </button>

        <div v-if="themeMenuOpen" class="theme-menu">
          <div class="theme-menu-hd">
            <span>主题皮肤（浅色主调）</span>
            <span>{{ THEME_PRESETS.length }} 组预设</span>
          </div>
          <button
            v-for="t in THEME_PRESETS"
            :key="t.id"
            type="button"
            class="theme-opt"
            :class="{ active: t.id === props.themeId }"
            @click="chooseTheme(t.id)"
          >
            <span class="sw-pair">
              <i class="swatch" :style="{ background: t.bgPreview }" />
              <i class="swatch" :style="{ background: t.primary }" />
            </span>
            <span>{{ t.name }}</span>
            <small>{{ t.tag }}</small>
          </button>
        </div>
      </div>

      <span class="user-chip" :title="`当前账号：${props.user.username}（${roleLabel(props.user.role)}）`">
        {{ props.user.display_name }}
        <small>{{ roleLabel(props.user.role) }}</small>
      </span>
      <button type="button" class="tbtn" @click="emit('logout')">退出</button>
    </div>
  </header>
</template>

<style scoped>
.theme-wrap {
  position: relative;
}

.theme-menu {
  position: absolute;
  right: 0;
  top: calc(100% + 8px);
  width: 242px;
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: 12px;
  padding: 8px;
  box-shadow: 0 12px 32px rgba(16, 39, 61, 0.16);
  z-index: 45;
}

.theme-menu-hd {
  font-size: 11.5px;
  color: var(--muted);
  padding: 4px 8px 6px;
  border-bottom: 1px solid var(--line);
  margin-bottom: 6px;
  display: flex;
  justify-content: space-between;
}

.theme-opt {
  width: 100%;
  border: 1px solid transparent;
  background: transparent;
  border-radius: 8px;
  padding: 7px 9px;
  display: flex;
  align-items: center;
  gap: 9px;
  text-align: left;
  font-size: 13px;
  color: var(--ink);
}

.theme-opt:hover {
  background: var(--soft);
  border-color: var(--line);
}

.theme-opt.active {
  background: var(--tint);
  border-color: var(--accent);
  color: var(--accent);
  font-weight: 600;
}

.sw-pair {
  display: inline-flex;
  align-items: center;
  gap: 3px;
}

.theme-opt small {
  margin-left: auto;
  font-size: 11px;
  color: var(--muted);
  font-weight: 400;
}

.user-chip {
  font-size: 12.5px;
  color: var(--muted);
  padding: 4px 10px;
  border-radius: 999px;
  background: var(--soft);
  border: 1px solid var(--line);
  white-space: nowrap;
}

.user-chip small {
  margin-left: 5px;
  color: var(--accent);
  font-weight: 700;
}
</style>
