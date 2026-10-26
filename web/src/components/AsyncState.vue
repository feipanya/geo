<script setup lang="ts" generic="T">
// D-12：首次加载骨架、慢网提示、错误可重试、空态说明；重新加载时保留旧内容并降低透明度
import type { AsyncState } from "../lib/async";

const props = defineProps<{ s: AsyncState<T>; empty?: boolean; emptyText?: string; rows?: number }>();
</script>

<template>
  <div v-if="props.s.error.value && !props.s.data.value" class="notice err" role="alert">
    <div class="spread">
      <span>{{ props.s.error.value }}</span>
      <button @click="props.s.reload()">重试</button>
    </div>
  </div>
  <div v-else-if="!props.s.data.value" class="skeleton" aria-busy="true">
    <div v-for="i in props.rows ?? 4" :key="i" class="bar" :style="{ width: `${92 - i * 9}%` }" />
    <p v-if="props.s.slow.value" class="muted">跨境网络较慢，仍在加载…</p>
  </div>
  <div v-else :class="{ refetching: props.s.loading.value }">
    <div v-if="props.s.error.value" class="notice err" style="margin-bottom: 12px">
      刷新失败：{{ props.s.error.value }} <button class="link" @click="props.s.reload()">重试</button>
    </div>
    <div v-if="props.empty" class="empty">
      <slot name="empty">
        <p>{{ props.emptyText ?? "暂无数据" }}</p>
      </slot>
    </div>
    <slot v-else />
  </div>
</template>

<style scoped>
.skeleton { padding: 8px 0; }
.bar {
  height: 14px; margin: 10px 0; border-radius: 4px;
  background: linear-gradient(90deg, var(--surface-2), var(--grid), var(--surface-2));
  background-size: 200% 100%;
  animation: shimmer 1.4s ease-in-out infinite;
}
@keyframes shimmer { 0% { background-position: 100% 0; } 100% { background-position: -100% 0; } }
@media (prefers-reduced-motion: reduce) { .bar { animation: none; } }
.refetching { opacity: 0.55; transition: opacity 0.15s; }
.empty { padding: 28px 8px; text-align: center; color: var(--ink-2); }
</style>
