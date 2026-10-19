<script setup lang="ts">
// 趋势：四种指标一次取回，切换不再请求。读 7 日滚动线，单日点只作参照
import { computed, ref } from "vue";
import { api, unwrap, type Schemas } from "../../api/client";
import AsyncState from "../../components/AsyncState.vue";
import TrendChart, { type TrendPoint } from "../../components/TrendChart.vue";
import { useAsync } from "../../lib/async";
import { frac, pct, rank } from "../../lib/format";
import ExportChart from "../ExportChart.vue";
import { ctx } from "../session";

const days = ref(30);
const metric = ref<"mention_rate" | "avg_rank" | "top3_rate" | "negative_rate">("mention_rate");
const s = useAsync(
  () => unwrap(api.GET("/api/client/monitor/trends", { params: { query: { brand_id: ctx.brandId!, days: days.value } } })),
  [() => ctx.brandId, days],
);
const METRICS = [
  { key: "mention_rate", label: "提及率" },
  { key: "avg_rank", label: "平均排名" },
  { key: "top3_rate", label: "Top3 率" },
  { key: "negative_rate", label: "负面率" },
] as const;
const label = computed(() => METRICS.find((m) => m.key === metric.value)?.label ?? "");
type P = Schemas["ClientTrendPoint"];
const points = computed<TrendPoint[]>(() =>
  (s.data.value?.points ?? []).map((p: P) => {
    if (metric.value === "avg_rank") {
      return { date: p.run_date, value: p.avg_rank ?? null, n: p.mention_rate.x, rolling: p.rolling_avg_rank ?? null, rollingN: p.rolling_mention_rate.x, incomplete: false };
    }
    const daily = p[metric.value];
    const roll = p[`rolling_${metric.value}` as const];
    return { date: p.run_date, value: daily.value ?? null, n: daily.n, rolling: roll.value ?? null, rollingN: roll.n, incomplete: false };
  }),
);
const isRank = computed(() => metric.value === "avg_rank");
const fmt = (v: number | null) => (isRank.value ? rank(v) : pct(v, 0));
</script>

<template>
  <div>
    <div class="page-head spread">
      <div><h1>趋势</h1><p class="sub">粗线是 7 日滚动值，浅色点是单日值。单日样本少、波动大，看趋势以粗线为准</p></div>
      <select v-model.number="days" aria-label="时间范围"><option :value="30">近 30 天</option><option :value="60">近 60 天</option><option :value="90">近 90 天</option></select>
    </div>
    <AsyncState :s="s" :empty="!s.data.value?.points.some((p) => p.answers > 0)" empty-text="这段时间还没有监测数据" :rows="6">
      <template v-if="s.data.value">
        <div class="card">
          <div class="spread">
            <div class="tabs" role="tablist">
              <button v-for="m in METRICS" :key="m.key" role="tab" :aria-selected="metric === m.key" :class="{ on: metric === m.key }" @click="metric = m.key">{{ m.label }}</button>
            </div>
            <ExportChart :name="`${label}趋势`" />
          </div>
          <p v-if="isRank" class="muted small">平均排名越小越好，只算提到品牌的回答，要和提及率一起看</p>
          <TrendChart :points="points" :format="fmt" :domain="isRank ? undefined : [0, 1]" :ticks="isRank ? undefined : [0, 0.25, 0.5, 0.75, 1]" :breaks="s.data.value.breaks.map((b) => b.run_date)" :label="`${label}趋势`" />
          <p v-for="b in s.data.value.breaks" :key="b.run_date" class="notice warn small">{{ b.run_date }}：{{ b.label }}</p>
        </div>
        <details class="card" style="margin-top: 12px">
          <summary>表格视图</summary>
          <div class="table-wrap">
            <table class="data">
              <thead><tr><th>日期</th><th class="r">回答数</th><th class="r">提及率</th><th class="r">7 日滚动</th><th class="r">平均排名</th><th class="r hide-sm">Top3</th><th class="r hide-sm">负面率</th></tr></thead>
              <tbody>
                <tr v-for="p in [...s.data.value.points].reverse()" :key="p.run_date">
                  <td class="nowrap">{{ p.run_date }}</td>
                  <td class="r">{{ p.answers }}</td>
                  <td class="r">{{ pct(p.mention_rate.value) }} <span class="muted small">{{ frac(p.mention_rate.x, p.mention_rate.n) }}</span></td>
                  <td class="r">{{ pct(p.rolling_mention_rate.value) }}</td>
                  <td class="r">{{ rank(p.avg_rank) }}</td>
                  <td class="r hide-sm">{{ pct(p.top3_rate.value) }}</td>
                  <td class="r hide-sm">{{ pct(p.negative_rate.value) }}</td>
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
.nowrap { white-space: nowrap; }
</style>
