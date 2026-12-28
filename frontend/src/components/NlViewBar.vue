<script setup lang="ts">
import { ref } from "vue";
import type { DashboardPageKey, ViewHighlightRule } from "../types";

const props = defineProps<{
  currentPage: DashboardPageKey;
  busy: boolean;
  canUndo: boolean;
  savedViewCount: number;
  activeExplanation: string;
  parseMode?: string;
  activeWarnings: string[];
  activeError: string;
  activeHighlight: ViewHighlightRule | null;
  highlightHitCount: number;
  visibleHighlightHitCount: number;
  activeTopN: number | null;
}>();

function parseModeBadge(mode?: string): { text: string; isAi: boolean } | null {
  if (!mode) return null;
  if (mode === "llm") return { text: "AI解析", isAi: true };
  if (mode === "deterministic" || mode === "deterministic_fallback") {
    return { text: "规则解析", isAi: false };
  }
  return null;
}

const emit = defineEmits<{
  (e: "submit-query", query: string): void;
  (e: "undo"): void;
  (e: "open-save"): void;
  (e: "open-saved-views"): void;
  (e: "clear-highlight"): void;
  (e: "clear-top-n"): void;
  (e: "clear-banner"): void;
}>();

const queryInput = ref("");

const QUICK_PROMPTS: string[] = [
  "高亮完成率低于60%的门店并按完成率升序",
  "切到线上销售按双商城业绩降序",
  "看同比负增长门店前10家",
  "切到会员资产按积分消化率升序",
  "恢复默认视角"
];

function submitCurrent(): void {
  const q = queryInput.value.trim();
  if (!q || props.busy) return;
  emit("submit-query", q);
}

function runQuickPrompt(q: string): void {
  if (props.busy) return;
  queryInput.value = q;
  emit("submit-query", q);
}
</script>

<template>
  <section class="box nl-bar" aria-label="自然语言分析视角">
    <div class="nl-row">
      <div class="nl-badge">智能视角</div>
      <input
        v-model="queryInput"
        class="nl-input"
        type="text"
        maxlength="300"
        :disabled="props.busy"
        placeholder="用自然语言切换分析视角，如：只看王宇负责的门店按完成率升序 / 切到线上销售看奥特莱斯双商城业绩"
        @keydown.enter.prevent="submitCurrent"
      />
      <button
        type="button"
        class="btn primary"
        :disabled="props.busy || !queryInput.trim()"
        @click="submitCurrent"
      >
        {{ props.busy ? "解析中..." : "应用视角" }}
      </button>
      <button
        v-if="props.canUndo"
        type="button"
        class="btn"
        :disabled="props.busy"
        title="恢复至应用该指令前的页面、筛选与排序状态"
        @click="emit('undo')"
      >
        撤销上次
      </button>
      <button type="button" class="btn" :disabled="props.busy" @click="emit('open-save')">
        保存视角
      </button>
      <button type="button" class="btn" :disabled="props.busy" @click="emit('open-saved-views')">
        常用视角
        <span v-if="props.savedViewCount > 0" class="pill" style="margin-left: 4px">{{ props.savedViewCount }}</span>
      </button>
    </div>

    <div class="nl-quick">
      <span class="nl-quick-lbl">快捷指令：</span>
      <button
        v-for="item in QUICK_PROMPTS"
        :key="item"
        type="button"
        class="nl-chip"
        :disabled="props.busy"
        @click="runQuickPrompt(item)"
      >
        {{ item }}
      </button>
    </div>

    <div
      v-if="props.activeExplanation || props.activeHighlight || props.activeTopN"
      class="nl-status"
    >
      <span v-if="props.activeExplanation" class="nl-exp">
        <b>当前视角：</b>{{ props.activeExplanation }}
      </span>
      <span
        v-if="parseModeBadge(props.parseMode)"
        class="nl-mode-pill"
        :class="{ ai: parseModeBadge(props.parseMode)?.isAi }"
        :title="parseModeBadge(props.parseMode)?.isAi ? '由企业大模型解析生成' : '由确定性规则引擎解析生成（零费用）'"
      >
        {{ parseModeBadge(props.parseMode)?.text }}
      </span>
      <span
        v-if="props.activeHighlight"
        class="nl-tag"
        :class="props.activeHighlight.tone === 'good' ? 'good' : 'warn'"
      >
        高亮：{{ props.activeHighlight.label || props.activeHighlight.field }}（<template
          v-if="props.activeTopN && props.visibleHighlightHitCount !== props.highlightHitCount"
        >当前显示命中 {{ props.visibleHighlightHitCount }} 家，总命中 {{ props.highlightHitCount }} 家</template><template
          v-else-if="props.activeTopN"
        >当前显示命中 {{ props.visibleHighlightHitCount }} 家</template><template v-else>命中 {{ props.highlightHitCount }} 家</template>）
        <button type="button" class="nl-x" title="清除高亮" @click="emit('clear-highlight')">×</button>
      </span>
      <span v-if="props.activeTopN" class="nl-tag">
        聚焦前 {{ props.activeTopN }} 家
        <button type="button" class="nl-x" title="显示全部门店" @click="emit('clear-top-n')">×</button>
      </span>
      <button
        v-if="props.activeExplanation && !props.activeHighlight && !props.activeTopN"
        type="button"
        class="nl-x-plain"
        title="收起提示"
        @click="emit('clear-banner')"
      >
        收起
      </button>
    </div>

    <div v-if="props.activeWarnings.length > 0" class="nl-warn">
      <div v-for="(w, idx) in props.activeWarnings" :key="idx">提示：{{ w }}</div>
    </div>
    <div v-if="props.activeError" class="nl-err">{{ props.activeError }}</div>
  </section>
</template>

<style scoped>
.nl-bar {
  padding: 10px 14px;
  margin-bottom: 14px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.nl-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.nl-badge {
  font-size: 12px;
  font-weight: 700;
  color: var(--accent);
  background: var(--tint);
  border: 1px solid var(--badge-bd);
  border-radius: 7px;
  padding: 4px 10px;
  white-space: nowrap;
}

.nl-input {
  flex: 1;
  min-width: 240px;
  height: 35px;
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 0 12px;
  background: var(--soft);
  font-size: 13px;
  transition: 0.15s;
}

.nl-input:focus {
  outline: none;
  border-color: var(--accent);
  background: var(--panel);
}

.nl-quick {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.nl-quick-lbl {
  font-size: 12px;
  color: var(--muted);
}

.nl-chip {
  border: 1px solid var(--line);
  background: var(--soft);
  color: var(--muted);
  border-radius: 999px;
  padding: 2px 10px;
  font-size: 12px;
  transition: 0.15s;
}

.nl-chip:hover:not(:disabled) {
  border-color: var(--accent);
  color: var(--accent);
  background: var(--tint);
}

.nl-status {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  padding: 7px 10px;
  border-radius: 8px;
  background: var(--soft);
  border: 1px solid var(--line);
  font-size: 12.5px;
}

.nl-exp {
  color: var(--ink);
}

.nl-mode-pill {
  font-size: 11px;
  padding: 1px 7px;
  border-radius: 999px;
  border: 1px solid var(--line);
  background: var(--panel);
  color: var(--muted);
  font-weight: 600;
  white-space: nowrap;
}

.nl-mode-pill.ai {
  background: var(--badge-bg);
  color: var(--badge-fg);
  border-color: var(--badge-bd);
}

.nl-tag {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 12px;
  background: var(--tint);
  color: var(--accent);
  font-weight: 600;
}

.nl-tag.warn {
  background: rgba(212, 91, 54, 0.12);
  color: var(--warn);
}

.nl-tag.good {
  background: rgba(0, 134, 120, 0.12);
  color: var(--good);
}

.nl-x {
  border: 0;
  background: transparent;
  color: inherit;
  font-size: 14px;
  line-height: 1;
  padding: 0 2px;
}

.nl-x-plain {
  margin-left: auto;
  border: 0;
  background: transparent;
  color: var(--muted);
  font-size: 12px;
}

.nl-warn {
  background: rgba(217, 119, 6, 0.1);
  border: 1px solid rgba(217, 119, 6, 0.28);
  color: #b45309;
  border-radius: 8px;
  padding: 6px 10px;
  font-size: 12.5px;
}

.nl-err {
  background: rgba(220, 38, 38, 0.1);
  border: 1px solid rgba(220, 38, 38, 0.25);
  color: #b91c1c;
  border-radius: 8px;
  padding: 6px 10px;
  font-size: 12.5px;
}
</style>
