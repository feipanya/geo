<script setup lang="ts">
// H-07 – H-09 任务与队列：今日概况（按客户 × 平台）、队列积压、失败任务（单条 / 批量重试）、pending 超时、手动入队。
// 没有手动重试和手动触发，每次出问题都得 SSH 上服务器敲命令。
import { computed, reactive, ref } from "vue";
import { ApiError, api, unwrap } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import { useAsync } from "../lib/async";
import { TASK_STATUS_COLOR, TASK_STATUS_LABEL, TIER_LABEL, dateTime } from "../lib/format";
import { usePlatformNames } from "../lib/platforms";
import { session } from "../lib/session";

const today = new Date().toLocaleDateString("sv-SE", { timeZone: "Asia/Shanghai" });
const runDate = ref(today);
const day = useAsync(() => unwrap(api.GET("/api/system/tasks", { params: { query: { run_date: runDate.value } } })), [runDate]);
const queue = useAsync(() => unwrap(api.GET("/api/system/queue/stats")));
const failed = useAsync(() => unwrap(api.GET("/api/system/tasks/failed", { params: { query: { days: 7 } } })));
const overdue = useAsync(() => unwrap(api.GET("/api/system/tasks/pending-timeout")));
const platformName = usePlatformNames();

const selected = ref<number[]>([]);
const notice = ref("");
const error = ref("");
const busy = ref(false);

async function reloadAll() {
  await Promise.all([day.reload(), queue.reload(), failed.reload(), overdue.reload()]);
}
async function retry(ids: number[]) {
  busy.value = true;
  notice.value = error.value = "";
  try {
    const out = ids.length === 1
      ? [await unwrap(api.POST("/api/system/tasks/{provider_task_id}/retry", { params: { path: { provider_task_id: ids[0] } } }))]
      : await unwrap(api.POST("/api/system/tasks/retry-batch", { body: { task_ids: ids } }));
    notice.value = out.map((r) => `#${r.task_id}：${r.message}`).join("；");
    selected.value = [];
    await reloadAll();
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "重试失败";
  } finally {
    busy.value = false;
  }
}

const form = reactive({ ws: 0, brand: 0, tier: "core" as "core" | "important" | "longtail" | "control", date: today });
const brands = computed(() => session.workspaces.find((w) => w.id === form.ws)?.brands ?? []);
async function enqueue() {
  if (!form.ws) return;
  const wsName = session.workspaces.find((w) => w.id === form.ws)?.name;
  if (!confirm(`立即为「${wsName}」入队一次 ${TIER_LABEL[form.tier]}（${form.date}）？会产生检测费用，照样过配额闸。`)) return;
  busy.value = true;
  notice.value = error.value = "";
  try {
    const r = await unwrap(api.POST("/api/system/tasks/enqueue", {
      body: { ws_id: form.ws, brand_id: form.brand || null, tier: form.tier, run_date: form.date },
    }));
    notice.value = r.locked_out
      ? "计划任务正在入队，这次跳过；稍后再试"
      : `新建 ${r.created} 个任务` + (r.skipped_by_quota.length ? `，配额拦截 ${r.skipped_by_quota.length} 个` : "");
    await reloadAll();
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "入队失败";
  } finally {
    busy.value = false;
  }
}
function toggleAll(ev: Event) {
  const on = (ev.target as HTMLInputElement).checked;
  selected.value = on ? (failed.data.value ?? []).filter((t) => t.status !== "completed").map((t) => t.id) : [];
}
</script>

<template>
  <div>
    <div class="page-head spread">
      <div>
        <h1>任务与队列</h1>
        <p class="sub">重试不会重复扣费：已拿到供应商任务号的只重新拉取结果，没拿到的沿用原任务号重提（供应商侧幂等）。</p>
      </div>
      <button @click="reloadAll">刷新</button>
    </div>
    <p v-if="notice" class="notice small" style="margin-bottom: 12px">{{ notice }}</p>
    <p v-if="error" class="notice err small" style="margin-bottom: 12px">{{ error }}</p>

    <AsyncState :s="queue" :rows="2">
      <div v-if="queue.data.value" class="grid grid-4" style="margin-bottom: 12px">
        <div class="card"><div class="muted small">Worker 队列积压</div><div class="big num">{{ queue.data.value.broker_queue ?? "—" }}</div><div class="muted small">{{ queue.data.value.broker_queue === null ? "Redis 连不上" : "条消息等待 Worker 取走" }}</div></div>
        <div class="card"><div class="muted small">在途检测任务</div><div class="big num">{{ Object.values(queue.data.value.in_flight).reduce((a, b) => a + b, 0) }}</div><div class="muted small">{{ Object.entries(queue.data.value.in_flight).map(([k, v]) => `${TASK_STATUS_LABEL[k] ?? k} ${v}`).join("、") || "无" }}</div></div>
        <div class="card"><div class="muted small">超时未完成</div><div class="big num" :class="{ bad: queue.data.value.overdue }">{{ queue.data.value.overdue }}</div><div class="muted small">最近一次轮询 {{ dateTime(queue.data.value.last_polled_at) }}</div></div>
        <div class="card"><div class="muted small">异步任务</div><div class="big num">{{ (queue.data.value.jobs.running ?? 0) + (queue.data.value.jobs.queued ?? 0) }}</div><div class="muted small">运行中 {{ queue.data.value.jobs.running ?? 0 }} · 排队 {{ queue.data.value.jobs.queued ?? 0 }}</div></div>
      </div>
      <p v-if="queue.data.value?.submission_paused" class="notice err small" style="margin-bottom: 12px">检测提交已暂停：{{ queue.data.value.submission_paused.reason }}。修复后在服务器执行 <code>python -m app.cli resume-submission</code>。</p>
    </AsyncState>

    <div class="card" style="margin-bottom: 12px">
      <div class="spread">
        <h2>执行概况</h2>
        <input v-model="runDate" type="date" aria-label="日期" />
      </div>
      <AsyncState :s="day" :rows="3" :empty="!day.data.value?.breakdown.length" empty-text="这天没有检测任务">
        <template v-if="day.data.value">
          <p class="small">任务：<span v-for="(n, k) in day.data.value.tasks" :key="k" class="tag" style="margin-right: 6px"><span class="dot" :style="{ background: TASK_STATUS_COLOR[k] ?? 'var(--muted)' }" />{{ TASK_STATUS_LABEL[k] ?? k }} {{ n }}</span></p>
          <div class="table-wrap">
            <table class="data">
              <thead><tr><th>客户</th><th>平台</th><th class="r">已完成</th><th class="r">失败</th><th class="r">进行中</th></tr></thead>
              <tbody>
                <tr v-for="b in day.data.value.breakdown" :key="`${b.workspace_id}-${b.platform_code}`">
                  <td>{{ b.workspace_name }}</td><td>{{ platformName(b.platform_code) }}</td>
                  <td class="r">{{ b.completed }}</td><td class="r" :class="{ bad: b.failed }">{{ b.failed }}</td><td class="r">{{ b.in_progress }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </template>
      </AsyncState>
    </div>

    <div class="card" style="margin-bottom: 12px">
      <div class="spread">
        <h2>pending 超时（跨境回调丢失的直接信号）</h2>
        <button v-if="overdue.data.value?.length" :disabled="busy" @click="retry(overdue.data.value.map((t) => t.id))">全部重新轮询</button>
      </div>
      <AsyncState :s="overdue" :rows="2" :empty="!overdue.data.value?.length" empty-text="没有超时任务">
        <div class="table-wrap">
          <table class="data">
            <thead><tr><th>任务</th><th>客户 / 品牌</th><th>状态</th><th>提交时间</th><th>超时时间</th><th>最近轮询</th></tr></thead>
            <tbody>
              <tr v-for="t in overdue.data.value" :key="t.id">
                <td class="small">#{{ t.id }}<div class="muted">{{ t.consumer_task_id }}</div></td>
                <td>{{ t.workspace_name }} / {{ t.brand_name }}<div class="muted small">{{ TIER_LABEL[t.tier] }} · {{ t.run_date }}</div></td>
                <td><span class="tag"><span class="dot" :style="{ background: TASK_STATUS_COLOR[t.status] ?? 'var(--muted)' }" />{{ TASK_STATUS_LABEL[t.status] ?? t.status }}</span></td>
                <td class="small">{{ dateTime(t.submitted_at) }}</td><td class="small">{{ dateTime(t.timeout_at) }}</td><td class="small">{{ dateTime(t.last_polled_at) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </AsyncState>
    </div>

    <div class="card" style="margin-bottom: 12px">
      <div class="spread">
        <h2>失败任务（近 7 天）</h2>
        <button class="primary" :disabled="busy || !selected.length" @click="retry(selected)">重试选中的 {{ selected.length }} 个</button>
      </div>
      <AsyncState :s="failed" :rows="3" :empty="!failed.data.value?.length" empty-text="近 7 天没有失败任务">
        <div class="table-wrap">
          <table class="data">
            <thead><tr><th><input type="checkbox" aria-label="全选" @change="toggleAll" /></th><th>任务</th><th>客户 / 品牌</th><th>状态</th><th class="r">失败子任务</th><th>原因</th><th /></tr></thead>
            <tbody>
              <tr v-for="t in failed.data.value" :key="t.id">
                <td><input v-model="selected" type="checkbox" :value="t.id" :aria-label="`选择任务 ${t.id}`" /></td>
                <td class="small">#{{ t.id }}<div class="muted">{{ t.consumer_task_id }}</div></td>
                <td>{{ t.workspace_name }} / {{ t.brand_name }}<div class="muted small">{{ TIER_LABEL[t.tier] }} · {{ t.run_date }}</div></td>
                <td><span class="tag"><span class="dot" :style="{ background: TASK_STATUS_COLOR[t.status] ?? 'var(--muted)' }" />{{ TASK_STATUS_LABEL[t.status] ?? t.status }}</span></td>
                <td class="r">{{ t.failed_subtasks }}<template v-if="t.subtask_count"> / {{ t.subtask_count }}</template></td>
                <td class="small reason">{{ t.error_code ? `${t.error_code}：` : "" }}{{ t.error_message ?? "—" }}</td>
                <td><button :disabled="busy" @click="retry([t.id])">重试</button></td>
              </tr>
            </tbody>
          </table>
        </div>
      </AsyncState>
    </div>

    <form class="card stack" @submit.prevent="enqueue">
      <h2>手动入队</h2>
      <p class="muted small">某个客户某一层立即跑一次（补数据用）：不看频率是否到期，任务号追加 -m{n}；照样过配额闸，会产生检测费用。</p>
      <div class="form-grid">
        <label class="field">客户<select v-model.number="form.ws" required><option :value="0" disabled>选择客户</option><option v-for="w in session.workspaces" :key="w.id" :value="w.id">{{ w.name }}</option></select></label>
        <label class="field">品牌<select v-model.number="form.brand"><option :value="0">全部品牌</option><option v-for="b in brands" :key="b.id" :value="b.id">{{ b.name }}</option></select></label>
        <label class="field">层级<select v-model="form.tier"><option v-for="(label, k) in TIER_LABEL" :key="k" :value="k">{{ label }}</option></select></label>
        <label class="field">检测日期<input v-model="form.date" type="date" required /></label>
      </div>
      <div><button class="primary" :disabled="busy || !form.ws">立即入队</button></div>
    </form>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
.big { font-size: 24px; font-weight: 600; margin: 4px 0; }
.bad { color: var(--critical); }
.reason { max-width: 320px; word-break: break-all; }
code { font-size: 12px; }
</style>
