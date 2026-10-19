<script setup lang="ts">
// 问答明细：每条 AI 回答里品牌有没有被提到、排第几、我方内容有没有被引用；点开看原文与证据
import { ref, watch } from "vue";
import { useRouter } from "vue-router";
import { api, unwrap } from "../../api/client";
import AsyncState from "../../components/AsyncState.vue";
import { useAsync } from "../../lib/async";
import { QUADRANT_LABEL, SENTIMENT_LABEL } from "../../lib/format";
import { ctx } from "../session";

type Quadrant = "ideal" | "cited_no_brand" | "found_not_cited" | "not_found";
const router = useRouter();
const days = ref(7);
const questionId = ref<number | null>(null);
const mentioned = ref<"" | "yes" | "no">("");
const quadrant = ref<"" | Quadrant>("");
const page = ref(1);
const s = useAsync(
  () =>
    unwrap(api.GET("/api/client/monitor/answers", {
      params: {
        query: {
          brand_id: ctx.brandId!, days: days.value, question_id: questionId.value, page: page.value,
          mentioned: mentioned.value === "" ? null : mentioned.value === "yes", quadrant: quadrant.value || null,
        },
      },
    })),
  [() => ctx.brandId, days, questionId, mentioned, quadrant, page],
);
watch([days, questionId, mentioned, quadrant, () => ctx.brandId], () => (page.value = 1));
const pages = (total: number, size: number) => Math.max(1, Math.ceil(total / size));
function open(id: number) {
  void router.push({ name: "answer", params: { id } });
}
</script>

<template>
  <div>
    <div class="page-head"><h1>问答明细</h1><p class="sub">每条是一个问题在一个 AI 平台上的一次回答。点开可以看原文、引用的信源和截图</p></div>
    <div class="row filters">
      <select v-model.number="days" aria-label="时间范围"><option :value="7">近 7 天</option><option :value="14">近 14 天</option><option :value="30">近 30 天</option></select>
      <select v-model="questionId" aria-label="问题">
        <option :value="null">全部问题</option>
        <option v-for="q in s.data.value?.questions ?? []" :key="q.id" :value="q.id">{{ q.text }}</option>
      </select>
      <select v-model="mentioned" aria-label="是否提及"><option value="">提及与否</option><option value="yes">提到了品牌</option><option value="no">没提到</option></select>
      <select v-model="quadrant" aria-label="信源情况"><option value="">信源情况</option><option v-for="(l, k) in QUADRANT_LABEL" :key="k" :value="k">{{ l }}</option></select>
    </div>
    <AsyncState :s="s" :empty="!s.data.value?.total" empty-text="没有符合条件的回答" :rows="6">
      <template v-if="s.data.value">
        <div class="card table-wrap">
          <table class="data">
            <thead><tr><th>日期</th><th>平台</th><th>问题</th><th>品牌</th><th class="hide-sm">评价</th><th>信源情况</th></tr></thead>
            <tbody>
              <tr v-for="a in s.data.value.items" :key="a.id" class="clickable" tabindex="0" @click="open(a.id)" @keydown.enter="open(a.id)">
                <td class="nowrap num small">{{ a.run_date }}</td>
                <td class="nowrap">{{ a.platform_name }}</td>
                <td>{{ a.question }}</td>
                <td class="nowrap">{{ a.mention_position ? `第 ${a.mention_position} 位` : "未提及" }}</td>
                <td class="hide-sm">{{ a.sentiment ? SENTIMENT_LABEL[a.sentiment] : "—" }}</td>
                <td class="small">{{ QUADRANT_LABEL[a.quadrant] }}<div class="muted">我方 {{ a.own_cited }} 条被引用 / {{ a.own_references }} 条被搜到</div></td>
              </tr>
            </tbody>
          </table>
          <div class="row pager">
            <button :disabled="page <= 1" @click="page--">上一页</button>
            <span class="muted small">第 {{ page }} / {{ pages(s.data.value.total, s.data.value.page_size) }} 页，共 {{ s.data.value.total }} 条</span>
            <button :disabled="page >= pages(s.data.value.total, s.data.value.page_size)" @click="page++">下一页</button>
          </div>
        </div>
      </template>
    </AsyncState>
  </div>
</template>

<style scoped>
.filters { margin-bottom: 12px; flex-wrap: wrap; }
.filters select { max-width: 100%; }
.small { font-size: 12px; }
.nowrap { white-space: nowrap; }
.pager { justify-content: center; margin-top: 10px; }
</style>
