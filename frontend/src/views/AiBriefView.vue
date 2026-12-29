<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { api, ApiError } from "../api";
import type {
  AiBriefCurrentResponse,
  AiBriefReport,
  AnomalyItem,
  FactEntry,
  FilterState,
  LlmGatewayStatus,
  UserProfile
} from "../types";
import { fmtDateTimeCn } from "../utils/format";

const props = defineProps<{
  user: UserProfile;
  filterState: FilterState;
  active?: boolean;
  modelConfigVersion?: number;
  dataSyncVersion?: number;
}>();

const emit = defineEmits<{
  (e: "open-store", storeName: string): void;
  (e: "open-rules"): void;
  (e: "open-model-config"): void;
  (e: "matched-count", count: number): void;
}>();

const loading = ref(false);
const generating = ref<"" | "ai" | "rule">("");
const pendingFilterReload = ref(false);
const errorMsg = ref("");
const noticeMsg = ref("");
const bannerDismissed = ref(false);
const factsExpanded = ref(false);
const copyDone = ref(false);

const currentRes = ref<AiBriefCurrentResponse | null>(null);
const activeReport = ref<AiBriefReport | null>(null);
const historyList = ref<AiBriefReport[]>([]);
const llmStatus = ref<LlmGatewayStatus | null>(null);

const sevFilter = ref<"ALL" | "red" | "amber" | "green">("ALL");
const pageFilter = ref<"ALL" | "overview" | "online_sales" | "member_structure" | "member_assets">("ALL");
const bottomTab = ref<"anomalies" | "facts" | "history">("anomalies");

const canUseLlm = computed(() => props.user.role === "ADMIN" || props.user.role === "ANALYST");

const displayAnomalies = computed<AnomalyItem[]>(() => {
  if (activeReport.value?.anomalies) return activeReport.value.anomalies;
  return currentRes.value?.scan?.anomalies || [];
});

const displayFacts = computed<FactEntry[]>(() => {
  if (activeReport.value?.fact_bundle?.facts) return activeReport.value.fact_bundle.facts;
  return currentRes.value?.scan?.fact_bundle?.facts || [];
});

const anomalyCounts = computed(() => {
  if (activeReport.value?.anomaly_counts) return activeReport.value.anomaly_counts;
  if (currentRes.value?.scan?.fact_bundle?.anomaly_counts) return currentRes.value.scan.fact_bundle.anomaly_counts;
  return { red: 0, amber: 0, green: 0, total: 0 };
});

const filteredAnomalies = computed(() => {
  return displayAnomalies.value.filter(
    (a) =>
      (sevFilter.value === "ALL" || a.severity === sevFilter.value) &&
      (pageFilter.value === "ALL" || a.page === pageFilter.value)
  );
});

const scopeLabel = computed(() => {
  return (
    activeReport.value?.filter_summary?.scope_label ||
    currentRes.value?.scan?.filter_summary?.scope_label ||
    "当前筛选范围"
  );
});

function modeLabel(mode: string): string {
  if (mode === "llm") return "智能归纳（事实约束）";
  if (mode === "deterministic_fallback") return "规则引擎降级直出";
  return "确定性规则直出";
}

function severityLabel(sev: string): string {
  if (sev === "red") return "红灯预警";
  if (sev === "amber") return "黄灯关注";
  return "绿灯亮点";
}

function priorityLabel(p: string): string {
  if (p === "high") return "高优先";
  if (p === "medium") return "重点关注";
  return "一般提醒";
}

function stripInlineFactIds(text: string | null | undefined): string {
  if (!text) return "";
  return text
    .replace(/\s*[（(]\s*(?:\[?(?:F|ANM)\d{2,4}\]?[\s、,，/]+)*\[?(?:F|ANM)\d{2,4}\]?\s*[）)]/g, "")
    .replace(/\s*\[\s*(?:F|ANM)\d{2,4}(?:[\s、,，/]+(?:F|ANM)\d{2,4})*\s*\]/g, "")
    .replace(/[ \t]+([，。；：！？、）】])/g, "$1")
    .replace(/([（【])[ \t]+/g, "$1")
    .replace(/[ \t]{2,}/g, " ")
    .trim();
}

function buildShareBriefText(rep: AiBriefReport): string {
  const sb = rep.structured_brief;
  if (!sb) {
    const raw = rep.summary_markdown || "";
    const cutIdx = raw.indexOf("\n## 四、");
    const prose = cutIdx >= 0 ? raw.slice(0, cutIdx) : raw;
    return prose
      .split("\n")
      .map((ln) => (ln.trim() ? stripInlineFactIds(ln) : ""))
      .join("\n")
      .trim();
  }
  const meta = rep.fact_bundle?.meta;
  const scope = rep.filter_summary?.scope_label || meta?.region || "当前范围";
  const period =
    meta?.period_start && meta?.period_end
      ? `${meta.target_month || ""}（${meta.period_start} ～ ${meta.period_end}）`
      : meta?.target_month || "";
  const lines: string[] = [
    `【零售经营阶段简报 · ${scope}】`,
    ...(period ? [`统计周期：${period}`] : []),
    `核心结论：${stripInlineFactIds(sb.headline)}`,
    "",
    stripInlineFactIds(sb.executive_summary)
  ];
  if (sb.highlights.length > 0) {
    lines.push("", "一、经营亮点");
    sb.highlights.forEach((h, i) => {
      lines.push(`${i + 1}. ${stripInlineFactIds(h.title)}：${stripInlineFactIds(h.detail)}`);
    });
  }
  if (sb.risks.length > 0) {
    lines.push("", "二、重点关注与风险预警");
    sb.risks.forEach((r, i) => {
      lines.push(`${i + 1}. [${priorityLabel(r.priority)}] ${stripInlineFactIds(r.title)}：${stripInlineFactIds(r.detail)}`);
    });
  }
  if (sb.action_plan.length > 0) {
    lines.push("", "三、建议落地行动");
    sb.action_plan.forEach((a, i) => {
      const imp = stripInlineFactIds(a.expected_impact);
      lines.push(`${i + 1}. [${a.owner_role}] ${stripInlineFactIds(a.action)}${imp ? `（预期效果：${imp}）` : ""}`);
    });
  }
  return lines.join("\n").trim();
}

const mergedNoticeBanner = computed<{ kind: "ok" | "info"; text: string } | null>(() => {
  if (bannerDismissed.value) return null;
  const notice = noticeMsg.value.trim();
  const fallback = (activeReport.value?.fallback_reason || "").trim();
  if (notice && fallback) {
    return { kind: "info", text: `${notice}；${fallback}` };
  }
  if (notice) {
    return { kind: "ok", text: notice };
  }
  if (fallback) {
    return { kind: "info", text: fallback };
  }
  return null;
});

watch(
  () => activeReport.value?.id,
  () => {
    factsExpanded.value = false;
  }
);

async function loadCurrentAndHistory(): Promise<void> {
  if (!props.filterState.version_id) return;
  loading.value = true;
  errorMsg.value = "";
  noticeMsg.value = "";
  bannerDismissed.value = false;
  try {
    const [cur, hist] = await Promise.all([
      api.getCurrentAiBrief({ ...props.filterState }),
      api.listAiBriefHistory(props.filterState.version_id, 20)
    ]);
    currentRes.value = cur;
    llmStatus.value = cur.llm_status;
    activeReport.value = cur.report;
    historyList.value = hist.reports;
    const mc =
      cur.report?.fact_bundle?.meta?.matched_store_count ?? cur.scan?.fact_bundle?.meta?.matched_store_count;
    if (typeof mc === "number") emit("matched-count", mc);
  } catch (err) {
    errorMsg.value = err instanceof ApiError ? err.message : "加载经营简报与异常扫描失败";
  } finally {
    loading.value = false;
  }
}

async function refreshLlmStatusOnly(): Promise<void> {
  try {
    const res = await api.getAiStatus();
    llmStatus.value = res.llm;
  } catch {
    // ignore background status refresh error
  }
}

watch(
  () => [
    props.filterState.version_id,
    props.filterState.line,
    props.filterState.supervisor,
    props.filterState.brand,
    props.filterState.biz_type,
    props.filterState.hide_closed_zero
  ],
  () => {
    if (generating.value || props.active === false) {
      pendingFilterReload.value = true;
      return;
    }
    pendingFilterReload.value = false;
    void loadCurrentAndHistory();
  },
  { immediate: true }
);

watch(
  () => props.active,
  (isNowActive) => {
    if (isNowActive && pendingFilterReload.value && !generating.value) {
      pendingFilterReload.value = false;
      void loadCurrentAndHistory();
    }
  }
);

watch(
  () => props.modelConfigVersion,
  () => {
    void refreshLlmStatusOnly();
  }
);

watch(
  () => props.dataSyncVersion,
  (nextV, prevV) => {
    if (nextV === undefined || nextV === prevV) return;
    if (generating.value || props.active === false) {
      pendingFilterReload.value = true;
      return;
    }
    pendingFilterReload.value = false;
    void loadCurrentAndHistory();
  }
);

async function handleGenerate(forceDeterministic: boolean): Promise<void> {
  generating.value = forceDeterministic ? "rule" : "ai";
  errorMsg.value = "";
  noticeMsg.value = "";
  bannerDismissed.value = false;
  try {
    const res = await api.generateAiBrief(
      { ...props.filterState },
      { force_refresh: true, force_deterministic: forceDeterministic }
    );
    activeReport.value = res.report;
    llmStatus.value = res.llm_status;
    noticeMsg.value =
      res.report.generation_mode === "llm"
        ? `已生成经营简报 #${res.report.id}（${res.report.model_name} · 费用 ¥${res.report.cost_rmb}）`
        : `已通过确定性规则引擎生成经营简报 #${res.report.id}`;
    const hist = await api.listAiBriefHistory(props.filterState.version_id, 20);
    historyList.value = hist.reports;
  } catch (err) {
    errorMsg.value = err instanceof ApiError ? err.message : "生成经营简报失败";
  } finally {
    generating.value = "";
  }
}

async function openHistoryReport(reportId: number): Promise<void> {
  loading.value = true;
  errorMsg.value = "";
  bannerDismissed.value = false;
  try {
    const res = await api.getAiBriefDetail(reportId);
    activeReport.value = res.report;
    noticeMsg.value = `已切换查阅历史简报 #${reportId}（${res.report.filter_summary?.scope_label || ""}）`;
  } catch (err) {
    errorMsg.value = err instanceof ApiError ? err.message : "读取历史简报失败";
  } finally {
    loading.value = false;
  }
}

async function handleCopyMarkdown(): Promise<void> {
  if (!activeReport.value) return;
  const shareText = buildShareBriefText(activeReport.value);
  if (!shareText) return;
  try {
    await navigator.clipboard.writeText(shareText);
    copyDone.value = true;
    setTimeout(() => {
      copyDone.value = false;
    }, 2000);
  } catch {
    noticeMsg.value = "当前浏览器不支持剪贴板直写，请点击「导出简报」下载文件。";
  }
}

async function handleExport(reportId?: number): Promise<void> {
  const targetId = reportId ?? activeReport.value?.id;
  if (!targetId) return;
  errorMsg.value = "";
  try {
    await api.exportAiBriefMarkdown(targetId);
  } catch (err) {
    errorMsg.value = err instanceof ApiError ? err.message : "导出简报文件失败";
  }
}
</script>

<template>
  <div>
    <!-- 操作与引擎状态条 -->
    <div class="box brief-toolbar">
      <div class="bt-left">
        <span class="pill" :class="llmStatus?.configured ? 'ok' : 'warn'">
          {{ llmStatus?.configured ? `大模型就绪 · ${llmStatus.channel_label}` : "确定性规则引擎（未配置大模型密钥）" }}
        </span>
        <span class="bt-meta">
          当前范围：<b>{{ scopeLabel }}</b>
          <template v-if="llmStatus?.configured"> · 模型：<code>{{ llmStatus.model_name }}</code></template>
        </span>
      </div>
      <div class="bt-actions">
        <button
          v-if="canUseLlm"
          type="button"
          class="btn primary"
          :disabled="!!generating || loading"
          @click="handleGenerate(false)"
        >
          {{ generating === "ai" ? "正在生成经营简报..." : activeReport ? "重新生成经营简报" : "一键生成经营简报" }}
        </button>
        <button
          type="button"
          class="btn"
          :class="{ primary: !canUseLlm }"
          :disabled="!!generating || loading"
          @click="handleGenerate(true)"
        >
          {{ generating === "rule" ? "快速生成中..." : "规则快速生成（零费用）" }}
        </button>
        <button v-if="activeReport" type="button" class="btn" @click="handleCopyMarkdown">
          {{ copyDone ? "已复制文本 ✓" : "复制发群" }}
        </button>
        <button v-if="activeReport" type="button" class="btn" @click="handleExport()">导出简报</button>
        <button type="button" class="btn" @click="emit('open-model-config')">模型配置</button>
        <button type="button" class="btn" @click="emit('open-rules')">调整预警阈值 ↗</button>
      </div>
    </div>

    <div v-if="errorMsg" class="banner err">{{ errorMsg }}</div>
    <div
      v-if="mergedNoticeBanner"
      class="banner banner-dismissible"
      :class="mergedNoticeBanner.kind === 'ok' ? 'ok' : ''"
    >
      <span>{{ mergedNoticeBanner.text }}</span>
      <button type="button" class="banner-close" title="关闭提示" aria-label="关闭提示" @click="bannerDismissed = true">
        ×
      </button>
    </div>
    <div v-if="!canUseLlm" class="banner">
      当前账号为只读权限：可查看历史简报、浏览实时异常扫描并使用「规则快速生成」，调用大模型生成需管理员或分析师权限。
    </div>

    <!-- 顶部 4 张汇总卡 -->
    <div class="kpis k4">
      <div
        class="box kpi kpi-click"
        @click="
          bottomTab = 'anomalies';
          sevFilter = sevFilter === 'red' ? 'ALL' : 'red';
        "
      >
        <div class="k-lbl">
          <span>红灯重点预警</span>
          <span class="tag err">高优攻坚</span>
        </div>
        <div class="k-val" style="color: var(--warn)">{{ anomalyCounts.red }}<span class="k-unit">项</span></div>
        <div class="k-sub"><span>点击筛选全部红灯异常项</span></div>
      </div>

      <div
        class="box kpi kpi-click"
        @click="
          bottomTab = 'anomalies';
          sevFilter = sevFilter === 'amber' ? 'ALL' : 'amber';
        "
      >
        <div class="k-lbl">
          <span>黄灯关注提醒</span>
          <span class="tag pii">定向跟进</span>
        </div>
        <div class="k-val">{{ anomalyCounts.amber }}<span class="k-unit">项</span></div>
        <div class="k-sub"><span>涵盖线上企微/任务与资产短板</span></div>
      </div>

      <div
        class="box kpi kpi-click"
        @click="
          bottomTab = 'anomalies';
          sevFilter = sevFilter === 'green' ? 'ALL' : 'green';
        "
      >
        <div class="k-lbl">
          <span>绿灯达标亮点</span>
          <span class="tag ok">标杆复制</span>
        </div>
        <div class="k-val" style="color: var(--good)">{{ anomalyCounts.green }}<span class="k-unit">项</span></div>
        <div class="k-sub"><span>提前达标或高转化亮点项</span></div>
      </div>

      <div class="box kpi">
        <div class="k-lbl">
          <span>事实核验与成本</span>
          <span
            v-if="activeReport"
            class="tag"
            :class="activeReport.fact_verification_passed ? 'ok' : 'err'"
          >
            {{ activeReport.fact_verification_passed ? "数值核验通过" : "含待复核数字" }}
          </span>
          <span v-else class="tag strip">待生成简报</span>
        </div>
        <div class="k-val" style="font-size: 20px">
          {{ activeReport ? modeLabel(activeReport.generation_mode) : "实时扫描已就绪" }}
        </div>
        <div class="k-sub">
          <template v-if="activeReport">
            <span>{{ fmtDateTimeCn(activeReport.created_at) }}</span>
            <span>费用 ¥{{ activeReport.cost_rmb }}</span>
          </template>
          <span v-else>{{ llmStatus?.mode_hint || "点击上方按钮生成阶段经营总结" }}</span>
        </div>
      </div>
    </div>

    <div v-if="loading && !activeReport && displayAnomalies.length === 0" class="box empty-state">
      正在执行确定性异常扫描与简报加载...
    </div>

    <!-- 经营简报正文区 -->
    <div v-if="activeReport?.structured_brief" class="box brief-card">
      <div class="card-h">
        <h2>
          阶段经营总结 · #{{ activeReport.id }}
          <span class="pill">{{ activeReport.filter_summary?.scope_label }}</span>
        </h2>
        <small>
          {{ activeReport.created_by }} 生成于 {{ fmtDateTimeCn(activeReport.created_at) }} ·
          引用 {{ activeReport.fact_verification?.verified_facts?.length || 0 }} 项确定性事实 ·
          校验 {{ activeReport.fact_verification?.checked_numbers_count || 0 }} 处数值
        </small>
      </div>

      <div class="chart-body">
        <div class="headline-box">
          <span class="pill" style="margin-right: 8px">核心定调</span>
          <strong>{{ stripInlineFactIds(activeReport.structured_brief.headline) }}</strong>
        </div>

        <p class="exec-summary">{{ stripInlineFactIds(activeReport.structured_brief.executive_summary) }}</p>

        <div
          v-if="activeReport.fact_verification && !activeReport.fact_verification.passed"
          class="banner err"
          style="margin-bottom: 14px"
        >
          确定性事实核验提示：检测到待复核项（无效事实锚点：
          {{ activeReport.fact_verification.invalid_fact_ids.join(", ") || "无" }}；未匹配数值：
          {{ activeReport.fact_verification.unverified_numbers.join(", ") || "无" }}），请以下方底数卡片为准。
        </div>

        <!-- 亮点 + 风险双栏 -->
        <div class="two-col eq" style="margin-bottom: 14px">
          <div class="sub-panel">
            <h3>一、经营亮点</h3>
            <div v-for="(h, idx) in activeReport.structured_brief.highlights" :key="idx" class="point-item good">
              <div class="pt-hd">
                <b>{{ stripInlineFactIds(h.title) }}</b>
              </div>
              <p>{{ stripInlineFactIds(h.detail) }}</p>
            </div>
            <div v-if="activeReport.structured_brief.highlights.length === 0" class="muted-empty">暂无亮点条目</div>
          </div>

          <div class="sub-panel">
            <h3>二、重点关注与风险预警</h3>
            <div v-for="(r, idx) in activeReport.structured_brief.risks" :key="idx" class="point-item" :class="r.priority">
              <div class="pt-hd">
                <span class="tag" :class="r.priority === 'high' ? 'err' : 'pii'">{{ priorityLabel(r.priority) }}</span>
                <b>{{ stripInlineFactIds(r.title) }}</b>
              </div>
              <p>{{ stripInlineFactIds(r.detail) }}</p>
            </div>
            <div v-if="activeReport.structured_brief.risks.length === 0" class="muted-empty">
              当前筛选范围内未检出重点风险。
            </div>
          </div>
        </div>

        <!-- 落地行动建议 -->
        <div class="sub-panel" style="margin-bottom: 14px">
          <h3>三、建议落地行动清单</h3>
          <div class="action-grid">
            <div v-for="(act, idx) in activeReport.structured_brief.action_plan" :key="idx" class="action-card">
              <div class="act-top">
                <span class="pill">{{ act.owner_role }}</span>
              </div>
              <div class="act-body">{{ stripInlineFactIds(act.action) }}</div>
              <div v-if="act.expected_impact" class="act-impact">
                预期效果：{{ stripInlineFactIds(act.expected_impact) }}
              </div>
            </div>
          </div>
        </div>

        <!-- 引用事实锚点速查（默认折叠为单行核验摘要条，点击可展开） -->
        <div v-if="activeReport.fact_verification?.verified_facts?.length" class="verified-strip">
          <button
            type="button"
            class="vs-toggle"
            :aria-expanded="factsExpanded"
            @click="factsExpanded = !factsExpanded"
          >
            <span class="vs-summary">
              <span class="tag" :class="activeReport.fact_verification.passed ? 'ok' : 'err'">
                {{ activeReport.fact_verification.passed ? "核验通过" : "待复核" }}
              </span>
              <span>
                {{
                  activeReport.fact_verification.passed
                    ? "已通过确定性事实核验"
                    : "已完成确定性事实核验（含待复核项）"
                }}
                · 共核对 <b>{{ activeReport.fact_verification.verified_facts.length }}</b> 项底数 /
                <b>{{ activeReport.fact_verification.checked_numbers_count || 0 }}</b> 处数值
              </span>
            </span>
            <span class="vs-chevron">{{ factsExpanded ? "收起明细 ▴" : "展开底数明细 ▾" }}</span>
          </button>
          <div v-if="factsExpanded" class="vs-chips">
            <span v-for="vf in activeReport.fact_verification.verified_facts" :key="vf.fact_id" class="vf-item">
              <code>{{ vf.fact_id }}</code>
              <span>{{ vf.label }}：</span>
              <b>{{ vf.formatted }}</b>
            </span>
          </div>
        </div>
      </div>
    </div>

    <div v-else-if="!loading" class="box empty-state" style="margin-bottom: 14px">
      <h3 style="margin: 0 0 6px">当前筛选范围尚未生成文字经营简报</h3>
      <p style="margin: 0 0 12px; color: var(--muted)">
        系统已完成实时确定性异常扫描（检出 {{ anomalyCounts.red }} 项红灯预警、{{ anomalyCounts.amber }} 项黄灯关注、{{ anomalyCounts.green }} 项绿灯亮点），点击上方按钮即可一键生成带事实核验的阶段经营简报。
      </p>
      <div style="display: flex; justify-content: center; gap: 8px">
        <button v-if="canUseLlm" type="button" class="btn primary" :disabled="!!generating" @click="handleGenerate(false)">
          一键生成经营简报
        </button>
        <button type="button" class="btn" :disabled="!!generating" @click="handleGenerate(true)">
          规则快速生成（零费用）
        </button>
      </div>
    </div>

    <!-- 下半区切换：异常关注清单 / 事实底表 / 历史简报 -->
    <div class="box">
      <div class="card-h">
        <div class="sub-tabs">
          <button
            type="button"
            class="sub-tab"
            :class="{ on: bottomTab === 'anomalies' }"
            @click="bottomTab = 'anomalies'"
          >
            确定性异常关注清单 ({{ displayAnomalies.length }})
          </button>
          <button type="button" class="sub-tab" :class="{ on: bottomTab === 'facts' }" @click="bottomTab = 'facts'">
            确定性事实核对底表 ({{ displayFacts.length }})
          </button>
          <button type="button" class="sub-tab" :class="{ on: bottomTab === 'history' }" @click="bottomTab = 'history'">
            历史简报记录 ({{ historyList.length }})
          </button>
        </div>

        <div v-if="bottomTab === 'anomalies'" class="tbl-tools">
          <select v-model="sevFilter" class="btn" style="height: 30px">
            <option value="ALL">全部级别</option>
            <option value="red">仅看红灯预警</option>
            <option value="amber">仅看黄灯关注</option>
            <option value="green">仅看绿灯亮点</option>
          </select>
          <select v-model="pageFilter" class="btn" style="height: 30px">
            <option value="ALL">全部板块</option>
            <option value="overview">数据概览</option>
            <option value="online_sales">线上销售</option>
            <option value="member_structure">会员结构</option>
            <option value="member_assets">会员资产</option>
          </select>
        </div>
      </div>

      <!-- TAB 1: 异常关注清单 -->
      <div v-if="bottomTab === 'anomalies'" class="scroll">
        <table>
          <thead>
            <tr>
              <th>编号</th>
              <th>级别</th>
              <th>所属板块</th>
              <th style="text-align: left">监控对象</th>
              <th style="text-align: left">异常指标</th>
              <th>实测值</th>
              <th>判定标准</th>
              <th style="text-align: left">事实摘要与建议</th>
              <th>事实锚点</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="anm in filteredAnomalies" :key="anm.anomaly_id">
              <td><code>{{ anm.anomaly_id }}</code></td>
              <td>
                <span class="tag" :class="anm.severity === 'red' ? 'err' : anm.severity === 'amber' ? 'pii' : 'ok'">
                  {{ severityLabel(anm.severity) }}
                </span>
              </td>
              <td>{{ anm.page_label }}</td>
              <td style="text-align: left; font-weight: 600">
                <button
                  v-if="anm.dimension === 'store'"
                  type="button"
                  class="shop-btn"
                  @click="emit('open-store', anm.target_name)"
                >
                  {{ anm.target_name }} ↗
                </button>
                <span v-else>{{ anm.target_name }}</span>
              </td>
              <td style="text-align: left">{{ anm.metric_label }}</td>
              <td><b>{{ anm.actual_text }}</b></td>
              <td>{{ anm.threshold_text }}</td>
              <td style="text-align: left; white-space: normal; min-width: 280px">
                <div>{{ anm.summary }}</div>
                <div style="font-size: 11.5px; color: var(--muted); margin-top: 2px">建议：{{ anm.suggested_action }}</div>
              </td>
              <td><code>{{ anm.fact_id }}</code></td>
            </tr>
            <tr v-if="filteredAnomalies.length === 0">
              <td colspan="9" style="text-align: center; padding: 24px; color: var(--muted)">
                当前筛选条件下无匹配异常条目
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <!-- TAB 2: 事实核对底表 -->
      <div v-else-if="bottomTab === 'facts'" class="scroll">
        <table>
          <thead>
            <tr>
              <th>事实编号</th>
              <th>板块</th>
              <th style="text-align: left">维度 / 对象</th>
              <th style="text-align: left">指标名称</th>
              <th style="text-align: left">确定性核算结果</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="f in displayFacts" :key="f.fact_id">
              <td><code>{{ f.fact_id }}</code></td>
              <td>{{ f.page_label }}</td>
              <td style="text-align: left">{{ f.scope }}</td>
              <td style="text-align: left; font-weight: 600">{{ f.label }}</td>
              <td style="text-align: left">{{ f.formatted }}</td>
            </tr>
          </tbody>
        </table>
      </div>

      <!-- TAB 3: 历史简报 -->
      <div v-else class="scroll">
        <table>
          <thead>
            <tr>
              <th>编号</th>
              <th style="text-align: left">分析范围与核心定调</th>
              <th>生成方式</th>
              <th>异常红/黄/绿</th>
              <th>核验</th>
              <th>生成人 / 北京时间</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="h in historyList"
              :key="h.id"
              :style="{ background: activeReport?.id === h.id ? 'var(--tint)' : '' }"
            >
              <td>#{{ h.id }}</td>
              <td style="text-align: left; white-space: normal; min-width: 260px">
                <div><b>{{ h.filter_summary?.scope_label || "全区" }}</b></div>
                <div style="font-size: 12px; color: var(--muted)">{{ stripInlineFactIds(h.headline) }}</div>
              </td>
              <td>{{ modeLabel(h.generation_mode) }}</td>
              <td>
                <span style="color: var(--warn); font-weight: 700">{{ h.anomaly_counts.red }}</span> /
                <span>{{ h.anomaly_counts.amber }}</span> /
                <span style="color: var(--good); font-weight: 700">{{ h.anomaly_counts.green }}</span>
              </td>
              <td>
                <span class="tag" :class="h.fact_verification_passed ? 'ok' : 'err'">
                  {{ h.fact_verification_passed ? "通过" : "待复核" }}
                </span>
              </td>
              <td>{{ h.created_by }} · {{ fmtDateTimeCn(h.created_at) }}</td>
              <td>
                <button
                  type="button"
                  class="btn"
                  style="height: 26px; padding: 0 9px; font-size: 12px; margin-right: 4px"
                  @click="openHistoryReport(h.id)"
                >
                  查看
                </button>
                <button
                  type="button"
                  class="btn"
                  style="height: 26px; padding: 0 9px; font-size: 12px"
                  @click="handleExport(h.id)"
                >
                  导出
                </button>
              </td>
            </tr>
            <tr v-if="historyList.length === 0">
              <td colspan="7" style="text-align: center; padding: 24px; color: var(--muted)">暂无历史经营简报记录</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </div>
</template>

<style scoped>
.brief-toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  padding: 12px 16px;
  margin-bottom: 14px;
}

.bt-left {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.bt-meta {
  font-size: 13px;
  color: var(--muted);
}

.bt-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.kpi-click {
  cursor: pointer;
  transition: border-color 0.15s ease;
}

.kpi-click:hover {
  border-color: var(--accent);
}

.brief-card {
  margin-bottom: 14px;
}

.headline-box {
  background: var(--tint);
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 10px 14px;
  font-size: 15px;
  margin-bottom: 12px;
}

.exec-summary {
  margin: 0 0 14px;
  font-size: 14px;
  line-height: 1.75;
  color: var(--ink);
}

.sub-panel {
  background: var(--soft);
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 12px 14px;
}

.sub-panel h3 {
  margin: 0 0 10px;
  font-size: 14px;
  color: var(--ink);
}

.point-item {
  background: var(--panel);
  border: 1px solid var(--line);
  border-left: 3px solid var(--accent);
  border-radius: 8px;
  padding: 9px 11px;
  margin-bottom: 8px;
}

.point-item:last-child {
  margin-bottom: 0;
}

.point-item.good {
  border-left-color: var(--good);
}

.point-item.high {
  border-left-color: var(--warn);
}

.point-item.medium {
  border-left-color: #d97706;
}

.pt-hd {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 4px;
  font-size: 13.5px;
}

.point-item p {
  margin: 0;
  font-size: 12.8px;
  color: var(--muted);
  line-height: 1.6;
}

.fid-chip {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 11px;
  padding: 1px 6px;
  border-radius: 5px;
  background: var(--tint);
  color: var(--accent);
  font-weight: 600;
}

.action-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
}

.action-card {
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 10px 12px;
}

.act-top {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 6px;
}

.act-body {
  font-size: 13px;
  line-height: 1.55;
  color: var(--ink);
}

.act-impact {
  margin-top: 6px;
  font-size: 12px;
  color: var(--muted);
}

.verified-strip {
  background: var(--soft);
  border: 1px dashed var(--line);
  border-radius: 10px;
  padding: 8px 12px;
}

.vs-toggle {
  width: 100%;
  border: 0;
  background: transparent;
  padding: 2px 0;
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  text-align: left;
  font-size: 12.5px;
  color: var(--ink);
}

.vs-summary {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.vs-chevron {
  font-size: 12px;
  color: var(--accent);
  font-weight: 600;
  white-space: nowrap;
}

.vs-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
  padding-top: 8px;
  border-top: 1px dashed var(--line);
}

.banner-dismissible {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.banner-close {
  border: 0;
  background: transparent;
  color: inherit;
  font-size: 16px;
  line-height: 1;
  padding: 2px 6px;
  border-radius: 6px;
  opacity: 0.72;
  flex: none;
}

.banner-close:hover {
  opacity: 1;
  background: rgba(0, 0, 0, 0.06);
}

.vf-item {
  font-size: 12px;
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: 6px;
  padding: 3px 8px;
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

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

.muted-empty {
  font-size: 12.5px;
  color: var(--muted);
  padding: 10px 0;
}

.pill.ok {
  background: rgba(22, 163, 74, 0.12);
  color: #15803d;
}

@media (max-width: 1000px) {
  .action-grid {
    grid-template-columns: 1fr;
  }
}
</style>
