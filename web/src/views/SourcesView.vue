<script setup lang="ts">
// E-04 信源平台权重表：AI 平台 × 信源域名的被引率，热力表（单色阶，越深被引率越高）。
// 格内始终写「被引/出现」，颜色只是辅助；出现次数太少（< 3）的格子不上色，免得小样本看起来很「热」。
import { computed, ref } from "vue";
import { api, unwrap } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import ExportPng from "../components/ExportPng.vue";
import FilterBar from "../components/FilterBar.vue";
import { useAsync } from "../lib/async";
import { useBrand } from "../lib/brand";
import { OWNER_LABEL, frac, pct } from "../lib/format";

const { path } = useBrand();
const days = ref(30);
const tiers = ref("");
const platforms = ref("");
const s = useAsync(
  () =>
    unwrap(api.GET("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/tracking/platform-weights", {
      params: { path: path.value, query: { days: days.value, tiers: tiers.value || null, platforms: platforms.value || null } },
    })),
  [days, tiers, platforms],
);
const MIN_N = 3;
const STEPS = [0.2, 0.4, 0.6, 0.8];
function step(cited: number, referenced: number): number {
  if (referenced < MIN_N || cited === 0) return 0; // 从没被引用的格子不上色，留白就是「冷」
  const r = cited / referenced;
  return STEPS.filter((t) => r >= t).length + 1;
}
function cellStyle(cited: number, referenced: number) {
  const k = step(cited, referenced);
  return k ? { background: `var(--seq-${k})`, color: `var(--seq-ink-${k})` } : {};
}
const platformCodes = computed(() => Object.keys(s.data.value?.platforms ?? {}));
const OWNER_DOT: Record<string, string> = { own: "var(--series-1)", competitor: "var(--series-2)", third: "var(--deemph)" };
</script>

<template>
  <div>
    <div class="page-head"><h1>信源平台权重</h1><p class="sub">各 AI 平台最爱引用哪些网站：被引率 = 被引用次数 / 出现在信源列表里的次数。直接决定发稿预算往哪投</p></div>
    <FilterBar v-model:days="days" v-model:tiers="tiers" v-model:platforms="platforms" :day-options="[7, 14, 30, 90]" />
    <AsyncState :s="s" :empty="!s.data.value?.domains.length" empty-text="这个窗口还没有信源数据">
      <template v-if="s.data.value">
        <div class="card table-wrap">
          <div class="spread"><h2>按归属：哪类内容最容易被引</h2><ExportPng name="信源按归属" /></div>
          <table class="data">
            <thead><tr><th>归属</th><th v-for="p in platformCodes" :key="p" class="r">{{ s.data.value.platforms[p] }}</th></tr></thead>
            <tbody>
              <tr v-for="o in s.data.value.by_owner" :key="o.owner_type">
                <td><span class="dot" :style="{ background: OWNER_DOT[o.owner_type] }" /> {{ OWNER_LABEL[o.owner_type] ?? o.owner_type }}</td>
                <td v-for="p in platformCodes" :key="p" class="r">
                  <template v-if="o.by_platform[p]">{{ pct(o.by_platform[p].value) }}<div class="muted small">{{ frac(o.by_platform[p].x, o.by_platform[p].n) }}</div></template>
                  <span v-else class="muted">—</span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="card table-wrap" style="margin-top: 12px">
          <div class="spread">
            <h2>按域名（共 {{ s.data.value.total_domains }} 个，按被引次数排前 {{ s.data.value.domains.length }}）</h2>
            <div class="legend small" aria-label="图例：颜色越深被引率越高">
              <span class="muted">被引率</span>
              <span v-for="k in 5" :key="k" class="key" :style="{ background: `var(--seq-${k})` }" />
              <span class="muted">低 → 高；未被引用或出现 &lt; {{ MIN_N }} 次不上色</span>
            </div>
            <ExportPng name="信源平台权重" />
          </div>
          <table class="data heat">
            <thead><tr><th>域名</th><th class="r">整体被引率</th><th v-for="p in platformCodes" :key="p" class="r">{{ s.data.value.platforms[p] }}</th></tr></thead>
            <tbody>
              <tr v-for="d in s.data.value.domains" :key="d.domain">
                <td><span class="dot" :style="{ background: OWNER_DOT[d.owner_type] }" :title="OWNER_LABEL[d.owner_type]" /> {{ d.domain }} <span class="muted small">{{ OWNER_LABEL[d.owner_type] }}</span></td>
                <td class="r">{{ pct(d.citation_rate.value) }}<div class="muted small">{{ frac(d.citation_rate.x, d.citation_rate.n) }}</div></td>
                <td v-for="p in platformCodes" :key="p" class="r cell" :style="d.by_platform[p] ? cellStyle(d.by_platform[p].cited, d.by_platform[p].referenced) : {}" :title="d.by_platform[p] ? `${s.data.value.platforms[p]}：被引 ${d.by_platform[p].cited} / 出现 ${d.by_platform[p].referenced}` : '未出现'">
                  <template v-if="d.by_platform[p]">{{ d.by_platform[p].cited }}/{{ d.by_platform[p].referenced }}</template>
                  <span v-else class="muted">—</span>
                </td>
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
.legend { display: inline-flex; align-items: center; gap: 4px; }
.key { width: 18px; height: 10px; border-radius: 2px; display: inline-block; }
table.heat td.cell { border-left: 2px solid var(--surface); font-variant-numeric: tabular-nums; }
</style>
