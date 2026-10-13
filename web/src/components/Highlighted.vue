<script setup lang="ts">
// 原文高亮：本品牌（蓝底）与竞品（橙底）。按片段渲染文本，不用 v-html，回答原文是外部数据。
import { computed } from "vue";

const props = defineProps<{ text: string | null; own: string[]; competitors: string[] }>();

interface Part {
  text: string;
  kind: "own" | "comp" | null;
}

const parts = computed<Part[]>(() => {
  const text = props.text ?? "";
  const terms = [
    ...props.own.map((t) => ({ t, kind: "own" as const })),
    ...props.competitors.map((t) => ({ t, kind: "comp" as const })),
  ]
    .filter((x) => x.t)
    .sort((a, b) => b.t.length - a.t.length);
  if (!terms.length || !text) return [{ text, kind: null }];
  const escaped = terms.map((x) => x.t.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
  const re = new RegExp(`(${escaped.join("|")})`, "gi");
  const kindOf = new Map(terms.map((x) => [x.t.toLowerCase(), x.kind]));
  return text
    .split(re)
    .filter((s) => s !== "")
    .map((s) => ({ text: s, kind: kindOf.get(s.toLowerCase()) ?? null }));
});
</script>

<template>
  <span class="hl"><template v-for="(p, i) in parts" :key="i"><mark v-if="p.kind" :class="p.kind">{{ p.text }}</mark><template v-else>{{ p.text }}</template></template></span>
</template>

<style scoped>
.hl { white-space: pre-wrap; }
mark { padding: 0 2px; border-radius: 3px; color: inherit; }
mark.own { background: color-mix(in srgb, var(--series-1) 22%, transparent); box-shadow: inset 0 -2px 0 var(--series-1); }
mark.comp { background: color-mix(in srgb, var(--series-2) 20%, transparent); box-shadow: inset 0 -2px 0 var(--series-2); }
</style>
