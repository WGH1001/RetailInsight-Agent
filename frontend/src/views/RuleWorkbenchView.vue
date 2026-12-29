<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { api, ApiError } from "../api";
import type {
  RulePreviewResponse,
  RuleProfileConfig,
  RuleProfileRecord,
  RuleStoreDimItem,
  RuleStoresResponse,
  StoreOverrideRule,
  UserProfile
} from "../types";
import { fmtDateTimeCn, fmtNum, fmtPct, fmtWan } from "../utils/format";

const props = defineProps<{
  user: UserProfile;
  versionId: string;
}>();

const emit = defineEmits<{
  (e: "rules-applied"): void;
  (e: "back-dashboard"): void;
}>();

type WorkbenchTab = "caliber" | "stores" | "dicts" | "thresholds" | "history";

const activeTab = ref<WorkbenchTab>("caliber");
const loading = ref(true);
const busy = ref("");
const notice = ref<{ kind: "ok" | "err"; text: string } | null>(null);

const activeRecord = ref<RuleProfileRecord | null>(null);
const draftName = ref("东北区域默认经营口径");
const draft = ref<RuleProfileConfig | null>(null);
const storesData = ref<RuleStoresResponse | null>(null);
const historyList = ref<RuleProfileRecord[]>([]);
const previewData = ref<RulePreviewResponse | null>(null);

// 门店搜索过滤
const storeKw = ref("");
const onlyOverridden = ref(false);
const supFilter = ref("");

// 新增字典项草稿
const newMergeFrom = ref("");
const newMergeTo = ref("N");
const newLineBrand = ref("");
const newLineTarget = ref("XCEM");
const newLabelCode = ref("");
const newLabelText = ref("");

const isRestrictedScope = computed(() => (props.user.scope_supervisors?.length || 0) > 0);
const canWrite = computed(
  () => (props.user.role === "ADMIN" || props.user.role === "ANALYST") && !isRestrictedScope.value
);
const isAdmin = computed(() => props.user.role === "ADMIN" && !isRestrictedScope.value);

const overriddenCount = computed(() => (draft.value ? Object.keys(draft.value.store_overrides).length : 0));

const ecAllTasks = computed<string[]>(() => {
  const fromSnap = storesData.value?.ec_all_task_names || [];
  const fromDraft = draft.value?.caliber.ec_invite_task_names || [];
  return Array.from(new Set([...fromSnap, ...fromDraft]));
});

const coreInviteSet = computed(() => new Set(storesData.value?.core_invite_tasks || []));

const filteredStores = computed<RuleStoreDimItem[]>(() => {
  const all = storesData.value?.stores || [];
  const kw = storeKw.value.trim().toLowerCase();
  const overrides = draft.value?.store_overrides || {};
  return all.filter((s) => {
    const hasOv = Boolean(overrides[s.store_name]);
    if (onlyOverridden.value && !hasOv) return false;
    const effSup = overrides[s.store_name]?.supervisor ?? s.effective_supervisor;
    if (supFilter.value && effSup !== supFilter.value) return false;
    if (kw && !s.store_name.toLowerCase().includes(kw) && !effSup.toLowerCase().includes(kw)) return false;
    return true;
  });
});

function cloneConfig(cfg: RuleProfileConfig): RuleProfileConfig {
  return JSON.parse(JSON.stringify(cfg)) as RuleProfileConfig;
}

async function loadAll(): Promise<void> {
  loading.value = true;
  notice.value = null;
  try {
    const [ruleRes, histRes] = await Promise.all([api.getActiveRules(), api.listRuleHistory(25)]);
    activeRecord.value = ruleRes.rule;
    draftName.value = ruleRes.rule.name;
    const loadedCfg = cloneConfig(ruleRes.rule.config);
    if (!loadedCfg.caliber.completion_benchmark_mode) {
      loadedCfg.caliber.completion_benchmark_mode = "monthly_target";
    }
    draft.value = loadedCfg;
    historyList.value = histRes.history;
    try {
      storesData.value = await api.listRuleStores(props.versionId || undefined);
    } catch {
      storesData.value = null;
    }
  } catch (err) {
    notice.value = { kind: "err", text: err instanceof ApiError ? err.message : "加载规则配置失败" };
  } finally {
    loading.value = false;
  }
}

onMounted(() => {
  void loadAll();
});

watch(
  () => props.versionId,
  (nextVid, prevVid) => {
    if (!nextVid || nextVid === prevVid) return;
    // 切换/同步新版本时仅刷新门店维度清单，保留用户未保存的规则草稿与试算预览
    void api
      .listRuleStores(nextVid)
      .then((res) => {
        storesData.value = res;
      })
      .catch(() => {});
  }
);

// --------------------------------------------------------------------
// EC 13 类邀约白名单
// --------------------------------------------------------------------
function isTaskChecked(taskName: string): boolean {
  if (!draft.value) return false;
  const list = draft.value.caliber.ec_invite_task_names;
  if (list.length === 0) return true; // 空列表语义 = 全部任务
  return list.includes(taskName);
}

function toggleEcTask(taskName: string): void {
  if (!draft.value || !canWrite.value) return;
  const all = ecAllTasks.value;
  let cur = [...draft.value.caliber.ec_invite_task_names];
  if (cur.length === 0) {
    cur = [...all];
  }
  if (cur.includes(taskName)) {
    cur = cur.filter((t) => t !== taskName);
  } else {
    cur.push(taskName);
  }
  draft.value.caliber.ec_invite_task_names = cur.length === all.length ? [] : cur;
  previewData.value = null;
}

function selectCoreTasks(): void {
  if (!draft.value || !canWrite.value) return;
  const core = storesData.value?.core_invite_tasks || [
    "黑金卡_常规",
    "30天即将降级_黑金卡",
    "金卡_常规",
    "30天即将降级_金卡",
    "即将升级_准黑金卡",
    "有效休眠生日维护"
  ];
  draft.value.caliber.ec_invite_task_names = [...core];
  previewData.value = null;
}

function selectAllTasks(): void {
  if (!draft.value || !canWrite.value) return;
  draft.value.caliber.ec_invite_task_names = [];
  previewData.value = null;
}

// --------------------------------------------------------------------
// 门店归属覆写
// --------------------------------------------------------------------
function getOverride(storeName: string): StoreOverrideRule {
  return draft.value?.store_overrides[storeName] || {};
}

function setStoreField(
  store: RuleStoreDimItem,
  field: keyof StoreOverrideRule,
  val: string | boolean | null
): void {
  if (!draft.value || !canWrite.value) return;
  const cur: StoreOverrideRule = { ...(draft.value.store_overrides[store.store_name] || {}) };
  if (val === "" || val === null) {
    delete cur[field];
  } else if (field === "is_closed") {
    if (Boolean(val) === store.raw_is_closed) delete cur.is_closed;
    else cur.is_closed = Boolean(val);
  } else {
    const strVal = String(val);
    const rawMap: Record<string, string> = {
      supervisor: store.raw_supervisor,
      line_name: store.raw_line,
      brand_code: store.raw_brand,
      biz_type: store.raw_biz_type
    };
    if (strVal === rawMap[field]) delete cur[field];
    else (cur as Record<string, unknown>)[field] = strVal;
  }

  if (Object.keys(cur).length === 0) {
    const next = { ...draft.value.store_overrides };
    delete next[store.store_name];
    draft.value.store_overrides = next;
  } else {
    draft.value.store_overrides = { ...draft.value.store_overrides, [store.store_name]: cur };
  }
  previewData.value = null;
}

function clearStoreOverride(storeName: string): void {
  if (!draft.value || !canWrite.value) return;
  const next = { ...draft.value.store_overrides };
  delete next[storeName];
  draft.value.store_overrides = next;
  previewData.value = null;
}

// --------------------------------------------------------------------
// 品牌合并 / 条线 / 展示名 / 渠道关键词字典
// --------------------------------------------------------------------
function addBrandMerge(): void {
  if (!draft.value || !canWrite.value) return;
  const from = newMergeFrom.value.trim().toUpperCase();
  const to = newMergeTo.value.trim().toUpperCase();
  if (!from || !to) return;
  draft.value.brand_merge_map = { ...draft.value.brand_merge_map, [from]: to };
  newMergeFrom.value = "";
  previewData.value = null;
}

function removeBrandMerge(key: string): void {
  if (!draft.value || !canWrite.value) return;
  const next = { ...draft.value.brand_merge_map };
  delete next[key];
  draft.value.brand_merge_map = next;
  previewData.value = null;
}

function addLineBrand(): void {
  if (!draft.value || !canWrite.value) return;
  const b = newLineBrand.value.trim().toUpperCase();
  const ln = newLineTarget.value.trim();
  if (!b || !ln) return;
  draft.value.line_brand_map = { ...draft.value.line_brand_map, [b]: ln };
  newLineBrand.value = "";
  previewData.value = null;
}

function removeLineBrand(key: string): void {
  if (!draft.value || !canWrite.value) return;
  const next = { ...draft.value.line_brand_map };
  delete next[key];
  draft.value.line_brand_map = next;
  previewData.value = null;
}

function addBrandLabel(): void {
  if (!draft.value || !canWrite.value) return;
  const c = newLabelCode.value.trim().toUpperCase();
  const txt = newLabelText.value.trim();
  if (!c || !txt) return;
  draft.value.brand_labels = { ...draft.value.brand_labels, [c]: txt };
  newLabelCode.value = "";
  newLabelText.value = "";
  previewData.value = null;
}

// --------------------------------------------------------------------
// 试算预览 / 保存 / 重置 / 历史回滚
// --------------------------------------------------------------------
async function handlePreview(): Promise<void> {
  if (!draft.value) return;
  busy.value = "preview";
  notice.value = null;
  try {
    previewData.value = await api.previewRuleDiff(draft.value, props.versionId || undefined);
    notice.value = {
      kind: "ok",
      text: `试算完成（未影响线上看板）：共检测到 ${previewData.value.changed_metric_count} 项 KPI 数值变化、${previewData.value.overridden_store_count} 家门店覆写。`
    };
  } catch (err) {
    notice.value = { kind: "err", text: err instanceof ApiError ? err.message : "实时试算失败（请确认已入库数据快照）" };
  } finally {
    busy.value = "";
  }
}

async function handleSave(): Promise<void> {
  if (!draft.value || !canWrite.value) return;
  busy.value = "save";
  notice.value = null;
  try {
    const res = await api.updateActiveRules(draft.value, draftName.value.trim() || undefined);
    activeRecord.value = res.rule;
    draft.value = cloneConfig(res.rule.config);
    previewData.value = null;
    notice.value = {
      kind: "ok",
      text: `规则已保存并全局热生效（版本 #${res.rule.id} · 哈希 ${res.rule.rule_hash}），四页看板已即时重算。`
    };
    const [histRes, stRes] = await Promise.all([
      api.listRuleHistory(25),
      api.listRuleStores(props.versionId || undefined).catch(() => null)
    ]);
    historyList.value = histRes.history;
    if (stRes) storesData.value = stRes;
    emit("rules-applied");
  } catch (err) {
    notice.value = { kind: "err", text: err instanceof ApiError ? err.message : "保存规则失败" };
  } finally {
    busy.value = "";
  }
}

async function handleReset(): Promise<void> {
  if (!isAdmin.value) return;
  if (!window.confirm("确认将全部口径开关、品牌合并、门店覆写与阈值恢复为系统默认基线？")) return;
  busy.value = "reset";
  notice.value = null;
  try {
    const res = await api.resetActiveRules();
    activeRecord.value = res.rule;
    draftName.value = res.rule.name;
    draft.value = cloneConfig(res.rule.config);
    previewData.value = null;
    notice.value = { kind: "ok", text: `已恢复系统默认规则（版本 #${res.rule.id}），看板已同步重置。` };
    await loadAll();
    emit("rules-applied");
  } catch (err) {
    notice.value = { kind: "err", text: err instanceof ApiError ? err.message : "恢复默认规则失败" };
  } finally {
    busy.value = "";
  }
}

async function handleRollback(ruleId: number): Promise<void> {
  if (!canWrite.value) return;
  busy.value = `rb:${ruleId}`;
  notice.value = null;
  try {
    const res = await api.activateRuleProfile(ruleId);
    activeRecord.value = res.rule;
    draftName.value = res.rule.name;
    draft.value = cloneConfig(res.rule.config);
    previewData.value = null;
    notice.value = { kind: "ok", text: `已回滚并激活历史规则 #${res.rule.id}（${res.rule.name}）。` };
    await loadAll();
    emit("rules-applied");
  } catch (err) {
    notice.value = { kind: "err", text: err instanceof ApiError ? err.message : "回滚历史规则失败" };
  } finally {
    busy.value = "";
  }
}

function fmtDiffVal(val: number | null, unit: string): string {
  if (val === null) return "—";
  if (unit === "%") return fmtPct(val);
  if (unit === "万元") return `${fmtWan(val)} 万`;
  return `${fmtNum(val)} ${unit}`;
}

function roleLabel(role: string): string {
  if (role === "ADMIN") return "管理员";
  if (role === "ANALYST") return "分析师";
  if (role === "VIEWER") return "只读";
  return role;
}

function channelLabel(key: string): string {
  if (key === "eeka_mall") return "EEKA 商城";
  if (key === "brand_mall") return "品牌商城小程序";
  if (key === "pos") return "线下门店（POS）";
  if (key === "offline") return "线下门店";
  return key;
}

function wecomModeLabel(mode: string): string {
  return mode === "period_new" ? "期间新加" : "累计已加";
}

function birthdaySourceLabel(src: string): string {
  return src === "4302_active_dormant" ? "4302有效休眠" : "4104全量";
}

function pickupSourceLabel(src: string): string {
  return src === "cs_card" ? "CS卡消费" : "POS本金";
}
</script>

<template>
  <div>
    <div class="topbar">
      <div class="title-wrap">
        <h1>自助规则与口径配置工作台</h1>
        <span class="submeta">
          规则指纹 <code>{{ activeRecord?.rule_hash || "—" }}</code> · 已覆写 {{ overriddenCount }} 家门店 · 修改后支持实时试算与全局热生效
        </span>
      </div>
      <div class="filters">
        <button v-if="canWrite" type="button" class="btn" :disabled="!draft || !!busy" @click="handlePreview">
          {{ busy === "preview" ? "试算中..." : "实时试算对比预览" }}
        </button>
        <button v-if="canWrite" type="button" class="btn primary" :disabled="!draft || !!busy" @click="handleSave">
          {{ busy === "save" ? "保存中..." : "保存并全局生效" }}
        </button>
        <button v-if="isAdmin" type="button" class="btn danger" :disabled="!!busy" @click="handleReset">
          恢复系统默认
        </button>
        <button type="button" class="btn" @click="emit('back-dashboard')">← 返回经营看板</button>
      </div>
    </div>

    <div v-if="notice" class="banner" :class="notice.kind">{{ notice.text }}</div>
    <div v-if="!canWrite" class="banner">当前角色「<b>{{ roleLabel(props.user.role) }}</b>」为只读权限：可查看生效规则与变更历史；规则试算、保存与回滚需全区权限的管理员或分析师操作。</div>

    <div v-if="loading || !draft" class="box empty-state">正在加载规则档案...</div>

    <template v-else>
      <!-- 实时试算对比预览面板 -->
      <div v-if="previewData" class="box" style="margin-bottom: 14px; border-color: var(--accent)">
        <div class="card-h" style="background: var(--tint)">
          <h2>
            实时试算对比预览（不影响当前看板）
            <span class="pill">{{ previewData.changed_metric_count }} 项 KPI 变动</span>
          </h2>
          <div style="display: flex; align-items: center; gap: 8px">
            <small>
              线上指纹 <code>{{ previewData.active_rule_hash }}</code> → 草稿指纹 <code>{{ previewData.draft_rule_hash }}</code>
            </small>
            <button type="button" class="btn" style="height: 28px" @click="previewData = null">收起预览</button>
          </div>
        </div>
        <div class="chart-body">
          <div class="two-col eq" style="margin-bottom: 0">
            <div>
              <div class="sec-hd">四页核心 KPI 变化对照（变更前 vs 试算后）</div>
              <div class="scroll" style="max-height: 300px">
                <table>
                  <thead>
                    <tr>
                      <th>页面 / 指标</th>
                      <th>变更前</th>
                      <th>试算后</th>
                      <th>差值</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr
                      v-for="m in previewData.metrics"
                      :key="m.key"
                      :style="{ background: m.changed ? 'var(--tint)' : '' }"
                    >
                      <td>
                        <span class="tag strip">{{ m.page }}</span>
                        <b>{{ m.label }}</b>
                      </td>
                      <td>{{ fmtDiffVal(m.before, m.unit) }}</td>
                      <td><b>{{ fmtDiffVal(m.after, m.unit) }}</b></td>
                      <td>
                        <span
                          v-if="m.changed && m.delta !== null"
                          :class="m.delta >= 0 ? 'up' : 'down'"
                        >
                          {{ m.delta >= 0 ? "+" : "−" }}{{ Math.abs(m.delta) }}{{ m.unit === "%" ? "个百分点" : m.unit }}
                        </span>
                        <span v-else style="color: var(--muted)">无变化</span>
                      </td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </div>

            <div>
              <div class="sec-hd">条线 / 运营负责人 / 品牌业绩归属变化</div>
              <div class="scroll" style="max-height: 300px">
                <table>
                  <thead>
                    <tr>
                      <th>维度 / 名称</th>
                      <th>门店数</th>
                      <th>变更前(万)</th>
                      <th>试算后(万)</th>
                      <th>完成率变化</th>
                    </tr>
                  </thead>
                  <tbody>
                    <template v-for="(label, dim) in { line: '条线', supervisor: '负责人', brand: '品牌' }" :key="dim">
                      <tr
                        v-for="it in previewData.ranking_diffs[dim as 'line' | 'supervisor' | 'brand']"
                        :key="`${dim}-${it.key}`"
                        :style="{ background: it.changed ? 'var(--tint)' : '' }"
                      >
                        <td>
                          <span class="tag ok">{{ label }}</span>
                          {{ it.label }}
                        </td>
                        <td>
                          {{ it.before_store_count }}
                          <template v-if="it.before_store_count !== it.after_store_count">
                            → <b>{{ it.after_store_count }}</b>
                          </template>
                        </td>
                        <td>{{ fmtWan(it.before_sales_wan) }}</td>
                        <td><b>{{ fmtWan(it.after_sales_wan) }}</b></td>
                        <td>
                          {{ fmtPct(it.before_rate_pct) }}
                          <template v-if="it.before_rate_pct !== it.after_rate_pct">
                            → <b>{{ fmtPct(it.after_rate_pct) }}</b>
                          </template>
                        </td>
                      </tr>
                    </template>
                  </tbody>
                </table>
              </div>
            </div>
          </div>
        </div>
      </div>

      <!-- 规则名称 + 5 大模块页签 -->
      <div class="box">
        <div class="card-h">
          <div class="sub-tabs">
            <button type="button" class="sub-tab" :class="{ on: activeTab === 'caliber' }" @click="activeTab = 'caliber'">
              1. 口径开关与 EC 白名单
            </button>
            <button type="button" class="sub-tab" :class="{ on: activeTab === 'stores' }" @click="activeTab = 'stores'">
              2. 门店归属覆写 ({{ overriddenCount }})
            </button>
            <button type="button" class="sub-tab" :class="{ on: activeTab === 'dicts' }" @click="activeTab = 'dicts'">
              3. 品牌合并、条线与渠道字典
            </button>
            <button type="button" class="sub-tab" :class="{ on: activeTab === 'thresholds' }" @click="activeTab = 'thresholds'">
              4. 红黄绿预警阈值
            </button>
            <button type="button" class="sub-tab" :class="{ on: activeTab === 'history' }" @click="activeTab = 'history'">
              5. 规则变更历史 ({{ historyList.length }})
            </button>
          </div>
          <div style="display: flex; align-items: center; gap: 8px">
            <span style="font-size: 12.5px; color: var(--muted)">方案名称：</span>
            <input v-model="draftName" class="search" style="width: 210px" :disabled="!canWrite" />
          </div>
        </div>

        <!-- TAB 1: 口径开关 + EC 13 类白名单 -->
        <div v-if="activeTab === 'caliber'" class="chart-body">
          <div class="caliber-grid">
            <div class="cal-card">
              <div class="cal-title">① 门店同期销售口径</div>
              <small>默认采用 2101 店铺明细（含撤店同期，与区域 100% 核对一致）</small>
              <div class="radio-group">
                <label>
                  <input v-model="draft.caliber.prior_sales_source" type="radio" value="2101" :disabled="!canWrite" />
                  <code>2101</code> 店铺明细同期（默认）
                </label>
                <label>
                  <input v-model="draft.caliber.prior_sales_source" type="radio" value="4204" :disabled="!canWrite" />
                  <code>4204</code> 门店行为同期（仅在营店）
                </label>
              </div>
            </div>

            <div class="cal-card">
              <div class="cal-title">② 企微添加率主展示口径</div>
              <small>两口径数据同步返回，切换仅调整主 KPI 与单店表默认展示率</small>
              <div class="radio-group">
                <label>
                  <input v-model="draft.caliber.wecom_mode" type="radio" value="cumulative" :disabled="!canWrite" />
                  累计已加企微（默认）
                </label>
                <label>
                  <input v-model="draft.caliber.wecom_mode" type="radio" value="period_new" :disabled="!canWrite" />
                  期间新加企微
                </label>
              </div>
            </div>

            <div class="cal-card">
              <div class="cal-title">③ 本月生日顾客人数口径</div>
              <small>默认取 4302 有效休眠生日基数，可切换至 4104 全量生日顾客</small>
              <div class="radio-group">
                <label>
                  <input v-model="draft.caliber.birthday_source" type="radio" value="4302_active_dormant" :disabled="!canWrite" />
                  <code>4302</code> 有效休眠生日（默认）
                </label>
                <label>
                  <input v-model="draft.caliber.birthday_source" type="radio" value="4104_all" :disabled="!canWrite" />
                  <code>4104</code> 全量本月生日
                </label>
              </div>
            </div>

            <div class="cal-card">
              <div class="cal-title">④ 储值提货消费口径</div>
              <small>默认取 POS 储值本金消费，可切换至 4404 阶段 CS 卡消费</small>
              <div class="radio-group">
                <label>
                  <input v-model="draft.caliber.recharge_pickup_source" type="radio" value="pos_principal" :disabled="!canWrite" />
                  <code>POS</code> 储值本金消费（默认）
                </label>
                <label>
                  <input v-model="draft.caliber.recharge_pickup_source" type="radio" value="cs_card" :disabled="!canWrite" />
                  <code>4404</code> 阶段 CS 卡消费
                </label>
              </div>
            </div>

            <div class="cal-card">
              <div class="cal-title">⑤ 积分消化率口径</div>
              <small>已取消期初积分；默认「下单/兑券/兑换 ÷ 新增」，可切全扣减</small>
              <div class="radio-group">
                <label>
                  <input v-model="draft.caliber.points_digestion_mode" type="radio" value="used_over_gain" :disabled="!canWrite" />
                  消化积分 ÷ 新增积分（默认）
                </label>
                <label>
                  <input v-model="draft.caliber.points_digestion_mode" type="radio" value="total_deduct_over_gain" :disabled="!canWrite" />
                  全扣减积分 ÷ 新增积分
                </label>
              </div>
            </div>
          </div>

          <div class="ec-box">
            <div class="ec-hd">
              <div>
                <b>EC 邀约维护任务白名单（当前快照发现 {{ ecAllTasks.length }} 类）</b>
                <small style="margin-left: 8px; color: var(--muted)">
                  {{
                    draft.caliber.ec_invite_task_names.length === 0
                      ? "当前：全部任务均纳入维护率统计"
                      : `当前已勾选 ${draft.caliber.ec_invite_task_names.length} 类`
                  }}
                </small>
              </div>
              <div style="display: flex; gap: 6px">
                <button type="button" class="btn" style="height: 28px" :disabled="!canWrite" @click="selectCoreTasks">
                  恢复核心 6 类
                </button>
                <button type="button" class="btn" style="height: 28px" :disabled="!canWrite" @click="selectAllTasks">
                  全选全部 ({{ ecAllTasks.length }})
                </button>
              </div>
            </div>
            <div class="task-chips">
              <label
                v-for="tname in ecAllTasks"
                :key="tname"
                class="task-chip"
                :class="{ checked: isTaskChecked(tname) }"
              >
                <input
                  type="checkbox"
                  :checked="isTaskChecked(tname)"
                  :disabled="!canWrite"
                  @change="toggleEcTask(tname)"
                />
                <span>{{ tname }}</span>
                <span v-if="coreInviteSet.has(tname)" class="tag ok" style="margin: 0 0 0 4px">核心</span>
              </label>
            </div>
          </div>
        </div>

        <!-- TAB 2: 门店归属覆写表 -->
        <div v-else-if="activeTab === 'stores'" class="chart-body">
          <div class="tbl-tools" style="margin-bottom: 10px">
            <input v-model="storeKw" class="search" placeholder="搜索店铺 / 运营负责人" />
            <select v-model="supFilter" class="btn" style="height: 32px">
              <option value="">全部运营负责人</option>
              <option v-for="sup in storesData?.supervisors || []" :key="sup" :value="sup">{{ sup }}</option>
            </select>
            <label style="font-size: 12.5px; color: var(--muted); display: flex; align-items: center; gap: 4px">
              <input v-model="onlyOverridden" type="checkbox" />
              仅看已覆写门店 ({{ overriddenCount }})
            </label>
            <span style="margin-left: auto; font-size: 12px; color: var(--muted)">
              展示 {{ filteredStores.length }} / {{ storesData?.store_count || 0 }} 家门店（覆写仅改规则配置，永不改写原始 Excel）
            </span>
          </div>

          <div v-if="!storesData" class="empty-state">请先在「数据管理」入库数据快照，即可在此按门店配置归属覆写。</div>
          <div v-else class="scroll">
            <table>
              <thead>
                <tr>
                  <th>店铺</th>
                  <th>当期达成/万</th>
                  <th>运营负责人（原始 → 覆写）</th>
                  <th>管理条线</th>
                  <th>品牌</th>
                  <th>业态</th>
                  <th>撤店标记</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                <tr
                  v-for="st in filteredStores"
                  :key="st.store_name"
                  :style="{ background: draft.store_overrides[st.store_name] ? 'var(--tint)' : '' }"
                >
                  <td>
                    <b>{{ st.store_name }}</b>
                    <span v-if="draft.store_overrides[st.store_name]" class="tag ok" style="margin-left: 6px">已覆写</span>
                  </td>
                  <td>{{ fmtWan(st.sales_wan) }}</td>
                  <td>
                    <span class="raw-hint">{{ st.raw_supervisor }} →</span>
                    <input
                      class="cell-inp"
                      list="sup-datalist"
                      :disabled="!canWrite"
                      :value="getOverride(st.store_name).supervisor ?? st.raw_supervisor"
                      @change="setStoreField(st, 'supervisor', ($event.target as HTMLInputElement).value.trim())"
                    />
                  </td>
                  <td>
                    <select
                      class="cell-sel"
                      :disabled="!canWrite"
                      :value="getOverride(st.store_name).line_name ?? st.effective_line"
                      @change="setStoreField(st, 'line_name', ($event.target as HTMLSelectElement).value)"
                    >
                      <option v-for="ln in storesData.lines" :key="ln" :value="ln">{{ ln }}</option>
                    </select>
                  </td>
                  <td>
                    <select
                      class="cell-sel"
                      :disabled="!canWrite"
                      :value="getOverride(st.store_name).brand_code ?? st.raw_brand"
                      @change="setStoreField(st, 'brand_code', ($event.target as HTMLSelectElement).value)"
                    >
                      <option v-for="b in storesData.brands" :key="b" :value="b">{{ b }}</option>
                    </select>
                  </td>
                  <td>
                    <select
                      class="cell-sel"
                      :disabled="!canWrite"
                      :value="getOverride(st.store_name).biz_type ?? st.raw_biz_type"
                      @change="setStoreField(st, 'biz_type', ($event.target as HTMLSelectElement).value)"
                    >
                      <option v-for="bt in storesData.biz_types" :key="bt" :value="bt">{{ bt }}</option>
                    </select>
                  </td>
                  <td>
                    <input
                      type="checkbox"
                      :disabled="!canWrite"
                      :checked="getOverride(st.store_name).is_closed ?? st.raw_is_closed"
                      @change="setStoreField(st, 'is_closed', ($event.target as HTMLInputElement).checked)"
                    />
                  </td>
                  <td>
                    <button
                      v-if="draft.store_overrides[st.store_name]"
                      type="button"
                      class="btn"
                      style="height: 25px; padding: 0 8px; font-size: 11.5px"
                      :disabled="!canWrite"
                      @click="clearStoreOverride(st.store_name)"
                    >
                      清除覆写
                    </button>
                    <span v-else style="color: var(--muted); font-size: 12px">默认</span>
                  </td>
                </tr>
              </tbody>
            </table>
            <datalist id="sup-datalist">
              <option v-for="sup in storesData.supervisors" :key="sup" :value="sup" />
            </datalist>
          </div>
        </div>

        <!-- TAB 3: 品牌合并、条线映射与渠道归类字典 -->
        <div v-else-if="activeTab === 'dicts'" class="chart-body">
          <div class="two-col eq">
            <div class="dict-card">
              <div class="sec-hd">品牌合并字典（如 L → N）</div>
              <table>
                <thead>
                  <tr>
                    <th>原品牌简码</th>
                    <th>归并目标品牌</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="(toVal, fromKey) in draft.brand_merge_map" :key="fromKey">
                    <td><code>{{ fromKey }}</code></td>
                    <td><b>{{ toVal }}</b></td>
                    <td>
                      <button type="button" class="btn danger" style="height: 24px; padding: 0 8px; font-size: 11.5px" :disabled="!canWrite" @click="removeBrandMerge(String(fromKey))">
                        删除
                      </button>
                    </td>
                  </tr>
                </tbody>
              </table>
              <div v-if="canWrite" class="add-row">
                <input v-model="newMergeFrom" class="search" style="width: 110px" placeholder="原简码(如 L)" />
                <span>→</span>
                <input v-model="newMergeTo" class="search" style="width: 110px" placeholder="目标码(如 N)" />
                <button type="button" class="btn primary" style="height: 32px" @click="addBrandMerge">添加合并</button>
              </div>

              <div class="sec-hd" style="margin-top: 16px">
                线上 / 线下渠道关键词归类
                <span class="tag strip" style="margin-left: 6px">预置参考口径（只读展示）</span>
              </div>
              <div style="font-size: 11.5px; color: var(--muted); margin-bottom: 6px">
                该渠道归类在 2106 报表入库物化阶段按系统预置规则执行，此处仅作透明口径展示。
              </div>
              <table>
                <thead>
                  <tr>
                    <th>渠道分组</th>
                    <th style="text-align: left">匹配关键词（预置参考）</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="(kwList, chKey) in draft.channel_rules" :key="chKey">
                    <td><b>{{ channelLabel(String(chKey)) }}</b></td>
                    <td style="text-align: left">
                      <span
                        v-for="kw in kwList"
                        :key="kw"
                        class="tag strip"
                        style="margin: 0 4px 2px 0"
                      >
                        {{ kw }}
                      </span>
                      <span v-if="!kwList.length" style="color: var(--muted)">—</span>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>

            <div class="dict-card">
              <div class="sec-hd">品牌 → 管理条线默认归属（KR / N / XCEM）</div>
              <table>
                <thead>
                  <tr>
                    <th>品牌简码</th>
                    <th>管理条线</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="(lineVal, bKey) in draft.line_brand_map" :key="bKey">
                    <td><code>{{ bKey }}</code></td>
                    <td><b>{{ lineVal }} 组</b></td>
                    <td>
                      <button type="button" class="btn danger" style="height: 24px; padding: 0 8px; font-size: 11.5px" :disabled="!canWrite" @click="removeLineBrand(String(bKey))">
                        删除
                      </button>
                    </td>
                  </tr>
                </tbody>
              </table>
              <div v-if="canWrite" class="add-row">
                <input v-model="newLineBrand" class="search" style="width: 100px" placeholder="品牌简码" />
                <span>→</span>
                <select v-model="newLineTarget" class="btn" style="height: 32px">
                  <option value="KR">KR</option>
                  <option value="N">N</option>
                  <option value="XCEM">XCEM</option>
                </select>
                <button type="button" class="btn primary" style="height: 32px" @click="addLineBrand">添加映射</button>
              </div>

              <div class="sec-hd" style="margin-top: 16px">品牌展示名称</div>
              <div class="label-tags">
                <span v-for="(lbl, code) in draft.brand_labels" :key="code" class="pill">{{ code }}: {{ lbl }}</span>
              </div>
              <div v-if="canWrite" class="add-row">
                <input v-model="newLabelCode" class="search" style="width: 80px" placeholder="简码" />
                <input v-model="newLabelText" class="search" style="width: 180px" placeholder="展示名称(如 N · 娜尔思)" />
                <button type="button" class="btn" style="height: 32px" @click="addBrandLabel">更新名称</button>
              </div>
            </div>
          </div>
        </div>

        <!-- TAB 4: 红黄绿预警阈值 -->
        <div v-else-if="activeTab === 'thresholds'" class="chart-body">
          <div class="cal-card" style="margin-bottom: 12px">
            <div class="cal-title">达成预警基准（解决月初 / 月中全员飘红）</div>
            <small>
              序时时间进度 = 截至快照日已过天数 ÷ 当月自然总天数 × 100%；切换为「按序时时间进度」后，完成率红黄绿着色及异常扫描将按「完成率 − 序时进度」超欠百分点判定（滞后容差取绿灯线与预警线之差，默认 10 个百分点）。
            </small>
            <div class="radio-group" style="flex-direction: row; gap: 20px; flex-wrap: wrap">
              <label>
                <input
                  v-model="draft.caliber.completion_benchmark_mode"
                  type="radio"
                  value="monthly_target"
                  :disabled="!canWrite"
                  @change="previewData = null"
                />
                按月度全额目标（默认）
              </label>
              <label>
                <input
                  v-model="draft.caliber.completion_benchmark_mode"
                  type="radio"
                  value="time_pace"
                  :disabled="!canWrite"
                  @change="previewData = null"
                />
                按月度序时时间进度（推荐月初 / 月中启用）
              </label>
            </div>
          </div>

          <div class="caliber-grid">
            <div class="cal-card">
              <div class="cal-title">目标完成率 · 绿灯达标线 (%)</div>
              <small>≥ 该值展示绿色（同步联动第 1 页排名与单店进度条）</small>
              <input v-model="draft.thresholds.completion_good_pct" type="number" step="0.5" class="thr-inp" :disabled="!canWrite" />
            </div>
            <div class="cal-card">
              <div class="cal-title">目标完成率 · 黄/蓝灯预警线 (%)</div>
              <small>低于该值展示橙红色预警提示</small>
              <input v-model="draft.thresholds.completion_warn_pct" type="number" step="0.5" class="thr-inp" :disabled="!canWrite" />
            </div>
            <div class="cal-card">
              <div class="cal-title">销售同比下滑预警线 (%)</div>
              <small>同比低于该负数阈值将纳入经营异常重点关注清单</small>
              <input v-model="draft.thresholds.yoy_warn_pct" type="number" step="1" class="thr-inp" :disabled="!canWrite" />
            </div>
            <div class="cal-card">
              <div class="cal-title">企微添加率预警线 (%)</div>
              <small>低于该值触发企微拉新关注提示</small>
              <input v-model="draft.thresholds.wecom_warn_pct" type="number" step="1" class="thr-inp" :disabled="!canWrite" />
            </div>
            <div class="cal-card">
              <div class="cal-title">朋友圈 / 群发任务执行预警线 (%)</div>
              <small>联动第 2 页任务进度条着色</small>
              <input v-model="draft.thresholds.task_exec_warn_pct" type="number" step="1" class="thr-inp" :disabled="!canWrite" />
            </div>
            <div class="cal-card">
              <div class="cal-title">EC 邀约维护率预警线 (%)</div>
              <small>联动第 2 页邀约维护进度条着色</small>
              <input v-model="draft.thresholds.invite_warn_pct" type="number" step="1" class="thr-inp" :disabled="!canWrite" />
            </div>
          </div>
        </div>

        <!-- TAB 5: 规则变更历史与一键回滚 -->
        <div v-else class="chart-body">
          <div class="scroll">
            <table>
              <thead>
                <tr>
                  <th>版本 #</th>
                  <th>规则名称</th>
                  <th>规则指纹</th>
                  <th>门店覆写数</th>
                  <th>核心口径摘要</th>
                  <th>操作人 / 时间</th>
                  <th>状态 / 回滚</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="h in historyList" :key="h.id">
                  <td>#{{ h.id }}</td>
                  <td><b>{{ h.name }}</b></td>
                  <td><code>{{ h.rule_hash }}</code></td>
                  <td>{{ h.store_override_count ?? Object.keys(h.config.store_overrides || {}).length }}</td>
                  <td style="text-align: left">
                    <span class="tag strip">同期：{{ h.config.caliber.prior_sales_source }}</span>
                    <span class="tag strip">企微：{{ wecomModeLabel(h.config.caliber.wecom_mode) }}</span>
                    <span class="tag strip">生日：{{ birthdaySourceLabel(h.config.caliber.birthday_source) }}</span>
                    <span class="tag strip">提货：{{ pickupSourceLabel(h.config.caliber.recharge_pickup_source) }}</span>
                  </td>
                  <td>{{ h.updated_by }} · {{ fmtDateTimeCn(h.updated_at) }}</td>
                  <td>
                    <span v-if="h.is_active" class="pill">当前生效</span>
                    <button
                      v-else-if="canWrite"
                      type="button"
                      class="btn"
                      style="height: 26px; padding: 0 9px; font-size: 12px"
                      :disabled="!!busy"
                      @click="handleRollback(h.id)"
                    >
                      一键回滚激活
                    </button>
                    <span v-else style="color: var(--muted)">历史</span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </template>
  </div>
</template>

<style scoped>
.sub-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.sub-tab {
  border: 1px solid var(--line);
  background: var(--soft);
  color: var(--muted);
  padding: 6px 12px;
  border-radius: 8px;
  font-size: 13px;
  font-weight: 600;
}

.sub-tab.on {
  background: var(--tint);
  border-color: var(--accent);
  color: var(--accent);
}

.sec-hd {
  font-size: 13px;
  font-weight: 700;
  color: var(--ink);
  margin-bottom: 8px;
}

.caliber-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
  margin-bottom: 14px;
}

.cal-card {
  background: var(--soft);
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 12px 14px;
}

.cal-title {
  font-size: 13.5px;
  font-weight: 700;
  margin-bottom: 4px;
}

.cal-card small {
  display: block;
  font-size: 11.5px;
  color: var(--muted);
  margin-bottom: 8px;
}

.radio-group {
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 13px;
}

.radio-group label {
  display: flex;
  align-items: center;
  gap: 6px;
  cursor: pointer;
}

.ec-box {
  background: var(--soft);
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 12px 14px;
}

.ec-hd {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 10px;
}

.task-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.task-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 5px 10px;
  border-radius: 8px;
  border: 1px solid var(--line);
  background: var(--panel);
  font-size: 12.5px;
  cursor: pointer;
}

.task-chip.checked {
  border-color: var(--accent);
  background: var(--tint);
  color: var(--accent);
  font-weight: 600;
}

.raw-hint {
  font-size: 11.5px;
  color: var(--muted);
  margin-right: 6px;
}

.cell-inp,
.cell-sel {
  height: 28px;
  border: 1px solid var(--line);
  border-radius: 6px;
  padding: 0 8px;
  background: var(--panel);
  font-size: 12.5px;
}

.cell-inp {
  width: 104px;
}

.dict-card {
  background: var(--soft);
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 12px 14px;
}

.add-row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 10px;
  flex-wrap: wrap;
}

.label-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 6px;
}

.thr-inp {
  width: 120px;
  height: 34px;
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 0 10px;
  background: var(--panel);
  font-size: 14px;
  font-weight: 700;
}

@media (max-width: 1100px) {
  .caliber-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 720px) {
  .caliber-grid {
    grid-template-columns: 1fr;
  }
}
</style>
