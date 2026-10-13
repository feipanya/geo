<script setup lang="ts">
// 情感构成：负面（暖色）· 中性（灰）· 正面（冷色）的发散式堆叠条；分母是已提及回答（§9.2）
import { computed } from "vue";
import type { Schemas } from "../api/client";
import { SENTIMENT_LABEL, pct } from "../lib/format";

const props = defineProps<{ sentiment: Record<string, Schemas["RateOut"]> }>();
const ORDER = ["negative", "neutral", "positive"];
const COLOR: Record<string, string> = { negative: "var(--diverge-neg)", neutral: "var(--diverge-mid)", positive: "var(--diverge-pos)" };
const n = computed(() => props.sentiment.positive?.n ?? 0);
</script>

<template>
  <div>
    <div class="sbar" role="img" :aria-label="ORDER.map((k) => `${SENTIMENT_LABEL[k]} ${pct(props.sentiment[k]?.value)}`).join('，')">
      <div v-if="!n" class="empty-bar" />
      <template v-for="k in ORDER" :key="k">
        <div
          v-if="props.sentiment[k]?.x"
          class="seg"
          :style="{ flexGrow: props.sentiment[k].x, background: COLOR[k] }"
          :title="`${SENTIMENT_LABEL[k]}：${props.sentiment[k].x}/${n}`"
        />
      </template>
    </div>
    <div class="legend num">
      <span v-for="k in ORDER" :key="k"><span class="sw" :style="{ background: COLOR[k] }" />{{ SENTIMENT_LABEL[k] }} {{ pct(props.sentiment[k]?.value) }}（{{ props.sentiment[k]?.x ?? 0 }}）</span>
      <span class="muted">分母：已提及 {{ n }}</span>
    </div>
  </div>
</template>

<style scoped>
.sbar { display: flex; gap: 2px; height: 12px; }
.seg { flex-basis: 0; border-radius: 2px; }
.seg:first-child { border-top-left-radius: 4px; border-bottom-left-radius: 4px; }
.seg:last-child { border-top-right-radius: 4px; border-bottom-right-radius: 4px; }
.empty-bar { flex: 1; background: var(--grid); border-radius: 4px; }
.legend { display: flex; flex-wrap: wrap; gap: 12px; margin-top: 8px; font-size: 12px; color: var(--ink-2); }
.legend > span { display: inline-flex; align-items: center; gap: 6px; }
.sw { width: 10px; height: 10px; border-radius: 2px; display: inline-block; }
</style>
