<script setup lang="ts">
// 内容效果：已经发布出去的文章，被 AI 搜到 / 引用 / 带出品牌了多少次，发出后多少天开始见效
import { computed, ref } from "vue";
import { api, unwrap } from "../../api/client";
import AsyncState from "../../components/AsyncState.vue";
import Sparkbars from "../../components/Sparkbars.vue";
import { useAsync } from "../../lib/async";
import { frac, pct, shortDate } from "../../lib/format";
import { ctx } from "../session";

const days = ref(30);
const s = useAsync(
  () => unwrap(api.GET("/api/client/tracking/articles", { params: { query: { brand_id: ctx.brandId!, days: days.value } } })),
  [() => ctx.brandId, days],
);
const labels = computed(() => {
  const w = s.data.value?.window;
  if (!w) return [];
  const start = new Date(`${w.start}T00:00:00+08:00`);
  return Array.from({ length: days.value }, (_, i) => shortDate(new Date(start.getTime() + i * 86400000).toISOString()));
});
const lag = (d: number | null | undefined) => (d === null || d === undefined ? "—" : `${d} 天`);
</script>

<template>
  <div>
    <div class="page-head spread">
      <div><h1>内容效果</h1><p class="sub">已经发布出去的文章被 AI 用了多少次。「见效」是发出后几天第一次被引用</p></div>
      <select v-model.number="days" aria-label="时间范围"><option :value="30">近 30 天</option><option :value="90">近 90 天</option><option :value="180">近 180 天</option></select>
    </div>
    <AsyncState :s="s" :empty="!s.data.value?.items.length" empty-text="还没有发布的文章" :rows="5">
      <template v-if="s.data.value">
        <div class="card table-wrap">
          <table class="data">
            <thead><tr><th>文章</th><th class="r">被搜到</th><th class="r">被引用</th><th class="r hide-sm">带出品牌</th><th class="r">引用率</th><th class="r">见效</th><th class="hide-sm">每日被引用</th></tr></thead>
            <tbody>
              <tr v-for="a in s.data.value.items" :key="a.url">
                <td><a :href="a.url" target="_blank" rel="noopener noreferrer nofollow">{{ a.title || a.url }}</a><div class="muted small">{{ a.published_at ? shortDate(a.published_at) + " 发布" : "" }}</div></td>
                <td class="r">{{ a.referenced }}</td>
                <td class="r">{{ a.cited }}</td>
                <td class="r hide-sm">{{ a.cited_with_mention }}</td>
                <td class="r">{{ pct(a.citation_rate.value, 2) }} <span class="muted small">{{ frac(a.citation_rate.x, a.citation_rate.n) }}</span></td>
                <td class="r nowrap">{{ lag(a.days_to_cited) }}</td>
                <td class="hide-sm"><Sparkbars :values="a.daily_cited" :labels="labels" unit="次" /></td>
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
