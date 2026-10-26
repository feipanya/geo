<script setup lang="ts">
// D-08 竞品排名 + 正负面关键词，E-10 竞品自动发现（待确认队列）。
// 出现率排行用「强调」形态：本品一行用强调色，其余品牌一律弱化灰——比的是本品和别人，不是给每个品牌配色。
import { computed, ref } from "vue";
import { ApiError, api, unwrap } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import ExportPng from "../components/ExportPng.vue";
import FilterBar from "../components/FilterBar.vue";
import MeterBar from "../components/MeterBar.vue";
import { useAsync } from "../lib/async";
import { useBrand } from "../lib/brand";
import { frac, pct, rank } from "../lib/format";
import { usePlatformNames } from "../lib/platforms";
import { canCreateTasks } from "../lib/session";
import { useTaskAction } from "../lib/tasks";

const { path, ws, brand } = useBrand();
const platformName = usePlatformNames();
const canAct = computed(() => canCreateTasks(ws.value));
const task = useTaskAction();
function counter(keyword: string) {
  void task.run(keyword, () =>
    unwrap(api.POST("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/operation/negative-keywords/to-task", { params: { path: path.value }, body: { keyword, days: days.value } })),
  );
}
const days = ref(30);
const tiers = ref("");
const platforms = ref("");
const s = useAsync(
  () =>
    unwrap(api.GET("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/monitor/competitors", {
      params: { path: path.value, query: { days: days.value, tiers: tiers.value || null, platforms: platforms.value || null } },
    })),
  [days, tiers, platforms],
);
const found = useAsync(
  () => unwrap(api.GET("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/competitors/discovered", { params: { path: path.value, query: { days: days.value } } })),
  [days],
);
const busy = ref("");
const error = ref("");
async function resolve(name: string, decision: "confirm" | "ignore" | "restore") {
  busy.value = name;
  error.value = "";
  try {
    await unwrap(api.POST("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/competitors/discovered/resolve", { params: { path: path.value }, body: { name, decision } }));
    await Promise.all([found.reload(), s.reload()]);
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "操作失败";
  } finally {
    busy.value = "";
  }
}
const KIND: Record<string, string> = { own: "本品", competitor: "已登记竞品", other: "未登记" };
const maxShare = computed(() => Math.max(0.01, ...(s.data.value?.board ?? []).map((b) => b.appearance.value ?? 0)));
</script>

<template>
  <div>
    <div class="page-head"><h1>竞品与口碑</h1><p class="sub">本品按有效值（含人工校正）计算，其余品牌按供应商的全量排名；出现率的分母是窗口内有效回答数</p></div>
    <FilterBar v-model:days="days" v-model:tiers="tiers" v-model:platforms="platforms" :day-options="[7, 14, 30, 90]" />
    <AsyncState :s="s" :empty="!s.data.value?.valid_answers" empty-text="这个窗口还没有检测数据">
      <template v-if="s.data.value">
        <div class="card table-wrap">
          <div class="spread"><h2>出现率排行</h2><ExportPng name="竞品出现率排行" /></div>
          <table class="data">
            <thead><tr><th>品牌</th><th>出现率</th><th class="r">平均名次</th><th class="r">第 1 名</th><th class="r">前 3 名</th><th class="r">排在本品前</th></tr></thead>
            <tbody>
              <tr v-for="b in s.data.value.board" :key="b.key" :class="{ own: b.kind === 'own' }">
                <td>{{ b.name }} <span class="tag">{{ KIND[b.kind] }}</span></td>
                <td><MeterBar :value="(b.appearance.value ?? 0) / maxShare" :color="b.kind === 'own' ? 'var(--series-1)' : undefined" :label="`${pct(b.appearance.value)}（${frac(b.appearance.x, b.appearance.n)}）`" /></td>
                <td class="r">{{ rank(b.avg_rank) }}</td>
                <td class="r">{{ b.top1 }}</td>
                <td class="r">{{ b.top3 }}</td>
                <td class="r">{{ b.kind === "own" ? "—" : b.ahead_of_own }}</td>
              </tr>
            </tbody>
          </table>
          <p class="muted small">「排在本品前」：该品牌名次比本品靠前，或本品没被提及而它上榜的回答数。条长按榜首的出现率缩放。</p>
        </div>

        <div class="grid grid-2" style="margin-top: 12px">
          <div v-for="p in s.data.value.by_platform" :key="p.platform_code" class="card">
            <h3>{{ p.platform_name }} <span class="muted small">有效回答 {{ p.valid }}</span></h3>
            <table class="data">
              <tbody>
                <tr v-for="l in p.leaders" :key="l.key">
                  <td>{{ l.name }} <span v-if="l.kind === 'own'" class="tag">本品</span></td>
                  <td><MeterBar :value="l.appearance.value" :color="l.kind === 'own' ? 'var(--series-1)' : undefined" :width="90" :label="frac(l.appearance.x, l.appearance.n)" /></td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>

        <div class="grid grid-2" style="margin-top: 12px">
          <div class="card">
            <h2>负面关键词</h2>
            <div v-if="task.message.value" class="notice small" style="margin-bottom: 8px">{{ task.message.value }} · <RouterLink :to="{ name: 'tasks', params: { ws, brand } }">查看内容任务</RouterLink></div>
            <div v-if="task.error.value" class="notice err small" style="margin-bottom: 8px">{{ task.error.value }}</div>
            <p v-if="!s.data.value.negative.length" class="muted">窗口内没有负面评价词</p>
            <table v-else class="data">
              <thead><tr><th>关键词</th><th class="r">回答数</th><th class="r">上期</th><th>语境</th><th v-if="canAct" /></tr></thead>
              <tbody>
                <tr v-for="t in s.data.value.negative" :key="t.keyword">
                  <td>{{ t.keyword }} <span v-if="t.rising" class="rising">▲ 上升</span></td>
                  <td class="r">{{ t.count }}</td>
                  <td class="r muted">{{ t.previous }}</td>
                  <td class="muted small">{{ t.contexts[0] ?? "—" }}</td>
                  <td v-if="canAct"><button class="primary" :disabled="task.busy.value === t.keyword" @click="counter(t.keyword)">生成应对内容</button></td>
                </tr>
              </tbody>
            </table>
          </div>
          <div class="card">
            <h2>正面关键词</h2>
            <p v-if="!s.data.value.positive.length" class="muted">窗口内没有正面评价词</p>
            <table v-else class="data">
              <thead><tr><th>关键词</th><th class="r">回答数</th><th class="r">上期</th></tr></thead>
              <tbody>
                <tr v-for="t in s.data.value.positive" :key="t.keyword"><td>{{ t.keyword }}</td><td class="r">{{ t.count }}</td><td class="r muted">{{ t.previous }}</td></tr>
              </tbody>
            </table>
          </div>
        </div>
      </template>
    </AsyncState>

    <div class="card" style="margin-top: 12px">
      <h2>新出现的品牌（待确认）</h2>
      <p class="muted small">AI 回答的全量排名里出现过、还没登记为竞品的品牌。确认后它的排名进入竞品对比；忽略后不再出现在这里。</p>
      <div v-if="error" class="notice err" style="margin-bottom: 8px">{{ error }}</div>
      <AsyncState :s="found" :empty="!found.data.value?.pending.length && !found.data.value?.ignored.length" empty-text="没有待确认的新品牌">
        <template v-if="found.data.value">
          <div v-if="found.data.value.pending.length" class="table-wrap">
            <table class="data">
              <thead><tr><th>品牌</th><th class="r">出现在</th><th class="r">最好名次</th><th class="r">平均名次</th><th>平台</th><th>最近一次</th><th /></tr></thead>
              <tbody>
                <tr v-for="d in found.data.value.pending" :key="d.name">
                  <td>{{ d.name }}<div class="muted small">{{ d.sample_question }}</div></td>
                  <td class="r">{{ d.answers }} 条回答</td>
                  <td class="r">{{ d.best_rank ?? "—" }}</td>
                  <td class="r">{{ rank(d.avg_rank) }}</td>
                  <td>{{ d.platforms.map(platformName).join("、") }}</td>
                  <td class="num">{{ d.last_seen }}</td>
                  <td>
                    <div class="actions">
                      <button class="primary" :disabled="busy === d.name" @click="resolve(d.name, 'confirm')">确认为竞品</button>
                      <button :disabled="busy === d.name" @click="resolve(d.name, 'ignore')">忽略</button>
                    </div>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          <details v-if="found.data.value.ignored.length" style="margin-top: 8px">
            <summary class="muted">已忽略 {{ found.data.value.ignored.length }} 个</summary>
            <div v-for="i in found.data.value.ignored" :key="i.name" class="row" style="margin-top: 6px">
              <span>{{ i.name }}</span><button class="link" :disabled="busy === i.name" @click="resolve(i.name, 'restore')">恢复</button>
            </div>
          </details>
        </template>
      </AsyncState>
    </div>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
tr.own td { font-weight: 500; }
.rising { color: var(--critical); font-size: 12px; margin-left: 4px; }
.actions { white-space: nowrap; display: flex; gap: 6px; }
</style>
