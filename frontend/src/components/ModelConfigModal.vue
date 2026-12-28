<script setup lang="ts">
import { computed, reactive, ref, watch } from "vue";
import { api, ApiError } from "../api";
import type { ModelConfigPreset, ModelConfigProbeResult, ModelConfigView } from "../types";
import { fmtDateTimeCn } from "../utils/format";
import { useEscapeClose } from "../utils/useEscapeClose";

const props = defineProps<{
  visible: boolean;
}>();

const emit = defineEmits<{
  (e: "close"): void;
  (e: "updated", config: ModelConfigView): void;
}>();

useEscapeClose(
  () => props.visible,
  () => emit("close")
);

const loading = ref(false);
const saving = ref(false);
const probing = ref(false);
const resetting = ref(false);
const errMsg = ref("");
const okMsg = ref("");
const probeRes = ref<ModelConfigProbeResult | null>(null);
const configView = ref<ModelConfigView | null>(null);

const form = reactive({
  env: "prod" as "prod" | "demo",
  base_url: "http://10.0.2.81:3000/v1",
  model_name: "DeepSeek-V4.1-Flash-1214",
  api_key: "",
  clear_api_key: false,
  timeout_sec: 60,
  price_in_per_1m: "2.0",
  price_out_per_1m: "8.0",
  reasoning_effort: "low" as "" | "low" | "medium" | "high"
});

const canManage = computed(() => Boolean(configView.value?.can_manage));
const canProbe = computed(() => Boolean(configView.value?.can_probe));

function fillFormFromView(v: ModelConfigView): void {
  form.env = v.env === "demo" ? "demo" : "prod";
  form.base_url = v.base_url;
  form.model_name = v.model_name;
  form.api_key = "";
  form.clear_api_key = false;
  form.timeout_sec = v.timeout_sec || 60;
  form.price_in_per_1m = v.price_in_per_1m || "2.0";
  form.price_out_per_1m = v.price_out_per_1m || "8.0";
  form.reasoning_effort = v.reasoning_effort ?? "low";
}

async function loadConfig(): Promise<void> {
  loading.value = true;
  errMsg.value = "";
  okMsg.value = "";
  probeRes.value = null;
  try {
    const res = await api.getAiModelConfig();
    configView.value = res.config;
    fillFormFromView(res.config);
  } catch (err) {
    errMsg.value = err instanceof ApiError ? err.message : "加载模型配置失败";
  } finally {
    loading.value = false;
  }
}

watch(
  () => props.visible,
  (vis) => {
    if (vis) void loadConfig();
  },
  { immediate: true }
);

function applyPreset(p: ModelConfigPreset): void {
  if (!canManage.value) return;
  form.env = p.env;
  form.base_url = p.base_url;
  form.model_name = p.model_name;
  form.timeout_sec = p.timeout_sec;
  form.price_in_per_1m = p.price_in_per_1m;
  form.price_out_per_1m = p.price_out_per_1m;
  form.reasoning_effort = p.reasoning_effort;
  probeRes.value = null;
  errMsg.value = "";
  okMsg.value = `已填入预设「${p.label}」，请点击「保存并热生效」或先测试连通性。`;
}

async function handleProbe(): Promise<void> {
  probing.value = true;
  errMsg.value = "";
  okMsg.value = "";
  probeRes.value = null;
  try {
    const res = await api.probeAiModelConfig({
      env: form.env,
      base_url: form.base_url.trim(),
      model_name: form.model_name.trim(),
      api_key: form.api_key.trim() ? form.api_key.trim() : undefined,
      timeout_sec: Number(form.timeout_sec) || 60,
      reasoning_effort: form.reasoning_effort
    });
    probeRes.value = res;
    okMsg.value = `连通性探测成功：${res.model_name}（耗时 ${res.latency_ms} ms，回复：${res.reply_preview}）`;
  } catch (err) {
    errMsg.value = err instanceof ApiError ? err.message : "模型连通性测试失败";
  } finally {
    probing.value = false;
  }
}

async function handleSave(): Promise<void> {
  if (!canManage.value) return;
  saving.value = true;
  errMsg.value = "";
  okMsg.value = "";
  try {
    const res = await api.updateAiModelConfig({
      env: form.env,
      base_url: form.base_url.trim(),
      model_name: form.model_name.trim(),
      api_key: form.api_key.trim() ? form.api_key.trim() : null,
      clear_api_key: form.clear_api_key,
      timeout_sec: Number(form.timeout_sec) || 60,
      price_in_per_1m: form.price_in_per_1m,
      price_out_per_1m: form.price_out_per_1m,
      reasoning_effort: form.reasoning_effort
    });
    configView.value = res.config;
    fillFormFromView(res.config);
    okMsg.value = "模型配置已加密保存并立即热生效，经营简报与智能视角将即时采用新配置。";
    emit("updated", res.config);
  } catch (err) {
    errMsg.value = err instanceof ApiError ? err.message : "保存模型配置失败";
  } finally {
    saving.value = false;
  }
}

async function handleReset(): Promise<void> {
  if (!canManage.value) return;
  resetting.value = true;
  errMsg.value = "";
  okMsg.value = "";
  probeRes.value = null;
  try {
    const res = await api.resetAiModelConfig();
    configView.value = res.config;
    fillFormFromView(res.config);
    okMsg.value = "已恢复为默认配置文件（config/models.yaml + .env）设置并热生效。";
    emit("updated", res.config);
  } catch (err) {
    errMsg.value = err instanceof ApiError ? err.message : "恢复默认模型配置失败";
  } finally {
    resetting.value = false;
  }
}

function keySourceLabel(src: string | undefined): string {
  if (src === "db_encrypted") return "已加密保存（页面配置）";
  if (src === "env") return "来自环境变量（.env）";
  return "未配置密钥（将自动降级为确定性规则引擎）";
}
</script>

<template>
  <div v-if="props.visible" class="modal-mask" @click.self="emit('close')">
    <div class="modal-card" style="max-width: 720px">
      <div class="dlg-h">
        <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
          <h3 style="margin: 0">大模型通道与参数配置</h3>
          <span v-if="configView" class="pill" :class="configView.configured ? 'ok' : 'warn'">
            {{ configView.configured ? "模型已就绪" : "当前未就绪（规则降级）" }}
          </span>
          <span v-if="configView" class="pill">
            {{ configView.source === "runtime_override" ? "页面加密覆写生效中" : "配置文件默认生效" }}
          </span>
        </div>
        <button type="button" class="btn" @click="emit('close')">关闭</button>
      </div>

      <div class="dlg-b">
        <div v-if="loading" class="empty-state" style="padding: 28px">正在读取当前模型配置...</div>

        <template v-else-if="configView">
          <div v-if="!canManage" class="banner">
            当前账号非管理员，仅可查看脱敏后的模型配置{{ canProbe ? "与执行连通性测试" : "" }}；修改配置需管理员权限。
          </div>
          <div v-if="configView.strict_inner_model_only" class="banner">
            已启用「仅内网模型」安全隔离策略：公网或非白名单模型端点将被系统自动拦截，确保数据不出内网。
          </div>
          <div v-if="errMsg" class="banner err">{{ errMsg }}</div>
          <div v-if="okMsg" class="banner ok">{{ okMsg }}</div>

          <!-- 预设快捷模板 -->
          <div v-if="configView.presets.length > 0" class="preset-box">
            <div class="preset-hd">一键套用团队预设模板（源自 config/models.yaml）</div>
            <div class="preset-chips">
              <button
                v-for="p in configView.presets"
                :key="p.id"
                type="button"
                class="preset-chip"
                :class="{ active: form.env === p.env && form.model_name === p.model_name && form.base_url === p.base_url }"
                :disabled="!canManage"
                @click="applyPreset(p)"
              >
                <span>{{ p.label }}</span>
                <small>¥{{ p.price_in_per_1m }}/{{ p.price_out_per_1m }}</small>
              </button>
            </div>
          </div>

          <!-- 表单主体 -->
          <div class="mc-grid">
            <div>
              <label class="mc-lbl">运行通道</label>
              <select v-model="form.env" class="mc-input" :disabled="!canManage">
                <option value="prod">企业内网通道（prod）</option>
                <option value="demo">开发云端通道（demo）</option>
              </select>
            </div>

            <div>
              <label class="mc-lbl">模型名称</label>
              <input
                v-model="form.model_name"
                class="mc-input"
                placeholder="例如：DeepSeek-V4.1-Flash-1214"
                :disabled="!canManage"
              />
            </div>

            <div style="grid-column: span 2">
              <label class="mc-lbl">接口地址（Base URL）</label>
              <input
                v-model="form.base_url"
                class="mc-input"
                placeholder="例如：http://10.0.2.81:3000/v1"
                :disabled="!canManage"
              />
            </div>

            <div style="grid-column: span 2">
              <label class="mc-lbl">
                API 密钥（静态加密存储，页面永不回显明文）
                <span class="mc-key-status">· {{ keySourceLabel(configView.api_key_source) }}</span>
              </label>
              <input
                v-model="form.api_key"
                type="password"
                autocomplete="new-password"
                class="mc-input"
                :placeholder="configView.has_api_key ? '已配置密钥（留空保持不变，填写将加密覆盖）' : '请输入 API 密钥（如 sk-...）'"
                :disabled="!canManage"
              />
              <label
                v-if="canManage && configView.api_key_source === 'db_encrypted'"
                style="display: inline-flex; align-items: center; gap: 5px; font-size: 12px; color: var(--muted); margin-top: 5px"
              >
                <input v-model="form.clear_api_key" type="checkbox" />
                清除页面保存的自定义密钥，回退使用环境变量（{{ configView.api_key_env }}）
              </label>
            </div>

            <div>
              <label class="mc-lbl">思考深度（防长推理截断）</label>
              <select v-model="form.reasoning_effort" class="mc-input" :disabled="!canManage">
                <option value="low">低（low · 推荐）</option>
                <option value="medium">中（medium）</option>
                <option value="high">高（high）</option>
                <option value="">不传递该参数</option>
              </select>
            </div>

            <div>
              <label class="mc-lbl">请求超时（秒，5～300）</label>
              <input
                v-model.number="form.timeout_sec"
                type="number"
                min="5"
                max="300"
                step="5"
                class="mc-input"
                :disabled="!canManage"
              />
            </div>

            <div>
              <label class="mc-lbl">输入单价（元 / 百万 Tokens）</label>
              <input v-model="form.price_in_per_1m" class="mc-input" placeholder="如 2.0" :disabled="!canManage" />
            </div>

            <div>
              <label class="mc-lbl">输出单价（元 / 百万 Tokens）</label>
              <input v-model="form.price_out_per_1m" class="mc-input" placeholder="如 8.0" :disabled="!canManage" />
            </div>
          </div>

          <div v-if="configView.updated_at" style="font-size: 12px; color: var(--muted); margin-top: 10px">
            最近修改：{{ configView.updated_by }} · {{ fmtDateTimeCn(configView.updated_at) }}
          </div>

          <div v-if="probeRes" class="probe-card">
            <b>连通探测回执：</b>
            通道 <code>{{ probeRes.channel_label }}</code> · 端点 <code>{{ probeRes.base_url_host }}</code> ·
            耗时 <b>{{ probeRes.latency_ms }} ms</b> · 估算费用 ¥{{ probeRes.cost_rmb }}
          </div>

          <div class="mc-actions">
            <div style="display: flex; gap: 8px; flex-wrap: wrap">
              <button
                v-if="canProbe"
                type="button"
                class="btn"
                :disabled="probing || saving || resetting"
                @click="handleProbe"
              >
                {{ probing ? "正在测试连通性..." : "测试连通性" }}
              </button>
              <button
                v-if="canManage && configView.source === 'runtime_override'"
                type="button"
                class="btn"
                :disabled="probing || saving || resetting"
                @click="handleReset"
              >
                {{ resetting ? "恢复中..." : "恢复默认（models.yaml + .env）" }}
              </button>
            </div>
            <div style="display: flex; gap: 8px">
              <button type="button" class="btn" @click="emit('close')">取消</button>
              <button
                v-if="canManage"
                type="button"
                class="btn primary"
                :disabled="probing || saving || resetting"
                @click="handleSave"
              >
                {{ saving ? "保存中..." : "保存并热生效" }}
              </button>
            </div>
          </div>
        </template>
      </div>
    </div>
  </div>
</template>

<style scoped>
.preset-box {
  background: var(--soft);
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 10px 12px;
  margin-bottom: 12px;
}

.preset-hd {
  font-size: 12px;
  color: var(--muted);
  margin-bottom: 8px;
  font-weight: 600;
}

.preset-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.preset-chip {
  border: 1px solid var(--line);
  background: var(--panel);
  color: var(--ink);
  border-radius: 8px;
  padding: 5px 9px;
  font-size: 12px;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  cursor: pointer;
}

.preset-chip:hover:not(:disabled) {
  border-color: var(--accent);
  color: var(--accent);
}

.preset-chip.active {
  background: var(--tint);
  border-color: var(--accent);
  color: var(--accent);
  font-weight: 600;
}

.preset-chip small {
  color: var(--muted);
  font-size: 11px;
}

.mc-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px 12px;
}

.mc-lbl {
  display: block;
  font-size: 12px;
  color: var(--muted);
  margin-bottom: 4px;
}

.mc-key-status {
  color: var(--accent);
  font-weight: 600;
}

.mc-input {
  width: 100%;
  height: 34px;
  border: 1px solid var(--line);
  background: var(--panel);
  color: var(--ink);
  border-radius: 8px;
  padding: 0 10px;
  font-size: 13px;
}

.probe-card {
  margin-top: 10px;
  padding: 8px 12px;
  border-radius: 8px;
  background: var(--soft);
  border: 1px solid var(--line);
  font-size: 12.5px;
}

.mc-actions {
  margin-top: 16px;
  padding-top: 12px;
  border-top: 1px solid var(--line);
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
</style>
