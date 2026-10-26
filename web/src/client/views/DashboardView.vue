<script setup lang="ts">
// 指标看板：每个比率都带分子分母；与上一期对比，只有超出正常波动的变化才标 ▲▼
import { ref } from "vue";
import { api, unwrap } from "../../api/client";
import AsyncState from "../../components/AsyncState.vue";
import SentimentBar from "../../components/SentimentBar.vue";
import StatTile from "../../components/StatTile.vue";
import { useAsync } from "../../lib/async";
import { frac, pct, rank } from "../../lib/format";
import ExportChart from "../ExportChart.vue";
import { ctx } from "../session";

const days = ref(7);
const s = useAsync(
  () => unwrap(api.GET("/api/client/monitor/dashboard", { params: { query: { brand_id: ctx.brandId!, days: days.value } } })),
  [() => ctx.brandId, days],
);
</script>

<template>
  <div>
    <div class="page-head spread">
      <div>
        <h1>指标看板</h1>
        <p v-if="s.data.value" class="sub">{{ s.data.value.window.start }} — {{ s.data.value.window.end }}，对比 {{ s.data.value.previous_window.start }} — {{ s.data.value.previous_window.end }}</p>
      </div>
      <select v-model.number="days" aria-label="时间范围"><option :value="7">近 7 天</option><option :value="14">近 14 天</option><option :value="30">近 30 天</option></select>
    </div>
    <AsyncState :s="s" :empty="!s.data.value?.answers" empty-text="这段时间还没有监测数据" :rows="5">
      <template v-if="s.data.value">
        <p v-if="s.data.value.incomplete" class="notice warn" style="margin-bottom: 12px">这一期有部分平台的数据还没有收齐，结论仅供参考。</p>
        <p v-else class="muted" style="margin: 0 0 12px">共 {{ s.data.value.answers }} 条 AI 回答</p>
        <div class="grid grid-3">
          <StatTile label="提及率" :rate="s.data.value.mention_rate" />
          <StatTile label="平均排名" :value="rank(s.data.value.avg_rank.value)" :hint="`被提及的 ${s.data.value.avg_rank.n} 条回答里的平均名次，越小越好；上期 ${rank(s.data.value.avg_rank.previous)}`" />
          <StatTile label="Top1 率" :rate="s.data.value.top1_rate" />
          <StatTile label="Top3 率" :rate="s.data.value.top3_rate" />
          <StatTile label="Top10 率" :rate="s.data.value.top10_rate" />
          <StatTile label="负面率" :rate="s.data.value.negative_rate" :up-is-good="false" />
        </div>
        <div class="grid grid-2" style="margin-top: 12px">
          <div class="card"><div class="spread"><h2>评价倾向</h2><ExportChart name="评价倾向" /></div><SentimentBar :sentiment="s.data.value.sentiment" /></div>
          <div v-if="s.data.value.control_baseline" class="card">
            <h2>大盘基线</h2>
            <p class="muted small">同期一组不做优化的对照问题。它的起伏是大盘本身的波动，品牌指标的变化要扣掉它再看</p>
            <div class="row num">
              <span>提及率 <b>{{ pct(s.data.value.control_baseline.mention_rate.value) }}</b></span>
              <span class="muted">{{ frac(s.data.value.control_baseline.mention_rate.x, s.data.value.control_baseline.mention_rate.n) }}</span>
              <span>平均排名 <b>{{ rank(s.data.value.control_baseline.avg_rank) }}</b></span>
            </div>
          </div>
        </div>
        <div class="card table-wrap" style="margin-top: 12px">
          <div class="spread"><h2>按 AI 平台</h2><ExportChart name="按 AI 平台" /></div>
          <table class="data">
            <thead><tr><th>平台</th><th class="r">提及率</th><th class="r">平均排名</th><th class="r">Top3</th><th class="r">负面率</th><th class="r hide-sm">回答数</th></tr></thead>
            <tbody>
              <tr v-for="r in s.data.value.by_platform" :key="r.platform_code">
                <td class="nowrap">{{ r.platform_name }}<span v-if="r.incomplete" class="tag">未收齐</span></td>
                <td class="r">{{ pct(r.mention_rate.value) }} <span class="muted small">{{ frac(r.mention_rate.x, r.mention_rate.n) }}</span></td>
                <td class="r">{{ rank(r.avg_rank) }}</td>
                <td class="r">{{ pct(r.top3_rate.value) }}</td>
                <td class="r">{{ pct(r.negative_rate.value) }}</td>
                <td class="r hide-sm">{{ r.answers }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </template>
    </AsyncState>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
.nowrap { white-space: nowrap; }
</style>
