<script setup lang="ts">
// E-14 人工校正（MVP 简化：列表 + 改判定，快捷键后置）。随机抽检，结果回流全部指标并计入准确率
import { ref } from "vue";
import { ApiError, api, unwrap, type Schemas } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import Highlighted from "../components/Highlighted.vue";
import { useAsync } from "../lib/async";
import { useBrand } from "../lib/brand";
import { SENTIMENT_LABEL, pct } from "../lib/format";

const { path } = useBrand();
const days = ref(7);
const queue = useAsync(() => unwrap(api.GET("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/monitor/corrections/queue", { params: { path: path.value, query: { days: days.value, size: 10 } } })), [days]);
const accuracy = useAsync(() => unwrap(api.GET("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/monitor/corrections/accuracy", { params: { path: path.value, query: { days: 30 } } })));
const done = ref(new Set<number>());
const error = ref("");

async function judge(item: Schemas["QueueItem"], position: number | null | "same", sentiment: string | null | "same") {
  error.value = "";
  const call = (field: "mention_position" | "sentiment", value: number | string | null) =>
    unwrap(api.POST("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/monitor/answers/{answer_id}/correct", {
      params: { path: { ...path.value, answer_id: item.id } },
      body: { field, value },
    }));
  try {
    await call("mention_position", position === "same" ? (item.mention_position ?? null) : position);
    await call("sentiment", sentiment === "same" ? (item.sentiment ?? null) : sentiment);
    done.value = new Set([...done.value, item.id]);
    void accuracy.reload();
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "保存失败";
  }
}
const pos = ref<Record<number, string>>({});
const sen = ref<Record<number, string>>({});
</script>

<template>
  <div>
    <div class="page-head spread">
      <div><h1>人工校正</h1><p class="sub">从近 {{ days }} 天还没人看过的回答里随机抽 10 条。正式接客户前要求提及判定准确率 &gt; 90%</p></div>
      <div class="row"><select v-model.number="days"><option :value="7">近 7 日</option><option :value="30">近 30 日</option></select><button @click="queue.reload()">换一批</button></div>
    </div>
    <div class="card table-wrap" style="margin-bottom: 12px">
      <h2>供应商判定准确率（近 30 日）</h2>
      <AsyncState :s="accuracy" :empty="!accuracy.data.value?.length" empty-text="还没有抽检记录">
        <table class="data">
          <thead><tr><th>平台</th><th>字段</th><th class="r">抽检</th><th class="r">改判</th><th class="r">准确率</th></tr></thead>
          <tbody>
            <tr v-for="r in accuracy.data.value ?? []" :key="r.platform_code + r.field">
              <td>{{ r.platform_name }}</td><td>{{ r.field === "mention_position" ? "提及判定" : "情感" }}</td>
              <td class="r">{{ r.reviewed }}</td><td class="r">{{ r.changed }}</td>
              <td class="r"><b>{{ pct(r.accuracy) }}</b><span v-if="r.field === 'mention_position' && r.accuracy !== null && r.accuracy < 0.9" class="tag"><span class="dot" style="background: var(--critical)" />低于 90%</span></td>
            </tr>
          </tbody>
        </table>
      </AsyncState>
    </div>
    <p v-if="error" class="notice err">{{ error }}</p>
    <AsyncState :s="queue" :empty="!queue.data.value?.items.length" empty-text="这段时间的回答都已看过">
      <template v-if="queue.data.value">
        <p class="muted small">未抽检 {{ queue.data.value.unreviewed_total }} 条</p>
        <div v-for="it in queue.data.value.items" :key="it.id" class="card item" :class="{ done: done.has(it.id) }">
          <div class="spread"><b>{{ it.question }}</b><span class="muted">{{ it.run_date }} · {{ it.platform_name }}</span></div>
          <p class="answer"><Highlighted :text="it.answer_text" :own="queue.data.value.highlight_own" :competitors="queue.data.value.highlight_competitors" /></p>
          <div class="row">
            <span>供应商判定：<b>{{ it.mention_position ? `第 ${it.mention_position} 位` : "未提及" }}</b> · <b>{{ it.sentiment ? SENTIMENT_LABEL[it.sentiment] : "无情感" }}</b></span>
            <span v-if="done.has(it.id)" class="tag"><span class="dot" style="background: var(--good)" />已处理</span>
          </div>
          <div v-if="!done.has(it.id)" class="row" style="margin-top: 8px">
            <button class="primary" @click="judge(it, 'same', 'same')">判定正确</button>
            <select v-model="pos[it.id]" aria-label="改提及位置"><option value="">改提及位置…</option><option value="none">未提及</option><option v-for="n in 10" :key="n" :value="String(n)">第 {{ n }} 位</option></select>
            <select v-model="sen[it.id]" aria-label="改情感"><option value="">改情感…</option><option value="positive">正面</option><option value="neutral">中性</option><option value="negative">负面</option><option value="none">无</option></select>
            <button
              :disabled="!pos[it.id] && !sen[it.id]"
              @click="judge(it, pos[it.id] ? (pos[it.id] === 'none' ? null : Number(pos[it.id])) : 'same', sen[it.id] ? (sen[it.id] === 'none' ? null : sen[it.id]) : 'same')"
            >保存改判</button>
          </div>
        </div>
      </template>
    </AsyncState>
  </div>
</template>

<style scoped>
.item { margin-bottom: 10px; }
.item.done { opacity: 0.6; }
.answer { max-height: 220px; overflow: auto; background: var(--surface-2); padding: 8px 10px; border-radius: 6px; }
.small { font-size: 12px; }
</style>
