<script setup lang="ts">
// 概览：近 7 天对比前 7 天 + 近 30 天提及率趋势。读 7 日滚动线：单日样本小、波动大
import { computed } from "vue";
import { api, unwrap } from "../../api/client";
import AsyncState from "../../components/AsyncState.vue";
import SentimentBar from "../../components/SentimentBar.vue";
import StatTile from "../../components/StatTile.vue";
import TrendChart, { type TrendPoint } from "../../components/TrendChart.vue";
import { useAsync } from "../../lib/async";
import { pct, rank } from "../../lib/format";
import ExportChart from "../ExportChart.vue";
import { ctx } from "../session";

const s = useAsync(() => unwrap(api.GET("/api/client/overview", { params: { query: { brand_id: ctx.brandId! } } })), [() => ctx.brandId]);
const points = computed<TrendPoint[]>(() =>
  (s.data.value?.trend ?? []).map((p) => ({
    date: p.run_date, value: p.mention_rate.value ?? null, n: p.mention_rate.n,
    rolling: p.rolling_mention_rate.value ?? null, rollingN: p.rolling_mention_rate.n, incomplete: false,
  })),
);
</script>

<template>
  <div>
    <div class="page-head">
      <h1>{{ s.data.value?.brand.name ?? "概览" }}</h1>
      <p v-if="s.data.value" class="sub">
        {{ s.data.value.window.start }} — {{ s.data.value.window.end }}：{{ s.data.value.platforms }} 个 AI 平台、{{ s.data.value.questions }} 个问题，共 {{ s.data.value.answers }} 条回答；对比前 7 天
      </p>
    </div>
    <AsyncState :s="s" :empty="!s.data.value?.answers" empty-text="这段时间还没有监测数据" :rows="5">
      <template v-if="s.data.value">
        <div class="grid grid-4">
          <StatTile label="提及率" :rate="s.data.value.mention_rate" hint="AI 回答里提到品牌的比例" />
          <StatTile label="平均排名" :value="rank(s.data.value.avg_rank.value)" :hint="`被提及时排在第几位，越小越好；上期 ${rank(s.data.value.avg_rank.previous)}`" />
          <StatTile label="Top3 率" :rate="s.data.value.top3_rate" hint="排进前三的比例" />
          <StatTile label="负面率" :rate="s.data.value.negative_rate" :up-is-good="false" hint="被提及的回答里评价负面的比例" />
        </div>
        <div class="grid grid-2" style="margin-top: 12px">
          <div class="card">
            <div class="spread"><h2>提及率趋势（近 30 天）</h2><ExportChart name="提及率趋势" /></div>
            <TrendChart :points="points" :format="(v) => pct(v, 0)" :domain="[0, 1]" :ticks="[0, 0.25, 0.5, 0.75, 1]" :breaks="s.data.value.breaks.map((b) => b.run_date)" label="提及率趋势" />
            <p class="muted small">粗线是 7 日滚动值，浅色点是单日值。单日样本少、上下波动大，看趋势以粗线为准</p>
            <p v-for="b in s.data.value.breaks" :key="b.run_date" class="notice warn small">{{ b.run_date }}：{{ b.label }}</p>
          </div>
          <div class="card">
            <div class="spread"><h2>评价倾向</h2><ExportChart name="评价倾向" /></div>
            <SentimentBar :sentiment="s.data.value.sentiment" />
            <p class="muted small">分母是提到品牌的回答（{{ s.data.value.avg_rank.n }} 条）</p>
          </div>
        </div>
      </template>
    </AsyncState>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
.grid-4 { grid-template-columns: repeat(4, minmax(0, 1fr)); }
@media (max-width: 960px) { .grid-4 { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
@media (max-width: 480px) { .grid-4 { grid-template-columns: minmax(0, 1fr); } }
</style>
