<script setup lang="ts">
// 客户数据（M6，仅 owner）：H-04 数据保留期、H-20 客户数据导出与删除
import { computed, ref, watch } from "vue";
import { useRoute } from "vue-router";
import { ApiError, api, unwrap, type Schemas } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import { useAsync } from "../lib/async";
import { downloadBlob } from "../lib/files";
import { dateTime } from "../lib/format";
import { waitJob } from "../lib/jobs";

const route = useRoute();
const wsId = computed(() => Number(route.params.ws));
const path = computed(() => ({ ws_id: wsId.value }));
const STATUS: Record<string, string> = { trial: "试用", active: "正式", suspended: "暂停", terminated: "已终止", archived: "已归档" };
const EXPORT_STATUS: Record<Schemas["DataExportOut"]["status"], string> = {
  queued: "排队中", running: "打包中", succeeded: "可下载", failed: "失败", expired: "已过期（文件已删除）",
};
const SUMMARY: [keyof Schemas["DataExportSummary"], string, string][] = [
  ["brands", "品牌", "个"], ["questions", "问题", "个"], ["answers", "回答", "条"], ["sources", "信源", "条"],
  ["knowledge", "知识库", "份"], ["articles", "已发布内容", "篇"], ["reports", "报告", "份"], ["screenshots", "截图", "张"],
];

const ws = useAsync(() => unwrap(api.GET("/api/system/workspaces/{ws_id}", { params: { path: path.value } })), [wsId]);
const retainDays = ref<number | null>(null);
const retainMsg = ref("");
watch(() => ws.data.value?.data_retain_days, (v) => (retainDays.value = v ?? null), { immediate: true });
async function saveRetain() {
  retainMsg.value = "";
  try {
    await unwrap(api.PATCH("/api/system/workspaces/{ws_id}", { params: { path: path.value }, body: { data_retain_days: retainDays.value } }));
    await ws.reload();
    retainMsg.value = "已保存";
  } catch (e) {
    retainMsg.value = e instanceof ApiError ? e.message : "保存失败";
  }
}
const list = useAsync(() => unwrap(api.GET("/api/system/workspaces/{ws_id}/data-exports", { params: { path: path.value } })), [wsId]);
const withShots = ref(false);
const busy = ref(false);
const downloading = ref<number | null>(null);
const message = ref("");
const error = ref("");
const running = computed(() => (list.data.value ?? []).some((e) => e.status === "queued" || e.status === "running"));

function size(bytes: number | null): string {
  if (bytes === null) return "—";
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}
const summary = (s: Schemas["DataExportSummary"]) =>
  SUMMARY.filter(([k]) => s[k]).map(([k, label, unit]) => `${label} ${s[k]} ${unit}`).join("、") || "没有数据";

async function start() {
  busy.value = true;
  error.value = message.value = "";
  try {
    const out = await unwrap(api.POST("/api/system/workspaces/{ws_id}/data-exports", { params: { path: path.value }, body: { include_screenshots: withShots.value } }));
    await list.reload();
    if (out.status !== "succeeded" && out.task_id) {
      message.value = "正在后台打包，数据多时要几分钟，可以离开这一页";
      const job = await waitJob(out.task_id, { timeoutMs: 30 * 60_000 });
      message.value = job.status === "succeeded" ? "打包完成，可以下载了" : "";
      if (job.status !== "succeeded") error.value = job.error ?? "打包失败";
      await list.reload();
    }
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "发起失败";
  } finally {
    busy.value = false;
  }
}

// ---- 删除客户数据（H-20，不可逆） ----
const del = useAsync(() => unwrap(api.GET("/api/system/workspaces/{ws_id}/data-deletion", { params: { path: path.value } })), [wsId]);
const TABLE: Record<string, string> = {
  raw_answer: "AI 回答", answer_reference: "信源", answer_brand_ranking: "品牌排名", answer_keyword_eval: "口碑词",
  answer_video: "视频引用", question: "问题", brand: "品牌", kb_document: "知识库资料", kb_chunk: "知识库切块",
  article: "文章", article_url: "已发布链接", report: "复盘报告", cost_record: "成本明细", llm_call_log: "模型调用记录",
  provider_task: "检测任务", provider_subtask: "检测子任务", async_job: "后台任务记录", alert_log: "告警记录",
  user_workspace_role: "账号与角色", workspace_export: "导出记录", correction: "人工校正",
};
const confirmName = ref("");
const skipExport = ref(false);
const deleting = ref(false);
const delError = ref("");
const totalRows = computed(() => Object.values(del.data.value?.counts ?? {}).reduce((a, b) => a + b, 0));
const countRows = computed(() => Object.entries(del.data.value?.counts ?? {}).sort((a, b) => b[1] - a[1]));
const canSubmit = computed(() => {
  const d = del.data.value;
  return !!d && d.can_delete && !deleting.value && confirmName.value.trim() === d.workspace_name && (!!d.latest_downloaded_export || skipExport.value);
});
async function purge() {
  const d = del.data.value;
  if (!d || !confirm(`永久删除「${d.workspace_name}」的全部业务数据与文件？删除后不可恢复。`)) return;
  deleting.value = true;
  delError.value = "";
  try {
    const out = await unwrap(api.POST("/api/system/workspaces/{ws_id}/data-deletion", { params: { path: path.value }, body: { confirm_name: confirmName.value, skip_export: skipExport.value } }));
    if (out.last_job && (out.last_job.status === "queued" || out.last_job.status === "running")) {
      const job = await waitJob(out.last_job.task_id, { timeoutMs: 60 * 60_000 });
      if (job.status !== "succeeded") delError.value = job.error ?? "删除失败";
    }
    await Promise.all([del.reload(), ws.reload(), list.reload()]);
  } catch (e) {
    delError.value = e instanceof ApiError ? e.message : "删除失败";
  } finally {
    deleting.value = false;
  }
}

async function download(e: Schemas["DataExportOut"]) {
  downloading.value = e.id;
  error.value = "";
  try {
    const blob = await unwrap(api.GET("/api/system/workspaces/{ws_id}/data-exports/{export_id}/download", { params: { path: { ...path.value, export_id: e.id } }, parseAs: "blob" }));
    downloadBlob(blob as unknown as Blob, `data-export-${wsId.value}-${e.created_at.slice(0, 10).replaceAll("-", "")}-${e.id}.zip`);
    await list.reload();
  } catch (err) {
    error.value = err instanceof ApiError ? err.message : "下载失败";
  } finally {
    downloading.value = null;
  }
}
</script>

<template>
  <div>
    <div class="page-head">
      <div>
        <RouterLink :to="{ name: 'workspaces' }" class="muted">← 客户与套餐</RouterLink>
        <h1>客户数据<template v-if="ws.data.value">：{{ ws.data.value.name }}</template></h1>
        <p class="sub">合规请求、服务终止后的交接都从这里导出。<span v-if="ws.data.value" class="tag">{{ STATUS[ws.data.value.status] }}</span></p>
      </div>
    </div>

    <section v-if="ws.data.value" class="card stack retain">
      <h2>数据保留期</h2>
      <template v-if="ws.data.value.data_deleted_at">
        <p>客户数据已于 {{ dateTime(ws.data.value.data_deleted_at) }} 删除。客户记录本身（名称、套餐、服务期、服务费）留作合同记录。</p>
      </template>
      <template v-else>
        <p v-if="ws.data.value.retain_until">
          {{ dateTime(ws.data.value.terminated_at) }} 终止，数据保留至 <b>{{ ws.data.value.retain_until }}</b>
          <span :class="{ due: ws.data.value.retain_days_left! <= 0 }">（{{ ws.data.value.retain_days_left! < 0 ? `已过 ${-ws.data.value.retain_days_left!} 天` : ws.data.value.retain_days_left === 0 ? "今天到期" : `还剩 ${ws.data.value.retain_days_left} 天` }}）</span>
        </p>
        <p v-else>客户终止后数据再保留一段时间，从终止那一刻算起。</p>
        <p class="muted">到期前 14 / 7 / 1 天与到期后每天都会提醒（告警类型「数据保留期到期」）；<b>不会自动删除</b>，到期后先导出交给客户，再在页面底部删除。</p>
        <form class="row" @submit.prevent="saveRetain">
          <label class="row">终止后保留<input v-model.number="retainDays" class="days" type="number" min="0" max="3650" required />天</label>
          <button :disabled="retainDays === ws.data.value.data_retain_days">保存</button>
          <span v-if="retainMsg" class="muted">{{ retainMsg }}</span>
        </form>
      </template>
    </section>

    <section class="card stack">
      <div class="spread">
        <h2>数据导出</h2>
        <div class="row">
          <label class="row muted"><input v-model="withShots" type="checkbox" :disabled="busy" />包含截图（包会大很多）</label>
          <button class="primary" :disabled="busy || running || !!ws.data.value?.data_deleted_at" @click="start">{{ running ? "正在打包…" : "发起导出" }}</button>
        </div>
      </div>
      <p class="muted">
        导出包里只有客户自己提供的资料（品牌、竞品、知识库、品牌口径、问题）与客户视图里本来就能看到的数据（监测结果、信源、排名、已发布的内容与报告），
        不含成本、配额、监测配置、对照组、未发布的稿件与内部记录。打包好后 7 天内可下载，之后自动删除；发起与每次下载都记入审计日志。
      </p>
      <p v-if="message" class="notice">{{ message }}</p>
      <p v-if="error" class="notice err" role="alert">{{ error }}</p>
      <AsyncState :s="list" :empty="!list.data.value?.length" empty-text="还没有导出过" :rows="3">
        <div class="table-wrap">
          <table class="data">
            <thead><tr><th>发起时间</th><th>状态</th><th>内容</th><th class="r">大小</th><th class="hide-sm">可下载至</th><th class="r hide-sm">下载次数</th><th class="hide-sm">发起人</th><th /></tr></thead>
            <tbody>
              <tr v-for="e in list.data.value" :key="e.id">
                <td class="num nowrap">{{ dateTime(e.created_at) }}</td>
                <td class="nowrap">
                  <span class="tag" :class="{ bad: e.status === 'failed' }">{{ EXPORT_STATUS[e.status] }}</span>
                  <div v-if="e.error" class="muted small">{{ e.error }}</div>
                </td>
                <td class="small">
                  {{ e.summary ? summary(e.summary) : "—" }}
                  <div class="muted">{{ e.include_screenshots ? "含截图" : "不含截图" }}</div>
                </td>
                <td class="r num nowrap">{{ size(e.size_bytes) }}</td>
                <td class="num nowrap hide-sm">{{ e.expires_at ? dateTime(e.expires_at) : "—" }}</td>
                <td class="r num hide-sm">{{ e.download_count }}</td>
                <td class="small hide-sm">{{ e.created_by ?? "—" }}</td>
                <td class="nowrap"><button v-if="e.status === 'succeeded'" :disabled="downloading !== null" @click="download(e)">{{ downloading === e.id ? "下载中…" : "下载" }}</button></td>
              </tr>
            </tbody>
          </table>
        </div>
      </AsyncState>
    </section>

    <section class="card stack danger-zone">
      <h2>删除客户数据</h2>
      <AsyncState :s="del" :rows="3">
        <template v-if="del.data.value">
          <template v-if="del.data.value.data_deleted_at">
            <p>已于 {{ dateTime(del.data.value.data_deleted_at) }} 删除，客户状态为「已归档」。零残留扫描已通过。</p>
            <p v-if="del.data.value.last_job?.result" class="muted">
              删除了 {{ del.data.value.last_job.result.rows }} 行数据、{{ del.data.value.last_job.result.files }} 个文件，匿名化客户账号 {{ del.data.value.last_job.result.accounts }} 个。
            </p>
          </template>
          <template v-else>
            <p>删除这个客户的全部业务数据与文件（监测结果、截图、知识库、文章、报告、导出包、账号与角色……），<b>不可恢复</b>。只保留：</p>
            <ul class="kept"><li v-for="k in del.data.value.kept" :key="k">{{ k }}</li></ul>
            <p class="muted">{{ del.data.value.backup_note }}。绑定这个客户的客户账号会被匿名化并停用。</p>
            <details v-if="countRows.length">
              <summary>将删除 {{ totalRows }} 行数据（按表）</summary>
              <ul class="counts"><li v-for="[t, n] in countRows" :key="t"><span>{{ TABLE[t] ?? t }}</span><span class="num">{{ n }}</span></li></ul>
            </details>
            <p v-for="b in del.data.value.blockers" :key="b.code" class="notice err">{{ b.message }}</p>
            <p v-if="del.data.value.last_job?.status === 'failed'" class="notice err">上次删除没完成：{{ del.data.value.last_job.error }}</p>
            <template v-if="del.data.value.can_delete">
              <p v-if="del.data.value.latest_downloaded_export">已下载过 {{ dateTime(del.data.value.latest_downloaded_export.created_at) }} 生成的导出包。</p>
              <label v-else class="row"><input v-model="skipExport" type="checkbox" />还没下载过导出包：不导出，直接删除</label>
              <label class="field">输入客户名「{{ del.data.value.workspace_name }}」确认<input v-model="confirmName" autocomplete="off" /></label>
              <div class="row">
                <button class="danger" :disabled="!canSubmit" @click="purge">{{ deleting ? "正在删除…" : "永久删除客户数据" }}</button>
                <span v-if="delError" class="notice err">{{ delError }}</span>
              </div>
            </template>
          </template>
        </template>
      </AsyncState>
    </section>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
.nowrap { white-space: nowrap; }
.tag.bad { color: var(--critical); }
.retain { margin-bottom: 12px; }
.retain p { margin: 0; }
.days { width: 80px; margin: 0 6px; }
.due { color: var(--critical); }
.danger-zone { margin-top: 12px; border-color: var(--critical); }
.danger-zone p { margin: 0; }
.kept { margin: 0; padding-left: 20px; }
.counts { list-style: none; padding: 0; margin: 6px 0 0; max-width: 360px; }
.counts li { display: flex; justify-content: space-between; gap: 12px; font-size: 12px; padding: 2px 0; }
</style>
