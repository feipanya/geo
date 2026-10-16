<script setup lang="ts">
// F-02 客户方向分析：扩词之前先想清楚卖给谁、解决什么场景。联网搜索核实公开信息，每次分析存一个新版本；
// 每个客群 / 场景给出核心词，勾选后一键转进词库（已在词库的跳过），再到「核心词与扩展」里扩成问题
import { computed, reactive, ref, watch } from "vue";
import { RouterLink } from "vue-router";
import { ApiError, api, unwrap } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import { useAsync } from "../lib/async";
import { useBrand } from "../lib/brand";
import { dateTime } from "../lib/format";
import { waitJob } from "../lib/jobs";
import { canEditKnowledge } from "../lib/session";

const { path } = useBrand();
const P = "/api/admin/workspaces/{workspace_id}/brands/{brand_id}" as const;
const analysisId = ref<number | null>(null);
const s = useAsync(() => unwrap(api.GET(`${P}/direction`, { params: { path: path.value, query: { analysis_id: analysisId.value } } })), [analysisId]);
const editable = computed(() => canEditKnowledge(path.value.workspace_id));
const running = ref(false);
const error = ref("");
const info = ref("");
type Category = "brand_core" | "scene_pain" | "competitor_compare" | "category_industry";
const picked = reactive(new Map<string, Category>());
const existing = computed(() => new Set(s.data.value?.existing_keywords ?? []));
const a = computed(() => s.data.value?.analysis ?? null);
watch(a, () => picked.clear());

const PRIORITY: Record<string, string> = { high: "高", medium: "中", low: "低" };
const CATEGORY: Record<Category, string> = { brand_core: "品牌核心词", scene_pain: "场景痛点词", competitor_compare: "竞品对比词", category_industry: "品类行业词" };

function toggle(term: string, category: Category) {
  if (existing.value.has(term)) return;
  if (picked.has(term)) picked.delete(term);
  else picked.set(term, category);
}

async function analyze() {
  if (!confirm("开始一次方向分析？会调用大模型并联网搜索（每次最多 5 次），产生少量费用，约需 1–3 分钟。")) return;
  running.value = true;
  error.value = "";
  info.value = "";
  try {
    const { task_id } = await unwrap(api.POST(`${P}/direction/analyze`, { params: { path: path.value } }));
    const job = await waitJob(task_id, { intervalMs: 3000, timeoutMs: 600_000 });
    if (job.status === "failed" || job.status === "timeout") error.value = `分析没有完成：${job.error ?? ""}`;
    analysisId.value = null;
    await s.reload();
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "提交失败";
  } finally {
    running.value = false;
  }
}

async function addKeywords() {
  error.value = "";
  info.value = "";
  try {
    const r = await unwrap(api.POST(`${P}/direction/to-keywords`, { params: { path: path.value }, body: { keywords: [...picked].map(([term, category]) => ({ term, category })) } }));
    info.value = `加入词库 ${r.created.length} 个${r.skipped.length ? `，已在词库跳过 ${r.skipped.length} 个` : ""}`;
    picked.clear();
    await s.reload();
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "加入失败";
  }
}
const host = (url: string) => {
  try {
    return new URL(url).hostname;
  } catch {
    return url;
  }
};
</script>

<template>
  <div>
    <div class="page-head spread">
      <div><h1>方向分析</h1><p class="sub">客群、应用场景与业务方向的优先级。每个客群的「典型提问方式」就是扩词的直接输入</p></div>
      <div class="row">
        <select v-if="s.data.value?.versions.length" :value="a?.id ?? ''" aria-label="历史版本" @change="analysisId = Number(($event.target as HTMLSelectElement).value) || null">
          <option v-for="(v, i) in s.data.value.versions" :key="v.id" :value="v.id">{{ i === 0 ? "最新 · " : "" }}{{ dateTime(v.created_at) }}</option>
        </select>
        <button v-if="editable" class="primary" :disabled="running" @click="analyze">{{ running ? "分析中…" : a ? "重新分析" : "开始分析" }}</button>
      </div>
    </div>
    <p v-if="error" class="notice err" role="alert">{{ error }}</p>
    <p v-if="info" class="notice">{{ info }} <RouterLink :to="{ name: 'lexicon', params: $route.params }">去核心词与扩展 →</RouterLink></p>

    <AsyncState :s="s" :empty="!a" empty-text="还没有分析过。建议先在「客户知识库」里补齐品牌资料，分析会参考它">
      <template v-if="a">
        <p class="muted small">
          {{ a.model }} · prompt {{ a.prompt_version }} · {{ a.search_count ? `联网搜索 ${a.search_count} 次` : "未联网（路由的模型不支持联网搜索）" }}
        </p>
        <div v-if="editable && picked.size" class="pick-bar card row">
          <span>已选 <b class="num">{{ picked.size }}</b> 个核心词</span>
          <button class="primary" @click="addKeywords">加入词库</button>
          <button class="link" @click="picked.clear()">清空</button>
        </div>

        <h2 class="sec">客群</h2>
        <div class="grid grid-2">
          <div v-for="au in a.audiences" :key="au.name" class="card">
            <h3>{{ au.name }}</h3>
            <p class="small">{{ au.profile }}</p>
            <p v-if="au.concerns.length" class="small"><span class="muted">关注：</span>{{ au.concerns.join("、") }}</p>
            <div class="small muted">典型提问</div>
            <ul class="qs"><li v-for="q in au.typical_questions" :key="q">{{ q }}</li></ul>
            <div class="terms">
              <button v-for="t in au.keywords" :key="t" type="button" class="chip" :class="{ on: picked.has(t), had: existing.has(t) }" :disabled="!editable || existing.has(t)" :aria-pressed="picked.has(t)" :title="existing.has(t) ? '已在词库' : '点选加入词库'" @click="toggle(t, 'scene_pain')">
                {{ t }}<span v-if="existing.has(t)" class="muted"> · 已在词库</span>
              </button>
            </div>
          </div>
        </div>

        <h2 class="sec">应用场景</h2>
        <div class="card table-wrap">
          <table class="data">
            <thead><tr><th>场景</th><th>说明</th><th>优先级</th><th>核心词</th></tr></thead>
            <tbody>
              <tr v-for="sc in a.scenarios" :key="sc.name">
                <td class="nowrap"><b>{{ sc.name }}</b></td>
                <td class="small">{{ sc.description }}</td>
                <td>{{ PRIORITY[sc.priority] ?? sc.priority }}</td>
                <td>
                  <div class="terms">
                    <button v-for="t in sc.keywords" :key="t" type="button" class="chip" :class="{ on: picked.has(t), had: existing.has(t) }" :disabled="!editable || existing.has(t)" :aria-pressed="picked.has(t)" @click="toggle(t, 'scene_pain')">{{ t }}</button>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <div class="grid grid-2" style="margin-top: 12px">
          <div class="card">
            <h2>业务方向优先级</h2>
            <ol class="dirs"><li v-for="d in a.directions" :key="d.name"><b>{{ d.name }}</b><div class="small muted">{{ d.reason }}</div></li></ol>
          </div>
          <div class="card">
            <h2>联网依据</h2>
            <p v-if="!a.evidence.length" class="muted small">没有引用外部来源</p>
            <ul class="ev"><li v-for="(e, i) in a.evidence" :key="i" class="small">{{ e.claim }} <a :href="e.url" target="_blank" rel="noopener noreferrer nofollow">{{ host(e.url) }}</a></li></ul>
          </div>
        </div>
        <p class="muted small">点选的核心词默认归为「{{ CATEGORY.scene_pain }}」，加入后可在「核心词与扩展」里改分类</p>
      </template>
    </AsyncState>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
.nowrap { white-space: nowrap; }
.sec { margin: 16px 0 8px; font-size: 15px; }
h3 { margin: 0 0 6px; font-size: 14px; }
.qs { margin: 4px 0 8px; padding-left: 18px; font-size: 13px; line-height: 1.7; }
.terms { display: flex; flex-wrap: wrap; gap: 6px; }
.chip { font-size: 12px; padding: 2px 10px; border-radius: 999px; border: 1px solid var(--border); background: var(--surface-2); color: var(--ink-2); }
.chip.on { border-color: var(--accent); color: var(--ink); background: var(--accent-wash); }
.chip.had { opacity: 0.7; cursor: default; }
.pick-bar { position: sticky; top: 64px; z-index: 5; margin: 8px 0; }
.dirs { margin: 0; padding-left: 20px; display: grid; gap: 8px; }
.ev { margin: 0; padding-left: 16px; display: grid; gap: 6px; }
.ev a { white-space: nowrap; }
</style>
