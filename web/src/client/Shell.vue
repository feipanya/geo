<script setup lang="ts">
// 客户视图的页头与导航：交付品牌（白标）在左，品牌切换与退出在右。不出现任何系统名
import { onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { api, unwrap } from "../api/client";
import { blobToDataUrl } from "../lib/files";
import { chooseBrand, ctx, signOut } from "./session";

const router = useRouter();
// logo 带登录态取字节再显示：接口不给存储地址（data: 地址，CSP 允许；blob: 不允许）
const logo = ref<string | null>(null);
onMounted(async () => {
  if (!ctx.me?.delivery.has_logo) return;
  try {
    logo.value = await blobToDataUrl((await unwrap(api.GET("/api/client/logo", { parseAs: "blob" }))) as unknown as Blob);
  } catch {
    logo.value = null; // 取不到就只显示名称
  }
});
const NAV = [
  { name: "overview", label: "概览" },
  { name: "dashboard", label: "指标看板" },
  { name: "trends", label: "趋势" },
  { name: "answers", label: "问答明细" },
  { name: "competitors", label: "竞品与口碑" },
  { name: "articles", label: "内容效果" },
  { name: "reports", label: "复盘报告" },
];

function switchBrand(ev: Event) {
  chooseBrand(Number((ev.target as HTMLSelectElement).value)); // 各页面把当前品牌当依赖，切换后自动重新取数
  const name = router.currentRoute.value.name; // 单条回答、单份报告属于原来的品牌
  if (name === "answer") void router.replace({ name: "answers" });
  else if (name === "report") void router.replace({ name: "reports" });
}
async function logout() {
  await signOut();
  await router.replace({ name: "login" });
}
</script>

<template>
  <div class="client">
    <header class="top no-print">
      <div class="mark">
        <img v-if="logo" :src="logo" alt="" class="logo" />
        <span class="name">{{ ctx.me?.delivery.name }}</span>
      </div>
      <div class="row right">
        <select v-if="(ctx.me?.brands.length ?? 0) > 1" :value="ctx.brandId ?? undefined" aria-label="品牌" @change="switchBrand">
          <option v-for="b in ctx.me?.brands" :key="b.id" :value="b.id">{{ b.name }}</option>
        </select>
        <span v-else-if="ctx.me?.brands.length" class="brand">{{ ctx.me.brands[0].name }}</span>
        <button class="link" :title="ctx.me?.email" @click="logout">退出</button>
      </div>
    </header>
    <nav class="tabs nav no-print" aria-label="页面">
      <RouterLink v-for="n in NAV" :key="n.name" v-slot="{ href, navigate, isActive }" :to="{ name: n.name }" custom>
        <a :href="href" :class="{ on: isActive }" :aria-current="isActive ? 'page' : undefined" @click="navigate">{{ n.label }}</a>
      </RouterLink>
    </nav>
    <main class="body">
      <p v-if="!ctx.brandId" class="notice">还没有可以查看的品牌，请联系服务方。</p>
      <slot v-else />
    </main>
  </div>
</template>

<style scoped>
.client { min-height: 100vh; background: var(--page); }
.top { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 10px 16px; border-bottom: 1px solid var(--grid); background: var(--surface); }
.mark { display: flex; align-items: center; gap: 10px; min-width: 0; }
.logo { height: 28px; max-width: 120px; object-fit: contain; }
.name { font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.right { gap: 12px; flex-wrap: nowrap; }
.right select { max-width: 160px; }
.brand { color: var(--ink-2); white-space: nowrap; }
.nav { padding: 0 16px; margin: 0; background: var(--surface); flex-wrap: wrap; }
.nav a { display: inline-block; padding: 10px 8px; color: var(--ink-2); text-decoration: none; border-bottom: 2px solid transparent; }
.nav a.on { color: var(--ink); border-bottom-color: var(--accent); }
.body { padding: 16px; max-width: 1200px; margin: 0 auto; }
</style>
