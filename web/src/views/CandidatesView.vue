<script setup lang="ts">
// 候选问题池：两个来源——平台推荐追问（B-20，真实用户路径，比大模型编的准）与语义扩展（F-03）。
// 人工采纳后才进正式问题库并开始监测；层级默认用分类建议，没有建议用长尾（先低频跑，有价值再升层）。
// 与正式库里已有问题相近的会标出来（F-04），采纳前就能看到是不是重复
import { computed, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { ApiError, api, unwrap } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import { useAsync } from "../lib/async";
import { useBrand } from "../lib/brand";
import { TIER_LABEL, dateTime } from "../lib/format";
import { waitJob } from "../lib/jobs";
import { usePlatformNames } from "../lib/platforms";

type Status = "pending" | "adopted" | "rejected";
type Tier = "core" | "important" | "longtail" | "control";
const CATEGORY: Record<string, string> = { brand_core: "品牌核心", scene_pain: "场景痛点", competitor_compare: "竞品对比", category_industry: "品类行业" };
const P = "/api/admin/workspaces/{workspace_id}/brands/{brand_id}/question-candidates" as const;

const { path } = useBrand();
const route = useRoute();
const router = useRouter();
const platformName = usePlatformNames();
const status = ref<Status>("pending");
const origin = computed(() => (route.query.origin === "expand" || route.query.origin === "recommended" ? route.query.origin : null));
const keywordId = computed(() => (route.query.keyword_id ? Number(route.query.keyword_id) || null : null));
const setQuery = (patch: Record<string, string | undefined>) => router.replace({ query: { ...route.query, ...patch } });
const s = useAsync(
  () => unwrap(api.GET(P, { params: { path: path.value, query: { status: status.value, origin: origin.value, keyword_id: keywordId.value, page_size: 200 } } })),
  [status, origin, keywordId],
);
const selected = ref(new Set<number>());
watch(() => s.data.value, () => (selected.value = new Set()));
const tierOf = ref<Record<number, Tier | undefined>>({});
const batchTier = ref<Tier | "">("");
const busy = ref(false);
const error = ref("");
const info = ref("");
const items = computed(() => s.data.value?.items ?? []);
const allOn = computed(() => items.value.length > 0 && items.value.every((c) => selected.value.has(c.id)));
function toggleAll() {
  selected.value = allOn.value ? new Set() : new Set(items.value.map((c) => c.id));
}
function toggle(id: number) {
  const next = new Set(selected.value);
  if (next.has(id)) next.delete(id);
  else next.add(id);
  selected.value = next;
}

async function run(fn: () => Promise<string | void>) {
  busy.value = true;
  error.value = "";
  info.value = "";
  try {
    info.value = (await fn()) ?? "";
    await s.reload();
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "操作失败";
  } finally {
    busy.value = false;
  }
}
const adopt = (id: number) => run(async () => void (await unwrap(api.POST(`${P}/{candidate_id}/adopt`, { params: { path: { ...path.value, candidate_id: id } }, body: { tier: tierOf.value[id] ?? null } }))));
const reject = (id: number) => run(async () => void (await unwrap(api.POST(`${P}/{candidate_id}/reject`, { params: { path: { ...path.value, candidate_id: id } } }))));
const adoptBatch = () =>
  run(async () => {
    const r = await unwrap(api.POST(`${P}/adopt-batch`, { params: { path: path.value }, body: { ids: [...selected.value], tier: batchTier.value || null } }));
    return `采纳 ${r.done} 条${r.skipped.length ? `，${r.skipped.length} 条已处理过或正式库里已有相同问题，跳过` : ""}`;
  });
const rejectBatch = () =>
  run(async () => {
    const r = await unwrap(api.POST(`${P}/reject-batch`, { params: { path: path.value }, body: { ids: [...selected.value] } }));
    return `拒绝 ${r.done} 条`;
  });
const classify = () =>
  run(async () => {
    const { task_id } = await unwrap(api.POST(`${P}/classify`, { params: { path: path.value } }));
    const job = await waitJob(task_id, { intervalMs: 2000 });
    if (job.status !== "succeeded") throw new ApiError(500, "JOB_FAILED", `分类没有完成：${job.error ?? ""}`);
    const r = job.result as { classified: number; failed_batches: number };
    return `给 ${r.classified} 条候选打了分类与层级建议${r.failed_batches ? `（${r.failed_batches} 批失败，可再点一次）` : ""}`;
  });
const TABS: [Status, string][] = [["pending", "待处理"], ["adopted", "已采纳"], ["rejected", "已拒绝"]];
const ORIGINS: [string | undefined, string][] = [[undefined, "全部来源"], ["recommended", "平台推荐追问"], ["expand", "语义扩展"]];
</script>

<template>
  <div>
    <div class="page-head"><h1>候选问题池</h1><p class="sub">平台推荐的追问与语义扩展出来的问题。采纳后进入正式问题库并开始监测</p></div>
    <div class="tabs" role="tablist">
      <button v-for="[k, label] in TABS" :key="k" role="tab" :aria-selected="status === k" :class="{ on: status === k }" @click="status = k">
        {{ label }}<span v-if="s.data.value" class="muted count">{{ s.data.value.counts[k] }}</span>
      </button>
    </div>
    <div class="row filters">
      <select :value="origin ?? ''" aria-label="来源" @change="setQuery({ origin: ($event.target as HTMLSelectElement).value || undefined })">
        <option v-for="[v, l] in ORIGINS" :key="l" :value="v ?? ''">{{ l }}</option>
      </select>
      <span v-if="keywordId && items[0]?.keyword" class="tag">核心词：{{ items[0].keyword }} <button class="link" aria-label="清除核心词筛选" @click="setQuery({ keyword_id: undefined })">×</button></span>
      <button v-if="status === 'pending' && s.data.value?.unclassified" :disabled="busy" @click="classify">给全部 {{ s.data.value.unclassified }} 条待处理候选打分类建议</button>
    </div>
    <p v-if="error" class="notice err" role="alert">{{ error }}</p>
    <p v-if="info" class="notice">{{ info }}</p>
    <div v-if="status === 'pending' && selected.size" class="card row batch">
      <span>已选 <b class="num">{{ selected.size }}</b> 条</span>
      <select v-model="batchTier" aria-label="批量采纳到哪一层"><option value="">按各自的建议层级</option><option v-for="t in ['core', 'important', 'longtail', 'control'] as const" :key="t" :value="t">全部采纳到{{ TIER_LABEL[t] }}</option></select>
      <button class="primary" :disabled="busy" @click="adoptBatch">批量采纳</button>
      <button :disabled="busy" @click="rejectBatch">批量拒绝</button>
    </div>
    <AsyncState :s="s" :empty="!items.length" :empty-text="status === 'pending' ? '没有待处理的候选问题。检测结果入库时会自动回流，也可以在「核心词与扩展」里扩出来' : '暂无'">
      <div v-if="s.data.value" class="card table-wrap">
        <table class="data">
          <thead>
            <tr>
              <th v-if="status === 'pending'" class="sel"><input type="checkbox" :checked="allOn" aria-label="全选" @change="toggleAll" /></th>
              <th class="q">问题</th><th class="src">来源</th><th>分类 / 建议层级</th><th class="r">出现次数</th><th>最近出现</th><th v-if="status === 'pending'">处理</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="c in items" :key="c.id">
              <td v-if="status === 'pending'" class="sel"><input type="checkbox" :checked="selected.has(c.id)" :aria-label="`选择 ${c.text}`" @change="toggle(c.id)" /></td>
              <td class="q">
                {{ c.text }}
                <div v-if="c.similar_question" class="small warn-text">与已有问题「{{ c.similar_question }}」相近（{{ Math.round((c.similarity ?? 0) * 100) }}%）</div>
              </td>
              <td class="small">
                <template v-if="c.origin === 'expand'">语义扩展<div v-if="c.keyword" class="muted">核心词：{{ c.keyword }}</div></template>
                <template v-else>{{ c.platforms.map(platformName).join("、") || "平台推荐" }}</template>
              </td>
              <td class="small">{{ c.category ? CATEGORY[c.category] : "—" }}<div v-if="c.tier_suggestion" class="muted">建议{{ TIER_LABEL[c.tier_suggestion] }}</div></td>
              <td class="r num">{{ c.origin === "expand" ? "—" : c.occurrence_count }}</td>
              <td class="num small">{{ dateTime(c.last_seen_at) }}</td>
              <td v-if="status === 'pending'">
                <div class="actions">
                  <select v-model="tierOf[c.id]" aria-label="采纳到哪一层">
                    <option :value="undefined">{{ c.tier_suggestion ? `建议：${TIER_LABEL[c.tier_suggestion]}` : "长尾层" }}</option>
                    <option v-for="t in ['core', 'important', 'longtail', 'control'] as const" :key="t" :value="t">{{ TIER_LABEL[t] }}</option>
                  </select>
                  <button class="primary" :disabled="busy" @click="adopt(c.id)">采纳</button>
                  <button :disabled="busy" @click="reject(c.id)">拒绝</button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </AsyncState>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
.actions { display: flex; gap: 6px; white-space: nowrap; }
.count { margin-left: 4px; }
.filters { margin-bottom: 10px; }
.batch { margin-bottom: 10px; }
.sel { width: 28px; }
.q { min-width: 200px; }
.src { min-width: 96px; }
.warn-text { color: var(--ink-2); border-left: 2px solid var(--warning); padding-left: 6px; margin-top: 2px; }
</style>
