<script setup lang="ts">
import { computed, reactive, ref, watch } from "vue";
import { api, ApiError } from "../api";
import type {
  BuiltinColumnMeta,
  DashboardPageKey,
  DerivedColumnSpec,
  FormulaExampleItem,
  FormulaValidateResponse,
  FormulaVariableMeta,
  PageReportLayout,
  ReportLayoutPayload
} from "../types";
import { fmtNum } from "../utils/format";
import { useEscapeClose } from "../utils/useEscapeClose";

const PAGE_LABELS: Record<DashboardPageKey, string> = {
  overview: "数据概览",
  online_sales: "线上销售",
  member_structure: "会员结构",
  member_assets: "会员资产"
};

const UNIT_PRESETS = ["", "万元", "%", "元", "件", "人", "倍"];

const props = defineProps<{
  visible: boolean;
  page: DashboardPageKey;
  versionId?: string;
  layoutPayload: ReportLayoutPayload | null;
}>();

const emit = defineEmits<{
  (e: "close"): void;
  (e: "updated", payload: ReportLayoutPayload): void;
}>();

useEscapeClose(
  () => props.visible,
  () => emit("close")
);

const activeTab = ref<"columns" | "derived">("columns");
const busy = ref(false);
const bannerErr = ref("");
const bannerOk = ref("");

// 列显隐与顺序草稿
interface OrderRow {
  key: string;
  label: string;
  locked: boolean;
  isDerived: boolean;
  isShared: boolean;
  visible: boolean;
}

const orderRows = ref<OrderRow[]>([]);
const personalDerived = ref<DerivedColumnSpec[]>([]);
const sharedDerived = ref<DerivedColumnSpec[]>([]);

// 派生公式编辑器
const editingScope = ref<"personal" | "shared">("personal");
const editingIndex = ref<number | null>(null);
const formulaForm = reactive({
  key: "",
  label: "",
  expression: "",
  unit: "万元",
  digits: 2
});
const validating = ref(false);
const validationResult = ref<FormulaValidateResponse | null>(null);
const validationError = ref("");

const canManageShared = computed(() => Boolean(props.layoutPayload?.can_manage_shared));

const builtinList = computed<BuiltinColumnMeta[]>(() => props.layoutPayload?.builtin_columns?.[props.page] || []);
const variableList = computed<FormulaVariableMeta[]>(() => props.layoutPayload?.formula_variables?.[props.page] || []);
const exampleList = computed<FormulaExampleItem[]>(() => props.layoutPayload?.formula_examples?.[props.page] || []);

function syncDraftFromProps(): void {
  bannerErr.value = "";
  bannerOk.value = "";
  validationResult.value = null;
  validationError.value = "";
  editingIndex.value = null;
  editingScope.value = "personal";
  formulaForm.key = "";
  formulaForm.label = "";
  formulaForm.expression = "";
  formulaForm.unit = "万元";
  formulaForm.digits = 2;

  const pLayout: PageReportLayout = props.layoutPayload?.personal?.[props.page] || {
    hidden_columns: [],
    column_order: [],
    derived_columns: []
  };
  const shared = (props.layoutPayload?.shared_derived?.[props.page] || []).map((d) => ({ ...d, is_shared: true }));
  const personal = (pLayout.derived_columns || []).map((d) => ({ ...d, is_shared: false }));

  sharedDerived.value = shared;
  personalDerived.value = personal;
  rebuildOrderRows(pLayout.hidden_columns || [], pLayout.column_order || []);
}

function rebuildOrderRows(hiddenCols: string[], customOrder: string[]): void {
  const hiddenSet = new Set(hiddenCols.filter((k) => k !== "store_name"));
  const metaMap = new Map<string, OrderRow>();

  for (const b of builtinList.value) {
    metaMap.set(b.key, {
      key: b.key,
      label: b.label,
      locked: b.locked || b.key === "store_name",
      isDerived: false,
      isShared: false,
      visible: b.key === "store_name" ? true : !hiddenSet.has(b.key)
    });
  }
  for (const d of sharedDerived.value) {
    if (metaMap.has(d.key)) continue;
    metaMap.set(d.key, {
      key: d.key,
      label: d.unit ? `${d.label} (${d.unit})` : d.label,
      locked: false,
      isDerived: true,
      isShared: true,
      visible: !hiddenSet.has(d.key)
    });
  }
  for (const d of personalDerived.value) {
    if (metaMap.has(d.key)) continue;
    metaMap.set(d.key, {
      key: d.key,
      label: d.unit ? `${d.label} (${d.unit})` : d.label,
      locked: false,
      isDerived: true,
      isShared: false,
      visible: !hiddenSet.has(d.key)
    });
  }

  const ordered: OrderRow[] = [];
  const seen = new Set<string>();
  const storeRow = metaMap.get("store_name");
  if (storeRow) {
    ordered.push(storeRow);
    seen.add("store_name");
  }
  for (const k of customOrder) {
    const it = metaMap.get(k);
    if (it && !seen.has(k)) {
      ordered.push(it);
      seen.add(k);
    }
  }
  for (const [k, it] of metaMap.entries()) {
    if (!seen.has(k)) {
      ordered.push(it);
      seen.add(k);
    }
  }
  orderRows.value = ordered;
}

watch(
  () => [props.visible, props.page, props.layoutPayload] as const,
  ([vis]) => {
    if (vis) syncDraftFromProps();
  },
  { immediate: true }
);

function moveRow(idx: number, delta: -1 | 1): void {
  const target = idx + delta;
  if (idx <= 0 || target <= 0 || target >= orderRows.value.length) return;
  const copy = [...orderRows.value];
  const [item] = copy.splice(idx, 1);
  copy.splice(target, 0, item);
  orderRows.value = copy;
}

function showAllColumns(): void {
  orderRows.value = orderRows.value.map((r) => ({ ...r, visible: true }));
}

function buildCurrentPageLayout(): PageReportLayout {
  const hidden = orderRows.value.filter((r) => !r.visible && !r.locked).map((r) => r.key);
  const order = orderRows.value.map((r) => r.key);
  return {
    hidden_columns: hidden,
    column_order: order,
    derived_columns: personalDerived.value.map((d) => ({
      key: d.key,
      label: d.label,
      expression: d.expression,
      unit: d.unit || "",
      digits: d.digits ?? 2,
      is_shared: false
    }))
  };
}

async function saveColumnLayout(): Promise<void> {
  busy.value = true;
  bannerErr.value = "";
  bannerOk.value = "";
  try {
    const updated = await api.updateReportLayout(props.page, buildCurrentPageLayout());
    bannerOk.value = "列设置已保存并生效。";
    emit("updated", updated);
  } catch (err) {
    bannerErr.value = err instanceof ApiError ? err.message : "保存列设置失败";
  } finally {
    busy.value = false;
  }
}

async function resetCurrentPage(): Promise<void> {
  busy.value = true;
  bannerErr.value = "";
  bannerOk.value = "";
  try {
    const updated = await api.resetReportLayout(props.page);
    bannerOk.value = `已恢复「${PAGE_LABELS[props.page]}」默认列设置。`;
    emit("updated", updated);
  } catch (err) {
    bannerErr.value = err instanceof ApiError ? err.message : "恢复默认布局失败";
  } finally {
    busy.value = false;
  }
}

function insertVar(varKey: string): void {
  const cur = formulaForm.expression.trim();
  formulaForm.expression = cur ? `${cur} ${varKey}` : varKey;
  validationResult.value = null;
  validationError.value = "";
}

function applyExample(ex: FormulaExampleItem): void {
  editingIndex.value = null;
  formulaForm.key = ex.key;
  formulaForm.label = ex.label;
  formulaForm.expression = ex.expression;
  formulaForm.unit = ex.unit;
  formulaForm.digits = ex.digits;
  validationResult.value = null;
  validationError.value = "";
}

function startEditDerived(scope: "personal" | "shared", idx: number): void {
  const list = scope === "shared" ? sharedDerived.value : personalDerived.value;
  const item = list[idx];
  if (!item) return;
  editingScope.value = scope;
  editingIndex.value = idx;
  formulaForm.key = item.key;
  formulaForm.label = item.label;
  formulaForm.expression = item.expression;
  formulaForm.unit = item.unit || "";
  formulaForm.digits = item.digits ?? 2;
  validationResult.value = null;
  validationError.value = "";
}

function clearFormulaEditor(): void {
  editingIndex.value = null;
  formulaForm.key = "";
  formulaForm.label = "";
  formulaForm.expression = "";
  formulaForm.unit = "万元";
  formulaForm.digits = 2;
  validationResult.value = null;
  validationError.value = "";
}

function generateAutoKey(): string {
  const existing = new Set([
    ...builtinList.value.map((b) => b.key),
    ...personalDerived.value.map((d) => d.key),
    ...sharedDerived.value.map((d) => d.key)
  ]);
  for (let i = 1; i <= 99; i++) {
    const cand = `custom_metric_${i}`;
    if (!existing.has(cand)) return cand;
  }
  return `custom_${Date.now().toString(36)}`;
}

async function runValidateFormula(): Promise<boolean> {
  validationResult.value = null;
  validationError.value = "";
  const expr = formulaForm.expression.trim();
  if (!expr) {
    validationError.value = "请输入公式表达式。";
    return false;
  }
  validating.value = true;
  try {
    const res = await api.validateDerivedFormula({
      page: props.page,
      expression: expr,
      digits: formulaForm.digits,
      version_id: props.versionId || null
    });
    validationResult.value = res;
    return true;
  } catch (err) {
    validationError.value = err instanceof ApiError ? err.message : "公式校验未通过";
    return false;
  } finally {
    validating.value = false;
  }
}

async function saveDerivedFormula(): Promise<void> {
  bannerErr.value = "";
  bannerOk.value = "";
  const label = formulaForm.label.trim();
  const expr = formulaForm.expression.trim();
  if (!label) {
    validationError.value = "请填写派生指标中文名称。";
    return;
  }
  if (!expr) {
    validationError.value = "请填写派生公式表达式。";
    return;
  }
  const key = (formulaForm.key.trim() || generateAutoKey()).toLowerCase();
  formulaForm.key = key;

  const ok = await runValidateFormula();
  if (!ok) return;

  const spec: DerivedColumnSpec = {
    key,
    label,
    expression: expr,
    unit: formulaForm.unit.trim(),
    digits: Math.max(0, Math.min(4, Number(formulaForm.digits) || 0)),
    is_shared: editingScope.value === "shared"
  };

  busy.value = true;
  try {
    let updated: ReportLayoutPayload;
    if (editingScope.value === "shared") {
      const nextShared = [...sharedDerived.value];
      if (editingIndex.value !== null && editingIndex.value < nextShared.length) {
        nextShared[editingIndex.value] = spec;
      } else {
        nextShared.push(spec);
      }
      updated = await api.updateSharedDerivedColumns(props.page, nextShared);
      bannerOk.value = `团队共享派生指标「${spec.label}」已发布并生效。`;
    } else {
      const nextPersonal = [...personalDerived.value];
      if (editingIndex.value !== null && editingIndex.value < nextPersonal.length) {
        nextPersonal[editingIndex.value] = spec;
      } else {
        nextPersonal.push(spec);
      }
      personalDerived.value = nextPersonal;
      const layout = buildCurrentPageLayout();
      if (!layout.column_order.includes(spec.key)) {
        layout.column_order.push(spec.key);
      }
      updated = await api.updateReportLayout(props.page, layout);
      bannerOk.value = `个人派生指标「${spec.label}」已保存并生效。`;
    }
    clearFormulaEditor();
    emit("updated", updated);
  } catch (err) {
    bannerErr.value = err instanceof ApiError ? err.message : "保存派生指标失败";
  } finally {
    busy.value = false;
  }
}

async function removeDerived(scope: "personal" | "shared", idx: number): Promise<void> {
  busy.value = true;
  bannerErr.value = "";
  bannerOk.value = "";
  try {
    let updated: ReportLayoutPayload;
    if (scope === "shared") {
      const nextShared = sharedDerived.value.filter((_, i) => i !== idx);
      updated = await api.updateSharedDerivedColumns(props.page, nextShared);
      bannerOk.value = "已移除团队共享派生指标。";
    } else {
      const removed = personalDerived.value[idx];
      personalDerived.value = personalDerived.value.filter((_, i) => i !== idx);
      const layout = buildCurrentPageLayout();
      if (removed) {
        layout.hidden_columns = layout.hidden_columns.filter((k) => k !== removed.key);
        layout.column_order = layout.column_order.filter((k) => k !== removed.key);
      }
      updated = await api.updateReportLayout(props.page, layout);
      bannerOk.value = "已删除个人派生指标。";
    }
    clearFormulaEditor();
    emit("updated", updated);
  } catch (err) {
    bannerErr.value = err instanceof ApiError ? err.message : "删除派生指标失败";
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <div v-if="props.visible" class="drawer-mask" @click.self="emit('close')">
    <div class="drawer-panel">
      <div class="dlg-h">
        <div>
          <h3>列设置与安全派生指标 · {{ PAGE_LABELS[props.page] }}</h3>
          <div style="font-size: 12px; color: var(--muted); margin-top: 2px">
            自定义单店明细列显隐、列序与四则派生公式，同步应用于当前页面展示与 Excel 导出
          </div>
        </div>
        <button type="button" class="btn" @click="emit('close')">关闭</button>
      </div>

      <div class="dlg-b">
        <div class="col-cfg-tabs">
          <button
            type="button"
            class="btn"
            :class="{ primary: activeTab === 'columns' }"
            @click="activeTab = 'columns'"
          >
            列显隐与顺序（{{ orderRows.filter((r) => r.visible).length }}/{{ orderRows.length }}）
          </button>
          <button
            type="button"
            class="btn"
            :class="{ primary: activeTab === 'derived' }"
            @click="activeTab = 'derived'"
          >
            派生指标公式（{{ personalDerived.length + sharedDerived.length }}）
          </button>
        </div>

        <div v-if="bannerErr" class="banner err">{{ bannerErr }}</div>
        <div v-if="bannerOk" class="banner ok">{{ bannerOk }}</div>

        <!-- Tab 1: 列显隐与列序 -->
        <div v-if="activeTab === 'columns'">
          <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px; gap: 8px; flex-wrap: wrap">
            <span style="font-size: 12.5px; color: var(--muted)">
              勾选控制单店明细与 Excel 导出显示列，「店铺」列固定首列不可隐藏。
            </span>
            <div style="display: flex; gap: 6px">
              <button type="button" class="btn" @click="showAllColumns">全部勾选</button>
              <button type="button" class="btn" :disabled="busy" @click="resetCurrentPage">一键恢复默认</button>
            </div>
          </div>

          <div class="col-order-list">
            <div v-for="(row, idx) in orderRows" :key="row.key" class="col-order-item">
              <label style="display: flex; align-items: center; gap: 8px; flex: 1; cursor: pointer">
                <input
                  type="checkbox"
                  :checked="row.visible"
                  :disabled="row.locked"
                  @change="row.visible = ($event.target as HTMLInputElement).checked"
                />
                <span style="font-weight: 600">{{ row.label }}</span>
                <span v-if="row.locked" class="pill">固定首列</span>
                <span v-else-if="row.isShared" class="pill">团队共享派生</span>
                <span v-else-if="row.isDerived" class="pill warn">个人派生</span>
              </label>
              <div style="display: flex; gap: 4px">
                <button
                  type="button"
                  class="btn"
                  style="padding: 2px 8px; font-size: 12px"
                  :disabled="row.locked || idx <= 1"
                  @click="moveRow(idx, -1)"
                >
                  上移
                </button>
                <button
                  type="button"
                  class="btn"
                  style="padding: 2px 8px; font-size: 12px"
                  :disabled="row.locked || idx === orderRows.length - 1"
                  @click="moveRow(idx, 1)"
                >
                  下移
                </button>
              </div>
            </div>
          </div>

          <div style="margin-top: 14px; display: flex; justify-content: flex-end; gap: 8px">
            <button type="button" class="btn" @click="emit('close')">取消</button>
            <button type="button" class="btn primary" :disabled="busy" @click="saveColumnLayout">
              {{ busy ? "保存中..." : "保存列设置" }}
            </button>
          </div>
        </div>

        <!-- Tab 2: 安全 AST 派生指标 -->
        <div v-else>
          <div class="box" style="padding: 12px 14px; margin-bottom: 12px; background: var(--soft)">
            <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px; flex-wrap: wrap; gap: 6px">
              <b>{{ editingIndex !== null ? "编辑派生指标" : "新增派生指标" }}</b>
              <div v-if="canManageShared" style="display: flex; gap: 6px; font-size: 12.5px">
                <label style="display: flex; align-items: center; gap: 4px">
                  <input v-model="editingScope" type="radio" value="personal" :disabled="editingIndex !== null" />
                  仅自己可见
                </label>
                <label style="display: flex; align-items: center; gap: 4px">
                  <input v-model="editingScope" type="radio" value="shared" :disabled="editingIndex !== null" />
                  发布为团队共享
                </label>
              </div>
            </div>

            <div class="formula-grid">
              <div>
                <label class="field-lbl">指标中文名称</label>
                <input v-model="formulaForm.label" class="input-ctl" placeholder="如：同比增减额" maxlength="24" />
              </div>
              <div>
                <label class="field-lbl">英文标识（留空自动生成）</label>
                <input v-model="formulaForm.key" class="input-ctl" placeholder="如：sales_delta_wan" maxlength="40" />
              </div>
              <div>
                <label class="field-lbl">展示单位</label>
                <select v-model="formulaForm.unit" class="input-ctl">
                  <option v-for="u in UNIT_PRESETS" :key="u" :value="u">{{ u || "无单位" }}</option>
                </select>
              </div>
              <div>
                <label class="field-lbl">小数位数</label>
                <select v-model.number="formulaForm.digits" class="input-ctl">
                  <option :value="0">0 位（整数）</option>
                  <option :value="1">1 位</option>
                  <option :value="2">2 位（推荐）</option>
                  <option :value="3">3 位</option>
                  <option :value="4">4 位</option>
                </select>
              </div>
            </div>

            <div style="margin-top: 10px">
              <label class="field-lbl">四则运算公式（仅允许下方合法数值列、数字、括号与 + - * /，除零自动显示 —）</label>
              <input
                v-model="formulaForm.expression"
                class="input-ctl"
                style="font-family: Consolas, monospace"
                placeholder="例如：sales_wan - prior_wan"
                maxlength="240"
                @input="validationResult = null; validationError = ''"
              />
            </div>

            <div style="margin-top: 8px">
              <div style="font-size: 11.5px; color: var(--muted); margin-bottom: 4px">点击插入可用字段：</div>
              <div class="chip-wrap">
                <button
                  v-for="v in variableList"
                  :key="v.key"
                  type="button"
                  class="var-chip"
                  :title="v.key"
                  @click="insertVar(v.key)"
                >
                  {{ v.label }} <code>{{ v.key }}</code>
                </button>
              </div>
            </div>

            <div v-if="exampleList.length > 0" style="margin-top: 8px; display: flex; align-items: center; gap: 6px; flex-wrap: wrap">
              <span style="font-size: 11.5px; color: var(--muted)">快速示例：</span>
              <button
                v-for="ex in exampleList"
                :key="ex.key"
                type="button"
                class="btn"
                style="padding: 2px 8px; font-size: 12px"
                @click="applyExample(ex)"
              >
                {{ ex.label }}（{{ ex.expression }}）
              </button>
            </div>

            <div v-if="validationError" class="banner err" style="margin-top: 10px; margin-bottom: 0">
              {{ validationError }}
            </div>

            <div v-if="validationResult" class="banner ok" style="margin-top: 10px; margin-bottom: 0">
              <div>
                <b>公式校验通过</b> · 引用字段：{{ validationResult.referenced_columns.join("、") || "常量表达式" }}
              </div>
              <div v-if="validationResult.samples.length > 0" style="margin-top: 4px; font-size: 12px">
                试算样例：
                <span v-for="(s, si) in validationResult.samples" :key="s.store_name" style="margin-right: 10px">
                  {{ s.store_name }} =
                  <b>{{ s.value === null ? "—" : `${fmtNum(s.value, formulaForm.digits)}${formulaForm.unit}` }}</b>
                  <span v-if="si < validationResult.samples.length - 1">；</span>
                </span>
              </div>
            </div>

            <div style="margin-top: 10px; display: flex; justify-content: flex-end; gap: 8px">
              <button v-if="editingIndex !== null" type="button" class="btn" @click="clearFormulaEditor">取消编辑</button>
              <button type="button" class="btn" :disabled="validating || busy" @click="runValidateFormula">
                {{ validating ? "试算中..." : "试算校验" }}
              </button>
              <button type="button" class="btn primary" :disabled="validating || busy" @click="saveDerivedFormula">
                {{ busy ? "保存中..." : editingIndex !== null ? "更新派生列" : "保存并生效" }}
              </button>
            </div>
          </div>

          <!-- 已配置列表 -->
          <div style="margin-bottom: 12px">
            <div style="font-weight: 700; font-size: 13.5px; margin-bottom: 6px">
              个人自定义派生列（{{ personalDerived.length }}/8）
            </div>
            <div v-if="personalDerived.length === 0" style="font-size: 12.5px; color: var(--muted); padding: 8px 0">
              尚未添加个人派生指标，可在上方选择示例或输入四则公式添加。
            </div>
            <div v-for="(dc, idx) in personalDerived" :key="dc.key" class="derived-item">
              <div>
                <b>{{ dc.label }}</b>
                <span v-if="dc.unit" class="pill" style="margin-left: 6px">{{ dc.unit }}</span>
                <div style="font-size: 12px; color: var(--muted); font-family: Consolas, monospace; margin-top: 2px">
                  {{ dc.key }} = {{ dc.expression }}
                </div>
              </div>
              <div style="display: flex; gap: 6px">
                <button type="button" class="btn" style="padding: 2px 8px; font-size: 12px" @click="startEditDerived('personal', idx)">
                  编辑
                </button>
                <button type="button" class="btn" style="padding: 2px 8px; font-size: 12px" :disabled="busy" @click="removeDerived('personal', idx)">
                  删除
                </button>
              </div>
            </div>
          </div>

          <div>
            <div style="font-weight: 700; font-size: 13.5px; margin-bottom: 6px">
              团队共享派生列（{{ sharedDerived.length }}/8）
              <span style="font-weight: 400; font-size: 12px; color: var(--muted)">
                {{ canManageShared ? "管理员/分析师可发布，全员可见" : "由管理员/分析师发布，全员自动生效" }}
              </span>
            </div>
            <div v-if="sharedDerived.length === 0" style="font-size: 12.5px; color: var(--muted); padding: 8px 0">
              当前页面暂无团队共享派生指标。
            </div>
            <div v-for="(dc, idx) in sharedDerived" :key="dc.key" class="derived-item">
              <div>
                <b>{{ dc.label }}</b>
                <span class="pill" style="margin-left: 6px">团队共享</span>
                <span v-if="dc.unit" class="pill" style="margin-left: 4px">{{ dc.unit }}</span>
                <div style="font-size: 12px; color: var(--muted); font-family: Consolas, monospace; margin-top: 2px">
                  {{ dc.key }} = {{ dc.expression }}
                </div>
              </div>
              <div v-if="canManageShared" style="display: flex; gap: 6px">
                <button type="button" class="btn" style="padding: 2px 8px; font-size: 12px" @click="startEditDerived('shared', idx)">
                  编辑
                </button>
                <button type="button" class="btn" style="padding: 2px 8px; font-size: 12px" :disabled="busy" @click="removeDerived('shared', idx)">
                  移除
                </button>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.col-cfg-tabs {
  display: flex;
  gap: 8px;
  margin-bottom: 12px;
}
.col-order-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.col-order-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 7px 10px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--panel);
}
.formula-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px 10px;
}
.field-lbl {
  display: block;
  font-size: 12px;
  color: var(--muted);
  margin-bottom: 3px;
}
.input-ctl {
  width: 100%;
  height: 32px;
  border: 1px solid var(--line);
  background: var(--panel);
  color: var(--ink);
  border-radius: 7px;
  padding: 0 9px;
  font-size: 13px;
}
.chip-wrap {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}
.var-chip {
  border: 1px solid var(--line);
  background: var(--panel);
  color: var(--ink);
  border-radius: 6px;
  padding: 2px 7px;
  font-size: 11.5px;
  cursor: pointer;
}
.var-chip:hover {
  border-color: var(--accent);
  color: var(--accent);
}
.var-chip code {
  font-size: 11px;
  color: var(--muted);
  margin-left: 3px;
}
.derived-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 8px 10px;
  border: 1px solid var(--line);
  border-radius: 8px;
  margin-bottom: 6px;
  background: var(--panel);
}
</style>
