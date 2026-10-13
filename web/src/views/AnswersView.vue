<script setup lang="ts">
// D-05 问答明细：可按平台、层级、是否提及、四象限筛选；每条带信源三色计数
import { ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { api, unwrap } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import FilterBar from "../components/FilterBar.vue";
import { useAsync } from "../lib/async";
import { useBrand } from "../lib/brand";
import { QUADRANT_LABEL, SENTIMENT_LABEL, TIER_LABEL } from "../lib/format";

const router = useRouter();
const route = useRoute();
const { path, ws, brand } = useBrand();
const days = ref(7);
const tiers = ref("");
const platforms = ref("");
const mentioned = ref<"" | "true" | "false">("");
const quadrant = ref(typeof route.query.quadrant === "string" ? route.query.quadrant : "");
const page = ref(1);
const PAGE = 30;
watch([days, tiers, platforms, mentioned, quadrant], () => (page.value = 1));

const s = useAsync(
  () =>
    unwrap(api.GET("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/monitor/answers", {
      params: {
        path: path.value,
        query: {
          days: days.value, page: page.value, page_size: PAGE, tiers: tiers.value || null, platforms: platforms.value || null,
          mentioned: mentioned.value === "" ? null : mentioned.value === "true",
          quadrant: (quadrant.value || null) as "ideal" | null,
        },
      },
    })),
  [days, tiers, platforms, mentioned, quadrant, page],
);

function open(id: number) {
  void router.push({ name: "answer", params: { ws: ws.value, brand: brand.value, answer: id } });
}
</script>

<template>
  <div>
    <div class="page-head"><h1>问答明细</h1><p class="sub"><span v-if="s.data.value">{{ s.data.value.window.start }} — {{ s.data.value.window.end }} · </span>提及位置与情感为有效值（人工校正优先），带「已校正」标记的可在详情里看到原判定</p></div>
    <div class="row">
      <FilterBar v-model:days="days" v-model:tiers="tiers" v-model:platforms="platforms" />
      <select v-model="mentioned" aria-label="是否提及" style="margin-bottom: 12px"><option value="">提及与否</option><option value="true">已提及</option><option value="false">未提及</option></select>
      <select v-model="quadrant" aria-label="四象限" style="margin-bottom: 12px"><option value="">全部象限</option><option v-for="(l, k) in QUADRANT_LABEL" :key="k" :value="k">{{ l }}</option></select>
    </div>
    <AsyncState :s="s" :empty="!s.data.value?.items.length" empty-text="没有符合条件的回答">
      <div v-if="s.data.value" class="card table-wrap">
        <table class="data">
          <thead><tr><th>日期</th><th>问题</th><th>平台</th><th class="r">提及位置</th><th>情感</th><th>信源（我的 / 竞品 / 第三方）</th><th>象限</th></tr></thead>
          <tbody>
            <tr v-for="a in s.data.value.items" :key="a.id" class="clickable" tabindex="0" @click="open(a.id)" @keydown.enter="open(a.id)">
              <td class="num">{{ a.run_date }}</td>
              <td>{{ a.question }}<div class="muted">{{ TIER_LABEL[a.tier] }}<span v-if="a.mode === 'reasoning_search'"> · 深度思考</span></div></td>
              <td>{{ a.platform_name }}</td>
              <td class="r">{{ a.mention_position ?? "未提及" }}<span v-if="a.is_corrected" class="tag">已校正</span></td>
              <td>{{ a.sentiment ? SENTIMENT_LABEL[a.sentiment] : "—" }}</td>
              <td class="num">
                <span class="own">{{ a.refs.own }}</span> / <span class="comp">{{ a.refs.competitor }}</span> / {{ a.refs.third }}
                <span class="muted">· 被引用 {{ a.refs.cited }}</span>
              </td>
              <td><span class="tag">{{ QUADRANT_LABEL[a.quadrant] }}</span></td>
            </tr>
          </tbody>
        </table>
        <div class="spread" style="margin-top: 12px">
          <span class="muted">共 {{ s.data.value.total }} 条</span>
          <div class="row">
            <button :disabled="page <= 1" @click="page--">上一页</button>
            <span class="num">{{ page }} / {{ Math.max(1, Math.ceil(s.data.value.total / PAGE)) }}</span>
            <button :disabled="page * PAGE >= s.data.value.total" @click="page++">下一页</button>
          </div>
        </div>
      </div>
    </AsyncState>
  </div>
</template>

<style scoped>
.own { font-weight: 600; }
.comp { font-weight: 600; }
</style>
