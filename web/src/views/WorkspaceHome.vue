<script setup lang="ts">
// /w/:ws：有品牌就进第一个品牌的看板；还没有品牌就引导创建（七步闭环的第①步）
import { onMounted, ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { ApiError, api, unwrap } from "../api/client";
import { loadContext, workspaceById } from "../lib/session";

const route = useRoute();
const router = useRouter();
const ws = Number(route.params.ws);
const name = ref("");
const domain = ref("");
const error = ref("");

onMounted(() => {
  const first = workspaceById(ws)?.brands[0];
  if (first) void router.replace({ name: "dashboard", params: { ws, brand: first.id } });
});

async function create() {
  error.value = "";
  try {
    const b = await unwrap(api.POST("/api/admin/workspaces/{workspace_id}/brands", { params: { path: { workspace_id: ws } }, body: { name: name.value, domain: domain.value || null } }));
    await loadContext();
    void router.replace({ name: "knowledge", params: { ws, brand: b.id } });
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "创建失败";
  }
}
</script>

<template>
  <div>
    <h1>{{ workspaceById(ws)?.name ?? "客户" }}</h1>
    <form v-if="!workspaceById(ws)?.brands.length" class="card stack" style="max-width: 520px" @submit.prevent="create">
      <h2>创建首个品牌</h2>
      <p class="sub">之后依次：维护别名、竞品与自有域名 → 导入问题并配置监测 → 跑出数据后在看板与运营页面跟进。</p>
      <label class="field">品牌名称<input v-model="name" required maxlength="100" /></label>
      <label class="field">官网域名（可选）<input v-model="domain" placeholder="example.com" /></label>
      <div class="row"><button class="primary">创建</button><span v-if="error" class="notice err">{{ error }}</span></div>
    </form>
  </div>
</template>
