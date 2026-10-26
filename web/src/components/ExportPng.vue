<script setup lang="ts">
// D-11 放在图表卡片标题旁的「导出 PNG」：导出所在的整张卡片，底部自动加「品牌 · 图表名 · 导出时间」。
import { computed, ref } from "vue";
import { useRoute } from "vue-router";
import { exportPng } from "../lib/exportPng";
import { workspaceById } from "../lib/session";

const props = defineProps<{ name: string }>();
const route = useRoute();
const busy = ref(false);
const failed = ref("");
const subject = computed(() => {
  const ws = route.params.ws ? workspaceById(Number(route.params.ws)) : undefined;
  const brand = ws?.brands.find((b) => b.id === Number(route.params.brand));
  return [ws?.name, brand?.name].filter(Boolean).join(" / ");
});

async function run(ev: MouseEvent) {
  const card = (ev.currentTarget as HTMLElement).closest(".card, [data-export]") as HTMLElement | null;
  if (!card) return;
  busy.value = true;
  failed.value = "";
  const now = new Date();
  const stamp = now.toLocaleString("zh-CN", { hour12: false, timeZone: "Asia/Shanghai" });
  // 文件名只用 ASCII：部分系统环境下浏览器会把中文文件名换成「download」；中文的品牌与图表名写在图片底部
  const compact = now.toLocaleString("sv-SE", { timeZone: "Asia/Shanghai" }).replace(/\D/g, "").replace(/^(\d{8})(\d{6}).*/, "$1-$2");
  const scope = [route.params.ws && `w${route.params.ws}`, route.params.brand && `b${route.params.brand}`].filter(Boolean).join("-");
  try {
    const caption = [subject.value, props.name, `导出于 ${stamp}`].filter(Boolean).join(" · ");
    await exportPng(card, `geo-${scope ? scope + "-" : ""}${compact}.png`, caption);
  } catch (e) {
    failed.value = e instanceof Error ? e.message : "导出失败";
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <span class="export" data-export-ignore>
    <button class="link small" :disabled="busy" :title="`把「${props.name}」导出为 PNG（客户报告用）`" @click="run">{{ busy ? "导出中…" : "导出 PNG" }}</button>
    <span v-if="failed" class="err small" role="alert">{{ failed }}（Safari 下可能不支持，请用 Chrome）</span>
  </span>
</template>

<style scoped>
.export { display: inline-flex; align-items: center; gap: 6px; white-space: nowrap; }
.small { font-size: 12px; }
.err { color: var(--critical); }
</style>
