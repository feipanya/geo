<script setup lang="ts">
// 复盘报告编辑（G-01 / G-02）：左边改稿与两项校验，右边是客户将看到的预览（也是打印 / 存 PDF 的版面）。
// 校验只标出来，不拦：正文里在模型输入中找不到出处的数字、工具与模型名称。已审的改稿会退回草稿
import { computed, ref, watch } from "vue";
import { RouterLink, useRoute, useRouter } from "vue-router";
import { ApiError, api, unwrap, type Schemas } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import ReportView from "../client/ReportView.vue";
import { useAsync } from "../lib/async";
import { useBrand } from "../lib/brand";
import { REPORT_STATUS } from "../lib/content";
import { dateTime } from "../lib/format";
import { downloadBlob } from "../lib/files";
import { waitJob } from "../lib/jobs";
import { canCreateTasks, canReview, session } from "../lib/session";

type Detail = Schemas["ReportDetailOut"];
const P = "/api/admin/workspaces/{workspace_id}/brands/{brand_id}/reports/{report_id}" as const;
const route = useRoute();
const router = useRouter();
const { path, ws } = useBrand();
const id = computed(() => Number(route.params.id));
const rp = computed(() => ({ ...path.value, report_id: id.value }));
const s = useAsync(() => unwrap(api.GET(P, { params: { path: rp.value } })), [id]);
const canWrite = computed(() => canCreateTasks(ws.value));
const reviewer = computed(() => canReview(ws.value));
const owner = computed(() => !!session.me?.is_owner);

const title = ref("");
const content = ref("");
// 「有没有改过」对照的是上次载入表单的内容，不是最新返回的数据：起草完成后重新取数时，
// 拿新数据比会把空表单当成「改过」，正文就再也填不进来
const base = ref({ title: "", content: "" });
const dirty = computed(() => title.value !== base.value.title || content.value !== base.value.content);
function load(d: Detail) {
  title.value = d.title;
  content.value = d.content_md ?? "";
  base.value = { title: title.value, content: content.value };
}
const editable = computed(() => canWrite.value && ["draft", "reviewed"].includes(s.data.value?.status ?? ""));
const busy = ref(false);
const error = ref("");
const info = ref("");

let following = 0;
watch(() => s.data.value, (d, prev) => {
  if (!d) return;
  if (!prev || prev.id !== d.id || !dirty.value) load(d);
  if (d.status === "generating" && d.task_id) void follow(d.task_id);
});
async function follow(taskId: string) {
  const mine = ++following;
  const job = await waitJob(taskId);
  if (mine === following && job.status !== "timeout") await s.reload();
}

async function act(fn: () => Promise<Detail>, done: string) {
  busy.value = true;
  error.value = "";
  info.value = "";
  try {
    const d = await fn();
    s.data.value = d;
    load(d);
    info.value = done;
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "操作失败";
  } finally {
    busy.value = false;
  }
}
const save = () => act(() => unwrap(api.PATCH(P, { params: { path: rp.value }, body: { title: title.value, content_md: content.value } })),
  s.data.value?.status === "reviewed" ? "已保存；改过的稿子退回草稿，需要重新审阅" : "已保存");
async function review() {
  if (dirty.value && !confirm("还有没保存的修改，先保存再标记已审？")) return;
  if (dirty.value) await save();
  if (error.value) return;
  const checks = s.data.value?.checks;
  if (checks && (checks.numbers.length || checks.traces.length) && !confirm("校验还有标出的问题，确定标记已审？")) return;
  await act(() => unwrap(api.POST(`${P}/review`, { params: { path: rp.value } })), "已标记已审，等 owner 发布");
}
async function publish() {
  const push = s.data.value?.push.channels_configured;
  if (!confirm(`发布后客户立即可见${push ? "，并推送到客户的群和邮箱" : ""}。同一周期之前发布的版本会自动撤回。确定发布？`)) return;
  const before = pushAt();
  await act(() => unwrap(api.POST(`${P}/publish`, { params: { path: rp.value } })), "已发布，客户视图里可以看到了");
  if (!error.value && push) void awaitPush(before);
}
// 推送在后台跑（发布不等外部请求）：隔几秒取一次，推送结果回来就更新
type PushEntry = { ok?: boolean | null; errcode?: unknown; errmsg?: string | null; error?: string | null };
const pushAt = () => (s.data.value?.push.result?.at as string | undefined) ?? null;
const pushResults = computed(() => Object.entries(s.data.value?.push.result ?? {}).filter(([k]) => k !== "at") as [string, PushEntry][]);
const CHANNEL: Record<string, string> = { wecom: "企业微信", feishu: "飞书", email: "邮件", skipped: "推送" };
async function awaitPush(before: string | null) {
  for (let i = 0; i < 10 && pushAt() === before; i++) {
    await new Promise((resolve) => setTimeout(resolve, 2000));
    try {
      const d = await unwrap(api.GET(P, { params: { path: rp.value } }));
      if ((d.push.result?.at ?? null) !== before) s.data.value = d;
    } catch {
      return;
    }
  }
}
async function resend() {
  if (!confirm("再推送一次到客户的群和邮箱？")) return;
  busy.value = true;
  error.value = "";
  const before = pushAt();
  try {
    await unwrap(api.POST(`${P}/send`, { params: { path: rp.value } }));
    info.value = "已在后台推送，结果稍后显示在下方";
    void awaitPush(before);
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "推送失败";
  } finally {
    busy.value = false;
  }
}
async function withdraw() {
  if (!confirm("撤回后客户看不到这份报告。确定撤回？")) return;
  await act(() => unwrap(api.POST(`${P}/withdraw`, { params: { path: rp.value } })), "已撤回");
}
async function regenerate() {
  if (!confirm("按同一周期重新起草一个新版本（会调用一次模型），当前版本原样保留。继续？")) return;
  busy.value = true;
  error.value = "";
  try {
    const r = await unwrap(api.POST(`${P}/regenerate`, { params: { path: rp.value } }));
    await router.push({ name: "report", params: { ...route.params, id: r.report_id } });
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "提交失败";
  } finally {
    busy.value = false;
  }
}
async function download() {
  if (dirty.value) info.value = "下载的是上次保存的版本";
  try {
    const blob = await unwrap(api.GET(`${P}/download`, { params: { path: rp.value, query: { format: "pptx" } }, parseAs: "blob" }));
    const d = s.data.value!;
    downloadBlob(blob as unknown as Blob, `report-${d.period_end.replaceAll("-", "")}-v${d.version}.pptx`);
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "下载失败";
  }
}
// PDF = 浏览器打印另存（M5 口径 1）：打印样式只留右边的预览
const print = () => window.print();
const preview = computed(() => (s.data.value ? { ...s.data.value, title: title.value, content_md: content.value } : null));
const INPUT_LABEL: Record<string, string> = {
  brand_name: "品牌", period: "周期", platforms: "平台", metrics: "核心指标", platform_breakdown: "按平台拆分", competitors: "竞品排名",
  control_baseline: "对照组基线", actions: "本期发布的内容", effects: "效果", cited_articles: "被引用的内容", next_plan: "下期计划素材（不进客户端）",
};
</script>

<template>
  <div>
    <div class="page-head spread no-print">
      <div>
        <RouterLink :to="{ name: 'reports', params: { ws: route.params.ws, brand: route.params.brand } }" class="small">← 复盘报告</RouterLink>
        <h1>{{ s.data.value?.title ?? "复盘报告" }}</h1>
        <p v-if="s.data.value" class="sub">
          <span class="tag">{{ REPORT_STATUS[s.data.value.status] ?? s.data.value.status }}</span>
          {{ s.data.value.period_start }} 至 {{ s.data.value.period_end }} · v{{ s.data.value.version }}
          <template v-if="s.data.value.created_by"> · {{ s.data.value.created_by }} 起草</template>
          <template v-if="s.data.value.reviewed_by"> · {{ s.data.value.reviewed_by }} 审阅</template>
          <template v-if="s.data.value.published_at"> · 发布于 {{ dateTime(s.data.value.published_at) }}</template>
        </p>
      </div>
      <div v-if="s.data.value" class="row">
        <select v-if="s.data.value.versions.length > 1" :value="s.data.value.id" aria-label="版本" @change="router.push({ name: 'report', params: { ...route.params, id: Number(($event.target as HTMLSelectElement).value) } })">
          <option v-for="v in s.data.value.versions" :key="v.id" :value="v.id">v{{ v.version }} · {{ REPORT_STATUS[v.status] ?? v.status }}</option>
        </select>
        <button v-if="reviewer && s.data.value.status === 'draft'" :disabled="busy" @click="review">标记已审</button>
        <button v-if="owner && s.data.value.status === 'reviewed'" class="primary" :disabled="busy || dirty" :title="dirty ? '先保存修改' : ''" @click="publish">发布给客户</button>
        <button v-if="owner && s.data.value.status === 'published'" class="danger" :disabled="busy" @click="withdraw">撤回发布</button>
        <button v-if="s.data.value.view && s.data.value.content_md" :disabled="busy" @click="download">下载 PPTX</button>
        <button v-if="s.data.value.view && s.data.value.content_md" :disabled="busy" @click="print">打印 / 存 PDF</button>
        <button v-if="canWrite && s.data.value.status !== 'generating'" class="link" :disabled="busy" @click="regenerate">重新起草</button>
      </div>
    </div>
    <p v-if="error" class="notice err no-print" role="alert">{{ error }}</p>
    <p v-if="info" class="notice no-print" role="status">{{ info }}</p>
    <AsyncState :s="s" :rows="6">
      <template v-if="s.data.value">
        <div v-if="s.data.value.status === 'generating'" class="card">
          <p>正在起草：先算本期数据快照，再调用模型写正文，通常半分钟左右。页面会自动刷新</p>
        </div>
        <div v-else-if="s.data.value.status === 'failed'" class="notice err">起草失败：{{ s.data.value.error }}。可以「重新起草」</div>
        <div v-if="s.data.value.status !== 'generating' && s.data.value.content_md !== null" class="layout">
          <section class="editor no-print">
            <div class="card stack">
              <label class="field">标题<input v-model="title" maxlength="120" :disabled="!editable" /></label>
              <label class="field">正文（Markdown：## 标题、- 列表、**加粗**）<textarea v-model="content" rows="24" :disabled="!editable" /></label>
              <div class="row">
                <button v-if="editable" class="primary" :disabled="busy || !dirty" @click="save">保存</button>
                <span v-if="dirty" class="muted small">有未保存的修改，预览已按当前内容更新</span>
                <span v-else-if="s.data.value.status === 'published'" class="muted small">已发布的报告不能改，要改先撤回</span>
              </div>
            </div>
            <div v-if="s.data.value.checks" class="card stack checks">
              <h2>校验（只标出，不拦截）</h2>
              <p v-if="dirty" class="muted small">按上次保存的正文算，保存后刷新</p>
              <div>
                <h3>找不到出处的数字 · {{ s.data.value.checks.numbers.length }}</h3>
                <p v-if="!s.data.value.checks.numbers.length" class="muted small">正文里的数字都能在本次模型输入里找到</p>
                <ul v-else class="flags"><li v-for="(f, i) in s.data.value.checks.numbers" :key="i"><b class="num">{{ f.value }}</b> <span class="muted">{{ f.context }}</span></li></ul>
              </div>
              <div>
                <h3>工具、供应商与模型名称 · {{ s.data.value.checks.traces.length }}</h3>
                <p v-if="!s.data.value.checks.traces.length" class="muted small">没有（客户被监测的 AI 平台名不算）</p>
                <ul v-else class="flags"><li v-for="(f, i) in s.data.value.checks.traces" :key="i"><b>{{ f.word }}</b> <span class="muted">{{ f.context }}</span></li></ul>
              </div>
              <details v-if="s.data.value.llm_inputs">
                <summary>本次的模型输入（数字以此为准）</summary>
                <div v-for="(v, k) in s.data.value.llm_inputs" :key="k" class="input-block">
                  <div class="muted small">{{ INPUT_LABEL[k] ?? k }}</div>
                  <pre>{{ v ?? "（空）" }}</pre>
                </div>
              </details>
              <details v-if="s.data.value.draft_md">
                <summary>模型初稿</summary>
                <pre>{{ s.data.value.draft_md }}</pre>
              </details>
              <p class="muted small">{{ s.data.value.model ?? "—" }} · prompt {{ s.data.value.prompt_version ?? "—" }}</p>
            </div>
            <div v-if="s.data.value.status === 'published' || s.data.value.push.result" class="card stack">
              <h2>推送给客户</h2>
              <p v-if="!s.data.value.push.channels_configured" class="muted small">客户没有配置推送渠道，发布后不推送（owner 在「交付与白标」页设置）</p>
              <template v-else>
                <p class="small">{{ s.data.value.push.pushed_at ? `最近一次推送成功：${dateTime(s.data.value.push.pushed_at)}` : "还没有推送成功过" }}</p>
                <ul v-if="pushResults.length" class="flags">
                  <li v-for="[k, r] in pushResults" :key="k">
                    <b>{{ CHANNEL[k] ?? k }}</b>：{{ r.ok ? "成功" : "失败" }}<span v-if="r.errcode !== null && r.errcode !== undefined && !r.ok" class="muted">（错误码 {{ r.errcode }}<template v-if="r.errmsg">：{{ r.errmsg }}</template>）</span><span v-if="r.error" class="muted">（{{ r.error }}）</span>
                  </li>
                </ul>
                <div v-if="owner && s.data.value.status === 'published'" class="row">
                  <button :disabled="busy" @click="resend">重新推送</button>
                  <span class="muted small">只推标题、本期结论与登录链接</span>
                </div>
              </template>
            </div>
          </section>
          <section class="preview">
            <div class="card">
              <ReportView v-if="preview" :report="preview" :delivery-name="s.data.value.delivery_name" :brand-name="s.data.value.brand_name" />
            </div>
          </section>
        </div>
      </template>
    </AsyncState>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
.layout { display: grid; grid-template-columns: minmax(0, 4fr) minmax(0, 7fr); gap: 12px; align-items: start; }
/* 左栏固定在视口里、自己滚动：它比一屏高，单靠 sticky 的话下面的校验与推送要等预览滚到底才露出来 */
.editor { position: sticky; top: 64px; max-height: calc(100vh - 80px); overflow-y: auto; display: flex; flex-direction: column; gap: 12px; }
textarea { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 13px; line-height: 1.6; }
.checks h3 { margin-bottom: 4px; }
.flags { margin: 0; padding-left: 18px; font-size: 13px; }
.flags li + li { margin-top: 4px; }
pre { white-space: pre-wrap; word-break: break-word; font-size: 12px; margin: 4px 0 8px; background: var(--surface-2); padding: 8px; border-radius: 6px; }
details summary { cursor: pointer; font-size: 13px; color: var(--ink-2); }
.input-block + .input-block { margin-top: 6px; }
@media (max-width: 1100px) {
  .layout { grid-template-columns: minmax(0, 1fr); }
  .editor { position: static; max-height: none; overflow: visible; }
}
@media print {
  .layout { display: block; }
  .preview .card { border: 0; padding: 0; }
}
</style>
