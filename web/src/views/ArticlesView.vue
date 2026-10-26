<script setup lang="ts">
// 文章：已经生成过正文的稿子（没生成的内容任务在「内容任务」里）。手动新建：选一个目标问题或填目标词，直接生成。
// 「按效果」（F-16）：只列已发布的，近 30 天被引次数 → 带来的提及变化（扣除对照组）→ 收录滞后期，找出真正有用的写法
import { computed, reactive, ref } from "vue";
import { RouterLink, useRouter } from "vue-router";
import { ApiError, api, unwrap } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import { useAsync } from "../lib/async";
import { useBrand } from "../lib/brand";
import { QUADRANT_LABEL, dateTime } from "../lib/format";
import { canCreateTasks } from "../lib/session";
import { ARTICLE_STATUS, PUBLISH_PLATFORM } from "../lib/content";

const STATUS = ARTICLE_STATUS;
const PLATFORM = PUBLISH_PLATFORM;
const FILTERS: [string, string][] = [["", "全部"], ["draft,rejected", "草稿与被打回"], ["pending_review", "待审核"], ["approved,scheduled", "待发布"], ["published", "已发布"], ["effect", "按效果（已发布）"]];
const QUAD_COLOR: Record<string, string> = { ideal: "var(--series-1)", cited_no_brand: "var(--series-2)", found_not_cited: "var(--series-3)", not_found: "var(--series-4)" };
const CONFIDENCE: Record<string, string> = { high: "置信度高", medium: "置信度中", low: "置信度低" };
const signed = (v: number) => `${v > 0 ? "+" : ""}${v.toFixed(1)} 个百分点`;

const { path, ws } = useBrand();
const router = useRouter();
const filter = ref("");
const byEffect = computed(() => filter.value === "effect");
const s = useAsync(
  () =>
    unwrap(api.GET("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/articles", {
      params: { path: path.value, query: byEffect.value ? { sort: "effect" } : { status: filter.value || null } },
    })),
  [filter],
);
const questions = useAsync(() => unwrap(api.GET("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/questions", { params: { path: path.value, query: { page_size: 200 } } })));
const canWrite = computed(() => canCreateTasks(ws.value));
const open = ref(false);
const form = reactive({ question_id: 0, keywords: "", platform: "", words: 1500 });
const busy = ref(false);
const error = ref("");

async function create() {
  busy.value = true;
  error.value = "";
  try {
    const keywords = form.keywords.split(/[,，、\s]+/).map((x) => x.trim()).filter(Boolean);
    const r = await unwrap(api.POST("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/articles/generate", {
      params: { path: path.value },
      body: { question_id: form.question_id || null, keywords, platform: (form.platform || null) as "zhihu" | null, word_count: form.words },
    }));
    await router.push({ name: "article", params: { ...router.currentRoute.value.params, id: r.article_id } });
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "提交失败";
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <div>
    <div class="page-head spread">
      <div><h1>文章</h1><p class="sub">生成过正文的稿子。从诊断来的待写任务在「内容任务」里，生成后出现在这里</p></div>
      <button v-if="canWrite" class="primary" @click="open = !open">{{ open ? "收起" : "手动新建" }}</button>
    </div>
    <form v-if="open" class="card form-grid new" @submit.prevent="create">
      <select v-model.number="form.question_id" aria-label="目标问题">
        <option :value="0">目标问题（可选）</option>
        <option v-for="q in questions.data.value?.items ?? []" :key="q.id" :value="q.id">{{ q.text }}</option>
      </select>
      <input v-model="form.keywords" placeholder="目标词，逗号分隔（没选问题时必填）" />
      <select v-model="form.platform" aria-label="发布平台"><option value="">平台（可选）</option><option v-for="(l, k) in PLATFORM" :key="k" :value="k">{{ l }}</option></select>
      <select v-model.number="form.words" aria-label="目标字数"><option v-for="n in [800, 1200, 1500, 2000, 3000]" :key="n" :value="n">{{ n }} 字</option></select>
      <button class="primary" :disabled="busy">{{ busy ? "提交中…" : "生成" }}</button>
      <p v-if="error" class="notice err small" role="alert">{{ error }}</p>
    </form>
    <div class="tabs" role="tablist">
      <button v-for="[k, l] in FILTERS" :key="k" role="tab" :aria-selected="filter === k" :class="{ on: filter === k }" @click="filter = k">{{ l }}</button>
    </div>
    <AsyncState :s="s" :empty="!s.data.value?.length" :empty-text="byEffect ? '还没有已发布的文章：发布页回填链接后出现在这里' : '还没有文章。到「内容任务」里生成，或手动新建'">
      <div v-if="byEffect" class="card table-wrap">
        <p class="muted small">近 30 天。被引用次数多的在前，其次是带来的提及变化（发文前 7 天 vs 后 14 天、扣除对照组），再次是收录滞后期；一篇发到多个账号时被引次数相加</p>
        <table class="data">
          <thead><tr><th>标题</th><th>发布</th><th class="r">被引 / 被搜到</th><th class="r">带来的提及变化</th><th class="r">收录滞后期</th><th>到过的最好象限</th><th>模型 / prompt</th></tr></thead>
          <tbody>
            <tr v-for="a in s.data.value ?? []" :key="a.id">
              <td class="t"><RouterLink :to="{ name: 'article', params: { ...$route.params, id: a.id } }">{{ a.title }}</RouterLink><span v-if="(a.effect?.urls ?? 0) > 1" class="muted small"> · {{ a.effect?.urls }} 个链接</span></td>
              <td class="num small nowrap">{{ a.effect?.published ?? "—" }}</td>
              <td class="r num">{{ a.effect?.cited ?? 0 }}<span class="muted"> / {{ a.effect?.referenced ?? 0 }}</span></td>
              <td class="r small nowrap">
                <template v-if="a.effect?.net_change_pp != null"><span class="num">{{ signed(a.effect.net_change_pp) }}</span><div class="muted">{{ CONFIDENCE[a.effect.confidence ?? ""] ?? "" }}</div></template>
                <span v-else class="muted" :title="a.effect?.confidence ? CONFIDENCE[a.effect.confidence] : ''">数据不足</span>
              </td>
              <td class="r small nowrap">{{ a.effect?.days_to_cited != null ? `${a.effect.days_to_cited} 天` : "还没被引用" }}</td>
              <td class="small nowrap"><span class="dot" :style="{ background: QUAD_COLOR[a.effect?.quadrant ?? 'not_found'] }" /> {{ QUADRANT_LABEL[a.effect?.quadrant ?? "not_found"] }}</td>
              <td class="small nowrap">{{ a.model?.split("/")[1] ?? "—" }}<span v-if="a.prompt_version" class="muted"> · {{ a.prompt_version }}</span></td>
            </tr>
          </tbody>
        </table>
      </div>
      <div v-else class="card table-wrap">
        <table class="data">
          <thead><tr><th>标题</th><th>状态</th><th>平台</th><th>目标问题</th><th class="r">字数</th><th>模型 / prompt</th><th>更新</th></tr></thead>
          <tbody>
            <tr v-for="a in s.data.value ?? []" :key="a.id">
              <td class="t"><RouterLink :to="{ name: 'article', params: { ...$route.params, id: a.id } }">{{ a.title }}</RouterLink></td>
              <td class="nowrap"><span class="tag">{{ STATUS[a.status] ?? a.status }}</span></td>
              <td class="nowrap">{{ PLATFORM[a.target_platform ?? ""] ?? "—" }}</td>
              <td class="small">{{ a.target_question ?? "—" }}</td>
              <td class="r num">{{ a.chars }}</td>
              <td class="small nowrap">{{ a.model?.split("/")[1] ?? "—" }}<span v-if="a.prompt_version" class="muted"> · {{ a.prompt_version }}</span></td>
              <td class="num small nowrap">{{ dateTime(a.updated_at) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </AsyncState>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
.nowrap { white-space: nowrap; }
.new { margin-bottom: 12px; }
.t { min-width: 200px; }
</style>
