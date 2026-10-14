<script setup lang="ts">
// D-03 客户概览 + 七步闭环引导（《管理端功能设计》§2.2）：
// ① 知识库 → ② 方向 → ③ 词库与问题 → ④ 监测运行 → ⑤ 运营中心 → ⑥ 发布与回流 → ⑦ 复盘，⑥ 再回到 ④。
// 还没有品牌时引导创建首个品牌（第①步的起点）。
import { computed, ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { ApiError, api, unwrap } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import StatTile from "../components/StatTile.vue";
import { useAsync } from "../lib/async";
import { TIER_LABEL, rank } from "../lib/format";
import { loadContext, workspaceById } from "../lib/session";

const route = useRoute();
const router = useRouter();
const ws = computed(() => Number(route.params.ws));
const hasBrand = computed(() => !!workspaceById(ws.value)?.brands.length);
const s = useAsync(
  () => (hasBrand.value ? unwrap(api.GET("/api/admin/workspaces/{workspace_id}/overview", { params: { path: { workspace_id: ws.value } } })) : Promise.resolve(null)),
  [ws],
);
const firstBrand = computed(() => workspaceById(ws.value)?.brands[0]?.id);
const STATUS: Record<string, [string, string]> = { done: ["✓ 已完成", "var(--good-text)"], todo: ["待完成", "var(--serious)"], later: ["后续上线", "var(--muted)"] };
function go(routeName: string | null) {
  if (routeName && firstBrand.value) void router.push({ name: routeName, params: { ws: ws.value, brand: firstBrand.value } });
}

const name = ref("");
const domain = ref("");
const error = ref("");
async function create() {
  error.value = "";
  try {
    const b = await unwrap(api.POST("/api/admin/workspaces/{workspace_id}/brands", { params: { path: { workspace_id: ws.value } }, body: { name: name.value, domain: domain.value || null } }));
    await loadContext();
    void router.replace({ name: "knowledge", params: { ws: ws.value, brand: b.id } });
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "创建失败";
  }
}
</script>

<template>
  <div>
    <div class="page-head"><h1>{{ workspaceById(ws)?.name ?? "客户" }}</h1><p class="sub">客户概览：数据卡片与七步闭环</p></div>
    <form v-if="!hasBrand" class="card stack" style="max-width: 520px" @submit.prevent="create">
      <h2>创建首个品牌</h2>
      <p class="sub">之后依次：维护别名、竞品与自有域名 → 导入问题并配置监测 → 跑出数据后在看板与运营中心跟进。</p>
      <label class="field">品牌名称<input v-model="name" required maxlength="100" /></label>
      <label class="field">官网域名（可选）<input v-model="domain" placeholder="example.com" /></label>
      <div class="row"><button class="primary">创建</button><span v-if="error" class="notice err">{{ error }}</span></div>
    </form>
    <AsyncState v-else :s="s" :rows="5">
      <template v-if="s.data.value">
        <div class="grid grid-4">
          <div class="card tile"><div class="muted">核心词</div><div class="big">{{ s.data.value.keyword_count }}</div><div class="muted small">语义扩展随 M4 上线</div></div>
          <div class="card tile"><div class="muted">在监测的问题</div><div class="big">{{ s.data.value.question_count }}</div><div class="muted small">{{ Object.entries(s.data.value.questions_by_tier).map(([t, n]) => `${TIER_LABEL[t] ?? t} ${n}`).join(" · ") || "—" }}</div></div>
          <div class="card tile"><div class="muted">本月监测次数</div><div class="big">{{ s.data.value.month_calls }}</div></div>
          <template v-for="b in s.data.value.brands" :key="b.brand_id">
            <StatTile :label="`${b.brand_name} · 近 7 日提及率`" :rate="b.mention_rate" :hint="`平均排名 ${rank(b.avg_rank)}`" />
          </template>
        </div>
        <div class="card" style="margin-top: 12px">
          <h2>七步闭环</h2>
          <ol class="steps">
            <li v-for="st in s.data.value.steps" :key="st.key" :class="{ clickable: st.route }" @click="go(st.route)">
              <div class="spread">
                <b>{{ st.title }}</b>
                <span class="small" :style="{ color: STATUS[st.status][1] }">{{ STATUS[st.status][0] }}</span>
              </div>
              <div class="muted small">{{ st.detail }}</div>
            </li>
          </ol>
          <p class="muted small">第⑥步发布并回流追踪后，回到第④步看监测数据的变化——这是一个闭环，不是一次性的流程。</p>
        </div>
      </template>
    </AsyncState>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
.tile { display: flex; flex-direction: column; gap: 2px; }
.big { font-size: 26px; font-weight: 600; }
.steps { list-style: none; margin: 0; padding: 0; display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 8px; }
.steps li { border: 1px solid var(--border); border-radius: 6px; padding: 10px 12px; }
.steps li.clickable { cursor: pointer; }
.steps li.clickable:hover { background: var(--accent-wash); }
</style>
