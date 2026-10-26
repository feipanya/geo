<script setup lang="ts">
// E-02 检索词图谱（词云 + 词频排行、平台改写对比 + 改写模式分析）与 E-03 覆盖缺口。
// 内容该对齐的是模型改写后的检索词，而不是用户的原始提问（《技术方案》§3.1）。
// 词云按频次排序排布（不随机摆放），字号表示次数、每个词旁写出次数，读数不靠估字号。
import { computed, ref } from "vue";
import { api, unwrap } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import ExportPng from "../components/ExportPng.vue";
import FilterBar from "../components/FilterBar.vue";
import { useAsync } from "../lib/async";
import { useBrand } from "../lib/brand";
import { usePlatformNames } from "../lib/platforms";
import { canCreateTasks } from "../lib/session";
import { useTaskAction } from "../lib/tasks";

const { path, ws, brand } = useBrand();
const platformName = usePlatformNames();
const canAct = computed(() => canCreateTasks(ws.value));
const task = useTaskAction();
async function toTask(keyword: string) {
  const r = await task.run(keyword, () =>
    unwrap(api.POST("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/search-keywords/to-task", { params: { path: path.value }, body: { keyword, days: days.value } })),
  );
  if (r) await gaps.reload();
}
const days = ref(30);
const tiers = ref("");
const platforms = ref("");
const tab = ref<"rank" | "rewrite" | "gaps">("rank");
const q = () => ({ path: path.value, query: { days: days.value, tiers: tiers.value || null, platforms: platforms.value || null } });
const graph = useAsync(() => unwrap(api.GET("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/search-keywords/graph", { params: q() })), [days, tiers, platforms]);
const gaps = useAsync(() => unwrap(api.GET("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/search-keywords/gaps", { params: q() })), [days, tiers, platforms]);
const maxOcc = computed(() => Math.max(1, ...(graph.data.value?.keywords.map((k) => k.occurrence) ?? [1])));
const cloud = computed(() => (graph.data.value?.keywords ?? []).slice(0, 60).map((k, i) => ({
  ...k,
  size: 12 + 16 * Math.sqrt(k.occurrence / maxOcc.value),
  strong: i < 10,
  title: `出现 ${k.occurrence} 次 · ${k.answers} 条回答 · ` + Object.entries(k.by_platform).map(([p, n]) => `${platformName(p)} ${n}`).join("、"),
})));
const share = (x: number, n: number) => (n ? Math.round((x / n) * 100) : 0);
const patternCols = computed(() =>
  (graph.data.value?.patterns ?? []).filter((p) => graph.data.value?.platform_patterns.some((r) => r.counts[p.key])),
);
</script>

<template>
  <div>
    <div class="page-head"><h1>检索词图谱</h1><p class="sub">模型把问题改写成什么词去搜，决定了它搜到谁、引用谁</p></div>
    <FilterBar v-model:days="days" v-model:tiers="tiers" v-model:platforms="platforms" :day-options="[7, 30, 90]" />
    <div class="tabs" role="tablist">
      <button :class="{ on: tab === 'rank' }" @click="tab = 'rank'">词频排行</button>
      <button :class="{ on: tab === 'rewrite' }" @click="tab = 'rewrite'">平台改写对比</button>
      <button :class="{ on: tab === 'gaps' }" @click="tab = 'gaps'">覆盖缺口<span v-if="gaps.data.value?.gaps.length" class="tag">{{ gaps.data.value.gaps.length }}</span></button>
    </div>
    <AsyncState v-if="tab !== 'gaps'" :s="graph" :empty="!graph.data.value?.keywords.length" empty-text="这个窗口内没有检索词数据">
      <div v-if="graph.data.value && tab === 'rank'" class="card" style="margin-bottom: 12px">
        <div class="spread"><h2>词云（前 {{ cloud.length }} 个，按次数排序）</h2><ExportPng name="检索词词云" /></div>
        <p class="muted small">字号表示出现次数，旁边的数字是准确次数；悬停看各平台分布</p>
        <div class="cloud">
          <span v-for="w in cloud" :key="w.keyword" class="word" :class="{ strong: w.strong }" :style="{ fontSize: w.size + 'px' }" :title="w.title">{{ w.keyword }}<sup class="num">{{ w.occurrence }}</sup></span>
        </div>
      </div>
      <div v-if="graph.data.value && tab === 'rank'" class="card table-wrap">
        <p class="muted small">{{ graph.data.value.total_answers }} 条回答里出现的检索词（一条回答里同一个词算一次）</p>
        <table class="data">
          <thead><tr><th>检索词</th><th style="width: 30%">次数</th><th class="r">回答</th><th class="r">问题</th><th v-for="(name, code) in graph.data.value.platforms" :key="code" class="r">{{ name }}</th></tr></thead>
          <tbody>
            <tr v-for="k in graph.data.value.keywords" :key="k.keyword">
              <td>{{ k.keyword }}</td>
              <td><div class="hbar"><span :style="{ width: (k.occurrence / maxOcc) * 100 + '%' }" /><b class="num">{{ k.occurrence }}</b></div></td>
              <td class="r">{{ k.answers }}</td><td class="r">{{ k.questions }}</td>
              <td v-for="(_, code) in graph.data.value.platforms" :key="code" class="r">{{ k.by_platform[code] ?? "—" }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <div v-if="graph.data.value && tab === 'rewrite'" class="card table-wrap" style="margin-bottom: 12px">
        <div class="spread"><h2>改写模式：各平台习惯把问题改成什么样</h2><ExportPng name="检索词改写模式" /></div>
        <p class="muted small">占比 = 命中该模式的检索词 / 该平台检索词总数；一个词可以同时命中多个模式</p>
        <ul v-if="graph.data.value.insights.length" class="insights">
          <li v-for="s in graph.data.value.insights" :key="s">{{ s }}</li>
        </ul>
        <p v-else class="muted small">各平台的改写习惯没有明显差异（或样本不足 20 个检索词），不下结论。</p>
        <table class="data">
          <thead><tr><th>平台</th><th class="r">每条回答检索词</th><th class="r">平均字数</th><th v-for="p in patternCols" :key="p.key" class="r">{{ p.label }}</th></tr></thead>
          <tbody>
            <tr v-for="r in graph.data.value.platform_patterns" :key="r.platform_code">
              <td>{{ graph.data.value.platforms[r.platform_code] ?? r.platform_code }}<div class="muted small">{{ r.keywords }} 个词 / {{ r.answers }} 条回答</div></td>
              <td class="r">{{ r.avg_per_answer }}</td><td class="r">{{ r.avg_length }}</td>
              <td v-for="p in patternCols" :key="p.key" class="r">{{ share(r.counts[p.key] ?? 0, r.keywords) }}%<div class="muted small">{{ r.counts[p.key] ?? 0 }}/{{ r.keywords }}</div></td>
            </tr>
          </tbody>
        </table>
      </div>
      <div v-if="graph.data.value && tab === 'rewrite'" class="card table-wrap">
        <p class="muted small">同一个问题在不同平台被改写成的检索词（各取前 5）。<b>加粗</b>的词至少两个平台都用了；重合度低的问题，内容要分平台对齐</p>
        <table class="data">
          <thead><tr><th>问题</th><th class="r">重合</th><th v-for="(name, code) in graph.data.value.platforms" :key="code">{{ name }}</th></tr></thead>
          <tbody>
            <tr v-for="r in graph.data.value.rewrites" :key="r.question_id">
              <td>{{ r.question }}</td>
              <td class="r num" :title="`${r.shared.length} 个词至少两个平台都用了，共 ${r.union} 个不同的词`">{{ r.shared.length }}/{{ r.union }}</td>
              <td v-for="(_, code) in graph.data.value.platforms" :key="code"><div v-for="w in r.by_platform[code] ?? []" :key="w" :class="{ shared: r.shared.includes(w) }">{{ w }}</div><span v-if="!r.by_platform[code]" class="muted">—</span></td>
            </tr>
          </tbody>
        </table>
      </div>
    </AsyncState>
    <AsyncState v-else :s="gaps" :empty="!gaps.data.value?.gaps.length">
      <template #empty><p>没有覆盖缺口。</p><p class="muted">已覆盖 {{ gaps.data.value?.covered_count ?? 0 }} 个高频检索词。</p></template>
      <div v-if="gaps.data.value" class="card table-wrap">
        <p class="muted small">判定规则：{{ gaps.data.value.rule }}。已覆盖 {{ gaps.data.value.covered_count }} 个。「建选题」会建一个内容任务（文章生成随 M4 上线），建好后这个词就算有内容瞄准，从清单里消失。</p>
        <div v-if="task.message.value" class="notice small" style="margin-bottom: 8px">{{ task.message.value }} · <RouterLink :to="{ name: 'tasks', params: { ws, brand } }">查看内容任务</RouterLink></div>
        <div v-if="task.error.value" class="notice err small" style="margin-bottom: 8px">{{ task.error.value }}</div>
        <table class="data">
          <thead><tr><th>检索词</th><th class="r">次数</th><th class="r">回答</th><th>平台</th><th>来自问题</th><th v-if="canAct" /></tr></thead>
          <tbody>
            <tr v-for="g in gaps.data.value.gaps" :key="g.keyword">
              <td><b>{{ g.keyword }}</b></td><td class="r">{{ g.occurrence }}</td><td class="r">{{ g.answers }}</td>
              <td>{{ g.platforms.map(platformName).join("、") }}</td><td class="muted">{{ g.questions.join("；") }}</td>
              <td v-if="canAct"><button class="primary" :disabled="task.busy.value === g.keyword" @click="toTask(g.keyword)">建选题</button></td>
            </tr>
          </tbody>
        </table>
      </div>
    </AsyncState>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
.hbar { display: flex; align-items: center; gap: 6px; }
.hbar span { display: block; height: 10px; min-width: 2px; background: var(--accent); border-radius: 0 4px 4px 0; }
.hbar b { font-weight: 500; font-size: 12px; }
.cloud { display: flex; flex-wrap: wrap; align-items: baseline; gap: 6px 14px; padding: 8px 0; line-height: 1.3; }
.word { color: var(--ink-2); white-space: nowrap; }
.word.strong { color: var(--ink); font-weight: 600; }
.word sup { font-size: 11px; color: var(--muted); font-weight: 400; margin-left: 2px; }
.insights { margin: 8px 0 12px; padding-left: 18px; font-size: 13px; }
.shared { font-weight: 600; color: var(--ink); }
</style>
