<script setup lang="ts">
// E-14 人工校正（一屏 + 快捷键）与 E-15 准确率趋势。随机抽检，校正值经 answer_effective 立即回流全部指标，
// 同时沉淀为评测集；某平台准确率持续偏低就调整权重或加一层本地复核。
import { computed, ref } from "vue";
import { api, unwrap } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import CorrectionDesk, { type DeskItem } from "../components/CorrectionDesk.vue";
import ExportPng from "../components/ExportPng.vue";
import { useAsync } from "../lib/async";
import { useBrand } from "../lib/brand";
import { pct, shortDate } from "../lib/format";

const { path } = useBrand();
const days = ref(7);
const field = ref<"mention_position" | "sentiment">("mention_position");
const queue = useAsync(() => unwrap(api.GET("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/monitor/corrections/queue", { params: { path: path.value, query: { days: days.value, size: 20 } } })), [days]);
const accuracy = useAsync(() => unwrap(api.GET("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/monitor/corrections/accuracy", { params: { path: path.value, query: { days: 30 } } })));
const trend = useAsync(() => unwrap(api.GET("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/monitor/corrections/accuracy-trend", { params: { path: path.value, query: { weeks: 12, field: field.value } } })), [field]);

const items = computed<DeskItem[]>(() => {
  const q = queue.data.value;
  return (q?.items ?? []).map((it) => ({ ...it, highlight_own: q!.highlight_own, highlight_competitors: q!.highlight_competitors }));
});
function submit(item: DeskItem, f: "mention_position" | "sentiment", value: number | string | null) {
  return unwrap(api.POST("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/monitor/answers/{answer_id}/correct", {
    params: { path: { ...path.value, answer_id: item.id } },
    body: { field: f, value },
  }));
}
function refreshStats() {
  void accuracy.reload();
  void trend.reload();
}
const LOW = 0.9;
const MIN_SAMPLES = 10; // 一周抽检少于 10 条，准确率只作参考
</script>

<template>
  <div>
    <div class="page-head spread">
      <div><h1>人工校正</h1><p class="sub">从近 {{ days }} 天还没人看过的回答里随机抽 20 条。正式接客户前要求提及判定准确率 &gt; 90%</p></div>
      <div class="row"><select v-model.number="days" aria-label="时间范围"><option :value="7">近 7 日</option><option :value="30">近 30 日</option></select><button @click="queue.reload()">换一批</button></div>
    </div>

    <AsyncState :s="queue" :empty="!items.length" empty-text="这段时间的回答都已看过">
      <p v-if="queue.data.value" class="muted small">还有 {{ queue.data.value.unreviewed_total }} 条没人看过</p>
      <CorrectionDesk :items="items" :submit="submit" @saved="refreshStats" />
    </AsyncState>

    <div class="stack" style="margin-top: 16px">
      <div class="card table-wrap">
        <div class="spread"><h2>准确率（近 30 日）</h2><ExportPng name="判定准确率" /></div>
        <AsyncState :s="accuracy" :empty="!accuracy.data.value?.length" empty-text="还没有抽检记录">
          <table class="data">
            <thead><tr><th>平台</th><th>字段</th><th class="r">抽检</th><th class="r">改判</th><th class="r">准确率</th></tr></thead>
            <tbody>
              <tr v-for="r in accuracy.data.value ?? []" :key="r.platform_code + r.field">
                <td>{{ r.platform_name }}</td><td>{{ r.field === "mention_position" ? "提及判定" : "情感" }}</td>
                <td class="r">{{ r.reviewed }}</td><td class="r">{{ r.changed }}</td>
                <td class="r"><b>{{ pct(r.accuracy) }}</b><span v-if="r.field === 'mention_position' && r.accuracy !== null && r.accuracy < LOW && r.reviewed >= MIN_SAMPLES" class="tag"><span class="dot" style="background: var(--critical)" />低于 90%</span><span v-else-if="r.reviewed < MIN_SAMPLES" class="muted small"> 样本少</span></td>
              </tr>
            </tbody>
          </table>
        </AsyncState>
      </div>
      <div class="card table-wrap">
        <div class="spread">
          <h2>准确率趋势（按周）</h2>
          <div class="row"><select v-model="field" aria-label="字段"><option value="mention_position">提及判定</option><option value="sentiment">情感</option></select><ExportPng :name="`${field === 'mention_position' ? '提及判定' : '情感'}准确率趋势`" /></div>
        </div>
        <AsyncState :s="trend" :empty="!trend.data.value?.rows.length" empty-text="还没有抽检记录">
          <template v-if="trend.data.value">
            <p class="muted small">每格 = 判定正确 / 抽检数；少于 {{ MIN_SAMPLES }} 条的周只作参考（灰字），低于 90% 标红</p>
            <table class="data trend">
              <thead><tr><th>平台</th><th v-for="w in trend.data.value.weeks" :key="w" class="r">{{ shortDate(w) }}</th></tr></thead>
              <tbody>
                <tr v-for="r in trend.data.value.rows" :key="r.platform_code + r.judge">
                  <td class="nowrap">{{ r.platform_name }}<div v-if="r.judge === 'llm'" class="muted small">本地模型补算</div></td>
                  <td v-for="c in r.weeks" :key="c.week" class="r" :class="{ thin: c.reviewed && c.reviewed < MIN_SAMPLES, low: c.accuracy !== null && c.accuracy < LOW && c.reviewed >= MIN_SAMPLES }" :title="c.reviewed ? `${c.reviewed - c.changed}/${c.reviewed}` : '这周没有抽检'">
                    <template v-if="c.reviewed">{{ pct(c.accuracy, 0) }}<div class="small frac">{{ c.reviewed - c.changed }}/{{ c.reviewed }}</div></template>
                    <span v-else class="muted">·</span>
                  </td>
                </tr>
              </tbody>
            </table>
          </template>
        </AsyncState>
      </div>
    </div>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
.nowrap { white-space: nowrap; }
.trend td, .trend th { padding: 6px 6px; }
.frac { color: var(--muted); }
.thin { color: var(--muted); }
.low { color: var(--critical); font-weight: 600; }
</style>
