<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { api, ApiError } from "../api";
import type { ReportCatalogItem, SnapshotVersion, UpstreamConnection, UserProfile } from "../types";
import { fmtNum, fmtSize } from "../utils/format";
import UpstreamConnModal from "../components/UpstreamConnModal.vue";

const props = defineProps<{
  user: UserProfile;
  snapshots: SnapshotVersion[];
}>();

const emit = defineEmits<{
  (e: "refresh-all"): void;
  (e: "back-dashboard"): void;
  (e: "open-caliber"): void;
}>();

const catalog = ref<ReportCatalogItem[]>([]);
const connections = ref<UpstreamConnection[]>([]);
const inspectedVersionId = ref("");
const sysFilter = ref("ALL");
const fileKw = ref("");
const busyAction = ref("");
const notice = ref<{ kind: "ok" | "err"; text: string } | null>(null);
const connModalOpen = ref(false);
const syncMonth = ref("");
const zipInputRef = ref<HTMLInputElement | null>(null);
const filesInputRef = ref<HTMLInputElement | null>(null);

const canWrite = computed(() => props.user.role === "ADMIN" || props.user.role === "ANALYST");
const isAdmin = computed(() => props.user.role === "ADMIN");

const defaultConn = computed<UpstreamConnection | null>(
  () => connections.value.find((c) => c.is_default) || connections.value[0] || null
);

const activeVersion = computed<SnapshotVersion | null>(
  () => props.snapshots.find((v) => v.is_active) || props.snapshots[0] || null
);

const inspectedVersion = computed<SnapshotVersion | null>(() => {
  if (inspectedVersionId.value) {
    const found = props.snapshots.find((v) => v.version_id === inspectedVersionId.value);
    if (found) return found;
  }
  return activeVersion.value;
});

const catalogMap = computed(() => {
  const m = new Map<string, ReportCatalogItem>();
  catalog.value.forEach((c) => m.set(c.report_key, c));
  return m;
});

const inspectedRows = computed(() => {
  const ver = inspectedVersion.value;
  const filesByKey = new Map((ver?.files || []).map((f) => [f.report_key, f]));
  const list = catalog.value.map((cat, idx) => {
    const f = filesByKey.get(cat.report_key) || null;
    return {
      idx: idx + 1,
      report_key: cat.report_key,
      name: cat.name,
      system: cat.system,
      period: cat.period === "current" ? "当期" : "同期",
      area_policy: cat.area_policy,
      contains_pii: cat.contains_pii,
      file_ext: cat.file_ext,
      file: f
    };
  });
  const kw = fileKw.value.trim().toLowerCase();
  return list.filter(
    (item) =>
      (sysFilter.value === "ALL" || item.system === sysFilter.value) &&
      (!kw || item.report_key.toLowerCase().includes(kw) || item.name.toLowerCase().includes(kw))
  );
});

const inspectedStats = computed(() => {
  const files = inspectedVersion.value?.files || [];
  const totalRows = files.reduce((a, f) => a + (f.row_count || 0), 0);
  const totalBytes = files.reduce((a, f) => a + (f.size_bytes || 0), 0);
  const piiCount = catalog.value.filter((c) => c.contains_pii).length;
  const fourWaySrc = inspectedVersion.value?.reconciliation?.four_way_sales_wan?.sources || {};
  const fourWayVal = Object.values(fourWaySrc).find((v) => v !== null && v !== undefined) || null;
  return { totalRows, totalBytes, piiCount, fourWayVal };
});

async function loadMeta(): Promise<void> {
  try {
    const catRes = await api.getReportCatalog();
    catalog.value = catRes.reports;
  } catch {
    // ignore
  }
  if (canWrite.value) {
    try {
      const connRes = await api.listUpstreamConnections();
      connections.value = connRes.connections;
    } catch {
      // ignore
    }
  }
}

onMounted(() => {
  void loadMeta();
});

function showOk(text: string): void {
  notice.value = { kind: "ok", text };
}

function showErr(err: unknown, fallback: string): void {
  notice.value = { kind: "err", text: err instanceof ApiError ? err.message : fallback };
}

async function handleProbe(): Promise<void> {
  busyAction.value = "probe";
  notice.value = null;
  try {
    const res = await api.probeUpstreamConnection();
    showOk(
      `WebOperon 连通成功（${res.base_url} · 认证：${res.auth_mode === "api_key" ? "只读 X-API-Key" : "JWT"} · 最新批次：${res.latest_job_id || "暂无"}）`
    );
  } catch (err) {
    showErr(err, "探测上游连接失败");
  } finally {
    busyAction.value = "";
  }
}

async function handleSync(): Promise<void> {
  busyAction.value = "sync";
  notice.value = null;
  try {
    const res = await api.syncWebOperon({
      target_month: syncMonth.value.trim() || null,
      activate: true
    });
    const reused = res.idempotent_reused ? "（同批次 SHA-256 一致，已幂等复用）" : "";
    const fb = res.fallback_keys.length ? `，单文件降级补拉 ${res.fallback_keys.length} 表` : "";
    showOk(`拉数入库完成：版本 ${res.version.version_id}（${res.version.parsed_ok_count}/24 成功${fb}）${reused}`);
    inspectedVersionId.value = res.version.version_id;
    emit("refresh-all");
  } catch (err) {
    showErr(err, "WebOperon 跨机拉数失败");
  } finally {
    busyAction.value = "";
  }
}

async function onZipPicked(ev: Event): Promise<void> {
  const input = ev.target as HTMLInputElement;
  const file = input.files?.[0];
  input.value = "";
  if (!file) return;
  busyAction.value = "zip";
  notice.value = null;
  try {
    const res = await api.uploadSnapshotZip(file, { target_month: syncMonth.value.trim() || undefined, activate: true });
    showOk(`ZIP 整包入库成功：${res.version.version_id}（解析通过 ${res.version.parsed_ok_count} 表）`);
    inspectedVersionId.value = res.version.version_id;
    emit("refresh-all");
  } catch (err) {
    showErr(err, "ZIP 上传入库失败");
  } finally {
    busyAction.value = "";
  }
}

async function onFilesPicked(ev: Event): Promise<void> {
  const input = ev.target as HTMLInputElement;
  const files = input.files ? Array.from(input.files) : [];
  input.value = "";
  if (!files.length) return;
  busyAction.value = "files";
  notice.value = null;
  try {
    const res = await api.uploadSnapshotFiles(files, { target_month: syncMonth.value.trim() || undefined, activate: true });
    showOk(`单表/多表上传入库成功：${res.version.version_id}（解析通过 ${res.version.parsed_ok_count} 表）`);
    inspectedVersionId.value = res.version.version_id;
    emit("refresh-all");
  } catch (err) {
    showErr(err, "Excel 上传入库失败");
  } finally {
    busyAction.value = "";
  }
}

async function handleActivate(versionId: string): Promise<void> {
  busyAction.value = `act:${versionId}`;
  notice.value = null;
  try {
    await api.activateSnapshot(versionId);
    showOk(`已将版本 ${versionId} 设为当前激活快照，四页看板已同步切换。`);
    emit("refresh-all");
  } catch (err) {
    showErr(err, "切换激活版本失败");
  } finally {
    busyAction.value = "";
  }
}

async function handleRecompute(versionId: string): Promise<void> {
  busyAction.value = `rec:${versionId}`;
  notice.value = null;
  try {
    const res = await api.recomputeSnapshot(versionId);
    showOk(`版本 ${versionId} 重新物化完成：${res.store_count} 家门店、${res.daily_row_count} 条日销售、${res.segment_row_count} 条切片。`);
    emit("refresh-all");
  } catch (err) {
    showErr(err, "重新物化计算失败");
  } finally {
    busyAction.value = "";
  }
}

async function handleDelete(versionId: string): Promise<void> {
  if (!window.confirm(`确认删除非激活历史快照 ${versionId}？（原件将同步清理，操作写入审计）`)) return;
  busyAction.value = `del:${versionId}`;
  notice.value = null;
  try {
    await api.deleteSnapshot(versionId);
    showOk(`已安全删除历史快照 ${versionId}`);
    if (inspectedVersionId.value === versionId) inspectedVersionId.value = "";
    emit("refresh-all");
  } catch (err) {
    showErr(err, "删除版本失败");
  } finally {
    busyAction.value = "";
  }
}

async function handleDownloadOriginal(versionId: string, reportKey: string, filename: string): Promise<void> {
  try {
    await api.downloadSnapshotFile(versionId, reportKey, filename);
  } catch (err) {
    showErr(err, "下载原始报表失败");
  }
}

function onConnSaved(msg: string): void {
  showOk(msg);
  void loadMeta();
}
</script>

<template>
  <div>
    <div class="topbar">
      <div class="title-wrap">
        <h1>数据管理与版本快照中心</h1>
        <span class="submeta">
          WebOperon V1.1.1 跨机直采（支持只读 X-API-Key / JWT）· 手工 ZIP/单表兜底 · 原件只读不可变
        </span>
      </div>
      <div class="filters">
        <button type="button" class="btn primary" @click="emit('back-dashboard')">← 返回经营看板</button>
      </div>
    </div>

    <div v-if="notice" class="banner" :class="notice.kind">{{ notice.text }}</div>

    <!-- 顶部 4 张总览卡 -->
    <div class="kpis k4">
      <div class="box kpi hero">
        <div class="k-lbl">
          <span>当前激活版本</span>
          <span>原件只读不可变</span>
        </div>
        <div class="k-val" style="font-size: 19px; line-height: 1.45">
          {{ activeVersion?.version_id || "尚未入库数据" }}
        </div>
        <div class="k-sub">
          <span>周期 <b>{{ activeVersion ? `${activeVersion.period_start || activeVersion.target_month} ～ ${activeVersion.period_end || ""}` : "—" }}</b></span>
          <span>{{ activeVersion?.upstream_job_id || activeVersion?.source_type || "待接入" }}</span>
        </div>
      </div>

      <div class="box kpi">
        <div class="k-lbl">
          <span>24 表用数与完整性</span>
          <span class="pill">{{ inspectedVersion?.parsed_ok_count || 0 }} / 24 成功</span>
        </div>
        <div class="k-val">{{ fmtNum(inspectedStats.totalRows) }}<span class="k-unit">行</span></div>
        <div class="k-sub">
          <span>原件体积 <b>{{ fmtSize(inspectedStats.totalBytes) }}</b></span>
          <span>历史版本 <b>{{ props.snapshots.length }}</b> 个</span>
        </div>
      </div>

      <div class="box kpi">
        <div class="k-lbl">
          <span>四方精确勾稽校验</span>
          <span class="pill" :class="{ warn: inspectedVersion && !inspectedVersion.reconciliation?.all_passed }">
            {{ inspectedVersion?.reconciliation?.all_passed ? "零误差通过" : "待完整24表" }}
          </span>
        </div>
        <div class="k-val" style="font-size: 24px">
          {{ inspectedStats.fourWayVal || "—" }}<span class="k-unit">万元</span>
        </div>
        <div class="k-sub"><span>2106 = 4203 = 2101 = 4406（Decimal 6 位）</span></div>
      </div>

      <div class="box kpi">
        <div class="k-lbl">
          <span>隐私安全与 PII 脱敏</span>
          <span class="pill">0 明文 PII</span>
        </div>
        <div class="k-val">{{ inspectedStats.piiCount }} / 24<span class="k-unit">表强制脱敏</span></div>
        <div class="k-sub"><span>HMAC-SHA256 哈希 · 汇总行物理剥离</span></div>
      </div>
    </div>

    <!-- 中部双栏：上游拉数与手工上传 + 版本快照列表 -->
    <div class="two-col eq">
      <div class="box">
        <div class="card-h">
          <h2>数据接入控制面（WebOperon 跨机拉数 & 手工兜底）</h2>
          <small v-if="!canWrite">当前角色 {{ props.user.role }} 仅可只读查看</small>
        </div>
        <div class="chart-body">
          <div class="conn-summary">
            <div>
              <b>当前上游连接：</b>
              <template v-if="defaultConn">
                <code>{{ defaultConn.name }}</code> · {{ defaultConn.base_url }}
                <span class="tag ok" style="margin-left: 6px">
                  {{ defaultConn.auth_mode === "api_key" ? "只读 X-API-Key" : "账号密码 JWT" }}
                </span>
              </template>
              <span v-else style="color: var(--muted)">尚未配置 WebOperon 上游连接</span>
            </div>
            <div style="display: flex; gap: 6px">
              <button v-if="isAdmin" type="button" class="btn" @click="connModalOpen = true">
                配置上游连接
              </button>
              <button
                v-if="canWrite && defaultConn"
                type="button"
                class="btn"
                :disabled="!!busyAction"
                @click="handleProbe"
              >
                {{ busyAction === "probe" ? "探测中..." : "探测连通性" }}
              </button>
            </div>
          </div>

          <div class="dm-sync-row">
            <input
              v-model="syncMonth"
              class="search"
              style="width: 150px"
              placeholder="目标月(如 2026-12)"
              :disabled="!canWrite"
            />
            <button
              type="button"
              class="btn primary"
              :disabled="!canWrite || !defaultConn || !!busyAction"
              @click="handleSync"
            >
              {{ busyAction === "sync" ? "正在拉取并核验 SHA-256..." : "一键跨机拉取 WebOperon 24 表" }}
            </button>
            <button
              type="button"
              class="btn"
              :disabled="!canWrite || !!busyAction"
              @click="zipInputRef?.click()"
            >
              {{ busyAction === "zip" ? "ZIP 解析入库中..." : "手动上传 ZIP 整包" }}
            </button>
            <button
              type="button"
              class="btn"
              :disabled="!canWrite || !!busyAction"
              @click="filesInputRef?.click()"
            >
              {{ busyAction === "files" ? "Excel 解析中..." : "上传单表 / 多表 Excel" }}
            </button>
            <input ref="zipInputRef" type="file" accept=".zip" hidden @change="onZipPicked" />
            <input ref="filesInputRef" type="file" accept=".xlsx,.xls,.xlsm" multiple hidden @change="onFilesPicked" />
          </div>

          <div class="sec-note">
            <b>防幻觉与安全红线：</b>
            跨机拉取自动强校验每份报表 <code>SHA-256</code>（缺件或异常自动降级单文件补拉，仍不匹配则 fail-closed 拒收）；
            原件落盘置只读保护；<code>4113/4407/4404/POS/2106</code> 敏感 PII 入库即执行加盐 HMAC-SHA256 哈希。
          </div>
        </div>
      </div>

      <div class="box">
        <div class="card-h">
          <h2>历史版本快照管理 <span class="pill">{{ props.snapshots.length }} 个</span></h2>
          <small>点击行可下方查看该版本 24 表清单</small>
        </div>
        <div class="scroll" style="max-height: 280px">
          <table>
            <thead>
              <tr>
                <th>版本 ID / 标题</th>
                <th>来源</th>
                <th>周期</th>
                <th>表数</th>
                <th>勾稽</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="v in props.snapshots"
                :key="v.version_id"
                :style="{
                  background: inspectedVersion?.version_id === v.version_id ? 'var(--tint)' : '',
                  cursor: 'pointer'
                }"
                @click="inspectedVersionId = v.version_id"
              >
                <td>
                  <code>{{ v.version_id }}</code>
                  <div style="font-size: 11.5px; color: var(--muted)">{{ v.title }}</div>
                </td>
                <td>{{ v.source_type === "weboperon" ? "WebOperon" : "手工上传" }}</td>
                <td>{{ v.target_month || "—" }}</td>
                <td><b>{{ v.parsed_ok_count }}</b> / {{ v.file_count }}</td>
                <td>
                  <span class="tag" :class="v.reconciliation?.all_passed ? 'ok' : 'pii'">
                    {{ v.reconciliation?.all_passed ? "通过" : "部分" }}
                  </span>
                </td>
                <td @click.stop>
                  <span v-if="v.is_active" class="pill" style="margin-right: 4px">当前激活</span>
                  <button
                    v-else-if="canWrite"
                    type="button"
                    class="btn"
                    style="height: 26px; padding: 0 8px; font-size: 12px; margin-right: 4px"
                    :disabled="!!busyAction"
                    @click="handleActivate(v.version_id)"
                  >
                    设为激活
                  </button>
                  <button
                    v-if="canWrite"
                    type="button"
                    class="btn"
                    style="height: 26px; padding: 0 8px; font-size: 12px; margin-right: 4px"
                    :disabled="!!busyAction"
                    @click="handleRecompute(v.version_id)"
                  >
                    重算
                  </button>
                  <button
                    v-if="canWrite && !v.is_active"
                    type="button"
                    class="btn danger"
                    style="height: 26px; padding: 0 8px; font-size: 12px"
                    :disabled="!!busyAction"
                    @click="handleDelete(v.version_id)"
                  >
                    删除
                  </button>
                </td>
              </tr>
              <tr v-if="props.snapshots.length === 0">
                <td colspan="6" style="text-align: center; padding: 24px; color: var(--muted)">
                  暂无数据快照，请先点击左侧一键拉取 WebOperon 或上传 ZIP/Excel
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>

    <!-- 底部：选中版本的 24 表标准清单 -->
    <div class="box tbl-box">
      <div class="card-h">
        <h2>
          24 表标准数据源清单
          <span v-if="inspectedVersion" class="pill">{{ inspectedVersion.version_id }}</span>
        </h2>
        <div class="tbl-tools">
          <div class="sys-tabs">
            <button
              v-for="sys in ['ALL', 'bi_finereport', 'bi_finebi', 'pos', 'ec']"
              :key="sys"
              type="button"
              class="sys-tab"
              :class="{ on: sysFilter === sys }"
              @click="sysFilter = sys"
            >
              {{
                sys === "ALL"
                  ? "全部 (24)"
                  : sys === "bi_finereport"
                    ? "BI FineReport"
                    : sys === "bi_finebi"
                      ? "BI FineBI"
                      : sys.toUpperCase()
              }}
            </button>
          </div>
          <input v-model="fileKw" class="search" placeholder="搜索表号 / 报表名" />
        </div>
      </div>

      <div class="scroll">
        <table>
          <thead>
            <tr>
              <th>#</th>
              <th>标准键</th>
              <th style="text-align: left">报表名称</th>
              <th>来源系统</th>
              <th>周期</th>
              <th>解析行数</th>
              <th>文件大小</th>
              <th style="text-align: left">安全与清洗规则</th>
              <th>SHA-256(前12位)</th>
              <th>状态 / 原件</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in inspectedRows" :key="row.report_key">
              <td>{{ row.idx }}</td>
              <td><code>{{ row.report_key }}</code></td>
              <td style="text-align: left; font-weight: 600">{{ row.name }}</td>
              <td>{{ row.system }}</td>
              <td>{{ row.period }}</td>
              <td>{{ row.file ? fmtNum(row.file.row_count) : "—" }}</td>
              <td>{{ row.file ? fmtSize(row.file.size_bytes) : "—" }}</td>
              <td style="text-align: left">
                <span v-if="row.contains_pii" class="tag pii">PII 哈希脱敏</span>
                <span class="tag strip">剥离汇总行</span>
                <span class="tag ok">{{ row.file_ext === ".xlsx" ? "reset_dimensions" : "xlrd" }}</span>
              </td>
              <td><code>{{ row.file ? row.file.sha256.slice(0, 12) : "—" }}</code></td>
              <td>
                <template v-if="row.file && inspectedVersion">
                  <span class="tag" :class="row.file.parse_status === 'ok' ? 'ok' : 'err'">
                    {{ row.file.parse_status === "ok" ? "已核验" : "失败" }}
                  </span>
                  <button
                    type="button"
                    class="btn"
                    style="height: 24px; padding: 0 8px; font-size: 11.5px"
                    @click="handleDownloadOriginal(inspectedVersion.version_id, row.report_key, row.file.filename)"
                  >
                    下载原件
                  </button>
                </template>
                <span v-else style="color: var(--muted)">未上传</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <div class="foot-note">
        <span>标准目录已锁定 WebOperon-Agent V1.1.0 / V1.1.1（W35.8）共 {{ catalogMap.size || 24 }} 份标准报表契约。</span>
        <button type="button" class="btn" @click="emit('open-caliber')">查看完整口径说明 ↗</button>
      </div>
    </div>

    <UpstreamConnModal
      :visible="connModalOpen"
      :existing="defaultConn"
      @close="connModalOpen = false"
      @saved="onConnSaved"
    />
  </div>
</template>

<style scoped>
.conn-summary {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  padding: 10px 12px;
  border-radius: 10px;
  background: var(--soft);
  border: 1px solid var(--line);
  margin-bottom: 12px;
  font-size: 13px;
}

.dm-sync-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  margin-bottom: 12px;
}

.sec-note {
  background: var(--soft);
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 10px 12px;
  font-size: 12px;
  color: var(--muted);
  line-height: 1.6;
}

.sys-tabs {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}

.sys-tab {
  border: 1px solid var(--line);
  background: var(--panel);
  color: var(--muted);
  padding: 4px 10px;
  border-radius: 999px;
  font-size: 12px;
}

.sys-tab.on {
  background: var(--tint);
  border-color: var(--accent);
  color: var(--accent);
  font-weight: 600;
}
</style>
