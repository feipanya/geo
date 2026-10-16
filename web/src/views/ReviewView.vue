<script setup lang="ts">
// 审核（F-09 – F-11）：待审队列 + 打回原因分布 + 按 prompt 版本的打回率与修改量。
// 某类打回反复出现（总在删套话、总在补数据）说明 prompt 有问题，不该让人一直手工改
import { computed, ref } from "vue";
import { RouterLink } from "vue-router";
import { api, unwrap } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import { useAsync } from "../lib/async";
import { useBrand } from "../lib/brand";
import { dateTime, pct } from "../lib/format";

const { path } = useBrand();
const A = "/api/admin/workspaces/{workspace_id}/brands/{brand_id}/articles" as const;
const queue = useAsync(() => unwrap(api.GET(A, { params: { path: path.value, query: { status: "pending_review" } } })));
const days = ref(90);
const stats = useAsync(() => unwrap(api.GET(`${A}/review-stats`, { params: { path: path.value, query: { days: days.value } } })), [days]);
const CAT: Record<string, string> = { fact_error: "事实错误", tone_mismatch: "语气不符", structure: "结构问题", ai_flavor: "AI 味重", compliance: "违规风险" };
const HINT: Record<string, string> = {
  fact_error: "补知识库资料、在 prompt 里强调只用资料里的数字",
  tone_mismatch: "补品牌口径、给正反例",
  structure: "调整 prompt 的结构要求（小标题、结论前置）",
  ai_flavor: "扩充 prompt 的「硬性禁止」清单，换更强的中文模型做 A/B",
  compliance: "补禁用语、敏感词表",
};
const maxCount = computed(() => Math.max(1, ...(stats.data.value?.by_category ?? []).map((c) => c.count)));
const scoreLevel = (v: number | null) => (v === null ? "" : v > 75 ? "var(--critical)" : v > 60 ? "var(--warning)" : "var(--good)");
</script>

<template>
  <div>
    <div class="page-head"><h1>审核</h1><p class="sub">待审的稿子都已跑完自动检测；打回必须选原因，原因分布用来改 prompt</p></div>
    <div class="card table-wrap">
      <h2>待审核（{{ queue.data.value?.length ?? 0 }}）</h2>
      <AsyncState :s="queue" :empty="!queue.data.value?.length" empty-text="没有待审的稿子">
        <table class="data">
          <thead><tr><th>标题</th><th>目标问题</th><th class="r">AI 味</th><th class="r">字数</th><th>模型 / prompt</th><th>提交时间</th></tr></thead>
          <tbody>
            <tr v-for="a in queue.data.value ?? []" :key="a.id">
              <td class="t"><RouterLink :to="{ name: 'article-review', params: { ...$route.params, id: a.id } }">{{ a.title }}</RouterLink></td>
              <td class="small">{{ a.target_question ?? "—" }}</td>
              <td class="r num nowrap"><span v-if="a.ai_score !== null" class="dot" :style="{ background: scoreLevel(a.ai_score) }" /> {{ a.ai_score ?? "—" }}</td>
              <td class="r num">{{ a.chars }}</td>
              <td class="small nowrap">{{ a.model?.split("/")[1] ?? "—" }}<span v-if="a.prompt_version" class="muted"> · {{ a.prompt_version }}</span></td>
              <td class="num small nowrap">{{ dateTime(a.updated_at) }}</td>
            </tr>
          </tbody>
        </table>
      </AsyncState>
    </div>

    <div class="grid grid-2" style="margin-top: 12px">
      <div class="card">
        <div class="spread">
          <h2>打回原因分布</h2>
          <select v-model.number="days" aria-label="时间范围"><option :value="30">近 30 日</option><option :value="90">近 90 日</option><option :value="365">近一年</option></select>
        </div>
        <AsyncState :s="stats" :empty="!stats.data.value?.reviewed" empty-text="这段时间还没有审核记录">
          <template v-if="stats.data.value">
            <p class="muted small">审核 {{ stats.data.value.reviewed }} 次，打回 {{ stats.data.value.rejected }} 次（同一篇打回后再提交算两次）</p>
            <div class="bars" role="list">
              <div v-for="c in stats.data.value.by_category" :key="c.category" class="bar-row" role="listitem" :title="`${CAT[c.category]}：${c.count}/${stats.data.value.rejected} 次打回`">
                <span class="lbl small">{{ CAT[c.category] ?? c.category }}</span>
                <span class="track"><span v-if="c.count" class="fill" :style="{ width: `${(c.count / maxCount) * 100}%` }" /></span>
                <span class="val num small">{{ c.count }}<span class="muted">/{{ stats.data.value.rejected }}</span></span>
              </div>
            </div>
            <ul class="hints small">
              <li v-for="c in stats.data.value.by_category.filter((x) => x.count > 0)" :key="c.category"><b>{{ CAT[c.category] }}</b>：{{ HINT[c.category] }}</li>
            </ul>
          </template>
        </AsyncState>
      </div>
      <div class="card table-wrap">
        <h2>按 prompt 版本对比</h2>
        <AsyncState :s="stats" :empty="!stats.data.value?.by_version.length" empty-text="还没有审核记录">
          <table class="data">
            <thead><tr><th>prompt</th><th>模型</th><th class="r">打回率</th><th class="r">平均修改量</th></tr></thead>
            <tbody>
              <tr v-for="v in stats.data.value?.by_version ?? []" :key="`${v.prompt_version}-${v.model}`">
                <td>{{ v.prompt_version ?? "—" }}</td><td class="small">{{ v.model ?? "—" }}</td>
                <td class="r num">{{ pct(v.reject_rate) }}<div class="muted small">{{ v.rejected }}/{{ v.reviewed }}</div></td>
                <td class="r num">{{ v.avg_chars_changed ?? "—" }} 字</td>
              </tr>
            </tbody>
          </table>
          <p class="muted small">修改量 = 每次审核时模型初稿之后累计的人工增删字数。一次过但改得多，同样说明 prompt 不到位；样本少于 20 次的对比只作参考</p>
        </AsyncState>
      </div>
    </div>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
.nowrap { white-space: nowrap; }
.t { min-width: 200px; }
.bars { display: grid; gap: 8px; margin: 8px 0; }
.bar-row { display: grid; grid-template-columns: 64px minmax(0, 1fr) 56px; align-items: center; gap: 8px; }
.track { height: 10px; background: var(--surface-2); border-radius: 0 4px 4px 0; }
.fill { display: block; height: 100%; background: var(--series-1); border-radius: 0 4px 4px 0; min-width: 2px; }
.val { text-align: right; }
.hints { margin: 6px 0 0; padding-left: 16px; display: grid; gap: 4px; }
</style>
