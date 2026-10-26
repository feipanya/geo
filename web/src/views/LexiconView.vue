<script setup lang="ts">
// 核心词与语义扩展（《管理端功能设计》§3.3，F-03）：核心词显示衍生问题数与待处理候选数；
// 「扩展」调用大模型把核心词扩成真人会问的问题，结果进候选池（入池前已去重），人工勾选才进监测
import { computed, reactive, ref } from "vue";
import { RouterLink } from "vue-router";
import { ApiError, api, unwrap } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import { useAsync } from "../lib/async";
import { useBrand } from "../lib/brand";
import { waitJob } from "../lib/jobs";
import { canEditKnowledge } from "../lib/session";

type Category = "brand_core" | "scene_pain" | "competitor_compare" | "category_industry";
const CATEGORY: Record<Category, string> = { brand_core: "品牌核心词", scene_pain: "场景痛点词", competitor_compare: "竞品对比词", category_industry: "品类行业词" };
// 四类核心词用已校验的分类色（固定顺序，不用状态色）；颜色只是辅助，旁边始终有分类文字
const COLOR: Record<Category, string> = { brand_core: "var(--series-1)", scene_pain: "var(--series-2)", competitor_compare: "var(--series-3)", category_industry: "var(--series-4)" };

const { path } = useBrand();
const P = "/api/admin/workspaces/{workspace_id}/brands/{brand_id}" as const;
const s = useAsync(() => unwrap(api.GET(`${P}/keywords`, { params: { path: path.value } })));
const editable = computed(() => canEditKnowledge(path.value.workspace_id));
const error = ref("");
const info = ref("");
const busy = ref(0);
const form = reactive({ term: "", category: "" as "" | Category });
const counts = reactive<Record<number, number>>({});
const q = ref("");
const items = computed(() => (s.data.value ?? []).filter((k) => !q.value || k.term.includes(q.value.trim())));

async function run(fn: () => Promise<unknown>, done?: string) {
  error.value = "";
  info.value = "";
  try {
    await fn();
    if (done) info.value = done;
    await s.reload();
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "操作失败";
  }
}
const add = () => run(() => unwrap(api.POST(`${P}/keywords`, { params: { path: path.value }, body: { term: form.term, category: form.category || null, heat: null, is_brand_word: false } })).then(() => (form.term = "")));
const setCategory = (id: number, category: string) => run(() => unwrap(api.PATCH(`${P}/keywords/{keyword_id}`, { params: { path: { ...path.value, keyword_id: id } }, body: { category: (category || null) as Category | null } })));
const remove = (id: number, term: string) => confirm(`删除核心词「${term}」？挂在它下面的问题不删，只是不再归到这个词`) && run(() => unwrap(api.DELETE(`${P}/keywords/{keyword_id}`, { params: { path: { ...path.value, keyword_id: id } } })));

async function expand(id: number, term: string) {
  const count = counts[id] ?? 10;
  busy.value = id;
  error.value = "";
  info.value = "";
  try {
    const { task_id } = await unwrap(api.POST(`${P}/keywords/{keyword_id}/expand`, { params: { path: { ...path.value, keyword_id: id } }, body: { count } }));
    const job = await waitJob(task_id, { intervalMs: 2000 });
    if (job.status !== "succeeded") error.value = `「${term}」扩展没有完成：${job.error ?? ""}`;
    else {
      const r = job.result as { created: number; duplicates: number; dropped: number };
      info.value = `「${term}」扩出 ${r.created} 个候选问题${r.duplicates ? `，与已有问题重复丢弃 ${r.duplicates} 个` : ""}${r.dropped ? `，不合格丢弃 ${r.dropped} 个` : ""}`;
    }
    await s.reload();
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "提交失败";
  } finally {
    busy.value = 0;
  }
}
</script>

<template>
  <div>
    <div class="page-head"><h1>核心词与扩展</h1><p class="sub">核心词扩成真人会向 AI 提的问题，进候选池等你勾选；扩出来直接监测等于直接花钱</p></div>
    <p v-if="error" class="notice err" role="alert">{{ error }}</p>
    <p v-if="info" class="notice">{{ info }} <RouterLink :to="{ name: 'candidates', params: $route.params, query: { origin: 'expand' } }">去候选问题池 →</RouterLink></p>
    <div class="card">
      <div class="spread">
        <form v-if="editable" class="row" @submit.prevent="add">
          <input v-model="form.term" placeholder="新核心词，如：新手蛋白粉" required maxlength="50" />
          <select v-model="form.category" aria-label="分类"><option value="">分类（可选）</option><option v-for="(l, k) in CATEGORY" :key="k" :value="k">{{ l }}</option></select>
          <button>添加</button>
        </form>
        <div class="row">
          <input v-model="q" placeholder="搜索核心词" aria-label="搜索核心词" />
          <RouterLink :to="{ name: 'direction', params: $route.params }" class="small">从方向分析选词 →</RouterLink>
        </div>
      </div>
      <AsyncState :s="s" :empty="!items.length" :empty-text="q ? '没有匹配的核心词' : '词库还是空的：先做一次方向分析，或手动添加核心词'">
        <div class="table-wrap" style="margin-top: 10px">
          <table class="data">
            <thead><tr><th>核心词</th><th>分类</th><th class="r">衍生问题</th><th class="r">待处理候选</th><th v-if="editable">扩展</th><th v-if="editable" /></tr></thead>
            <tbody>
              <tr v-for="k in items" :key="k.id">
                <td><span class="dot" :style="{ background: k.category ? COLOR[k.category as Category] : 'var(--grid)' }" /> <b>{{ k.term }}</b><span v-if="k.is_brand_word" class="tag" style="margin-left: 6px">品牌词</span></td>
                <td>
                  <select v-if="editable" :value="k.category ?? ''" aria-label="改分类" @change="setCategory(k.id, ($event.target as HTMLSelectElement).value)">
                    <option value="">未分类</option><option v-for="(l, c) in CATEGORY" :key="c" :value="c">{{ l }}</option>
                  </select>
                  <span v-else>{{ k.category ? CATEGORY[k.category as Category] : "—" }}</span>
                </td>
                <td class="r num">{{ k.question_count }}</td>
                <td class="r num">
                  <RouterLink v-if="k.pending_candidates" :to="{ name: 'candidates', params: $route.params, query: { keyword_id: k.id } }">{{ k.pending_candidates }}</RouterLink>
                  <span v-else class="muted">0</span>
                </td>
                <td v-if="editable" class="nowrap">
                  <select v-model.number="counts[k.id]" aria-label="扩几个"><option :value="undefined">10 个</option><option v-for="n in [5, 20, 30]" :key="n" :value="n">{{ n }} 个</option></select>
                  <button :disabled="busy !== 0" @click="expand(k.id, k.term)">{{ busy === k.id ? "扩展中…" : "扩展" }}</button>
                </td>
                <td v-if="editable" class="r"><button class="link danger" @click="remove(k.id, k.term)">删除</button></td>
              </tr>
            </tbody>
          </table>
        </div>
      </AsyncState>
    </div>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
.nowrap { white-space: nowrap; }
.nowrap select { margin-right: 6px; }
</style>
