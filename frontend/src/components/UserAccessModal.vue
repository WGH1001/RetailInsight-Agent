<script setup lang="ts">
import { computed, reactive, ref, watch } from "vue";
import { api, ApiError } from "../api";
import type { AdminUserRecord, UserRole } from "../types";
import { fmtDateTimeCn } from "../utils/format";
import { useEscapeClose } from "../utils/useEscapeClose";

const props = defineProps<{
  visible: boolean;
}>();

const emit = defineEmits<{
  (e: "close"): void;
}>();

useEscapeClose(
  () => props.visible,
  () => emit("close")
);

const loading = ref(false);
const saving = ref(false);
const errMsg = ref("");
const okMsg = ref("");

const users = ref<AdminUserRecord[]>([]);
const availableSupervisors = ref<string[]>([]);
const editingUserId = ref<number | null>(null);
const customSupervisorInput = ref("");

const form = reactive({
  username: "",
  display_name: "",
  role: "VIEWER" as UserRole,
  scope_mode: "all" as "all" | "selected",
  scope_supervisors: [] as string[],
  is_active: true,
  password: ""
});

const allSupervisorChoices = computed(() => {
  const s = new Set<string>(availableSupervisors.value);
  for (const sup of form.scope_supervisors) {
    if (sup) s.add(sup);
  }
  return Array.from(s).sort();
});

function roleLabel(role: string): string {
  if (role === "ADMIN") return "管理员";
  if (role === "ANALYST") return "分析师";
  if (role === "VIEWER") return "只读";
  return role;
}

function resetFormForCreate(): void {
  editingUserId.value = null;
  form.username = "";
  form.display_name = "";
  form.role = "VIEWER";
  form.scope_mode = "selected";
  form.scope_supervisors = [];
  form.is_active = true;
  form.password = "";
  customSupervisorInput.value = "";
}

function startEdit(u: AdminUserRecord): void {
  editingUserId.value = u.user_id;
  form.username = u.username;
  form.display_name = u.display_name;
  form.role = u.role;
  form.scope_mode = u.scope_supervisors.length > 0 ? "selected" : "all";
  form.scope_supervisors = [...u.scope_supervisors];
  form.is_active = u.is_active;
  form.password = "";
  errMsg.value = "";
  okMsg.value = "";
}

function toggleSupervisor(sup: string): void {
  if (form.scope_supervisors.includes(sup)) {
    form.scope_supervisors = form.scope_supervisors.filter((x) => x !== sup);
  } else {
    form.scope_supervisors = [...form.scope_supervisors, sup];
  }
}

function addCustomSupervisor(): void {
  const clean = customSupervisorInput.value.trim();
  if (!clean) return;
  if (!form.scope_supervisors.includes(clean)) {
    form.scope_supervisors = [...form.scope_supervisors, clean];
  }
  if (!availableSupervisors.value.includes(clean)) {
    availableSupervisors.value = [...availableSupervisors.value, clean].sort();
  }
  customSupervisorInput.value = "";
}

async function loadUsers(): Promise<void> {
  loading.value = true;
  errMsg.value = "";
  try {
    const res = await api.listAdminUsers();
    users.value = res.users;
    availableSupervisors.value = res.available_supervisors;
  } catch (err) {
    errMsg.value = err instanceof ApiError ? err.message : "加载账号列表失败";
  } finally {
    loading.value = false;
  }
}

watch(
  () => props.visible,
  (vis) => {
    if (vis) {
      errMsg.value = "";
      okMsg.value = "";
      resetFormForCreate();
      void loadUsers();
    }
  },
  { immediate: true }
);

watch(
  () => form.role,
  (nextRole) => {
    if (nextRole !== "VIEWER") {
      form.scope_mode = "all";
      form.scope_supervisors = [];
    }
  }
);

async function handleSubmit(): Promise<void> {
  errMsg.value = "";
  okMsg.value = "";
  const scopes = form.role !== "VIEWER" || form.scope_mode === "all" ? [] : [...form.scope_supervisors];
  if (form.role === "VIEWER" && form.scope_mode === "selected" && scopes.length === 0) {
    errMsg.value = "指定运营负责人权限时，请至少勾选一位负责人（或切换为「全部区域」）。";
    return;
  }
  saving.value = true;
  try {
    if (editingUserId.value === null) {
      if (!form.username.trim()) {
        errMsg.value = "请输入登录用户名（3～64位字母/数字/下划线）。";
        return;
      }
      if (!form.password || form.password.length < 8) {
        errMsg.value = "新建账号密码长度不能少于 8 位。";
        return;
      }
      const res = await api.createAdminUser({
        username: form.username.trim(),
        display_name: form.display_name.trim() || form.username.trim(),
        password: form.password,
        role: form.role,
        scope_supervisors: scopes,
        is_active: form.is_active
      });
      okMsg.value = `已创建账号「${res.user.display_name}（${res.user.username}）」并生效数据权限。`;
      resetFormForCreate();
    } else {
      if (form.password && form.password.length < 8) {
        errMsg.value = "重置密码长度不能少于 8 位（留空则保持原密码）。";
        return;
      }
      const res = await api.updateAdminUser(editingUserId.value, {
        display_name: form.display_name.trim() || form.username,
        role: form.role,
        scope_supervisors: scopes,
        is_active: form.is_active,
        new_password: form.password ? form.password : null
      });
      okMsg.value = `已更新账号「${res.user.display_name}（${res.user.username}）」的权限配置。`;
      startEdit(res.user);
    }
    await loadUsers();
  } catch (err) {
    errMsg.value = err instanceof ApiError ? err.message : "保存账号配置失败";
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <div v-if="props.visible" class="drawer-mask">
    <div class="drawer-panel" style="width: min(96vw, 880px)">
      <div class="dlg-h">
        <div>
          <h3>账号与运营负责人数据权限管理</h3>
          <div style="font-size: 12px; color: var(--muted); margin-top: 2px">
            为各运营负责人分配独立账号与所辖门店范围，登录全站四页看板、导出、简报、智能视角与多月趋势均自动隔离
          </div>
        </div>
        <button type="button" class="btn" @click="emit('close')">关闭</button>
      </div>

      <div class="dlg-b">
        <div v-if="errMsg" class="banner err">{{ errMsg }}</div>
        <div v-if="okMsg" class="banner ok">{{ okMsg }}</div>

        <!-- 新建 / 编辑表单 -->
        <div class="box" style="padding: 12px 14px; margin-bottom: 14px; background: var(--soft)">
          <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px; gap: 8px; flex-wrap: wrap">
            <b>{{ editingUserId === null ? "新建运营负责人 / 成员账号" : `编辑账号：${form.username}` }}</b>
            <button v-if="editingUserId !== null" type="button" class="btn" style="padding: 2px 10px; font-size: 12px" @click="resetFormForCreate">
              + 切换为新建账号
            </button>
          </div>

          <div class="ua-grid">
            <div>
              <label class="ua-lbl">登录用户名</label>
              <input
                v-model="form.username"
                class="ua-input"
                placeholder="如 sup_wangyu"
                :disabled="editingUserId !== null"
              />
            </div>

            <div>
              <label class="ua-lbl">显示名称</label>
              <input v-model="form.display_name" class="ua-input" placeholder="如 王宇（运营负责人）" />
            </div>

            <div>
              <label class="ua-lbl">系统角色</label>
              <select v-model="form.role" class="ua-input">
                <option value="VIEWER">只读（推荐运营负责人）</option>
                <option value="ANALYST">分析师（可同步拉数/改规则/调大模型）</option>
                <option value="ADMIN">管理员（全站配置与账号管理）</option>
              </select>
            </div>

            <div>
              <label class="ua-lbl">
                {{ editingUserId === null ? "初始密码（至少 8 位）" : "重置密码（留空保持不变）" }}
              </label>
              <input
                v-model="form.password"
                type="password"
                autocomplete="new-password"
                class="ua-input"
                :placeholder="editingUserId === null ? '不少于 8 位字母与数字组合' : '留空不修改密码'"
              />
            </div>
          </div>

          <div style="margin-top: 10px">
            <div style="display: flex; align-items: center; gap: 16px; flex-wrap: wrap; font-size: 12.5px; margin-bottom: 6px">
              <span style="color: var(--muted); font-weight: 600">行级数据范围：</span>
              <label style="display: inline-flex; align-items: center; gap: 4px">
                <input v-model="form.scope_mode" type="radio" value="all" />
                全部区域（不限运营负责人）
              </label>
              <label
                style="display: inline-flex; align-items: center; gap: 4px"
                :style="{ opacity: form.role !== 'VIEWER' ? 0.5 : 1 }"
                :title="form.role !== 'VIEWER' ? '仅只读角色支持限定运营负责人范围，管理员与分析师默认为全区权限' : ''"
              >
                <input v-model="form.scope_mode" type="radio" value="selected" :disabled="form.role !== 'VIEWER'" />
                仅限所辖运营负责人
              </label>
              <span v-if="form.role !== 'VIEWER'" style="font-size: 11.5px; color: var(--muted)">
                （管理员/分析师固定为全区权限）
              </span>
              <label style="display: inline-flex; align-items: center; gap: 5px; margin-left: auto">
                <input v-model="form.is_active" type="checkbox" />
                账号启用
              </label>
            </div>

            <div v-if="form.scope_mode === 'selected'" class="scope-box">
              <div class="scope-chips">
                <label v-for="sup in allSupervisorChoices" :key="sup" class="scope-chip" :class="{ on: form.scope_supervisors.includes(sup) }">
                  <input
                    type="checkbox"
                    :checked="form.scope_supervisors.includes(sup)"
                    @change="toggleSupervisor(sup)"
                  />
                  <span>{{ sup }}</span>
                </label>
                <span v-if="allSupervisorChoices.length === 0" style="font-size: 12px; color: var(--muted)">
                  当前尚无已物化门店负责人，可在下方手动添加负责人姓名。
                </span>
              </div>
              <div style="display: flex; gap: 6px; margin-top: 8px">
                <input
                  v-model="customSupervisorInput"
                  class="ua-input"
                  style="max-width: 220px; height: 28px; font-size: 12px"
                  placeholder="补充运营负责人姓名"
                  @keyup.enter="addCustomSupervisor"
                />
                <button type="button" class="btn" style="height: 28px; padding: 0 10px; font-size: 12px" @click="addCustomSupervisor">
                  添加勾选
                </button>
              </div>
            </div>
          </div>

          <div style="margin-top: 10px; display: flex; justify-content: flex-end; gap: 8px">
            <button type="button" class="btn primary" :disabled="saving" @click="handleSubmit">
              {{ saving ? "保存中..." : editingUserId === null ? "创建账号" : "保存权限修改" }}
            </button>
          </div>
        </div>

        <!-- 账号清单表格 -->
        <div class="box">
          <div class="card-h">
            <h2>已有账号与权限清单 <span class="pill">{{ users.length }} 个</span></h2>
            <small>所有密码均采用不可逆加盐哈希，严禁回显明文</small>
          </div>
          <div v-if="loading" class="empty-state" style="padding: 24px">正在加载账号...</div>
          <div v-else class="scroll" style="max-height: 360px">
            <table>
              <thead>
                <tr>
                  <th style="text-align: left">账号 / 显示名</th>
                  <th>角色</th>
                  <th style="text-align: left">可见数据范围</th>
                  <th>状态</th>
                  <th>创建时间</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="u in users" :key="u.user_id" :style="{ background: editingUserId === u.user_id ? 'var(--tint)' : '' }">
                  <td style="text-align: left">
                    <b>{{ u.display_name }}</b>
                    <div style="font-size: 11.5px; color: var(--muted)"><code>{{ u.username }}</code></div>
                  </td>
                  <td>
                    <span class="pill" :class="u.role === 'ADMIN' ? 'ok' : ''">{{ roleLabel(u.role) }}</span>
                  </td>
                  <td style="text-align: left; white-space: normal">
                    <span v-if="u.scope_supervisors.length === 0" class="tag ok">全部区域</span>
                    <template v-else>
                      <span v-for="s in u.scope_supervisors" :key="s" class="pill" style="margin: 0 4px 2px 0">
                        {{ s }}
                      </span>
                    </template>
                  </td>
                  <td>
                    <span class="tag" :class="u.is_active ? 'ok' : 'err'">{{ u.is_active ? "已启用" : "已停用" }}</span>
                  </td>
                  <td style="font-size: 12px; color: var(--muted)">{{ fmtDateTimeCn(u.created_at) }}</td>
                  <td>
                    <button type="button" class="btn" style="height: 26px; padding: 0 10px; font-size: 12px" @click="startEdit(u)">
                      编辑
                    </button>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.ua-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px 12px;
}

.ua-lbl {
  display: block;
  font-size: 12px;
  color: var(--muted);
  margin-bottom: 3px;
}

.ua-input {
  width: 100%;
  height: 32px;
  border: 1px solid var(--line);
  background: var(--panel);
  color: var(--ink);
  border-radius: 7px;
  padding: 0 9px;
  font-size: 13px;
}

.scope-box {
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 8px 10px;
}

.scope-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.scope-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 9px;
  border-radius: 999px;
  border: 1px solid var(--line);
  font-size: 12px;
  cursor: pointer;
}

.scope-chip.on {
  background: var(--tint);
  border-color: var(--accent);
  color: var(--accent);
  font-weight: 600;
}
</style>
