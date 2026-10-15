<script setup lang="ts">
// D-09 视频统计 + 结论式提示：不只摆分布，直接告诉运营「该往哪投」。结论由后端按规则生成，样本不够时不下结论。
import { computed, ref } from "vue";
import { api, unwrap } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import ExportPng from "../components/ExportPng.vue";
import FilterBar from "../components/FilterBar.vue";
import MeterBar from "../components/MeterBar.vue";
import { useAsync } from "../lib/async";
import { useBrand } from "../lib/brand";
import { frac, pct } from "../lib/format";
import { usePlatformNames } from "../lib/platforms";

const { path } = useBrand();
const platformName = usePlatformNames();
const days = ref(30);
const tiers = ref("");
const platforms = ref("");
const s = useAsync(
  () =>
    unwrap(api.GET("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/monitor/videos", {
      params: { path: path.value, query: { days: days.value, tiers: tiers.value || null, platforms: platforms.value || null } },
    })),
  [days, tiers, platforms],
);
const totalRefs = computed(() => Object.values(s.data.value?.sources ?? {}).reduce((a, b) => a + b, 0));
</script>

<template>
  <div>
    <div class="page-head"><h1>视频统计</h1><p class="sub">AI 回答里引用的视频：哪个平台爱引视频、视频来自哪里</p></div>
    <FilterBar v-model:days="days" v-model:tiers="tiers" v-model:platforms="platforms" :day-options="[7, 14, 30, 90]" />
    <AsyncState :s="s" :empty="!s.data.value?.platforms.length" empty-text="这个窗口还没有检测数据">
      <template v-if="s.data.value">
        <div class="card">
          <h2>结论</h2>
          <ul v-if="s.data.value.conclusions.length" class="conclusions">
            <li v-for="c in s.data.value.conclusions" :key="c">{{ c }}</li>
          </ul>
          <p v-else class="muted">样本还不够下结论（单个平台视频引用少于 5 条时不判断集中度）</p>
        </div>
        <div class="grid grid-2" style="margin-top: 12px">
          <div class="card table-wrap">
            <div class="spread"><h2>各平台</h2><ExportPng name="视频各平台" /></div>
            <table class="data">
              <thead><tr><th>平台</th><th>带视频的回答</th><th class="r">视频引用</th><th>主要来源</th></tr></thead>
              <tbody>
                <tr v-for="p in s.data.value.platforms" :key="p.platform_code">
                  <td>{{ p.platform_name }}</td>
                  <td><MeterBar :value="p.with_video.value" color="var(--series-1)" :width="90" :label="`${pct(p.with_video.value)}（${frac(p.with_video.x, p.with_video.n)}）`" /></td>
                  <td class="r">{{ p.refs }}</td>
                  <td class="small">{{ Object.entries(p.sources).map(([k, v]) => `${k} ${v}`).join("、") || "—" }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <div class="card table-wrap">
            <div class="spread"><h2>视频来源（全部平台）</h2><ExportPng name="视频来源" /></div>
            <p v-if="!totalRefs" class="muted">没有视频引用</p>
            <table v-else class="data">
              <tbody>
                <tr v-for="(n, src) in s.data.value.sources" :key="src">
                  <td>{{ src }}</td>
                  <td><MeterBar :value="n / totalRefs" color="var(--series-1)" :width="120" :label="`${pct(n / totalRefs)}（${n}/${totalRefs}）`" /></td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
        <div v-if="s.data.value.top_videos.length" class="card table-wrap" style="margin-top: 12px">
          <h2>被引用最多的视频</h2>
          <table class="data">
            <thead><tr><th>视频</th><th>来源</th><th>作者</th><th class="r">被引次数</th><th>平台</th></tr></thead>
            <tbody>
              <tr v-for="v in s.data.value.top_videos" :key="(v.url ?? '') + v.title">
                <td><a v-if="v.url" :href="v.url" target="_blank" rel="noopener noreferrer">{{ v.title || v.url }}</a><span v-else>{{ v.title }}</span></td>
                <td>{{ v.source }}</td>
                <td>{{ v.author ?? "—" }}</td>
                <td class="r">{{ v.count }}</td>
                <td class="small">{{ v.platforms.map(platformName).join("、") }}</td>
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
.conclusions { margin: 0; padding-left: 18px; }
.conclusions li + li { margin-top: 6px; }
</style>
