<script setup lang="ts">
// unified diff 逐行显示：增删用行首的 + / − 文字标出，底色只是辅助
import { computed } from "vue";

const props = defineProps<{ diff: string }>();
const lines = computed(() =>
  props.diff
    .split("\n")
    .filter((l) => !l.startsWith("---") && !l.startsWith("+++"))
    .map((l) => ({ kind: l.startsWith("@@") ? "hunk" : l.startsWith("+") ? "add" : l.startsWith("-") ? "del" : "ctx", text: l })),
);
</script>

<template>
  <p v-if="!lines.length" class="muted">两版内容一样</p>
  <pre v-else class="diff"><span v-for="(l, i) in lines" :key="i" :class="l.kind">{{ (l.kind === "del" ? "−" + l.text.slice(1) : l.text) || " " }}</span></pre>
</template>

<style scoped>
.diff { margin: 0; padding: 8px 0; max-height: 520px; overflow: auto; font: 12px/1.6 ui-monospace, SFMono-Regular, Menlo, monospace; background: var(--surface-2); border-radius: 6px; white-space: pre-wrap; word-break: break-all; }
.diff span { display: block; padding: 0 10px; }
.add { background: color-mix(in srgb, var(--good) 14%, transparent); }
.del { background: color-mix(in srgb, var(--critical) 14%, transparent); }
.hunk { color: var(--muted); }
</style>
