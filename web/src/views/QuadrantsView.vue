<script setup lang="ts">
// E-01 四象限诊断（纯规则，零 LLM 成本）：每个象限都对应一个优化动作
import { computed, ref } from "vue";
import { useRouter } from "vue-router";
import { api, unwrap } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import ExportPng from "../components/ExportPng.vue";
import FilterBar from "../components/FilterBar.vue";
import QuadrantBar from "../components/QuadrantBar.vue";
import { useAsync } from "../lib/async";
import { useBrand } from "../lib/brand";
import { QUADRANT_LABEL, frac, pct } from "../lib/format";

const router = useRouter();
const { path, ws, brand } = useBrand();
const days = ref(7);
const tiers = ref("");
const platforms = ref("");
const s = useAsync(
  () =>
    unwrap(api.GET("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/tracking/quadrants", {
      params: { path: path.value, query: { days: days.value, tiers: tiers.value || null, platforms: platforms.value || null } },
    })),
  [days, tiers, platforms],
);
const ORDER = ["ideal", "cited_no_brand", "found_not_cited", "not_found"];
const overallCells = computed(() => Object.fromEntries((s.data.value?.overall ?? []).map((c) => [c.quadrant, c.x])));
const COLOR: Record<string, string> = { ideal: "var(--series-1)", cited_no_brand: "var(--series-2)", found_not_cited: "var(--series-3)", not_found: "var(--series-4)" };
function drill(q: string) {
  void router.push({ name: "answers", params: { ws: ws.value, brand: brand.value }, query: { quadrant: q } });
}
</script>

<template>
  <div>
    <div class="page-head"><h1>四象限诊断</h1><p class="sub">以「我的内容」为视角：自有域名与登记文章算我的内容。还没维护自有域名时，所有回答都会落在「没被搜到」</p></div>
    <FilterBar v-model:days="days" v-model:tiers="tiers" v-model:platforms="platforms" />
    <AsyncState :s="s" :empty="!s.data.value?.overall.some((c) => c.n > 0)" empty-text="这个窗口还没有检测数据">
      <template v-if="s.data.value">
        <div class="grid grid-4">
          <div v-for="c in s.data.value.overall" :key="c.quadrant" class="card cell">
            <div class="row"><span class="sw" :style="{ background: COLOR[c.quadrant] }" /><b>{{ c.label }}</b></div>
            <div class="big">{{ pct(c.value) }}</div>
            <div class="muted num">{{ frac(c.x, c.n) }} 条回答</div>
            <div class="muted small">{{ c.meaning }}</div>
            <div class="small">→ {{ c.action }}</div>
            <button class="link small" @click="drill(c.quadrant)">看这些回答</button>
          </div>
        </div>
        <div class="card table-wrap" style="margin-top: 12px">
          <div class="spread"><h2>按平台</h2><ExportPng name="四象限按平台" /></div>
          <div class="overall"><span class="muted small">整体</span><QuadrantBar :cells="overallCells" legend /></div>
          <table class="data">
            <thead><tr><th>平台</th><th style="width: 40%">构成</th><th v-for="q in ORDER" :key="q" class="r">{{ QUADRANT_LABEL[q] }}</th></tr></thead>
            <tbody>
              <tr v-for="r in s.data.value.by_platform" :key="r.key">
                <td>{{ r.label }}</td><td><QuadrantBar :cells="r.cells" /></td>
                <td v-for="q in ORDER" :key="q" class="r">{{ r.cells[q] }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="card table-wrap" style="margin-top: 12px">
          <div class="spread"><h2>按问题（「没被搜到」占比高的排前面：最该补内容）</h2><ExportPng name="四象限按问题" /></div>
          <table class="data">
            <thead><tr><th>问题</th><th style="width: 30%">构成</th><th v-for="q in ORDER" :key="q" class="r">{{ QUADRANT_LABEL[q] }}</th></tr></thead>
            <tbody>
              <tr v-for="r in s.data.value.by_question" :key="r.key">
                <td>{{ r.label }}</td><td><QuadrantBar :cells="r.cells" /></td>
                <td v-for="q in ORDER" :key="q" class="r">{{ r.cells[q] }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </template>
    </AsyncState>
  </div>
</template>

<style scoped>
.cell { display: flex; flex-direction: column; gap: 4px; }
.big { font-size: 26px; font-weight: 600; }
.small { font-size: 12px; }
.overall { margin-bottom: 12px; }
.sw { width: 10px; height: 10px; border-radius: 2px; display: inline-block; }
</style>
