<script setup lang="ts">
// 指标卡：值 + 分子/分母 + 环比。只有显著变化才标 ▲▼（《技术方案》§9.3），其余写明「波动范围内」或「样本不足」
import { computed } from "vue";
import type { Schemas } from "../api/client";
import { REASON_LABEL, frac, pct, pp } from "../lib/format";

// 只用到这些字段：管理端的 RateCompare 与客户视图的 ClientRateChange 都能传
type RateChange = Pick<Schemas["RateCompare"], "value" | "x" | "n" | "significant" | "direction" | "change_pp" | "reason" | "previous">;

const props = defineProps<{
  label: string;
  rate?: RateChange;
  value?: string;
  hint?: string;
  upIsGood?: boolean;
}>();

const tone = computed(() => {
  const r = props.rate;
  if (!r?.significant || !r.direction) return "neutral";
  const good = (r.direction === "up") === (props.upIsGood ?? true);
  return good ? "good" : "bad";
});
</script>

<template>
  <div class="card tile">
    <div class="label">{{ props.label }}</div>
    <div class="value">{{ props.value ?? pct(props.rate?.value) }}</div>
    <div v-if="props.rate" class="n muted num">n = {{ frac(props.rate.x, props.rate.n) }}</div>
    <div v-if="props.rate" class="delta" :class="tone">
      <template v-if="props.rate.significant">
        <span aria-hidden="true">{{ props.rate.direction === "up" ? "▲" : "▼" }}</span>
        {{ pp(props.rate.change_pp) }}
      </template>
      <template v-else>
        {{ REASON_LABEL[props.rate.reason] }}<span v-if="props.rate.change_pp !== null">（{{ pp(props.rate.change_pp) }}）</span>
      </template>
      <span class="muted">· 上期 {{ pct(props.rate.previous.value) }}，n = {{ frac(props.rate.previous.x, props.rate.previous.n) }}</span>
    </div>
    <div v-if="props.hint" class="muted hint">{{ props.hint }}</div>
  </div>
</template>

<style scoped>
.tile { display: flex; flex-direction: column; gap: 2px; min-height: 120px; }
.label { color: var(--ink-2); font-size: 13px; }
.value { font-size: 28px; font-weight: 600; line-height: 1.2; }
.n { font-size: 12px; }
.delta { font-size: 12px; color: var(--ink-2); margin-top: 4px; }
.delta.good { color: var(--good-text); }
.delta.bad { color: var(--critical); }
.hint { font-size: 12px; }
</style>
