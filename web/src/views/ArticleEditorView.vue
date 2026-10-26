<script setup lang="ts">
// 文章编辑（F-05 – F-07）与审核台（F-08 – F-10）：同一个页面，两种布局。
// - 编辑：左边改稿，右边是上下文（目标问题、检索词、知识库引用、诊断结论）、配图、自动检测与提交审核
// - 审核台（路由 article-review）：三栏——左正文（审核员可改）、中上下文、右自动检测结果与通过 / 打回（必选原因）
// 每次保存记一条修改留痕；改过稿检测就不算数，提交与通过前要重新检测
import { computed, onBeforeUnmount, reactive, ref, watch } from "vue";
import { RouterLink, useRoute } from "vue-router";
import { ApiError, api, unwrap, type Schemas } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import CheckReport from "../components/CheckReport.vue";
import { useAsync } from "../lib/async";
import { useBrand } from "../lib/brand";
import { dateTime } from "../lib/format";
import { blobToDataUrl, copyText, downloadBlob } from "../lib/files";
import { waitJob } from "../lib/jobs";
import { canCreateTasks } from "../lib/session";
import { ARTICLE_STATUS, PUBLISH_PLATFORM } from "../lib/content";

type Detail = Schemas["ArticleDetail"];
const STATUS = ARTICLE_STATUS;
const PLATFORM = PUBLISH_PLATFORM;
const SOURCE: Record<string, string> = { operation_suggestion: "运营中心建议", negative_keyword: "负面词应对", keyword_gap: "检索词缺口", manual: "手动新建" };

const REJECT: [string, string][] = [["fact_error", "事实错误"], ["tone_mismatch", "语气不符"], ["structure", "结构问题"], ["ai_flavor", "AI 味重"], ["compliance", "违规风险"]];
const route = useRoute();
const review = computed(() => route.name === "article-review");
const { path, ws } = useBrand();
const id = computed(() => Number(route.params.id));
const P = "/api/admin/workspaces/{workspace_id}/brands/{brand_id}/articles/{article_id}" as const;
const pp = computed(() => ({ ...path.value, article_id: id.value }));
const s = useAsync(() => unwrap(api.GET(P, { params: { path: pp.value } })), [id]);
const canWrite = computed(() => canCreateTasks(ws.value));
const form = reactive({ title: "", body: "", note: "" });
const dirty = computed(() => !!s.data.value && (form.title !== s.data.value.title || form.body !== (s.data.value.body ?? "")));
const error = ref("");
const info = ref("");
const busy = ref(false);
const tab = ref<"edit" | "preview" | "revisions">("edit");
const gen = reactive({ platform: "" as string, words: 1500 });

function load(d: Detail | null) {
  if (!d) return;
  form.title = d.title;
  form.body = d.body ?? "";
  gen.platform = d.target_platform ?? "";
  gen.words = d.word_count ?? 1500;
  void loadImages(d);
}
watch(s.data, (d) => load(d));
watch(() => s.data.value?.generating, (task) => task && void follow(task));
watch(() => s.data.value?.checking, (task) => task && void followCheck(task));

const checking = ref(false);
async function followCheck(task: string) {
  if (checking.value) return;
  checking.value = true;
  const job = await waitJob(task, { intervalMs: 2000 });
  checking.value = false;
  if (job.status !== "succeeded") error.value = `检测没有完成：${job.error ?? ""}`;
  await s.reload();
}
const recheck = () =>
  act(async () => {
    if (dirty.value) throw new ApiError(409, "DIRTY", "先保存修改再检测");
    const r = await unwrap(api.POST(`${P}/check`, { params: { path: pp.value } }));
    void followCheck(r.task_id);
  });
const submit = () => act(async () => (s.data.value = await unwrap(api.POST(`${P}/submit-review`, { params: { path: pp.value } }))), "已提交审核");
const approve = () => act(async () => (s.data.value = await unwrap(api.POST(`${P}/approve`, { params: { path: pp.value } }))), "已通过，可以去排期发布");
const rejectForm = reactive({ category: "", reason: "" });
const reject = () =>
  act(async () => {
    if (!rejectForm.category) throw new ApiError(400, "NO_CATEGORY", "打回必须选原因分类");
    s.data.value = await unwrap(api.POST(`${P}/reject`, { params: { path: pp.value }, body: { reject_category: rejectForm.category as "ai_flavor", reject_reason: rejectForm.reason || null } }));
    Object.assign(rejectForm, { category: "", reason: "" });
  }, "已打回，运营修改后会重新提交");

const generating = ref(false);
async function follow(task: string) {
  if (generating.value) return;
  generating.value = busy.value = true;
  const job = await waitJob(task, { intervalMs: 3000, timeoutMs: 600_000 });
  generating.value = busy.value = false;
  if (job.status !== "succeeded") error.value = `生成没有完成：${job.error ?? ""}`;
  await s.reload();
}

async function act(fn: () => Promise<unknown>, done = "") {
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
const save = () =>
  act(async () => {
    s.data.value = await unwrap(api.PATCH(P, { params: { path: pp.value }, body: { title: form.title, body: form.body, note: form.note || null } }));
    form.note = "";
  }, "已保存");
async function regenerate() {
  const hasBody = !!s.data.value?.body;
  if (hasBody && !confirm("重新生成会覆盖当前正文（旧版本留在修改记录里）。继续？")) return;
  await act(async () => {
    const r = await unwrap(api.POST("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/articles/generate", { params: { path: path.value }, body: { article_id: id.value, platform: (gen.platform || null) as "zhihu" | null, word_count: gen.words, keywords: [] } }));
    void follow(r.task_id);
  });
}
const useTitle = (t: string) => (form.title = t);

// 配图
const previews = reactive<Record<number, string>>({});
async function loadImages(d: Detail) {
  for (const img of d.images) {
    if (!img.uploaded) {
      delete previews[img.slot];
      continue;
    }
    try {
      const blob = await unwrap(api.GET(`${P}/images/{slot}`, { params: { path: { ...pp.value, slot: img.slot } }, parseAs: "blob" }));
      previews[img.slot] = await blobToDataUrl(blob as unknown as Blob);
    } catch {
      delete previews[img.slot];
    }
  }
}
async function upload(slot: number, ev: Event) {
  const file = (ev.target as HTMLInputElement).files?.[0];
  if (!file) return;
  await act(async () => {
    s.data.value = await unwrap(api.POST(`${P}/images/{slot}`, {
      params: { path: { ...pp.value, slot } },
      body: { file: "" },
      bodySerializer: () => {
        const fd = new FormData();
        fd.append("file", file);
        return fd;
      },
    }));
  }, "图片已上传");
  (ev.target as HTMLInputElement).value = "";
}
const removeImage = (slot: number) => act(async () => (s.data.value = await unwrap(api.DELETE(`${P}/images/{slot}`, { params: { path: { ...pp.value, slot } } }))));

// 导出与复制
const exportDocx = () =>
  act(async () => {
    const blob = await unwrap(api.GET(`${P}/export`, { params: { path: pp.value, query: { format: "docx" } }, parseAs: "blob" }));
    downloadBlob(blob as unknown as Blob, `geo-article-${id.value}.docx`);
  });
async function copy(format: "markdown" | "text" | "wechat") {
  if (dirty.value && !confirm("还有没保存的修改，复制的是上次保存的版本。继续？")) return;
  await act(async () => {
    const out = (await unwrap(api.GET(`${P}/export`, { params: { path: pp.value, query: { format } } }))) as Schemas["ExportOut"];
    if (format === "wechat") {
      const text = (await unwrap(api.GET(`${P}/export`, { params: { path: pp.value, query: { format: "text" } } }))) as Schemas["ExportOut"];
      await copyText(text.content, out.content);
    } else await copyText(out.content);
  }, { markdown: "已复制 Markdown", text: "已复制纯文本", wechat: "已复制公众号格式，直接粘进公众号编辑器" }[format]);
}

// 预览：用服务端生成的公众号 HTML（文本已转义），与复制出去的效果一致
const preview = ref("");
watch(tab, async (t) => {
  if (t !== "preview") return;
  const out = (await unwrap(api.GET(`${P}/export`, { params: { path: pp.value, query: { format: "wechat" } } }))) as Schemas["ExportOut"];
  preview.value = out.content;
});
const revisions = useAsync(async () => (tab.value === "revisions" ? unwrap(api.GET(`${P}/revisions`, { params: { path: pp.value } })) : null), [tab]);

function beforeUnload(e: BeforeUnloadEvent) {
  if (dirty.value) e.preventDefault();
}
window.addEventListener("beforeunload", beforeUnload);
onBeforeUnmount(() => window.removeEventListener("beforeunload", beforeUnload));
const why = computed(() => {
  const ref = s.data.value?.source_ref ?? {};
  const sg = ref.suggestion as { text?: string } | undefined;
  return sg?.text ?? (ref.keyword ? `「${ref.keyword}」` : "");
});
</script>

<template>
  <div>
    <div class="page-head spread">
      <div>
        <p class="crumb small"><RouterLink :to="{ name: review ? 'review' : 'articles', params: { ws: route.params.ws, brand: route.params.brand } }">{{ review ? "审核" : "文章" }}</RouterLink> / {{ review ? "审核台" : "编辑" }}</p>
        <h1>{{ s.data.value?.title ?? "文章" }}</h1>
      </div>
      <div v-if="s.data.value" class="row">
        <span class="tag">{{ STATUS[s.data.value.status] ?? s.data.value.status }}</span>
        <RouterLink v-if="canWrite && ['approved', 'scheduled', 'published'].includes(s.data.value.status)" class="btn-link" :to="{ name: 'publish', params: { ws: route.params.ws, brand: route.params.brand }, query: { article: s.data.value.id } }">去排期</RouterLink>
        <button :disabled="busy || !s.data.value.body" @click="exportDocx">导出 Word</button>
        <button :disabled="busy || !s.data.value.body" @click="copy('markdown')">复制 Markdown</button>
        <button :disabled="busy || !s.data.value.body" @click="copy('text')">复制纯文本</button>
        <button :disabled="busy || !s.data.value.body" @click="copy('wechat')">复制公众号格式</button>
      </div>
    </div>
    <p v-if="error" class="notice err" role="alert">{{ error }}</p>
    <p v-if="info" class="notice">{{ info }}</p>

    <AsyncState :s="s">
      <div v-if="s.data.value" class="layout" :class="{ three: review }">
        <div class="card main">
          <div class="tabs" role="tablist">
            <button role="tab" :aria-selected="tab === 'edit'" :class="{ on: tab === 'edit' }" @click="tab = 'edit'">编辑</button>
            <button role="tab" :aria-selected="tab === 'preview'" :class="{ on: tab === 'preview' }" :disabled="!s.data.value.body" @click="tab = 'preview'">预览</button>
            <button role="tab" :aria-selected="tab === 'revisions'" :class="{ on: tab === 'revisions' }" @click="tab = 'revisions'">修改记录（{{ s.data.value.revisions }}）</button>
          </div>
          <template v-if="tab === 'edit'">
            <div v-if="generating" class="empty" aria-busy="true">
              <p>正在生成…</p>
              <p class="muted">通常需要 1–2 分钟；可以离开这个页面，生成完回来就能看到</p>
            </div>
            <div v-else-if="!s.data.value.body" class="empty">
              <p>还没有正文。</p>
              <p v-if="canWrite" class="muted">选好平台与字数后生成，会自动带上目标问题、检索词、知识库与品牌口径。</p>
            </div>
            <template v-else>
              <input v-model="form.title" class="title-input" maxlength="200" :disabled="!s.data.value.can_edit" aria-label="标题" />
              <div v-if="s.data.value.alt_titles.length" class="alts small">
                <span class="muted">备选标题：</span>
                <button v-for="t in s.data.value.alt_titles" :key="t" class="link" :disabled="!s.data.value.can_edit" @click="useTitle(t)">{{ t }}</button>
              </div>
              <textarea v-model="form.body" class="body-input" :disabled="!s.data.value.can_edit" aria-label="正文（Markdown）" />
              <div class="spread small">
                <span class="muted">Markdown；单独一行「[配图 n：描述]」是配图位 · {{ s.data.value.chars }} 字（保存后更新）<template v-if="s.data.value.word_count"> / 目标 {{ s.data.value.word_count }} 字</template></span>
                <div v-if="s.data.value.can_edit" class="row">
                  <input v-model="form.note" placeholder="这次改了什么（可选）" maxlength="200" />
                  <button class="primary" :disabled="busy || !dirty" @click="save">保存</button>
                </div>
              </div>
            </template>
          </template>
          <!-- eslint-disable-next-line vue/no-v-html -- 服务端生成、文本已转义的 HTML -->
          <div v-else-if="tab === 'preview'" class="preview" v-html="preview" />
          <AsyncState v-else :s="revisions" :empty="!revisions.data.value?.length" empty-text="还没有修改记录">
            <table class="data">
              <thead><tr><th>#</th><th>类型</th><th class="r">新增</th><th class="r">删除</th><th>人</th><th>说明</th><th>时间</th></tr></thead>
              <tbody>
                <tr v-for="r in revisions.data.value ?? []" :key="r.id">
                  <td class="num">{{ r.revision_no }}</td><td>{{ r.kind === "generated" ? "模型初稿" : "人工修改" }}</td>
                  <td class="r num">{{ r.chars_added }}</td><td class="r num">{{ r.chars_removed }}</td>
                  <td class="small">{{ r.editor ?? "—" }}</td><td class="small">{{ r.note ?? "" }}</td><td class="num small">{{ dateTime(r.created_at) }}</td>
                </tr>
              </tbody>
            </table>
          </AsyncState>
        </div>

        <div class="mid stack">
          <div v-if="canWrite && s.data.value.editable && !review" class="card">
            <h2>{{ s.data.value.body ? "重新生成" : "生成正文" }}</h2>
            <div class="row">
              <select v-model="gen.platform" aria-label="发布平台"><option value="">平台（可选）</option><option v-for="(l, k) in PLATFORM" :key="k" :value="k">{{ l }}</option></select>
              <select v-model.number="gen.words" aria-label="目标字数"><option v-for="n in [800, 1200, 1500, 2000, 3000]" :key="n" :value="n">{{ n }} 字</option></select>
              <button class="primary" :disabled="busy" @click="regenerate">{{ generating ? "生成中…" : "生成" }}</button>
            </div>
            <p class="muted small">会产生大模型费用；当前路由的模型与 prompt 版本记在文章上</p>
          </div>
          <div class="card">
            <h2>上下文</h2>
            <dl class="ctx small">
              <dt>来源</dt><dd>{{ SOURCE[s.data.value.source_type ?? ""] ?? "—" }}<div v-if="why" class="muted">{{ why }}</div></dd>
              <dt>目标问题</dt><dd>{{ s.data.value.target_question ?? "—" }}</dd>
              <dt>目标词</dt><dd>{{ s.data.value.target_keywords.join("、") || "—" }}</dd>
              <dt>平台</dt><dd>{{ PLATFORM[s.data.value.target_platform ?? ""] ?? "—" }}</dd>
              <dt>模型</dt><dd>{{ s.data.value.model ?? "—" }}<span v-if="s.data.value.prompt_version"> · prompt {{ s.data.value.prompt_version }}</span></dd>
            </dl>
            <div v-if="s.data.value.rag_refs.length" class="small">
              <div class="muted">引用的知识库片段</div>
              <ul class="refs"><li v-for="r in s.data.value.rag_refs" :key="String(r.chunk_id)">《{{ r.title }}》{{ r.heading ?? "" }}</li></ul>
            </div>
            <p v-else-if="s.data.value.body" class="muted small">生成时知识库里没有检索到相关资料</p>
          </div>
          <div v-if="s.data.value.images.length" class="card">
            <h2>配图</h2>
            <div v-for="img in s.data.value.images" :key="img.slot" class="img-slot">
              <div class="small"><b>配图 {{ img.slot }}</b>：{{ img.description }}</div>
              <img v-if="previews[img.slot]" :src="previews[img.slot]" :alt="img.description" />
              <div v-if="canWrite && s.data.value.editable" class="row small">
                <label class="link">{{ img.uploaded ? "换一张" : "上传图片" }}<input type="file" accept="image/jpeg,image/png,image/webp" hidden @change="upload(img.slot, $event)" /></label>
                <button v-if="img.uploaded" class="link danger" @click="removeImage(img.slot)">移除</button>
              </div>
            </div>
            <p class="muted small">jpg / png / webp，不超过 5 MB。导出 Word 时嵌进文档；复制到各平台时保留「此处插入配图」提示，请在平台编辑器里上传</p>
          </div>
        </div>

        <div class="side stack">
          <div v-if="s.data.value.body" class="card">
            <div class="spread"><h2>审核前检测</h2><button v-if="s.data.value.can_edit" :disabled="busy || checking" @click="recheck">{{ checking ? "检测中…" : "重新检测" }}</button></div>
            <CheckReport :report="s.data.value.check ?? null" :current="s.data.value.check_current" :running="checking" :checked-at="s.data.value.checked_at" />
          </div>
          <div v-if="s.data.value.reject_category && s.data.value.status === 'rejected'" class="card">
            <h2>打回原因</h2>
            <p><span class="tag">{{ REJECT.find(([k]) => k === s.data.value?.reject_category)?.[1] }}</span> {{ s.data.value.reject_reason ?? "" }}</p>
            <p class="muted small">{{ s.data.value.reviewed_by }} · {{ dateTime(s.data.value.reviewed_at) }}。改好后重新检测、再提交审核</p>
          </div>
          <div v-if="canWrite && s.data.value.editable && s.data.value.body" class="card">
            <h2>提交审核</h2>
            <p class="muted small">四项检测都跑完、且检测的就是当前这一稿才能提交；标红的项审核员会看到</p>
            <button class="primary" :disabled="busy || dirty || !s.data.value.check_current" @click="submit">提交审核</button>
          </div>
          <div v-if="s.data.value.can_review" class="card">
            <h2>审核</h2>
            <p v-if="!s.data.value.check_current" class="notice warn small">改过稿后要重新检测才能通过</p>
            <button class="primary" :disabled="busy || dirty || !s.data.value.check_current" @click="approve">通过</button>
            <div class="reject">
              <div class="small muted">打回必须选原因（原因分布会指向 prompt 该改哪里）</div>
              <div class="cats">
                <label v-for="[k, l] in REJECT" :key="k" class="small"><input v-model="rejectForm.category" type="radio" name="reject" :value="k" /> {{ l }}</label>
              </div>
              <textarea v-model="rejectForm.reason" rows="2" maxlength="1000" placeholder="具体说明（可选）" />
              <button class="danger" :disabled="busy" @click="reject">打回</button>
            </div>
          </div>
          <RouterLink v-if="!review && s.data.value.status === 'pending_review' && s.data.value.can_review" class="small" :to="{ name: 'article-review', params: route.params }">到审核台（三栏）→</RouterLink>
        </div>
      </div>
    </AsyncState>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
.crumb { margin: 0 0 4px; }
/* 编辑：左稿右栏（上下文在上、检测在下）；审核台：三栏——正文 / 上下文 / 检测与决定（F-09） */
.layout { display: grid; grid-template-columns: minmax(0, 2fr) minmax(260px, 1fr); gap: 12px; align-items: start; }
.layout > .main { grid-row: span 2; }
.layout.three { grid-template-columns: minmax(0, 1.6fr) minmax(220px, 0.8fr) minmax(260px, 1fr); }
.layout.three > .main { grid-row: auto; }
@media (max-width: 1100px) { .layout.three { grid-template-columns: minmax(0, 2fr) minmax(260px, 1fr); } .layout.three > .main { grid-row: span 2; } }
@media (max-width: 960px) { .layout, .layout.three { grid-template-columns: minmax(0, 1fr); } .layout > .main, .layout.three > .main { grid-row: auto; } }
.reject { border-top: 1px solid var(--grid); margin-top: 10px; padding-top: 8px; display: grid; gap: 6px; }
.reject textarea { width: 100%; box-sizing: border-box; }
.cats { display: flex; flex-wrap: wrap; gap: 4px 12px; }
.reject button { justify-self: start; }
.btn-link { padding: 6px 12px; border-radius: 6px; background: var(--accent); color: #fff; text-decoration: none; font-size: 14px; }
.title-input { width: 100%; box-sizing: border-box; font-size: 18px; font-weight: 600; margin-bottom: 6px; }
.alts { display: flex; flex-wrap: wrap; gap: 4px 12px; margin-bottom: 8px; }
.body-input { width: 100%; box-sizing: border-box; min-height: 520px; font: 14px/1.8 var(--font); margin-bottom: 8px; }
/* 预览的是粘进公众号后的样子：公众号正文是白底深字，暗色主题下也按白底显示 */
.preview { max-width: 680px; background: #ffffff; padding: 16px 20px; border-radius: 6px; border: 1px solid var(--grid); }
.ctx { display: grid; grid-template-columns: 64px minmax(0, 1fr); gap: 6px 8px; margin: 0 0 8px; }
.ctx dt { color: var(--muted); }
.ctx dd { margin: 0; }
.refs { margin: 4px 0 0; padding-left: 16px; }
.img-slot { border-top: 1px solid var(--grid); padding: 8px 0; display: grid; gap: 6px; }
.img-slot img { max-width: 100%; border-radius: 6px; }
label.link { cursor: pointer; color: var(--accent); }
</style>
