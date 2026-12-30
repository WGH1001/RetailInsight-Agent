<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from "vue";
import { THEME_PRESETS, getThemePreset, type ThemeId } from "../themes";
import type { BatchSyncStatusResponse, PageKey, UserProfile } from "../types";

const props = defineProps<{
  activePage: PageKey;
  themeId: ThemeId;
  user: UserProfile;
  appVersion: string;
  batchSyncStatus?: BatchSyncStatusResponse | null;
}>();

const emit = defineEmits<{
  (e: "select-page", page: PageKey): void;
  (e: "select-theme", id: ThemeId): void;
  (e: "open-caliber"): void;
  (e: "open-model-config"): void;
  (e: "open-user-access"): void;
  (e: "open-change-password"): void;
  (e: "open-batch-sync"): void;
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

type DropdownKey = "system" | "user";
const openMenu = ref<DropdownKey | null>(null);
const systemWrapRef = ref<HTMLDivElement | null>(null);
const userWrapRef = ref<HTMLDivElement | null>(null);

function toggleMenu(key: DropdownKey): void {
  openMenu.value = openMenu.value === key ? null : key;
}

function closeMenus(): void {
  openMenu.value = null;
}

function onDocClick(ev: MouseEvent): void {
  if (!openMenu.value) return;
  const target = ev.target as Node;
  if (systemWrapRef.value?.contains(target) || userWrapRef.value?.contains(target)) {
    return;
  }
  openMenu.value = null;
}

function onDocKeydown(ev: KeyboardEvent): void {
  if (ev.key === "Escape" && openMenu.value) {
    openMenu.value = null;
  }
}

function selectPage(page: PageKey): void {
  closeMenus();
  emit("select-page", page);
}

function openModelConfig(): void {
  closeMenus();
  emit("open-model-config");
}

function openUserAccess(): void {
  closeMenus();
  emit("open-user-access");
}

function openCaliber(): void {
  closeMenus();
  emit("open-caliber");
}

function chooseTheme(id: ThemeId): void {
  emit("select-theme", id);
}

function handleOpenChangePassword(): void {
  closeMenus();
  emit("open-change-password");
}

function handleLogout(): void {
  closeMenus();
  emit("logout");
}

function handleOpenBatchSync(): void {
  closeMenus();
  emit("open-batch-sync");
}

onMounted(() => {
  document.addEventListener("click", onDocClick);
  document.addEventListener("keydown", onDocKeydown);
});

onBeforeUnmount(() => {
  document.removeEventListener("click", onDocClick);
  document.removeEventListener("keydown", onDocKeydown);
});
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
        @click="selectPage(tab.key)"
      >
        {{ tab.label }}
      </button>
    </nav>

    <div class="tools">
      <button
        v-if="props.batchSyncStatus?.status === 'running'"
        type="button"
        class="tbtn batch-sync-pill"
        :title="props.batchSyncStatus.summary_text || '后台正在同步历史月份，点击查看进度明细'"
        @click="handleOpenBatchSync"
      >
        <span class="sync-dot" aria-hidden="true" />
        <span>
          同步中 {{ props.batchSyncStatus.completed_count }}/{{ props.batchSyncStatus.total
          }}{{ props.batchSyncStatus.current_month ? ` · ${props.batchSyncStatus.current_month}` : "" }}
        </span>
      </button>

      <button
        type="button"
        class="tbtn"
        :class="{ on: props.activePage === 'data_center' }"
        @click="selectPage('data_center')"
      >
        数据管理
      </button>

      <div ref="systemWrapRef" class="menu-wrap">
        <button
          type="button"
          class="tbtn"
          :class="{ on: props.activePage === 'rules', open: openMenu === 'system' }"
          :aria-expanded="openMenu === 'system'"
          aria-haspopup="menu"
          @click.stop="toggleMenu('system')"
        >
          <span>系统管理</span>
          <span class="caret" :class="{ flipped: openMenu === 'system' }">▾</span>
        </button>

        <div v-if="openMenu === 'system'" class="drop-menu system-menu" role="menu">
          <button
            type="button"
            class="menu-item"
            :class="{ active: props.activePage === 'rules' }"
            role="menuitem"
            @click="selectPage('rules')"
          >
            <span>规则配置</span>
            <small v-if="props.activePage === 'rules'">当前</small>
          </button>

          <button type="button" class="menu-item" role="menuitem" @click="openModelConfig">
            <span>模型配置</span>
          </button>

          <button
            v-if="props.user.role === 'ADMIN'"
            type="button"
            class="menu-item"
            role="menuitem"
            @click="openUserAccess"
          >
            <span>账号权限</span>
          </button>

          <button type="button" class="menu-item" role="menuitem" @click="openCaliber">
            <span>口径说明</span>
          </button>
        </div>
      </div>

      <div ref="userWrapRef" class="menu-wrap">
        <button
          type="button"
          class="user-trigger"
          :class="{ open: openMenu === 'user' }"
          :aria-expanded="openMenu === 'user'"
          aria-haspopup="menu"
          :title="`当前账号：${props.user.username}（${roleLabel(props.user.role)}）`"
          @click.stop="toggleMenu('user')"
        >
          <span class="user-name">{{ props.user.display_name }}</span>
          <small class="user-role">{{ roleLabel(props.user.role) }}</small>
          <span class="caret" :class="{ flipped: openMenu === 'user' }">▾</span>
        </button>

        <div v-if="openMenu === 'user'" class="drop-menu user-menu" role="menu">
          <div class="user-menu-hd">
            <div class="user-menu-title">
              <strong>{{ props.user.display_name }}</strong>
              <span class="role-pill">{{ roleLabel(props.user.role) }}</span>
            </div>
            <div class="user-menu-sub">账号：{{ props.user.username }}</div>
          </div>

          <div class="menu-section-hd">
            <span>主题换肤</span>
            <small>{{ getThemePreset(props.themeId).name }}</small>
          </div>

          <div class="theme-list">
            <button
              v-for="t in THEME_PRESETS"
              :key="t.id"
              type="button"
              class="theme-opt"
              :class="{ active: t.id === props.themeId }"
              role="menuitemradio"
              :aria-checked="t.id === props.themeId"
              @click="chooseTheme(t.id)"
            >
              <span class="sw-pair">
                <i class="swatch swatch-bd" :style="{ background: t.bgPreview }" />
                <i class="swatch" :style="{ background: t.primary }" />
              </span>
              <span>{{ t.name }}</span>
              <small>{{ t.tag }}</small>
            </button>
          </div>

          <div class="menu-divider" />

          <button type="button" class="menu-item" role="menuitem" @click="handleOpenChangePassword">
            <span>修改密码</span>
          </button>

          <button type="button" class="menu-item danger" role="menuitem" @click="handleLogout">
            <span>退出登录</span>
          </button>
        </div>
      </div>
    </div>
  </header>
</template>

<style scoped>
.menu-wrap {
  position: relative;
}

.batch-sync-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  border-color: var(--accent);
  background: var(--tint);
  color: var(--accent);
  font-weight: 600;
  font-size: 12px;
  white-space: nowrap;
}

.sync-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--accent);
  animation: ri-pulse 1.4s ease-in-out infinite;
}

@keyframes ri-pulse {
  0%,
  100% {
    opacity: 1;
    transform: scale(1);
  }
  50% {
    opacity: 0.35;
    transform: scale(0.75);
  }
}

.tbtn.open {
  border-color: var(--accent);
  color: var(--accent);
  background: var(--soft);
}

.caret {
  font-size: 11px;
  line-height: 1;
  opacity: 0.78;
  transition: transform 0.15s ease;
}

.caret.flipped {
  transform: rotate(180deg);
}

.drop-menu {
  position: absolute;
  right: 0;
  top: calc(100% + 8px);
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: 12px;
  padding: 6px;
  box-shadow: 0 12px 32px rgba(16, 39, 61, 0.16);
  z-index: 45;
}

.system-menu {
  width: 168px;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.user-menu {
  width: 248px;
}

.menu-item {
  width: 100%;
  border: 1px solid transparent;
  background: transparent;
  border-radius: 8px;
  padding: 8px 10px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  text-align: left;
  font-size: 13px;
  color: var(--ink);
  transition: 0.14s;
}

.menu-item:hover {
  background: var(--soft);
  border-color: var(--line);
}

.menu-item.active {
  background: var(--tint);
  border-color: var(--accent);
  color: var(--accent);
  font-weight: 600;
}

.menu-item small {
  font-size: 11px;
  color: var(--accent);
  font-weight: 600;
}

.menu-item.danger {
  color: var(--warn);
  font-weight: 600;
  justify-content: center;
}

.menu-item.danger:hover {
  background: rgba(212, 91, 54, 0.1);
  border-color: rgba(212, 91, 54, 0.35);
}

.user-trigger {
  border: 1px solid var(--line);
  background: var(--soft);
  color: var(--nav-ink);
  padding: 5px 11px;
  border-radius: 999px;
  font-size: 13px;
  white-space: nowrap;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  transition: 0.15s;
}

.user-trigger:hover,
.user-trigger.open {
  border-color: var(--accent);
  background: var(--tint);
}

.user-name {
  font-weight: 600;
  color: var(--nav-ink);
}

.user-role {
  font-size: 11.5px;
  color: var(--accent);
  font-weight: 700;
}

.user-menu-hd {
  padding: 6px 8px 8px;
  border-bottom: 1px solid var(--line);
  margin-bottom: 6px;
}

.user-menu-title {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 13.5px;
  color: var(--ink);
}

.role-pill {
  font-size: 11px;
  padding: 1px 7px;
  border-radius: 999px;
  background: var(--badge-bg);
  color: var(--badge-fg);
  border: 1px solid var(--badge-bd);
  font-weight: 600;
}

.user-menu-sub {
  margin-top: 2px;
  font-size: 11.5px;
  color: var(--muted);
}

.menu-section-hd {
  font-size: 11.5px;
  color: var(--muted);
  padding: 2px 8px 5px;
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.menu-section-hd small {
  font-size: 11px;
  color: var(--accent);
  font-weight: 600;
}

.theme-list {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.theme-opt {
  width: 100%;
  border: 1px solid transparent;
  background: transparent;
  border-radius: 8px;
  padding: 6px 9px;
  display: flex;
  align-items: center;
  gap: 9px;
  text-align: left;
  font-size: 13px;
  color: var(--ink);
  transition: 0.14s;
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

.swatch-bd {
  border: 1px solid rgba(16, 39, 61, 0.16);
}

.theme-opt small {
  margin-left: auto;
  font-size: 11px;
  color: var(--muted);
  font-weight: 400;
}

.menu-divider {
  height: 1px;
  background: var(--line);
  margin: 7px 4px;
}
</style>
