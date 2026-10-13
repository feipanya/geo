<script setup lang="ts">
// 四象限构成：横向堆叠条，段与段之间留 2px 背景色间隙；颜色按固定顺序取类别色 1–4（已过色盲校验）。
// 浅色模式下有两色对比度不足 3:1，所以计数一律以文字出现在旁边（表格），颜色从不单独传达信息。
import { computed } from "vue";
import { QUADRANT_LABEL } from "../lib/format";

const props = defineProps<{ cells: Record<string, number>; legend?: boolean; height?: number }>();
const ORDER = ["ideal", "cited_no_brand", "found_not_cited", "not_found"];
const COLOR: Record<string, string> = {
  ideal: "var(--series-1)",
  cited_no_brand: "var(--series-2)",
  found_not_cited: "var(--series-3)",
  not_found: "var(--series-4)",
};
const total = computed(() => ORDER.reduce((s, k) => s + (props.cells[k] ?? 0), 0));
const segs = computed(() =>
  ORDER.filter((k) => (props.cells[k] ?? 0) > 0).map((k) => ({ k, n: props.cells[k], w: (props.cells[k] / total.value) * 100 })),
);
</script>

<template>
  <div>
    <div class="qbar" :style="{ height: (props.height ?? 12) + 'px' }" role="img" :aria-label="ORDER.map((k) => `${QUADRANT_LABEL[k]} ${props.cells[k] ?? 0}`).join('，')">
      <div v-if="!total" class="empty-bar" />
      <div v-for="s in segs" :key="s.k" class="seg" :style="{ width: s.w + '%', background: COLOR[s.k] }" :title="`${QUADRANT_LABEL[s.k]}：${s.n}/${total}`" />
    </div>
    <div v-if="props.legend" class="legend">
      <span v-for="k in ORDER" :key="k"><span class="sw" :style="{ background: COLOR[k] }" />{{ QUADRANT_LABEL[k] }}</span>
    </div>
  </div>
</template>

<style scoped>
.qbar { display: flex; gap: 2px; width: 100%; min-width: 80px; }
.seg { border-radius: 2px; }
.seg:first-child { border-top-left-radius: 4px; border-bottom-left-radius: 4px; }
.seg:last-child { border-top-right-radius: 4px; border-bottom-right-radius: 4px; }
.empty-bar { flex: 1; background: var(--grid); border-radius: 4px; }
.legend { display: flex; flex-wrap: wrap; gap: 12px; margin-top: 8px; font-size: 12px; color: var(--ink-2); }
.legend > span { display: inline-flex; align-items: center; gap: 6px; }
.sw { width: 10px; height: 10px; border-radius: 2px; display: inline-block; }
</style>
