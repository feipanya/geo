<script setup lang="ts">
// 用户与权限（H-05，仅 owner）：内部账号与客户账号分两栏管理，避免误把客户账号提权。
// 账号类型不互转；一个客户账号只绑一个客户；owner 只经邀请产生。角色变化下一个请求就生效。
import { computed, reactive, ref } from "vue";
import { ApiError, api, unwrap, type Schemas } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import ExportLimitsCard from "../components/ExportLimitsCard.vue";
import { useAsync } from "../lib/async";
import { copyText } from "../lib/files";
import { dateTime } from "../lib/format";
import { session } from "../lib/session";

type Tab = "internal" | "client";
type User = Schemas["SystemUserOut"];
const ROLE: Record<string, string> = { owner: "owner", operator: "运营", reviewer: "审核员", client: "客户" };

const tab = ref<Tab>("internal");
const users = useAsync(() => unwrap(api.GET("/api/system/users", { params: { query: { type: tab.value } } })), [tab]);
const invitations = useAsync(() => unwrap(api.GET("/api/system/invitations")));
const pending = computed(() => (invitations.data.value ?? []).filter((i) => (i.role === "client") === (tab.value === "client")));
const workspaces = computed(() => session.workspaces);
const when = (iso: string | null | undefined) => (iso ? dateTime(iso).slice(0, -3) : "—");

const error = ref("");
const info = ref("");
const busy = ref(false);
async function act(fn: () => Promise<unknown>, done: string) {
  busy.value = true;
  error.value = "";
  info.value = "";
  try {
    await fn();
    info.value = done;
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "操作失败";
  } finally {
    busy.value = false;
  }
}
function replace(u: User) {
  users.data.value = (users.data.value ?? []).map((x) => (x.id === u.id ? u : x));
}

// ---- 邀请 -----------------------------------------------------------------------------------
const inviteOpen = ref(false);
const invite = reactive({ email: "", role: "operator" as "owner" | "operator" | "reviewer", workspace_id: null as number | null });
const link = ref<{ url: string; expires_at: string } | null>(null);
function sendInvite() {
  const role = tab.value === "client" ? "client" : invite.role;
  act(async () => {
    const out = await unwrap(api.POST("/api/system/invitations", {
      body: { email: invite.email.trim(), role, workspace_id: role === "owner" ? null : invite.workspace_id },
    }));
    // 客户账号的邀请直接进客户视图（独立入口 /c/，页面上没有任何系统名）
    const page = role === "client" ? "/c/invite" : "/invite";
    link.value = { url: `${location.origin}${page}?token=${encodeURIComponent(out.token)}`, expires_at: out.expires_at };
    invite.email = "";
    await invitations.reload();
  }, "邀请已生成：链接只显示这一次，复制后发给对方");
}
function revokeInvitation(i: Schemas["PendingInvitationOut"]) {
  if (!confirm(`撤销发给 ${i.email} 的邀请？链接会立即失效`)) return;
  act(async () => {
    await unwrap(api.DELETE("/api/system/invitations/{invitation_id}", { params: { path: { invitation_id: i.id } } }));
    await invitations.reload();
  }, "邀请已撤销");
}

// ---- 账号 -----------------------------------------------------------------------------------
function toggleActive(u: User) {
  if (u.is_active && !confirm(`停用 ${u.email}？会立即强制下线，之后无法登录，直到重新启用`)) return;
  act(async () => {
    replace(await unwrap(api.PATCH("/api/system/users/{user_id}", { params: { path: { user_id: u.id } }, body: { is_active: !u.is_active } })));
  }, u.is_active ? "已停用并强制下线" : "已启用");
}
function logout(u: User) {
  act(async () => {
    await unwrap(api.POST("/api/system/users/{user_id}/sessions/revoke", { params: { path: { user_id: u.id } } }));
    await users.reload();
  }, `${u.email} 已强制下线`);
}
const adding = reactive<Record<number, { workspace_id: number | null; role: "operator" | "reviewer" }>>({});
function addRole(u: User) {
  const a = adding[u.id];
  if (!a?.workspace_id) return;
  act(async () => {
    replace(await unwrap(api.POST("/api/system/users/{user_id}/roles", { params: { path: { user_id: u.id } }, body: { workspace_id: a.workspace_id!, role: a.role } })));
    delete adding[u.id];
  }, "已添加角色");
}
function removeRole(u: User, r: User["roles"][number]) {
  const what = r.role === "client" ? `解除 ${u.email} 与「${r.workspace_name}」的绑定？解除后这个账号看不到任何数据` : `撤销 ${u.email} 在「${r.workspace_name}」的${ROLE[r.role]}角色？`;
  if (!confirm(what)) return;
  act(async () => {
    replace(await unwrap(api.DELETE("/api/system/users/{user_id}/roles/{role_id}", { params: { path: { user_id: u.id, role_id: r.id } } })));
  }, r.role === "client" ? "已解除绑定" : "已撤销角色");
}
const isOwner = (u: User) => u.roles.some((r) => r.role === "owner");
const isMe = (u: User) => u.id === session.me?.id;
</script>

<template>
  <div>
    <div class="page-head spread">
      <div><h1>用户与权限</h1><p class="sub">邀请制，不代设密码。内部账号与客户账号类型不互转；一个客户账号只看一个客户。停用即强制下线，角色变化下一个请求就生效</p></div>
      <button class="primary" @click="inviteOpen = !inviteOpen; link = null">{{ inviteOpen ? "收起" : tab === "client" ? "邀请客户账号" : "邀请内部账号" }}</button>
    </div>
    <div class="tabs" role="tablist">
      <button role="tab" :aria-selected="tab === 'internal'" :class="{ on: tab === 'internal' }" @click="tab = 'internal'; link = null">内部账号</button>
      <button role="tab" :aria-selected="tab === 'client'" :class="{ on: tab === 'client' }" @click="tab = 'client'; link = null">客户账号</button>
    </div>
    <p v-if="error" class="notice err" role="alert">{{ error }}</p>
    <p v-if="info" class="notice" role="status">{{ info }}</p>

    <div v-if="inviteOpen" class="card stack" style="margin-bottom: 12px">
      <form class="form-grid" @submit.prevent="sendInvite">
        <label class="field">邮箱<input v-model="invite.email" type="email" required maxlength="200" placeholder="name@example.com" /></label>
        <label v-if="tab === 'internal'" class="field">角色
          <select v-model="invite.role"><option value="operator">运营（operator）</option><option value="reviewer">审核员（reviewer）</option><option value="owner">owner（全部客户 + 系统管理）</option></select>
        </label>
        <label v-if="tab === 'client' || invite.role !== 'owner'" class="field">客户
          <select v-model.number="invite.workspace_id" required>
            <option :value="null" disabled>选择客户</option>
            <option v-for="w in workspaces" :key="w.id" :value="w.id">{{ w.name }}</option>
          </select>
        </label>
        <div class="field"><span>&nbsp;</span><button class="primary" :disabled="busy || !invite.email.trim() || (tab === 'client' || invite.role !== 'owner' ? !invite.workspace_id : false)">生成邀请链接</button></div>
      </form>
      <p class="muted small">{{ tab === "client" ? "客户账号只收集邮箱；只读这一个客户的数据，看不到成本、配额与其他客户" : "owner 必须绑定二次验证；运营与审核员只能看被授权的客户，运营看不到成本" }}</p>
      <div v-if="link" class="stack">
        <div class="row link-row"><input :value="link.url" readonly aria-label="邀请链接" @focus="($event.target as HTMLInputElement).select()" /><button @click="copyText(link.url)">复制</button></div>
        <p class="muted small">72 小时内有效（至 {{ when(link.expires_at) }}）。再给同一邮箱、同一角色发邀请，这条链接就作废</p>
      </div>
    </div>

    <AsyncState :s="users" :rows="4">
      <div :key="tab" class="card table-wrap"><!-- 切栏重建：手机上横向滚动的位置不带到另一栏 -->
        <table v-if="users.data.value?.length" class="data">
          <thead><tr><th>账号</th><th>状态</th><th>{{ tab === "client" ? "客户" : "角色" }}</th><th class="hide-sm">最近登录</th><th class="r hide-sm">在线会话</th><th /></tr></thead>
          <tbody>
            <tr v-for="u in users.data.value" :key="u.id">
              <td><div>{{ u.display_name }}</div><div class="muted small">{{ u.email }}</div></td>
              <td class="small nowrap">
                <span class="dot" :style="{ background: !u.is_active ? 'var(--deemph)' : u.locked ? 'var(--warning)' : 'var(--good)' }" />
                {{ !u.is_active ? "已停用" : u.locked ? "锁定中" : "可用" }}<template v-if="u.mfa_enabled"> · 二次验证</template>
              </td>
              <td class="small">
                <div class="roles">
                  <span v-for="r in u.roles" :key="r.id" class="tag">
                    {{ r.workspace_id ? r.workspace_name : "全部客户" }}<template v-if="tab === 'internal'"> · {{ ROLE[r.role] }}</template>
                    <button v-if="r.role !== 'owner'" class="link" :disabled="busy" :aria-label="`移除 ${r.workspace_name} ${ROLE[r.role]}`" @click="removeRole(u, r)">×</button>
                  </span>
                  <span v-if="!u.roles.length" class="muted">{{ tab === "client" ? "未绑定（重新邀请即可绑定）" : "没有任何角色" }}</span>
                </div>
                <form v-if="tab === 'internal' && !isOwner(u) && adding[u.id]" class="row add-role" @submit.prevent="addRole(u)">
                  <select v-model.number="adding[u.id].workspace_id" aria-label="客户"><option :value="null" disabled>客户</option><option v-for="w in workspaces" :key="w.id" :value="w.id">{{ w.name }}</option></select>
                  <select v-model="adding[u.id].role" aria-label="角色"><option value="operator">运营</option><option value="reviewer">审核员</option></select>
                  <button class="primary" :disabled="busy || !adding[u.id].workspace_id">添加</button>
                  <button type="button" class="link" @click="delete adding[u.id]">取消</button>
                </form>
              </td>
              <td class="num small nowrap hide-sm">{{ when(u.last_login_at) }}</td>
              <td class="r num small hide-sm">{{ u.active_sessions }}</td>
              <td class="r actions">
                <button v-if="tab === 'internal' && !isOwner(u) && !adding[u.id]" class="link" @click="adding[u.id] = { workspace_id: null, role: 'operator' }">加角色</button>
                <button v-if="u.active_sessions && !isMe(u)" class="link" :disabled="busy" @click="logout(u)">强制下线</button>
                <button v-if="!isMe(u)" class="link" :class="{ danger: u.is_active }" :disabled="busy" @click="toggleActive(u)">{{ u.is_active ? "停用" : "启用" }}</button>
              </td>
            </tr>
          </tbody>
        </table>
        <p v-else class="muted">{{ tab === "client" ? "还没有客户账号。客户登录后只读自己的数据，用上面的按钮邀请" : "还没有其他内部账号" }}</p>
      </div>
    </AsyncState>

    <div class="card table-wrap" style="margin-top: 12px">
      <h2>待接受的邀请</h2>
      <AsyncState :s="invitations" :rows="2">
        <table v-if="pending.length" class="data">
          <thead><tr><th>邮箱</th><th>{{ tab === "client" ? "客户" : "角色" }}</th><th class="hide-sm">邀请人</th><th class="hide-sm">发出</th><th>过期</th><th /></tr></thead>
          <tbody>
            <tr v-for="i in pending" :key="i.id">
              <td>{{ i.email }}</td>
              <td class="small">{{ i.workspace_name ?? "全部客户" }}<template v-if="tab === 'internal'"> · {{ ROLE[i.role] }}</template></td>
              <td class="small hide-sm">{{ i.invited_by ?? "—" }}</td>
              <td class="num small nowrap hide-sm">{{ when(i.created_at) }}</td>
              <td class="num small nowrap">{{ when(i.expires_at) }}</td>
              <td class="r"><button class="link danger" :disabled="busy" @click="revokeInvitation(i)">撤销</button></td>
            </tr>
          </tbody>
        </table>
        <p v-else class="muted small">没有待接受的邀请</p>
      </AsyncState>
    </div>
    <ExportLimitsCard style="margin-top: 12px" />
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
.nowrap { white-space: nowrap; }
.actions { white-space: nowrap; }
.actions button + button { margin-left: 12px; }
.roles { display: flex; flex-wrap: wrap; gap: 4px; }
.roles .tag button { margin-left: 2px; }
.add-role { margin-top: 6px; flex-wrap: wrap; }
.link-row input { flex: 1; min-width: 0; }
</style>
