<script setup lang="ts">
// E-14 跨客户校正队列（仅 owner）：每周质量抽检 SOP 一次抽全部在服客户（试用 / 正式 / 暂停）。
// 校正仍提交到各品牌下的校正端点，按客户作用域写入，校正值立即回流该客户的指标。
import { computed, ref } from "vue";
import { api, unwrap } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import CorrectionDesk, { type DeskItem } from "../components/CorrectionDesk.vue";
import { useAsync } from "../lib/async";

const days = ref(7);
const queue = useAsync(() => unwrap(api.GET("/api/system/corrections/queue", { params: { query: { days: days.value, size: 30 } } })), [days]);
const raw = computed(() => queue.data.value?.items ?? []);
const items = computed<DeskItem[]>(() => raw.value.map((it) => ({ ...it, context: `${it.workspace_name} / ${it.brand_name}` })));
function submit(item: DeskItem, field: "mention_position" | "sentiment", value: number | string | null) {
  const it = raw.value.find((x) => x.id === item.id)!;
  return unwrap(api.POST("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/monitor/answers/{answer_id}/correct", {
    params: { path: { workspace_id: it.workspace_id, brand_id: it.brand_id, answer_id: it.id } },
    body: { field, value },
  }));
}
const clients = computed(() => new Set(raw.value.map((it) => it.workspace_id)).size);
</script>

<template>
  <div>
    <div class="page-head spread">
      <div>
        <h1>跨客户校正队列</h1>
        <p class="sub">从全部在服客户近 {{ days }} 天还没人看过的回答里随机抽 30 条；各客户自己的准确率与趋势在品牌页「人工校正」里看。</p>
      </div>
      <div class="row"><select v-model.number="days" aria-label="时间范围"><option :value="7">近 7 日</option><option :value="30">近 30 日</option></select><button @click="queue.reload()">换一批</button></div>
    </div>
    <AsyncState :s="queue" :empty="!items.length" empty-text="这段时间各客户的回答都已看过">
      <p v-if="queue.data.value" class="muted small">本批来自 {{ clients }} 个客户；全部客户还有 {{ queue.data.value.unreviewed_total }} 条没人看过</p>
      <CorrectionDesk :items="items" :submit="submit" />
    </AsyncState>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
</style>
