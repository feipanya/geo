<script setup lang="ts">
// E-05 运营中心：每日一屏，按问题列出当天结果。单问题每天只有几条回答，所以当天只给原始计数，
// 升降按 7 日滚动判，且只在显著时标 ▲▼（《技术方案》§9.3）——多数时候会写「样本不足」，这是如实的。
import { ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { api, unwrap } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import { useAsync } from "../lib/async";
import { useBrand } from "../lib/brand";
import { REASON_LABEL, TIER_LABEL, frac, pct, pp, rank } from "../lib/format";

const route = useRoute();
const router = useRouter();
const { path, ws, brand } = useBrand();
const runDate = ref<string>((route.query.run_date as string) ?? "");
const tiers = ref("");
const s = useAsync(
  () =>
    unwrap(api.GET("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/operation/daily", {
      params: { path: path.value, query: { run_date: runDate.value || null, tiers: tiers.value || null } },
    })),
  [runDate, tiers],
);
watch(
  () => s.data.value?.run_date,
  (d) => d && !runDate.value && (runDate.value = d),
);
const STATUS: Record<string, [string, string]> = {
  declined: ["▼ 下滑", "var(--critical)"],
  negative_new: ["⚠ 负面新增", "var(--serious)"],
  improved: ["▲ 改善", "var(--good-text)"],
  stable: ["稳定", "var(--muted)"],
};
const ATTR: Record<string, string> = { succeeded: "已归因", failed: "归因失败", skipped: "无需归因" };
function open(qid: number) {
  void router.push({ name: "operation-question", params: { ws: ws.value, brand: brand.value, question: qid }, query: { run_date: runDate.value } });
}
</script>

<template>
  <div>
    <div class="page-head spread">
      <div><h1>运营中心</h1><p class="sub">每天一屏：哪些问题变了、为什么、下一步做什么。每条建议都能一键建成内容任务</p></div>
      <div class="row">
        <label class="row small">日期<input v-model="runDate" type="date" :max="s.data.value?.latest_run_date ?? undefined" /></label>
        <select v-model="tiers" aria-label="层级">
          <option value="">客户问题（不含对照组）</option><option value="core">核心层</option><option value="important">重要层</option><option value="longtail">长尾层</option>
        </select>
      </div>
    </div>
    <AsyncState :s="s" :empty="!s.data.value?.items.length" :empty-text="`${runDate || '这一天'}没有检测结果`">
      <template v-if="s.data.value">
        <div class="row" style="margin-bottom: 12px">
          <span v-for="(n, k) in s.data.value.counts" :key="k" class="tag"><span class="dot" :style="{ background: STATUS[k][1] }" />{{ STATUS[k][0] }} {{ n }}</span>
        </div>
        <div class="card table-wrap">
          <table class="data">
            <thead><tr><th>问题</th><th class="r">当天提及</th><th class="r">平均排名</th><th class="r">负面</th><th>近 7 日 vs 前 7 日</th><th>状态</th><th>归因</th></tr></thead>
            <tbody>
              <tr v-for="r in s.data.value.items" :key="r.question_id" class="clickable" tabindex="0" @click="open(r.question_id)" @keydown.enter="open(r.question_id)">
                <td>{{ r.question }}<div class="muted small">{{ TIER_LABEL[r.tier] }}</div></td>
                <td class="r">{{ frac(r.day.x, r.day.n) }}</td>
                <td class="r">{{ rank(r.avg_rank) }}</td>
                <td class="r">{{ r.negative || "—" }}</td>
                <td class="small">
                  {{ frac(r.rolling.x, r.rolling.n) }}（{{ pct(r.rolling.value) }}） vs {{ frac(r.rolling.previous.x, r.rolling.previous.n) }}
                  <div class="muted">{{ r.rolling.significant ? pp(r.rolling.change_pp) : REASON_LABEL[r.rolling.reason] }}</div>
                </td>
                <td><span class="status" :style="{ color: STATUS[r.status][1] }">{{ STATUS[r.status][0] }}</span></td>
                <td class="small muted">{{ r.attribution ? ATTR[r.attribution] : "未生成" }}</td>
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
.status { font-size: 13px; white-space: nowrap; }
</style>
