<script setup lang="ts">
// F-08 审核前自动检测的结果：AI 味（模型）、查重、敏感词、品牌口径（规则）。审核界面直接可见，
// 状态色只表达「通过 / 注意 / 风险」，旁边一律有文字，不靠颜色单独传达
import { computed } from "vue";
import { dateTime } from "../lib/format";

interface Hit { word: string; count: number; context: string }
interface Dup { id: number; title: string; rate: number }
interface Report {
  ai: { status: string; error?: string; score?: number; level?: string; dimensions?: Record<string, number>; issues?: { dimension: string; evidence: string; suggestion: string }[]; dropped?: number };
  duplicate: { rate: number; level: string; articles: Dup[]; kb_rate: number; kb_level: string; kb: Dup[] };
  sensitive: { forbidden: Hit[]; system: Hit[]; level: string };
  guideline: { missing: string[]; brand_mentions: number; issues: string[]; level: string };
  complete: boolean;
  overall: string;
}
const props = withDefaults(defineProps<{ report: Record<string, unknown> | null; current?: boolean; running?: boolean; checkedAt?: string | null }>(), { current: false, running: false, checkedAt: null });
const r = computed(() => props.report as unknown as Report | null);
const LEVEL: Record<string, [string, string]> = {
  ok: ["通过", "var(--good)"],
  warn: ["注意", "var(--warning)"],
  block: ["风险", "var(--critical)"],
  unknown: ["未完成", "var(--axis)"],
  incomplete: ["未完成", "var(--axis)"],
};
const DIM: Record<string, string> = { cliche: "套话密度", mechanical: "结构机械", hollow: "信息空洞", repetitive: "表达雷同", impersonal: "缺乏个性" };
</script>

<template>
  <div class="report">
    <p v-if="props.running" class="notice small">检测进行中…</p>
    <p v-else-if="!r" class="muted small">还没有检测结果</p>
    <template v-else>
      <div class="spread small">
        <span><span class="dot" :style="{ background: LEVEL[r.overall]?.[1] }" /> 总体：<b>{{ LEVEL[r.overall]?.[0] ?? r.overall }}</b></span>
        <span class="muted">{{ props.checkedAt ? dateTime(props.checkedAt) : "" }}</span>
      </div>
      <p v-if="!props.current" class="notice warn small">检测之后稿子又改过、或有一项没跑完：结果仅供参考，提交 / 通过前要重新检测</p>

      <section>
        <h3><span class="dot" :style="{ background: LEVEL[r.ai.level ?? 'unknown']?.[1] }" /> AI 味
          <span v-if="r.ai.status === 'ok'" class="num">{{ r.ai.score }}<span class="muted"> / 100</span></span>
          <span class="muted small"> {{ LEVEL[r.ai.level ?? "unknown"]?.[0] }}（&gt; 60 注意，&gt; 75 风险）</span>
        </h3>
        <p v-if="r.ai.status !== 'ok'" class="small err-text">没跑完：{{ r.ai.error }}</p>
        <template v-else>
          <div class="dims small">
            <span v-for="(v, k) in r.ai.dimensions" :key="k">{{ DIM[k] ?? k }} <b class="num">{{ v }}</b></span>
          </div>
          <ul class="issues small">
            <li v-for="(i, n) in r.ai.issues" :key="n"><span class="tag">{{ DIM[i.dimension] ?? i.dimension }}</span> 「{{ i.evidence }}」<div class="muted">{{ i.suggestion }}</div></li>
          </ul>
          <p v-if="r.ai.dropped" class="muted small">另有 {{ r.ai.dropped }} 条在正文里找不到原句，已丢弃</p>
        </template>
      </section>

      <section>
        <h3><span class="dot" :style="{ background: LEVEL[r.duplicate.level]?.[1] }" /> 查重 <span class="num">{{ r.duplicate.rate }}%</span>
          <span class="muted small"> 与本品牌其他文章重合（&gt; 30% 注意，&gt; 50% 风险）</span></h3>
        <ul v-if="r.duplicate.articles.length" class="small plain"><li v-for="d in r.duplicate.articles" :key="d.id">{{ d.title }} · {{ d.rate }}%</li></ul>
        <p class="small"><span class="dot" :style="{ background: LEVEL[r.duplicate.kb_level]?.[1] }" /> 与知识库原文重合 <b class="num">{{ r.duplicate.kb_rate }}%</b><span class="muted">（事实出自资料是正常的，&gt; 60% 说明大段照抄）</span></p>
      </section>

      <section>
        <h3><span class="dot" :style="{ background: LEVEL[r.sensitive.level]?.[1] }" /> 敏感词
          <span class="muted small"> {{ r.sensitive.forbidden.length + r.sensitive.system.length ? "" : "没有命中" }}</span></h3>
        <ul class="small plain">
          <li v-for="h in r.sensitive.forbidden" :key="'f' + h.word"><span class="tag">品牌禁用</span> <b>{{ h.word }}</b> × {{ h.count }} <span class="muted">…{{ h.context }}…</span></li>
          <li v-for="h in r.sensitive.system" :key="'s' + h.word"><span class="tag">极限 / 功效用语</span> <b>{{ h.word }}</b> × {{ h.count }} <span class="muted">…{{ h.context }}…</span></li>
        </ul>
      </section>

      <section>
        <h3><span class="dot" :style="{ background: LEVEL[r.guideline.level]?.[1] }" /> 品牌口径 <span class="muted small"> 品牌名出现 {{ r.guideline.brand_mentions }} 次</span></h3>
        <ul v-if="r.guideline.issues.length" class="small plain"><li v-for="i in r.guideline.issues" :key="i">{{ i }}</li></ul>
        <p v-else class="muted small">必须包含的说法都在</p>
      </section>
    </template>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
section { border-top: 1px solid var(--grid); padding: 8px 0; }
h3 { font-size: 13px; margin: 0 0 4px; display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.dims { display: flex; flex-wrap: wrap; gap: 4px 12px; color: var(--ink-2); }
.issues { margin: 6px 0 0; padding-left: 16px; display: grid; gap: 4px; }
.plain { margin: 4px 0 0; padding-left: 16px; display: grid; gap: 2px; }
.err-text { color: var(--critical); }
</style>
