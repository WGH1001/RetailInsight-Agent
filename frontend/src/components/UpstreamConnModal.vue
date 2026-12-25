<script setup lang="ts">
import { ref, watch } from "vue";
import { api, ApiError } from "../api";
import type { UpstreamConnection } from "../types";

const props = defineProps<{
  visible: boolean;
  existing: UpstreamConnection | null;
}>();

const emit = defineEmits<{
  (e: "close"): void;
  (e: "saved", msg: string): void;
}>();

const authMode = ref<"api_key" | "password">("api_key");
const name = ref("weboperon-prod");
const baseUrl = ref("http://10.0.2.103:8080");
const tenantId = ref("tenant_a");
const defaultAreaCode = ref("QY1201");
const apiKeyInput = ref("");
const username = ref("");
const passwordInput = ref("");
const saving = ref(false);
const errorMsg = ref("");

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
      name.value = "weboperon-prod";
      baseUrl.value = "http://10.0.2.103:8080";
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
  if (!name.value.trim() || !baseUrl.value.trim().startsWith("http")) {
    errorMsg.value = "请填写合法的连接名称和上游地址（http:// 或 https://）";
    return;
  }
  if (authMode.value === "api_key") {
    if (!apiKeyInput.value.trim() && !props.existing?.has_api_key) {
      errorMsg.value = "请输入 WebOperon V1.1.1 只读 API Key";
      return;
    }
  } else {
    if (!username.value.trim()) {
      errorMsg.value = "账号密码模式需填写用户名";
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
      base_url: baseUrl.value.trim(),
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
        `连接已保存并探测成功（认证：${probe.auth_mode === "api_key" ? "只读 X-API-Key" : "JWT"}，最近批次：${probe.latest_job_id || "暂无"}）`
      );
    } else {
      emit("saved", `上游连接「${name.value.trim()}」已加密保存（零明文回显）`);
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
        <h3>配置 WebOperon 上游采集连接（AES-256-GCM 静态加密）</h3>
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
            <b>只读 API Key（推荐）</b>
            <small>WebOperon V1.1.1 · 走 X-API-Key 头直连 6 个只读接口，避开生产登录验证码</small>
          </button>
          <button
            type="button"
            class="mode-btn"
            :class="{ on: authMode === 'password' }"
            @click="authMode = 'password'"
          >
            <b>账号密码（JWT）</b>
            <small>调用 /api/v1/auth/login 获取 Bearer Token，适用于测试/无验证码环境</small>
          </button>
        </div>

        <div class="form-grid">
          <label>
            <span>连接名称</span>
            <input v-model="name" type="text" placeholder="weboperon-prod" />
          </label>
          <label>
            <span>默认区域编码</span>
            <input v-model="defaultAreaCode" type="text" placeholder="QY1201" />
          </label>
          <label class="full">
            <span>WebOperon 服务地址</span>
            <input v-model="baseUrl" type="text" placeholder="http://10.0.2.103:8080" />
          </label>
          <label>
            <span>租户 ID（tenant_id）</span>
            <input v-model="tenantId" type="text" placeholder="tenant_a" />
          </label>

          <template v-if="authMode === 'api_key'">
            <label class="full">
              <span>
                只读 API Key（X-API-Key）
                <em v-if="props.existing?.has_api_key" class="saved-hint">已加密存储 ********（留空保留原值）</em>
              </span>
              <input
                v-model="apiKeyInput"
                type="password"
                autocomplete="off"
                :placeholder="props.existing?.has_api_key ? '留空则沿用已加密保存的 Key' : '粘贴 WebOperon 只读 API Key'"
              />
            </label>
          </template>

          <template v-else>
            <label>
              <span>服务账号（username）</span>
              <input v-model="username" type="text" placeholder="sync_bot" />
            </label>
            <label class="full">
              <span>
                登录密码（password）
                <em v-if="props.existing?.has_password" class="saved-hint">已加密存储 ********（留空保留原值）</em>
              </span>
              <input
                v-model="passwordInput"
                type="password"
                autocomplete="off"
                :placeholder="props.existing?.has_password ? '留空则沿用已加密保存的密码' : '输入服务账号密码'"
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
