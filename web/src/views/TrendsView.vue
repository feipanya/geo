<script setup lang="ts">
// D-06 趋势：四种指标一次取回，切换不再请求；完成率 < 90% 的日期标为不完整；标出换 Provider 的断层
import { computed, ref } from "vue";
import { api, unwrap, type Schemas } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import ExportPng from "../components/ExportPng.vue";
import FilterBar from "../components/FilterBar.vue";
import TrendChart, { type TrendPoint } from "../components/TrendChart.vue";
import { useAsync } from "../lib/async";
import { useBrand } from "../lib/brand";
import { frac, pct, rank } from "../lib/format";

const { path } = useBrand();
const days = ref(30);
const tiers = ref("");
const platforms = ref("");
const metric = ref<"mention_rate" | "avg_rank" | "top3_rate" | "negative_rate">("mention_rate");
const s = useAsync(
  () =>
    unwrap(api.GET("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/monitor/trends", {
      params: { path: path.value, query: { days: days.value, tiers: tiers.value || null, platforms: platforms.value || null } },
    })),
  [days, tiers, platforms],
);
const METRICS = [
  { key: "mention_rate", label: "提及率" },
  { key: "avg_rank", label: "平均排名" },
  { key: "top3_rate", label: "Top3 率" },
  { key: "negative_rate", label: "负面率" },
] as const;

type P = Schemas["TrendPoint"];
const points = computed<TrendPoint[]>(() =>
  (s.data.value?.points ?? []).map((p: P) => {
    if (metric.value === "avg_rank") {
      return { date: p.run_date, value: p.avg_rank ?? null, n: p.mention_rate.x, rolling: p.rolling_avg_rank ?? null, rollingN: p.rolling_mention_rate.x, incomplete: p.sample.incomplete };
    }
    const daily = p[metric.value];
    const roll = p[`rolling_${metric.value}` as const];
    return { date: p.run_date, value: daily.value ?? null, n: daily.n, rolling: roll.value ?? null, rollingN: roll.n, incomplete: p.sample.incomplete };
  }),
);
const isRank = computed(() => metric.value === "avg_rank");
const fmt = (v: number | null) => (isRank.value ? rank(v) : pct(v, 0));
const domain = computed<[number, number] | undefined>(() => (isRank.value ? undefined : [0, 1]));
const ticks = computed(() => (isRank.value ? undefined : [0, 0.25, 0.5, 0.75, 1]));
</script>

<template>
  <div>
    <div class="page-head"><h1>趋势分析</h1><p class="sub">读滚动线，不读单日点：单问题单日样本小，95% 波动范围可达 ±31 个百分点（《技术方案》§9.3）</p></div>
    <FilterBar v-model:days="days" v-model:tiers="tiers" v-model:platforms="platforms" :day-options="[14, 30, 60, 90]" />
    <AsyncState :s="s" :empty="!s.data.value?.points.some((p) => p.sample.valid > 0)" empty-text="这个时间段还没有检测数据" :rows="6">
      <template v-if="s.data.value">
        <div class="card">
          <div class="export-row"><ExportPng :name="`${METRICS.find((m) => m.key === metric)?.label}趋势`" /></div>
          <div class="tabs" role="tablist">
            <button v-for="m in METRICS" :key="m.key" role="tab" :aria-selected="metric === m.key" :class="{ on: metric === m.key }" @click="metric = m.key">{{ m.label }}</button>
          </div>
          <p v-if="isRank" class="muted small">平均排名越小越好；分母是已提及回答，需与提及率一起看</p>
          <TrendChart :points="points" :format="fmt" :domain="domain" :ticks="ticks" :breaks="s.data.value.breaks.map((b) => b.run_date)" :label="`${METRICS.find((m) => m.key === metric)?.label}趋势`" />
          <div v-for="b in s.data.value.breaks" :key="b.run_date" class="notice warn small" style="margin-top: 8px">
            <template v-if="b.kind === 'provider_change'">{{ b.run_date }} 起数据来源变化（{{ b.before.join("、") }} → {{ b.after.join("、") }}），前后数值不能直接比较</template>
            <template v-else-if="b.kind === 'llm_fill'">{{ b.run_date }} 起{{ b.label }}：判定口径与供应商不同，前后数值不能直接比较</template>
            <template v-else>{{ b.run_date }} 口径变更：{{ b.label }}。前后数值不能直接比较</template>
          </div>
        </div>
        <details class="card" style="margin-top: 12px">
          <summary>表格视图</summary>
          <div class="table-wrap">
            <table class="data">
              <thead><tr><th>日期</th><th class="r">样本</th><th class="r">提及率</th><th class="r">7 日滚动</th><th class="r">平均排名</th><th class="r">Top3</th><th class="r">负面率</th></tr></thead>
              <tbody>
                <tr v-for="p in [...s.data.value.points].reverse()" :key="p.run_date">
                  <td>{{ p.run_date }}<span v-if="p.sample.incomplete" class="tag">不完整</span></td>
                  <td class="r">{{ p.sample.valid }}/{{ p.sample.planned }}</td>
                  <td class="r">{{ pct(p.mention_rate.value) }} <span class="muted">{{ frac(p.mention_rate.x, p.mention_rate.n) }}</span></td>
                  <td class="r">{{ pct(p.rolling_mention_rate.value) }} <span class="muted">{{ frac(p.rolling_mention_rate.x, p.rolling_mention_rate.n) }}</span></td>
                  <td class="r">{{ rank(p.avg_rank) }}</td>
                  <td class="r">{{ pct(p.top3_rate.value) }}</td>
                  <td class="r">{{ pct(p.negative_rate.value) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </details>
      </template>
    </AsyncState>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
.export-row { display: flex; justify-content: flex-end; margin-bottom: 4px; }
</style>
