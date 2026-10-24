<script setup lang="ts">
// H-01 客户列表 + 状态机；H-02 新建客户（MVP 用单页表单代替四步向导）
import { computed, reactive, ref } from "vue";
import { ApiError, api, unwrap, type Schemas } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import { useAsync } from "../lib/async";
import { money } from "../lib/format";
import { loadContext } from "../lib/session";

const showArchived = ref(false);
const expiringOnly = ref(false);
// H-03：试用 / 正式中、服务期 30 天内到期或已过期的客户。过期不自动暂停，每天告警到改状态为止
const RUNNING = ["trial", "active"];
const isExpiring = (w: Schemas["WorkspaceListItem"]) =>
  RUNNING.includes(w.status) && w.days_to_service_end !== null && w.days_to_service_end <= 30;
// H-04：已终止的客户，数据保留期 30 天内到期或已过（不自动删除，每天提醒到删除为止）
const isRetainDue = (w: Schemas["WorkspaceListItem"]) => w.retain_days_left !== null && w.retain_days_left <= 30;
const rows = computed(() => (s.data.value ?? []).filter((w) => !expiringOnly.value || isExpiring(w) || isRetainDue(w)));
function leftColor(days: number): string {
  return days < 0 ? "var(--critical)" : days <= 7 ? "var(--serious)" : "var(--warning)";
}
const s = useAsync(() => unwrap(api.GET("/api/system/workspaces", { params: { query: { include_archived: showArchived.value } } })), [showArchived]);
const STATUS: Record<string, string> = { trial: "试用", active: "正式", suspended: "暂停", terminated: "已终止", archived: "已归档" };
const creating = ref(false);
const error = ref("");
const form = reactive({
  name: "", industry: "", contact_name: "", contact_email: "", plan_name: "", monthly_quota: null as number | null,
  service_fee: "", service_start: "", service_end: "", quota_action: "alert" as "alert" | "downgrade" | "stop",
});

async function create() {
  error.value = "";
  try {
    await unwrap(api.POST("/api/system/workspaces", {
      body: {
        name: form.name, industry: form.industry || null, contact_name: form.contact_name || null,
        contact_email: form.contact_email || null, plan_name: form.plan_name || null, monthly_quota: form.monthly_quota,
        service_fee: form.service_fee || null, service_start: form.service_start || null, service_end: form.service_end || null,
        quota_action: form.quota_action, data_retain_days: 90,
      },
    }));
    creating.value = false;
    Object.assign(form, { name: "", industry: "", contact_name: "", contact_email: "", plan_name: "", monthly_quota: null, service_fee: "", service_start: "", service_end: "" });
    await Promise.all([s.reload(), loadContext()]);
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "保存失败";
  }
}

async function transition(w: Schemas["WorkspaceListItem"], status: string) {
  const reason = status === "active" ? null : prompt(`把「${w.name}」改为「${STATUS[status]}」的原因（会写进审计日志）`);
  if (status !== "active" && reason === null) return;
  try {
    await unwrap(api.POST("/api/system/workspaces/{ws_id}/status", { params: { path: { ws_id: w.id } }, body: { status: status as "active", reason } }));
    await Promise.all([s.reload(), loadContext()]);
  } catch (e) {
    alert(e instanceof ApiError ? e.message : "操作失败");
  }
}
</script>

<template>
  <div>
    <div class="page-head spread">
      <div><h1>客户与套餐</h1><p class="sub">试用 → 正式 → 暂停 → 已终止 → 已归档。暂停与终止的客户不再入队检测。</p></div>
      <div class="row">
        <label class="row muted" title="服务期或数据保留期 30 天内到期、已过期的"><input v-model="expiringOnly" type="checkbox" />只看 30 天内到期</label>
        <label class="row muted"><input v-model="showArchived" type="checkbox" />显示已归档</label>
        <button class="primary" @click="creating = !creating">{{ creating ? "收起" : "新建客户" }}</button>
      </div>
    </div>
    <form v-if="creating" class="card stack" style="margin-bottom: 12px" @submit.prevent="create">
      <h2>新建客户</h2>
      <div class="form-grid">
        <label class="field">客户名称 *<input v-model="form.name" required maxlength="100" /></label>
        <label class="field">行业<input v-model="form.industry" /></label>
        <label class="field">联系人<input v-model="form.contact_name" /></label>
        <label class="field">联系邮箱<input v-model="form.contact_email" type="email" /></label>
        <label class="field">套餐<input v-model="form.plan_name" placeholder="如 标准版" /></label>
        <label class="field">月度检测配额（次）<input v-model.number="form.monthly_quota" type="number" min="0" /></label>
        <label class="field">月服务费（元）<input v-model="form.service_fee" inputmode="decimal" placeholder="用于算监测成本占比" /></label>
        <label class="field">配额触顶<select v-model="form.quota_action"><option value="alert">只告警，照常跑</option><option value="downgrade">降级：只跑核心层与对照组</option><option value="stop">停止检测</option></select></label>
        <label class="field">服务期开始<input v-model="form.service_start" type="date" /></label>
        <label class="field">服务期结束<input v-model="form.service_end" type="date" /></label>
      </div>
      <p class="muted">建好后：在客户页创建首个品牌并维护知识库；客户账号通过邀请链接开通。</p>
      <div class="row"><button class="primary">保存</button><span v-if="error" class="notice err">{{ error }}</span></div>
    </form>
    <AsyncState :s="s" :empty="!rows.length" :empty-text="expiringOnly ? '没有服务期或数据保留期 30 天内到期的客户' : '还没有客户，点右上角新建'">
      <div class="card table-wrap">
        <table class="data">
          <thead><tr><th>客户</th><th>状态</th><th>服务期</th><th class="hide-sm">套餐</th><th class="r">本月检测 / 配额</th><th class="r hide-sm">本月消耗</th><th class="r hide-sm">品牌 / 账号</th><th>操作</th></tr></thead>
          <tbody>
            <tr v-for="w in rows" :key="w.id">
              <td><RouterLink :to="{ name: 'workspace', params: { ws: w.id } }">{{ w.name }}</RouterLink><div class="muted">{{ w.industry ?? "" }}</div></td>
              <td>
                <span class="tag">{{ STATUS[w.status] }}</span>
                <div v-if="w.retain_until" class="muted retain">
                  <span v-if="isRetainDue(w)" class="dot" :style="{ background: leftColor(w.retain_days_left!) }" />
                  数据保留至 {{ w.retain_until }}{{ w.retain_days_left! < 0 ? `（已过 ${-w.retain_days_left!} 天）` : w.retain_days_left === 0 ? "（今天到期）" : "" }}
                </div>
              </td>
              <td>
                {{ w.service_start ?? "—" }} ~ {{ w.service_end ?? "—" }}
                <div v-if="isExpiring(w)" class="muted left"><span class="dot" :style="{ background: leftColor(w.days_to_service_end!) }" /> {{ w.days_to_service_end! < 0 ? `已过期 ${-w.days_to_service_end!} 天，仍在监测` : w.days_to_service_end === 0 ? "今天到期" : `还剩 ${w.days_to_service_end} 天` }}</div>
              </td>
              <td class="hide-sm">{{ w.plan_name ?? "—" }}<div class="muted">{{ w.service_fee ? `服务费 ${money(w.service_fee)}/月` : "" }}</div></td>
              <td class="r">{{ w.month_calls }} / {{ w.monthly_quota ?? "不限" }}</td>
              <td class="r hide-sm">{{ money(w.month_cost) }}</td>
              <td class="r hide-sm">{{ w.brand_count }} / {{ w.account_count }}</td>
              <td class="actions"><div class="row"><button v-for="t in w.allowed_transitions" :key="t" @click="transition(w, t)">改为{{ STATUS[t] }}</button><RouterLink class="btn" :to="{ name: 'sys-ws-data', params: { ws: w.id } }">客户数据</RouterLink></div></td>
            </tr>
          </tbody>
        </table>
      </div>
    </AsyncState>
  </div>
</template>

<style scoped>
.left { white-space: nowrap; }
.retain { min-width: 9em; font-size: 12px; }
.actions .row { flex-wrap: wrap; }
.actions button, .actions .btn { white-space: nowrap; }
</style>
