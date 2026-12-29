<script setup lang="ts">
import { reactive, ref, watch } from "vue";
import { api, ApiError } from "../api";
import { useEscapeClose } from "../utils/useEscapeClose";

const props = defineProps<{
  visible: boolean;
  username: string;
}>();

const emit = defineEmits<{
  (e: "close"): void;
}>();

useEscapeClose(
  () => props.visible,
  () => {
    if (!saving.value) emit("close");
  }
);

const saving = ref(false);
const errMsg = ref("");
const okMsg = ref("");

const form = reactive({
  oldPassword: "",
  newPassword: "",
  confirmPassword: ""
});

function resetForm(): void {
  form.oldPassword = "";
  form.newPassword = "";
  form.confirmPassword = "";
  errMsg.value = "";
  okMsg.value = "";
}

watch(
  () => props.visible,
  (vis) => {
    if (vis) resetForm();
  }
);

async function handleSubmit(): Promise<void> {
  errMsg.value = "";
  okMsg.value = "";
  if (!form.oldPassword) {
    errMsg.value = "请输入当前原密码。";
    return;
  }
  if (!form.newPassword || form.newPassword.length < 8) {
    errMsg.value = "新密码长度至少为 8 位。";
    return;
  }
  if (form.newPassword === form.oldPassword) {
    errMsg.value = "新密码不能与原密码相同。";
    return;
  }
  if (form.newPassword !== form.confirmPassword) {
    errMsg.value = "两次输入的新密码不一致，请核对。";
    return;
  }
  saving.value = true;
  try {
    const res = await api.changePassword(form.oldPassword, form.newPassword);
    okMsg.value = res.message || "密码修改成功，下次登录请使用新密码。";
    form.oldPassword = "";
    form.newPassword = "";
    form.confirmPassword = "";
  } catch (err) {
    errMsg.value = err instanceof ApiError ? err.message : "修改密码失败，请稍后重试";
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <!-- 表单编辑类弹窗：禁用点击外部遮罩误关，保留按钮与 Esc 键关闭 -->
  <div v-if="props.visible" class="modal-mask">
    <div class="modal-card" style="max-width: 460px">
      <div class="dlg-h">
        <div>
          <h3 style="margin: 0">修改登录密码</h3>
          <div style="font-size: 12px; color: var(--muted); margin-top: 2px">
            当前账号：<code>{{ props.username }}</code>（密码采用不可逆加盐哈希安全存储）
          </div>
        </div>
        <button type="button" class="btn" :disabled="saving" @click="emit('close')">关闭</button>
      </div>

      <form class="dlg-b" @submit.prevent="handleSubmit">
        <div v-if="errMsg" class="banner err">{{ errMsg }}</div>
        <div v-if="okMsg" class="banner ok">{{ okMsg }}</div>

        <div class="pwd-field">
          <label class="pwd-lbl">当前原密码</label>
          <input
            v-model="form.oldPassword"
            type="password"
            autocomplete="current-password"
            class="pwd-inp"
            placeholder="请输入当前正在使用的密码"
            :disabled="saving"
          />
        </div>

        <div class="pwd-field">
          <label class="pwd-lbl">新密码（至少 8 位）</label>
          <input
            v-model="form.newPassword"
            type="password"
            autocomplete="new-password"
            class="pwd-inp"
            placeholder="建议字母、数字与符号组合，不少于 8 位"
            :disabled="saving"
          />
        </div>

        <div class="pwd-field">
          <label class="pwd-lbl">确认新密码</label>
          <input
            v-model="form.confirmPassword"
            type="password"
            autocomplete="new-password"
            class="pwd-inp"
            placeholder="请再次输入新密码"
            :disabled="saving"
          />
        </div>

        <div class="pwd-actions">
          <button type="button" class="btn" :disabled="saving" @click="emit('close')">取消</button>
          <button type="submit" class="btn primary" :disabled="saving">
            {{ saving ? "提交中..." : "确认修改密码" }}
          </button>
        </div>
      </form>
    </div>
  </div>
</template>

<style scoped>
.pwd-field {
  margin-bottom: 12px;
}

.pwd-lbl {
  display: block;
  font-size: 12.5px;
  color: var(--muted);
  margin-bottom: 4px;
  font-weight: 600;
}

.pwd-inp {
  width: 100%;
  height: 36px;
  border: 1px solid var(--line);
  background: var(--panel);
  color: var(--ink);
  border-radius: 8px;
  padding: 0 11px;
  font-size: 13.5px;
}

.pwd-inp:focus {
  outline: none;
  border-color: var(--accent);
}

.pwd-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 16px;
  padding-top: 12px;
  border-top: 1px solid var(--line);
}
</style>
