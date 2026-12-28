<script setup lang="ts">
import { ref, watch } from "vue";
import { api, ApiError } from "../api";
import type { UpstreamConnection } from "../types";
import { useEscapeClose } from "../utils/useEscapeClose";

const props = defineProps<{
  visible: boolean;
  existing: UpstreamConnection | null;
}>();

const emit = defineEmits<{
  (e: "close"): void;
  (e: "saved", msg: string): void;
}>();

useEscapeClose(
  () => props.visible,
  () => emit("close")
);

const authMode = ref<"api_key" | "password">("api_key");
const name = ref("行者采集-生产");
const baseUrl = ref("http://10.0.2.103");
const tenantId = ref("tenant_a");
const defaultAreaCode = ref("QY1201");
const apiKeyInput = ref("");
const username = ref("");
const passwordInput = ref("");
const saving = ref(false);
const errorMsg = ref("");

function normalizeBaseUrl(raw: string): string {
  let clean = raw.trim().replace(/\/+$/, "");
  if (clean.toLowerCase().endsWith("/collect")) {
    clean = clean.slice(0, -8).replace(/\/+$/, "");
  }
  return clean;
}

watch(
  () => [props.visible, props.existing],
  () => {
    if (!props.visible) return;
    errorMsg.value = "";
    apiKeyInput.value = "";
    passwordInput.value = "";
    if (props.existing) {
      name.value = props.existing.name;
      baseUrl.value = props.existing.base_url;
      tenantId.value = props.existing.tenant_id;
      defaultAreaCode.value = props.existing.default_area_code;
      username.value = props.existing.username || "";
      authMode.value = props.existing.auth_mode === "password" ? "password" : "api_key";
    } else {
      name.value = "行者采集-生产";
      baseUrl.value = "http://10.0.2.103";
      tenantId.value = "tenant_a";
      defaultAreaCode.value = "QY1201";
      username.value = "";
      authMode.value = "api_key";
    }
  },
  { immediate: true }
);

async function submit(andProbe: boolean): Promise<void> {
  errorMsg.value = "";
  const cleanedUrl = normalizeBaseUrl(baseUrl.value);
  baseUrl.value = cleanedUrl;
  if (!name.value.trim() || !cleanedUrl.startsWith("http")) {
    errorMsg.value = "请填写合法的连接名称和上游地址（如 http://10.0.2.103）";
    return;
  }
  if (authMode.value === "api_key") {
    if (!apiKeyInput.value.trim() && !props.existing?.has_api_key) {
      errorMsg.value = "请输入上游采集只读密钥";
      return;
    }
  } else {
    if (!username.value.trim()) {
      errorMsg.value = "账号登录模式需填写用户名";
      return;
    }
    if (!passwordInput.value && !props.existing?.has_password) {
      errorMsg.value = "请输入登录密码";
      return;
    }
  }

  saving.value = true;
  try {
    await api.upsertUpstreamConnection({
      name: name.value.trim(),
      base_url: cleanedUrl,
      tenant_id: tenantId.value.trim() || "tenant_a",
      default_area_code: defaultAreaCode.value.trim() || "QY1201",
      username: authMode.value === "password" ? username.value.trim() : username.value.trim(),
      password: authMode.value === "password" ? (passwordInput.value || null) : null,
      api_key: authMode.value === "api_key" ? (apiKeyInput.value.trim() || null) : null,
      clear_api_key: authMode.value === "password",
      is_default: true,
      is_enabled: true
    });

    if (andProbe) {
      const probe = await api.probeUpstreamConnection(name.value.trim());
      emit(
        "saved",
        `连接已保存并探测成功（认证：${probe.auth_mode === "api_key" ? "只读密钥" : "账号登录"}，最新批次：${probe.latest_job_id || "暂无"}）`
      );
    } else {
      emit("saved", `上游连接「${name.value.trim()}」已加密保存`);
    }
    emit("close");
  } catch (err) {
    errorMsg.value = err instanceof ApiError ? err.message : "保存或探测上游连接失败";
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <div v-if="props.visible" class="modal-mask" @click.self="emit('close')">
    <div class="modal-card" style="max-width: 560px">
      <div class="dlg-h">
        <h3>配置上游采集连接（行者采集 · 密钥加密存储）</h3>
        <button type="button" class="btn" @click="emit('close')">关闭</button>
      </div>

      <div class="dlg-b">
        <div v-if="errorMsg" class="banner err">{{ errorMsg }}</div>

        <div class="mode-switch">
          <button
            type="button"
            class="mode-btn"
            :class="{ on: authMode === 'api_key' }"
            @click="authMode = 'api_key'"
          >
            <b>只读密钥（推荐）</b>
            <small>适用于行者采集生产环境，直连只读报表接口，免登录验证码</small>
          </button>
          <button
            type="button"
            class="mode-btn"
            :class="{ on: authMode === 'password' }"
            @click="authMode = 'password'"
          >
            <b>账号登录</b>
            <small>使用账号与密码登录获取凭证，适用于无验证码的测试环境</small>
          </button>
        </div>

        <div class="form-grid">
          <label>
            <span>连接名称</span>
            <input v-model="name" type="text" placeholder="行者采集-生产" />
          </label>
          <label>
            <span>默认区域编码</span>
            <input v-model="defaultAreaCode" type="text" placeholder="QY1201" />
          </label>
          <label class="full">
            <span>上游采集服务地址</span>
            <input v-model="baseUrl" type="text" placeholder="http://10.0.2.103" />
            <small style="font-weight: 400; color: var(--muted); font-size: 11.5px">
              填写服务根地址即可（生产默认 80 端口，如 http://10.0.2.103）；若误粘贴了末尾 /collect 将自动清理
            </small>
          </label>
          <label>
            <span>租户标识</span>
            <input v-model="tenantId" type="text" placeholder="tenant_a" />
          </label>

          <template v-if="authMode === 'api_key'">
            <label class="full">
              <span>
                只读密钥
                <em v-if="props.existing?.has_api_key" class="saved-hint">已加密存储 ********（留空保留原值）</em>
              </span>
              <input
                v-model="apiKeyInput"
                type="password"
                autocomplete="off"
                :placeholder="props.existing?.has_api_key ? '留空则沿用已加密保存的密钥' : '粘贴行者采集只读密钥'"
              />
            </label>
          </template>

          <template v-else>
            <label>
              <span>采集系统账号</span>
              <input v-model="username" type="text" placeholder="输入采集服务账号" />
            </label>
            <label class="full">
              <span>
                登录密码
                <em v-if="props.existing?.has_password" class="saved-hint">已加密存储 ********（留空保留原值）</em>
              </span>
              <input
                v-model="passwordInput"
                type="password"
                autocomplete="off"
                :placeholder="props.existing?.has_password ? '留空则沿用已加密保存的密码' : '输入采集账号密码'"
              />
            </label>
          </template>
        </div>

        <div class="dlg-actions">
          <button type="button" class="btn" :disabled="saving" @click="emit('close')">取消</button>
          <button type="button" class="btn" :disabled="saving" @click="submit(false)">
            {{ saving ? "处理中..." : "仅保存" }}
          </button>
          <button type="button" class="btn primary" :disabled="saving" @click="submit(true)">
            {{ saving ? "保存并探测中..." : "保存并探测连通性" }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.mode-switch {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
  margin-bottom: 14px;
}

.mode-btn {
  border: 1px solid var(--line);
  background: var(--soft);
  border-radius: 10px;
  padding: 10px 12px;
  text-align: left;
  transition: 0.15s;
}

.mode-btn.on {
  border-color: var(--accent);
  background: var(--tint);
}

.mode-btn b {
  display: block;
  font-size: 13.5px;
  color: var(--ink);
  margin-bottom: 3px;
}

.mode-btn.on b {
  color: var(--accent);
}

.mode-btn small {
  display: block;
  font-size: 11.5px;
  color: var(--muted);
  line-height: 1.45;
}

.form-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
}

.form-grid label {
  display: flex;
  flex-direction: column;
  gap: 5px;
  font-size: 12.5px;
  font-weight: 600;
}

.form-grid label.full {
  grid-column: 1 / -1;
}

.form-grid input {
  height: 36px;
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 0 11px;
  background: var(--soft);
}

.form-grid input:focus {
  outline: none;
  border-color: var(--accent);
  background: var(--panel);
}

.saved-hint {
  font-style: normal;
  font-weight: 400;
  color: var(--accent);
  margin-left: 6px;
  font-size: 11.5px;
}

.dlg-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 18px;
  padding-top: 12px;
  border-top: 1px solid var(--line);
}
</style>
