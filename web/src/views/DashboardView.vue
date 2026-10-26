<script setup lang="ts">
// D-04 指标看板：每个比率都带分子分母；环比是 7 日滚动对比上一窗口，只有显著变化才标 ▲▼
import { ref } from "vue";
import { api, unwrap } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import ExportPng from "../components/ExportPng.vue";
import FilterBar from "../components/FilterBar.vue";
import SentimentBar from "../components/SentimentBar.vue";
import StatTile from "../components/StatTile.vue";
import { useAsync } from "../lib/async";
import { useBrand } from "../lib/brand";
import { frac, pct, rank } from "../lib/format";

const { path } = useBrand();
const days = ref(7);
const tiers = ref("");
const platforms = ref("");
const s = useAsync(
  () =>
    unwrap(api.GET("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/monitor/dashboard", {
      params: { path: path.value, query: { days: days.value, tiers: tiers.value || null, platforms: platforms.value || null } },
    })),
  [days, tiers, platforms],
);
</script>

<template>
  <div>
    <div class="page-head">
      <h1>指标看板</h1>
      <p v-if="s.data.value" class="sub">
        {{ s.data.value.window.start }} — {{ s.data.value.window.end }}，对比 {{ s.data.value.previous_window.start }} — {{ s.data.value.previous_window.end }}
        · 判定取人工校正后的有效值
      </p>
    </div>
    <FilterBar v-model:days="days" v-model:tiers="tiers" v-model:platforms="platforms" />
    <AsyncState :s="s" :empty="s.data.value?.sample.planned === 0 && s.data.value?.sample.valid === 0" :rows="5">
      <template #empty>
        <p>这个窗口还没有检测数据。</p>
        <p class="muted">先在「问题与监测配置」里导入问题并配置平台，入队后结果会出现在这里。</p>
      </template>
      <template v-if="s.data.value">
        <p v-if="s.data.value.sample.incomplete" class="notice warn" style="margin-bottom: 12px">
          数据不完整：有效样本 {{ s.data.value.sample.valid }} / 计划 {{ s.data.value.sample.planned }}（完成率 {{ pct(s.data.value.sample.completion) }}，低于 90%），本窗口不下结论。
        </p>
        <p v-else class="muted" style="margin: 0 0 12px">有效样本 {{ s.data.value.sample.valid }} / 计划 {{ s.data.value.sample.planned }}</p>
        <div class="grid grid-3">
          <StatTile label="提及率" :rate="s.data.value.mention_rate" />
          <StatTile
            label="平均排名（已提及回答）"
            :value="rank(s.data.value.avg_rank.value)"
            :hint="`n = ${s.data.value.avg_rank.n}，上期 ${rank(s.data.value.avg_rank.previous)}。需与提及率一起看：提及减少时剩下的往往排名靠前`"
          />
          <StatTile label="Top1 率" :rate="s.data.value.top1_rate" />
          <StatTile label="Top3 率" :rate="s.data.value.top3_rate" />
          <StatTile label="Top10 率" :rate="s.data.value.top10_rate" />
          <StatTile label="负面率（已提及回答）" :rate="s.data.value.negative_rate" :up-is-good="false" />
        </div>
        <div class="grid grid-2" style="margin-top: 12px">
          <div class="card"><div class="spread"><h2>情感分布</h2><ExportPng name="情感分布" /></div><SentimentBar :sentiment="s.data.value.sentiment" /></div>
          <div v-if="s.data.value.control_baseline" class="card">
            <h2>对照组基线</h2>
            <p class="muted small">对照组不投放内容，不并入客户指标；它的变化就是大盘波动</p>
            <div class="row num">
              <span>提及率 <b>{{ pct(s.data.value.control_baseline.mention_rate.value) }}</b></span>
              <span class="muted">n={{ frac(s.data.value.control_baseline.mention_rate.x, s.data.value.control_baseline.mention_rate.n) }}</span>
              <span>平均排名 <b>{{ rank(s.data.value.control_baseline.avg_rank) }}</b></span>
            </div>
          </div>
        </div>
        <div class="grid grid-2" style="margin-top: 12px">
          <div v-for="g in [{ t: '按平台', rows: s.data.value.by_platform }, { t: '按层级', rows: s.data.value.by_tier }]" :key="g.t" class="card table-wrap">
            <div class="spread"><h2>{{ g.t }}</h2><ExportPng :name="`指标${g.t}`" /></div>
            <table class="data">
              <thead><tr><th></th><th class="r">提及率</th><th class="r">平均排名</th><th class="r">Top3</th><th class="r">负面率</th><th class="r">样本</th></tr></thead>
              <tbody>
                <tr v-for="r in g.rows" :key="r.key">
                  <td>{{ r.label }}</td>
                  <td class="r">{{ pct(r.mention_rate.value) }} <span class="muted">{{ frac(r.mention_rate.x, r.mention_rate.n) }}</span></td>
                  <td class="r">{{ rank(r.avg_rank) }}</td>
                  <td class="r">{{ pct(r.top3_rate.value) }}</td>
                  <td class="r">{{ pct(r.negative_rate.value) }} <span class="muted">{{ frac(r.negative_rate.x, r.negative_rate.n) }}</span></td>
                  <td class="r">{{ r.sample.valid }}/{{ r.sample.planned }}<span v-if="r.sample.incomplete" class="tag">不完整</span></td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      </template>
    </AsyncState>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
</style>
