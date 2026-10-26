<script setup lang="ts">
// 图表卡片的「导出 PNG」（客户视图）：底部写交付品牌 · 品牌 · 图表名 · 导出时间，文件名不带任何系统名（白标）
import { ref } from "vue";
import { exportPng } from "../lib/exportPng";
import { ctx, deliveryName } from "./session";

const props = defineProps<{ name: string }>();
const busy = ref(false);
const failed = ref("");

async function run(ev: MouseEvent) {
  const card = (ev.currentTarget as HTMLElement).closest(".card") as HTMLElement | null;
  if (!card) return;
  busy.value = true;
  failed.value = "";
  const now = new Date();
  const stamp = now.toLocaleString("zh-CN", { hour12: false, timeZone: "Asia/Shanghai" });
  const compact = now.toLocaleString("sv-SE", { timeZone: "Asia/Shanghai" }).replace(/\D/g, "").replace(/^(\d{8})(\d{6}).*/, "$1-$2");
  const brand = ctx.me?.brands.find((b) => b.id === ctx.brandId)?.name;
  try {
    await exportPng(card, `chart-${compact}.png`, [deliveryName(), brand, props.name, `导出于 ${stamp}`].filter(Boolean).join(" · "));
  } catch (e) {
    failed.value = e instanceof Error ? e.message : "导出失败";
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <span class="export" data-export-ignore>
    <button class="link" :disabled="busy" @click="run">{{ busy ? "导出中…" : "导出图片" }}</button>
    <span v-if="failed" class="err">{{ failed }}</span>
  </span>
</template>

<style scoped>
.export { font-size: 12px; white-space: nowrap; }
.err { color: var(--critical); margin-left: 6px; }
</style>
