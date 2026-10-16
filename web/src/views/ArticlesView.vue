<script setup lang="ts">
// 文章：已经生成过正文的稿子（没生成的内容任务在「内容任务」里）。按效果排序随文章库（F-16）上线。
// 手动新建：选一个目标问题或填目标词，直接生成
import { computed, reactive, ref } from "vue";
import { RouterLink, useRouter } from "vue-router";
import { ApiError, api, unwrap } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import { useAsync } from "../lib/async";
import { useBrand } from "../lib/brand";
import { dateTime } from "../lib/format";
import { canCreateTasks } from "../lib/session";

const STATUS: Record<string, string> = { draft: "草稿", pending_review: "待审核", approved: "审核通过", rejected: "被打回", scheduled: "已排期", publishing: "发布中", published: "已发布", failed: "发布失败" };
const PLATFORM: Record<string, string> = { wechat_mp: "公众号", zhihu: "知乎", baijiahao: "百家号", toutiao: "头条", official_site: "官网", bilibili: "B 站专栏", other: "其他" };
const FILTERS: [string, string][] = [["", "全部"], ["draft,rejected", "草稿与被打回"], ["pending_review", "待审核"], ["approved,scheduled", "待发布"], ["published", "已发布"]];

const { path, ws } = useBrand();
const router = useRouter();
const filter = ref("");
const s = useAsync(() => unwrap(api.GET("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/articles", { params: { path: path.value, query: { status: filter.value || null } } })), [filter]);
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
    <AsyncState :s="s" :empty="!s.data.value?.length" empty-text="还没有文章。到「内容任务」里生成，或手动新建">
      <div class="card table-wrap">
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
