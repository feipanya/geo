<script setup lang="ts">
// 单篇作品：引用趋势、按平台、目标问题上的四象限、收录滞后期、最近引用记录
import { computed, ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { api, unwrap } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import QuadrantBar from "../components/QuadrantBar.vue";
import Sparkbars from "../components/Sparkbars.vue";
import { useAsync } from "../lib/async";
import { useBrand } from "../lib/brand";
import { QUADRANT_LABEL, dateTime, pct, shortDate } from "../lib/format";

const route = useRoute();
const router = useRouter();
const { path, ws, brand } = useBrand();
const id = Number(route.params.tracked);
const days = ref(30);
const s = useAsync(
  () => unwrap(api.GET("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/tracking/articles/{article_url_id}", { params: { path: { ...path.value, article_url_id: id }, query: { days: days.value } } })),
  [days],
);
const cited = computed(() => s.data.value?.daily.map((d) => d.cited) ?? []);
async function remove() {
  if (!confirm("取消追踪这篇文章？历史信源会重算为非自有内容。")) return;
  await unwrap(api.DELETE("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/tracking/articles/{article_url_id}", { params: { path: { ...path.value, article_url_id: id } } }));
  void router.push({ name: "tracking", params: { ws: ws.value, brand: brand.value } });
}
</script>

<template>
  <div>
    <AsyncState :s="s" :rows="6">
      <template v-if="s.data.value">
        <div class="page-head spread">
          <div>
            <h1>{{ s.data.value.article.title || s.data.value.article.url }}</h1>
            <p class="sub"><a :href="s.data.value.article.url" target="_blank" rel="noopener noreferrer">{{ s.data.value.article.url }}</a> · 发布于 {{ dateTime(s.data.value.article.published_at) }}</p>
          </div>
          <div class="row">
            <select v-model.number="days"><option :value="7">近 7 日</option><option :value="30">近 30 日</option><option :value="90">近 90 日</option></select>
            <button class="danger" @click="remove">取消追踪</button>
          </div>
        </div>
        <div class="grid grid-4">
          <div class="card"><div class="muted">被搜到</div><div class="big">{{ s.data.value.stats.referenced }}</div></div>
          <div class="card"><div class="muted">被引用</div><div class="big">{{ s.data.value.stats.cited }}</div><div class="muted small">其中品牌被提及 {{ s.data.value.stats.cited_with_mention }}</div></div>
          <div class="card"><div class="muted">被引率</div><div class="big">{{ pct(s.data.value.stats.citation_rate, 2) }}</div><div class="muted small">{{ s.data.value.stats.cited }}/{{ s.data.value.stats.valid_answers }}</div></div>
          <div class="card">
            <div class="muted">收录滞后期</div>
            <div class="small">首次被搜到：{{ s.data.value.milestones.first_referenced ?? "—" }}（{{ s.data.value.milestones.days_to_referenced ?? "—" }} 天）</div>
            <div class="small">首次被引用：{{ s.data.value.milestones.first_cited ?? "—" }}（{{ s.data.value.milestones.days_to_cited ?? "—" }} 天）</div>
            <div class="small">首次带来提及：{{ s.data.value.milestones.first_mention ?? "—" }}（{{ s.data.value.milestones.days_to_mention ?? "—" }} 天）</div>
          </div>
        </div>
        <div class="grid grid-2" style="margin-top: 12px">
          <div class="card">
            <h2>每日被引用次数</h2>
            <Sparkbars :values="cited" :labels="s.data.value.daily.map((d) => shortDate(d.run_date))" unit="次" />
            <p class="muted small">{{ s.data.value.window.start }} — {{ s.data.value.window.end }}</p>
          </div>
          <div class="card">
            <h2>四象限（{{ s.data.value.quadrant_scope === "target_question" ? "目标问题的回答" : "全部问题的回答" }}）</h2>
            <QuadrantBar :cells="s.data.value.quadrants" legend />
            <div class="row num" style="margin-top: 8px"><span v-for="(n, q) in s.data.value.quadrants" :key="q" class="tag">{{ QUADRANT_LABEL[q] }} {{ n }}</span></div>
          </div>
        </div>
        <div class="grid grid-2" style="margin-top: 12px">
          <div class="card table-wrap">
            <h2>按平台</h2>
            <p v-if="!s.data.value.by_platform.length" class="muted">还没有平台引用过它</p>
            <table v-else class="data">
              <thead><tr><th>平台</th><th class="r">被搜到</th><th class="r">被引用</th><th class="r">被引用且提及</th></tr></thead>
              <tbody><tr v-for="p in s.data.value.by_platform" :key="p.platform_code"><td>{{ p.platform_name }}</td><td class="r">{{ p.referenced }}</td><td class="r">{{ p.cited }}</td><td class="r">{{ p.cited_with_mention }}</td></tr></tbody>
            </table>
          </div>
          <div class="card table-wrap">
            <h2>最近的引用记录</h2>
            <p v-if="!s.data.value.recent.length" class="muted">暂无</p>
            <table v-else class="data">
              <thead><tr><th>日期</th><th>问题</th><th>平台</th><th>引用</th></tr></thead>
              <tbody>
                <tr v-for="r in s.data.value.recent" :key="r.answer_id" class="clickable" @click="router.push({ name: 'answer', params: { ws, brand, answer: r.answer_id } })">
                  <td class="num">{{ r.run_date }}</td><td>{{ r.question }}</td><td>{{ r.platform_code }}</td>
                  <td>{{ r.is_cited ? (r.mentioned ? "被引用 · 已提及" : "被引用 · 未提及") : "仅被搜到" }}</td>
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
.big { font-size: 26px; font-weight: 600; }
.small { font-size: 12px; }
</style>
