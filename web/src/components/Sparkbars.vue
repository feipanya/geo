<script setup lang="ts">
// 迷你柱：窗口内每天的计数（单一色相）。每根柱子都可悬停 / 聚焦看到当天数值。
import { computed } from "vue";

const props = defineProps<{ values: number[]; labels?: string[]; unit?: string }>();
const max = computed(() => Math.max(1, ...props.values));
const W = 120;
const H = 28;
const bw = computed(() => Math.min(8, Math.max(2, W / Math.max(1, props.values.length) - 2)));
</script>

<template>
  <svg :width="W" :height="H" role="img" :aria-label="`每日${props.unit ?? ''}：${props.values.join('、')}`">
    <line x1="0" :x2="W" :y1="H - 0.5" :y2="H - 0.5" stroke="var(--axis)" />
    <g v-for="(v, i) in props.values" :key="i">
      <rect
        v-if="v > 0"
        :x="i * (W / props.values.length) + 1"
        :y="H - 1 - (v / max) * (H - 4)"
        :width="bw"
        :height="(v / max) * (H - 4)"
        rx="1.5"
        fill="var(--accent)"
      >
        <title>{{ props.labels?.[i] ?? `第 ${i + 1} 天` }}：{{ v }}{{ props.unit ?? "" }}</title>
      </rect>
    </g>
  </svg>
</template>
