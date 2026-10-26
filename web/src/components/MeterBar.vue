<script setup lang="ts">
// 表格里的比例条：0–1 的值画成一根细横条（从左侧基线起，数据端 4px 圆角），数值始终以文字写在旁边，
// 颜色从不单独传达信息。强调某一行（如本品）时传 color，其余行用默认的弱化灰，保持「一个重点、其余是背景」。
import { computed } from "vue";

const props = withDefaults(defineProps<{ value: number | null; label?: string; color?: string; width?: number }>(), {
  label: "",
  color: "var(--deemph)",
  width: 120,
});
const pctWidth = computed(() => Math.max(0, Math.min(1, props.value ?? 0)) * 100);
</script>

<template>
  <span class="meter-cell">
    <span class="track" :style="{ width: props.width + 'px' }" role="img" :aria-label="props.label">
      <span v-if="pctWidth > 0" class="fill" :style="{ width: pctWidth + '%', background: props.color }" />
    </span>
    <span v-if="props.label" class="num text">{{ props.label }}</span>
  </span>
</template>

<style scoped>
.meter-cell { display: inline-flex; align-items: center; gap: 8px; white-space: nowrap; }
.track { display: inline-block; height: 8px; background: var(--grid); border-radius: 4px; overflow: hidden; flex: none; }
.fill { display: block; height: 100%; border-radius: 0 4px 4px 0; min-width: 2px; }
.text { color: var(--ink-2); font-size: 13px; }
</style>
