<script setup lang="ts">
import { ref } from "vue";
import { api, ApiError } from "../api";
import type { TokenResponse } from "../types";

const props = defineProps<{
  appVersion: string;
}>();

const emit = defineEmits<{
  (e: "logged-in", payload: TokenResponse): void;
}>();

const username = ref("admin");
const password = ref("");
const loading = ref(false);
const errorMsg = ref("");

async function handleSubmit(): Promise<void> {
  if (!username.value.trim() || !password.value) {
    errorMsg.value = "请输入用户名与密码";
    return;
  }
  loading.value = true;
  errorMsg.value = "";
  try {
    const res = await api.login(username.value.trim(), password.value);
    emit("logged-in", res);
  } catch (err) {
    errorMsg.value = err instanceof ApiError ? err.message : "登录失败，请检查服务端连接";
  } finally {
    loading.value = false;
  }
}
</script>

<template>
  <div class="login-page">
    <div class="box login-card">
      <div class="login-brand">
        <span class="logo-mark">RI</span>
        <div>
          <h1>零售经营数据分析系统</h1>
          <small>经营看板与多源数据管理平台 · V{{ props.appVersion }}</small>
        </div>
      </div>

      <p class="login-desc">
        24 份业务报表自动汇算 · 高精度核对 · 零明文隐私保护
      </p>

      <div v-if="errorMsg" class="banner err">{{ errorMsg }}</div>

      <form class="login-form" @submit.prevent="handleSubmit">
        <label>
          <span>账号</span>
          <input v-model="username" type="text" autocomplete="username" placeholder="请输入用户名" />
        </label>
        <label>
          <span>密码</span>
          <input
            v-model="password"
            type="password"
            autocomplete="current-password"
            placeholder="请输入密码"
          />
        </label>
        <button class="btn primary login-submit" type="submit" :disabled="loading">
          {{ loading ? "正在验证身份..." : "登录经营看板" }}
        </button>
      </form>

      <div class="login-foot">
        分级权限管理（管理员 / 分析师 / 只读）· 支持运营负责人分区域查看
      </div>
    </div>
  </div>
</template>

<style scoped>
.login-page {
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  background: radial-gradient(circle at top right, var(--tint), var(--bg) 52%);
}

.login-card {
  width: min(94vw, 420px);
  padding: 28px 28px 24px;
}

.login-brand {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 12px;
}

.login-brand h1 {
  margin: 0;
  font-size: 20px;
}

.login-brand small {
  color: var(--muted);
  font-size: 12px;
}

.login-desc {
  margin: 0 0 18px;
  font-size: 12.5px;
  color: var(--muted);
  line-height: 1.6;
}

.login-form {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.login-form label {
  display: flex;
  flex-direction: column;
  gap: 5px;
  font-size: 13px;
  font-weight: 600;
}

.login-form input {
  height: 38px;
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 0 12px;
  background: var(--soft);
}

.login-form input:focus {
  outline: none;
  border-color: var(--accent);
  background: var(--panel);
}

.login-submit {
  height: 40px;
  margin-top: 4px;
  font-size: 14px;
}

.login-foot {
  margin-top: 16px;
  padding-top: 12px;
  border-top: 1px solid var(--line);
  font-size: 11.5px;
  color: var(--muted);
  text-align: center;
}
</style>
