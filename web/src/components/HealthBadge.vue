<script setup lang="ts">
// 状态色只用于状态，并且永远配文字（不只靠颜色传达含义）
const props = defineProps<{ health: string; reasons?: string[] }>();
const LABEL: Record<string, string> = { green: "正常", yellow: "关注", red: "异常" };
const COLOR: Record<string, string> = { green: "var(--good)", yellow: "var(--warning)", red: "var(--critical)" };
</script>

<template>
  <span class="tag" :title="(props.reasons ?? []).join('；') || LABEL[props.health]">
    <span class="dot" :style="{ background: COLOR[props.health] }" aria-hidden="true" />
    {{ LABEL[props.health] ?? props.health }}
  </span>
</template>
