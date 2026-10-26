<script setup lang="ts">
// F-01 知识库文档：上传 / 链接 / 手填 → 抽取 → 切分 → 嵌入（后台任务），供文章生成检索（RAG）。
// 只收录网上可公开获取的资料：这是大模型路由不受境内外限制的前提（2026-10-10 决策）
import { computed, onBeforeUnmount, reactive, ref, watch } from "vue";
import { ApiError, api, unwrap } from "../api/client";
import AsyncState from "./AsyncState.vue";
import { useAsync } from "../lib/async";
import { useBrand } from "../lib/brand";
import { dateTime } from "../lib/format";
import { waitJob } from "../lib/jobs";

const props = withDefaults(defineProps<{ canEdit?: boolean }>(), { canEdit: true });
const { path } = useBrand();
const P = "/api/admin/workspaces/{workspace_id}/brands/{brand_id}" as const;
const docs = useAsync(() => unwrap(api.GET(`${P}/kb-documents`, { params: { path: path.value } })));
const error = ref("");
const busy = ref(false);
const source = ref<"upload" | "url" | "manual">("upload");
const form = reactive({ title: "", url: "", content: "" });
const file = ref<File | null>(null);
const fileInput = ref<HTMLInputElement | null>(null);

const STATUS: Record<string, [string, string]> = {
  pending: ["排队中", "var(--axis)"],
  processing: ["处理中", "var(--accent)"],
  ready: ["可用", "var(--good)"],
  failed: ["失败", "var(--critical)"],
};
const SOURCE: Record<string, string> = { upload: "上传", url: "链接", manual: "手填" };
const MODE: Record<string, string> = { vector: "向量检索", keyword: "关键词检索", empty: "暂无资料" };
const busyDocs = computed(() => (docs.data.value?.items ?? []).some((d) => d.status === "pending" || d.status === "processing"));
let timer: ReturnType<typeof setInterval> | undefined;
watch(busyDocs, (on) => {
  clearInterval(timer);
  if (on) timer = setInterval(() => void docs.reload(), 3000);
});
onBeforeUnmount(() => clearInterval(timer));

function onFile(ev: Event) {
  file.value = (ev.target as HTMLInputElement).files?.[0] ?? null;
}

async function submit() {
  busy.value = true;
  error.value = "";
  try {
    let created;
    if (source.value === "upload") {
      if (!file.value) throw new ApiError(400, "NO_FILE", "请选择文件");
      const f = file.value;
      const title = form.title.trim();
      created = await unwrap(api.POST(`${P}/kb-documents/upload`, {
        params: { path: path.value },
        body: { file: "", title: title || null },
        bodySerializer: () => {
          const fd = new FormData();
          fd.append("file", f);
          if (title) fd.append("title", title);
          return fd;
        },
      }));
    } else {
      created = await unwrap(api.POST(`${P}/kb-documents`, {
        params: { path: path.value },
        body: { source_type: source.value, title: form.title.trim() || null, url: source.value === "url" ? form.url.trim() : null, content: source.value === "manual" ? form.content : null },
      }));
    }
    Object.assign(form, { title: "", url: "", content: "" });
    file.value = null;
    if (fileInput.value) fileInput.value.value = "";
    await docs.reload();
    const job = await waitJob(created.task_id, { intervalMs: 1500 });
    if (job.status === "failed") error.value = `《${created.document.title}》处理失败：${job.error ?? ""}`;
    await docs.reload();
  } catch (e) {
    const dup = e instanceof ApiError && e.code === "DUPLICATE_DOCUMENT";
    error.value = e instanceof ApiError ? e.message + (dup ? "，不用重复添加" : "") : "提交失败";
  } finally {
    busy.value = false;
  }
}

async function reprocess(id: number) {
  error.value = "";
  try {
    await unwrap(api.POST(`${P}/kb-documents/{document_id}/reprocess`, { params: { path: { ...path.value, document_id: id } } }));
    await docs.reload();
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "操作失败";
  }
}
async function remove(id: number, title: string) {
  if (!confirm(`删除《${title}》？切块会一并删除，已生成的文章不受影响`)) return;
  try {
    await unwrap(api.DELETE(`${P}/kb-documents/{document_id}`, { params: { path: { ...path.value, document_id: id } } }));
    if (openId.value === id) openId.value = null;
    await docs.reload();
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "删除失败";
  }
}

// 切块预览
const openId = ref<number | null>(null);
const detail = useAsync(async () => (openId.value === null ? null : unwrap(api.GET(`${P}/kb-documents/{document_id}`, { params: { path: { ...path.value, document_id: openId.value } } }))), [openId]);
const toggle = (id: number) => (openId.value = openId.value === id ? null : id);

// 试检索：与文章生成同一套
const query = reactive({ q: "", keywords: "" });
const searching = ref(false);
type SearchOut = Awaited<ReturnType<typeof runSearch>>;
const result = ref<SearchOut | null>(null);
function runSearch() {
  return unwrap(api.GET(`${P}/kb-search`, { params: { path: path.value, query: { q: query.q, keywords: query.keywords || null } } }));
}
async function search() {
  searching.value = true;
  error.value = "";
  try {
    result.value = await runSearch();
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "检索失败";
  } finally {
    searching.value = false;
  }
}
const kb = (n: number) => (n >= 10000 ? `${(n / 10000).toFixed(1)} 万字` : `${n} 字`);
</script>

<template>
  <div class="stack">
    <div class="card">
      <div class="spread">
        <h2>知识库文档</h2>
        <span v-if="docs.data.value" class="muted small">
          {{ MODE[docs.data.value.search.mode] }}<template v-if="docs.data.value.search.mode !== 'empty'"> · {{ docs.data.value.search.embedded_chunks }}/{{ docs.data.value.search.chunks }} 个切块有向量</template>
        </span>
      </div>
      <p class="notice warn small"><b>只收录网上可公开获取的资料</b>（官网、产品页、公开报道、白皮书等）。合同、内部报价、客户名单等非公开资料不要放进来。</p>
      <p v-if="docs.data.value && !docs.data.value.search.embedding_model" class="muted small">未配置向量检索，文章生成按关键词匹配知识库（配置方法见《部署与运维方案》§9）</p>
      <p v-if="error" class="notice err small" role="alert">{{ error }}</p>

      <form v-if="props.canEdit" class="add stack" @submit.prevent="submit">
        <div class="tabs" role="tablist">
          <button v-for="(label, k) in SOURCE" :key="k" type="button" role="tab" :aria-selected="source === k" :class="{ on: source === k }" @click="source = k as typeof source">{{ label }}</button>
        </div>
        <div v-if="source === 'upload'" class="row">
          <input ref="fileInput" type="file" :accept="docs.data.value?.allowed_extensions.join(',') ?? '.txt,.md,.docx,.pdf'" aria-label="选择文件" @change="onFile" />
          <span class="muted small">txt、md、docx、pdf，单个不超过 {{ docs.data.value?.max_upload_mb ?? 10 }} MB；扫描版 PDF 抽不出文字</span>
        </div>
        <input v-if="source === 'url'" v-model="form.url" type="url" placeholder="https://…（网页地址；PDF 请下载后上传）" required maxlength="2000" />
        <input v-model="form.title" :placeholder="source === 'manual' ? '标题' : '标题（可选，默认用文件名或网页标题）'" :required="source === 'manual'" maxlength="200" />
        <textarea v-if="source === 'manual'" v-model="form.content" rows="6" placeholder="粘贴资料正文，可用 # 标题分节" required />
        <div><button class="primary" :disabled="busy">{{ busy ? "处理中…" : "加入知识库" }}</button></div>
      </form>

      <AsyncState :s="docs" :empty="!docs.data.value?.items.length" empty-text="还没有文档。文章生成会从这里检索事实与数字，没有资料时模型只能写通用内容">
        <div class="table-wrap">
          <table class="data">
            <thead><tr><th>文档</th><th>来源</th><th>状态</th><th class="r">字数</th><th class="r">切块</th><th>更新</th><th></th></tr></thead>
            <tbody>
              <template v-for="d in docs.data.value?.items ?? []" :key="d.id">
                <tr>
                  <td class="title-cell">
                    <button class="link" :aria-expanded="openId === d.id" @click="toggle(d.id)">{{ d.title }}</button>
                    <div v-if="d.url && d.url !== d.title" class="muted small ellipsis">{{ d.url }}</div>
                    <div v-if="d.error" class="small" :class="d.status === 'failed' ? 'err-text' : 'muted'">{{ d.error }}</div>
                  </td>
                  <td>{{ SOURCE[d.source_type ?? ""] ?? "—" }}</td>
                  <td class="nowrap"><span class="dot" :style="{ background: STATUS[d.status]?.[1] }" /> {{ STATUS[d.status]?.[0] ?? d.status }}</td>
                  <td class="r num">{{ d.chars ? kb(d.chars) : "—" }}</td>
                  <td class="r num">{{ d.chunk_count }}</td>
                  <td class="num small nowrap">{{ dateTime(d.updated_at) }}</td>
                  <td class="r nowrap acts">
                    <template v-if="props.canEdit">
                      <button class="link" :disabled="d.status === 'pending' || d.status === 'processing'" @click="reprocess(d.id)">重新处理</button>
                      <button class="link danger" @click="remove(d.id, d.title)">删除</button>
                    </template>
                  </td>
                </tr>
                <tr v-if="openId === d.id" class="detail">
                  <td colspan="7">
                    <AsyncState :s="detail" :empty="!detail.data.value?.chunks.length" empty-text="还没有切块" :rows="2">
                      <ol class="chunks">
                        <li v-for="c in detail.data.value?.chunks ?? []" :key="c.index">
                          <div class="muted small">#{{ c.index + 1 }} · {{ c.heading ?? "（无标题）" }} · {{ c.token_count }} token<span v-if="!c.embedded"> · 无向量</span></div>
                          <div class="chunk">{{ c.content }}</div>
                        </li>
                      </ol>
                    </AsyncState>
                  </td>
                </tr>
              </template>
            </tbody>
          </table>
        </div>
      </AsyncState>
    </div>

    <div class="card">
      <h2>试检索</h2>
      <p class="muted small">与文章生成用同一套检索：输入一个目标问题，看知识库能给出哪些片段</p>
      <form class="row" @submit.prevent="search">
        <input v-model="query.q" placeholder="目标问题，如：健身新手蛋白粉怎么选" required maxlength="500" class="grow" />
        <input v-model="query.keywords" placeholder="目标词（可选，逗号分隔）" maxlength="500" />
        <button :disabled="searching">{{ searching ? "检索中…" : "检索" }}</button>
      </form>
      <div v-if="result" style="margin-top: 10px">
        <p class="muted small">{{ MODE[result.mode] }}<template v-if="result.note"> · {{ result.note }}</template></p>
        <p v-if="result.mode !== 'empty' && !result.hits.length" class="muted">没有匹配的片段</p>
        <ol class="chunks">
          <li v-for="h in result.hits" :key="h.chunk_id">
            <div class="muted small">《{{ h.title }}》{{ h.heading ?? "" }} · 相关度 {{ h.score.toFixed(2) }}</div>
            <div class="chunk">{{ h.content }}</div>
          </li>
        </ol>
      </div>
    </div>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
.nowrap { white-space: nowrap; }
.grow { flex: 1 1 240px; min-width: 0; }
.add { margin: 12px 0; }
.add .tabs { margin-bottom: 0; }
.add textarea, .add input:not([type="file"]) { width: 100%; box-sizing: border-box; }
.acts button + button { margin-left: 12px; }
.title-cell { max-width: 360px; }
.ellipsis { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.err-text { color: var(--critical); }
.detail td { background: var(--surface-2); }
.chunks { list-style: none; padding: 0; margin: 0; display: grid; gap: 8px; max-height: 420px; overflow: auto; }
.chunk { white-space: pre-wrap; line-height: 1.6; font-size: 13px; }
</style>
