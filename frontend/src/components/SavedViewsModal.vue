<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { api, ApiError } from "../api";
import type { DashboardPageKey, SavedViewRecord, SavedViewSpec, UserProfile } from "../types";
import { fmtShortTimeCn } from "../utils/format";
import { useEscapeClose } from "../utils/useEscapeClose";

const props = defineProps<{
  visible: boolean;
  mode: "list" | "save";
  user: UserProfile;
  currentPage: DashboardPageKey;
  currentSpec: SavedViewSpec;
  views: SavedViewRecord[];
}>();

const emit = defineEmits<{
  (e: "close"): void;
  (e: "apply-view", view: SavedViewRecord): void;
  (e: "refresh-views"): void;
}>();

useEscapeClose(
  () => props.visible,
  () => emit("close")
);

const PAGE_LABELS: Record<DashboardPageKey, string> = {
  overview: "数据概览",
  online_sales: "线上销售",
  member_structure: "会员结构",
  member_assets: "会员资产"
};

const SORT_LABELS: Record<string, string> = {
  store_name: "店铺",
  supervisor: "运营负责人",
  brand: "品牌",
  line: "条线",
  biz_type: "业态",
  target_wan: "目标",
  sales_wan: "销售达成",
  completion_rate_pct: "目标完成率",
  prior_wan: "同期销售",
  yoy_pct: "销售同比",
  atv_yuan: "客单价",
  upt: "客单件",
  big_order_cnt: "5千+大单",
  four_plus_rate_pct: "一单四+占比",
  total_sales_wan: "总销售",
  eeka_mall_sales_wan: "EEKA商城业绩",
  eeka_mall_share_pct: "EEKA商城占比",
  brand_mall_sales_wan: "品牌商城业绩",
  brand_mall_share_pct: "品牌商城占比",
  wecom_rate_pct: "企微添加率",
  exec_rate_pct: "任务执行率",
  invite_rate_pct: "邀约维护率",
  member_total: "会员总数",
  gold_plus_repurchase_rate_pct: "金卡+回购率",
  gold_plus_contrib_wan: "金卡+贡献",
  birthday_repurchase_rate_pct: "生日回购率",
  seg_6a_repurchase_rate_pct: "6A回购率",
  recharge_wan: "储值充值",
  pickup_wan: "提货金额",
  stored_balance_wan: "储值余额",
  points_digestion_rate_pct: "积分消化率",
  gift_redeemed_cnt: "礼品核销量",
  gift_usage_rate_pct: "礼品使用率",
  gift_driven_sales_wan: "礼品带动业绩"
};

const activeTab = ref<"all" | "mine" | "shared">("all");
const saveName = ref("");
const saveShared = ref(false);
const busy = ref("");
const errorMsg = ref("");
const okMsg = ref("");

const canShare = computed(() => props.user.role === "ADMIN" || props.user.role === "ANALYST");

const filteredViews = computed(() => {
  if (activeTab.value === "mine") return props.views.filter((v) => v.is_owner);
  if (activeTab.value === "shared") return props.views.filter((v) => v.is_shared);
  return props.views;
});

watch(
  () => [props.visible, props.mode],
  () => {
    if (!props.visible) return;
    errorMsg.value = "";
    okMsg.value = "";
    if (props.mode === "save") {
      const parts: string[] = [PAGE_LABELS[props.currentPage]];
      if (props.currentSpec.supervisor) parts.push(props.currentSpec.supervisor);
      if (props.currentSpec.line) parts.push(`${props.currentSpec.line}组`);
      if (props.currentSpec.brand) parts.push(`${props.currentSpec.brand}品牌`);
      if (props.currentSpec.biz_type) parts.push(props.currentSpec.biz_type);
      saveName.value = parts.join(" · ");
      saveShared.value = false;
    }
  }
);

function summarizeSpec(spec: SavedViewSpec): string[] {
  const tags: string[] = [];
  if (spec.line) tags.push(`条线:${spec.line}组`);
  if (spec.supervisor) tags.push(`负责人:${spec.supervisor}`);
  if (spec.brand) tags.push(`品牌:${spec.brand}`);
  if (spec.biz_type) tags.push(`业态:${spec.biz_type}`);
  if (spec.keyword) tags.push(`搜索:${spec.keyword}`);
  if (spec.sort_by) tags.push(`排序:${SORT_LABELS[spec.sort_by] || spec.sort_by}(${spec.sort_asc ? "升" : "降"})`);
  if (spec.highlight) tags.push(`高亮:${spec.highlight.label || spec.highlight.field}`);
  if (spec.top_n) tags.push(`前${spec.top_n}家`);
  if (!spec.hide_closed_zero) tags.push("含撤店");
  if (tags.length === 0) tags.push("默认全区视角");
  return tags;
}

async function handleSave(): Promise<void> {
  const cleanName = saveName.value.trim();
  if (!cleanName) {
    errorMsg.value = "请填写常用视角名称";
    return;
  }
  busy.value = "save";
  errorMsg.value = "";
  okMsg.value = "";
  try {
    await api.createSavedView({
      name: cleanName,
      page_key: props.currentPage,
      is_shared: canShare.value ? saveShared.value : false,
      view_spec: props.currentSpec
    });
    okMsg.value = `已保存常用视角「${cleanName}」`;
    saveName.value = "";
    emit("refresh-views");
  } catch (err) {
    errorMsg.value = err instanceof ApiError ? err.message : "保存常用视角失败";
  } finally {
    busy.value = "";
  }
}

async function handleToggleShare(view: SavedViewRecord): Promise<void> {
  busy.value = `share:${view.id}`;
  errorMsg.value = "";
  okMsg.value = "";
  try {
    await api.updateSavedView(view.id, { is_shared: !view.is_shared });
    okMsg.value = !view.is_shared ? `已将「${view.name}」设为团队共享视角` : `已将「${view.name}」取消共享`;
    emit("refresh-views");
  } catch (err) {
    errorMsg.value = err instanceof ApiError ? err.message : "更新共享状态失败";
  } finally {
    busy.value = "";
  }
}

async function handleDelete(view: SavedViewRecord): Promise<void> {
  if (!window.confirm(`确认删除常用视角「${view.name}」？`)) return;
  busy.value = `del:${view.id}`;
  errorMsg.value = "";
  okMsg.value = "";
  try {
    await api.deleteSavedView(view.id);
    okMsg.value = `已删除常用视角「${view.name}」`;
    emit("refresh-views");
  } catch (err) {
    errorMsg.value = err instanceof ApiError ? err.message : "删除常用视角失败";
  } finally {
    busy.value = "";
  }
}
</script>

<template>
  <div v-if="props.visible" class="modal-mask" @click.self="emit('close')">
    <div class="modal-card" style="max-width: 780px">
      <div class="dlg-h">
        <h3>{{ props.mode === "save" ? "保存当前分析视角" : "常用视角管理" }}</h3>
        <button type="button" class="btn" @click="emit('close')">关闭</button>
      </div>

      <div class="dlg-b">
        <div v-if="errorMsg" class="banner err" style="margin-bottom: 10px">{{ errorMsg }}</div>
        <div v-if="okMsg" class="banner ok" style="margin-bottom: 10px">{{ okMsg }}</div>

        <!-- 保存当前视角表单 -->
        <div class="save-box">
          <div class="sb-title">
            保存当前「{{ PAGE_LABELS[props.currentPage] }}」视图配置
          </div>
          <div class="sb-tags">
            <span v-for="(t, i) in summarizeSpec(props.currentSpec)" :key="i" class="pill">{{ t }}</span>
          </div>
          <div class="sb-row">
            <input
              v-model="saveName"
              class="search"
              style="flex: 1; min-width: 220px"
              maxlength="96"
              placeholder="请输入视角名称（如：王宇滞后门店跟进）"
              @keydown.enter.prevent="handleSave"
            />
            <label v-if="canShare" class="share-chk">
              <input v-model="saveShared" type="checkbox" />
              发布为团队共享视角
            </label>
            <button type="button" class="btn primary" :disabled="busy === 'save'" @click="handleSave">
              {{ busy === "save" ? "保存中..." : "保存为常用视角" }}
            </button>
          </div>
        </div>

        <!-- 已有常用视角列表 -->
        <div class="list-hd">
          <div class="sub-tabs">
            <button type="button" class="sub-tab" :class="{ on: activeTab === 'all' }" @click="activeTab = 'all'">
              全部 ({{ props.views.length }})
            </button>
            <button type="button" class="sub-tab" :class="{ on: activeTab === 'mine' }" @click="activeTab = 'mine'">
              我创建的 ({{ props.views.filter((v) => v.is_owner).length }})
            </button>
            <button type="button" class="sub-tab" :class="{ on: activeTab === 'shared' }" @click="activeTab = 'shared'">
              团队共享 ({{ props.views.filter((v) => v.is_shared).length }})
            </button>
          </div>
        </div>

        <div class="views-list">
          <div v-for="v in filteredViews" :key="v.id" class="view-item">
            <div class="vi-main">
              <div class="vi-top">
                <b>{{ v.name }}</b>
                <span class="pill">{{ v.page_label }}</span>
                <span class="tag" :class="v.is_shared ? 'ok' : 'strip'">
                  {{ v.is_shared ? "团队共享" : "个人视角" }}
                </span>
                <small class="vi-meta">{{ v.owner_username }} · {{ fmtShortTimeCn(v.created_at) }}</small>
              </div>
              <div class="vi-tags">
                <span v-for="(t, i) in summarizeSpec(v.view_spec)" :key="i" class="spec-chip">{{ t }}</span>
              </div>
            </div>

            <div class="vi-actions">
              <button
                type="button"
                class="btn primary"
                style="height: 28px; padding: 0 10px; font-size: 12px"
                @click="
                  emit('apply-view', v);
                  emit('close');
                "
              >
                立即应用
              </button>
              <button
                v-if="v.can_edit && canShare"
                type="button"
                class="btn"
                style="height: 28px; padding: 0 9px; font-size: 12px"
                :disabled="!!busy"
                @click="handleToggleShare(v)"
              >
                {{ v.is_shared ? "取消共享" : "设为共享" }}
              </button>
              <button
                v-if="v.can_delete"
                type="button"
                class="btn danger"
                style="height: 28px; padding: 0 9px; font-size: 12px"
                :disabled="!!busy"
                @click="handleDelete(v)"
              >
                删除
              </button>
            </div>
          </div>

          <div v-if="filteredViews.length === 0" class="empty-state" style="padding: 20px">
            暂无已保存的常用视角，可直接在上方保存当前分析条件。
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.save-box {
  background: var(--soft);
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 12px 14px;
  margin-bottom: 14px;
}

.sb-title {
  font-size: 13.5px;
  font-weight: 700;
  margin-bottom: 8px;
}

.sb-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 10px;
}

.sb-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.share-chk {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12.5px;
  color: var(--muted);
  cursor: pointer;
}

.list-hd {
  margin-bottom: 10px;
}

.sub-tabs {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}

.sub-tab {
  border: 1px solid var(--line);
  background: var(--soft);
  color: var(--muted);
  padding: 5px 11px;
  border-radius: 8px;
  font-size: 12.5px;
  font-weight: 600;
}

.sub-tab.on {
  background: var(--tint);
  border-color: var(--accent);
  color: var(--accent);
}

.views-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 340px;
  overflow-y: auto;
}

.view-item {
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 10px 12px;
  background: var(--panel);
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.vi-main {
  flex: 1;
  min-width: 240px;
}

.vi-top {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 6px;
}

.vi-meta {
  font-size: 11.5px;
  color: var(--muted);
  margin-left: auto;
}

.vi-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}

.spec-chip {
  font-size: 11.5px;
  color: var(--muted);
  background: var(--soft);
  border: 1px solid var(--line);
  border-radius: 5px;
  padding: 1px 7px;
}

.vi-actions {
  display: flex;
  align-items: center;
  gap: 6px;
}
</style>
