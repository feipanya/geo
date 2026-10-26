<script setup lang="ts">
// 审计日志（A-11 / G-05，仅 owner）：只能追加、这里只读。按操作、账号、客户、时间筛选；导出 CSV 本身也记一次导出
import { computed, reactive, ref } from "vue";
import { ApiError, api, unwrap } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import { useAsync } from "../lib/async";
import { downloadBlob } from "../lib/files";
import { bizDay, dateTime } from "../lib/format";
import { session } from "../lib/session";

const ACTION: Record<string, string> = {
  login: "登录", logout: "登出", login_failed: "登录失败", account_locked: "账号锁定", export: "导出",
  permission_change: "权限变更", config_change: "配置变更", delete: "删除", view_client_data: "查看客户数据",
  invitation_created: "发出邀请", invitation_accepted: "接受邀请", password_changed: "改密码", mfa_enabled: "开启二次验证",
  mfa_reset: "重置二次验证", recovery_code_used: "使用恢复码", recovery_codes_regenerated: "重新生成恢复码",
  sessions_revoked: "强制下线", monitor_run_now: "立即检测", alert_test: "告警测试", report_review: "报告标记已审",
  report_publish: "报告发布", report_withdraw: "报告撤回", report_push: "报告推送",
};
const PAGE_SIZE = 50;
const day = (iso: string, delta: number) => new Date(Date.parse(`${iso}T00:00:00Z`) + delta * 86400000).toISOString().slice(0, 10);
const today = bizDay(new Date());
const form = reactive({ start: day(today, -29), end: today, action: "", email: "", workspace_id: 0 });
const applied = ref({ ...form });
const page = ref(1);
const query = computed(() => ({
  start: applied.value.start, end: applied.value.end, action: applied.value.action || null,
  email: applied.value.email.trim() || null, workspace_id: applied.value.workspace_id || null,
}));
const s = useAsync(() => unwrap(api.GET("/api/system/audit-logs", { params: { query: { ...query.value, page: page.value, page_size: PAGE_SIZE } } })), [query, page]);
const pages = computed(() => Math.max(1, Math.ceil((s.data.value?.total ?? 0) / PAGE_SIZE)));
const error = ref("");
const busy = ref(false);

function search() {
  page.value = 1;
  applied.value = { ...form };
}
async function exportCsv() {
  busy.value = true;
  error.value = "";
  try {
    const blob = await unwrap(api.GET("/api/system/audit-logs/export", { params: { query: query.value }, parseAs: "blob" }));
    downloadBlob(blob as unknown as Blob, `audit-${query.value.start.replaceAll("-", "")}-${query.value.end.replaceAll("-", "")}.csv`);
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "导出失败";
  } finally {
    busy.value = false;
  }
}
const detail = (d: Record<string, unknown> | null | undefined) => (d ? JSON.stringify(d) : "");
</script>

<template>
  <div>
    <div class="page-head spread">
      <div><h1>审计日志</h1><p class="sub">登录、导出、权限与配置变更、查看客户数据、报告审阅发布推送等。只能追加，任何人都改不了</p></div>
      <button :disabled="busy || !s.data.value?.total" @click="exportCsv">导出 CSV</button>
    </div>
    <form class="card form-grid filters" @submit.prevent="search">
      <label class="field">开始<input v-model="form.start" type="date" :max="form.end" required /></label>
      <label class="field">结束<input v-model="form.end" type="date" :max="today" required /></label>
      <label class="field">操作
        <select v-model="form.action"><option value="">全部</option><option v-for="a in s.data.value?.actions ?? []" :key="a" :value="a">{{ ACTION[a] ?? a }}</option></select>
      </label>
      <label class="field">账号邮箱<input v-model="form.email" maxlength="200" placeholder="包含即可" /></label>
      <label class="field">客户
        <select v-model.number="form.workspace_id"><option :value="0">全部</option><option v-for="w in session.workspaces" :key="w.id" :value="w.id">{{ w.name }}</option></select>
      </label>
      <div class="field"><span>&nbsp;</span><button class="primary">查询</button></div>
    </form>
    <p v-if="error" class="notice err" role="alert">{{ error }}</p>
    <AsyncState :s="s" :empty="!s.data.value?.items.length" empty-text="这段时间没有符合条件的记录" :rows="6">
      <div v-if="s.data.value" class="card table-wrap">
        <table class="data">
          <thead><tr><th>时间</th><th>操作</th><th>账号</th><th>客户</th><th class="hide-sm">对象</th><th>详情</th><th class="hide-sm">IP</th></tr></thead>
          <tbody>
            <tr v-for="r in s.data.value.items" :key="r.id">
              <td class="num small nowrap">{{ dateTime(r.occurred_at) }}</td>
              <td class="nowrap">{{ ACTION[r.action] ?? r.action }}</td>
              <td class="small">{{ r.user_email ?? "—" }}</td>
              <td class="small">{{ r.workspace_name ?? (r.workspace_id ? `#${r.workspace_id}` : "—") }}</td>
              <td class="small hide-sm">{{ r.object_type ? `${r.object_type}${r.object_id ? " #" + r.object_id : ""}` : "—" }}</td>
              <td class="small detail" :title="detail(r.detail)">{{ detail(r.detail) }}</td>
              <td class="num small hide-sm">{{ r.ip ?? "—" }}</td>
            </tr>
          </tbody>
        </table>
        <div class="spread pager">
          <span class="muted small">共 {{ s.data.value.total }} 条</span>
          <div class="row">
            <button :disabled="page <= 1" @click="page--">上一页</button>
            <span class="num small">{{ page }} / {{ pages }}</span>
            <button :disabled="page >= pages" @click="page++">下一页</button>
          </div>
        </div>
      </div>
    </AsyncState>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
.nowrap { white-space: nowrap; }
.filters { margin-bottom: 12px; }
.detail { max-width: 320px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
.pager { margin-top: 10px; }
</style>
