<script setup lang="ts">
// 复盘报告的在线预览（G-02）：客户视图与管理端编辑页共用，打印样式下就是「下载 PDF」的版面。
// 数字全部来自起草时的快照（之后的人工校正不影响已发布的报告）；正文按安全的 Markdown 子集渲染，不用 v-html
import { computed } from "vue";
import type { Schemas } from "../api/client";
import StatTile from "../components/StatTile.vue";
import TrendChart, { type TrendPoint } from "../components/TrendChart.vue";
import { dateTime, frac, pct, pp, rank } from "../lib/format";
import { sections } from "../lib/mdblocks";

export interface ReportDoc {
  title: string;
  period_start: string;
  period_end: string;
  data_as_of: string | null;
  content_md: string | null;
  view: Schemas["ClientReportView"] | null;
}

const props = defineProps<{ report: ReportDoc; deliveryName: string; brandName: string }>();
const v = computed(() => props.report.view);
const parts = computed(() => sections(props.report.content_md ?? ""));
const points = computed<TrendPoint[]>(() =>
  (v.value?.trend ?? []).map((p) => ({
    date: p.run_date, value: p.mention_rate.value ?? null, n: p.mention_rate.n,
    rolling: p.rolling_mention_rate.value ?? null, rollingN: p.rolling_mention_rate.n, incomplete: false,
  })),
);
const cited = computed(() => new Map((v.value?.cited ?? []).map((c) => [c.url, c])));
const CONFIDENCE: Record<string, string> = { high: "高", medium: "中", low: "低（仅供参考）" };
type Ratio = { value?: number | null; x: number; n: number };
const rate = (r: Ratio) => (r.n ? `${pct(r.value)}（${frac(r.x, r.n)}）` : "—");
// 表格里比率分两行（值 / x/n）：编辑页的预览栏、手机上都窄，一行放不下会把标题列挤成竖排
const val = (r: Ratio) => (r.n ? pct(r.value) : "—");
const xn = (r: Ratio) => (r.n ? frac(r.x, r.n) : "");
</script>

<template>
  <article class="report-doc">
    <header class="doc-head">
      <div class="eyebrow">{{ props.deliveryName }}</div>
      <h1>{{ props.report.title }}</h1>
      <p class="sub">
        {{ props.brandName }} · {{ props.report.period_start }} 至 {{ props.report.period_end }}
        <template v-if="v">（{{ v.period.days }} 天，对比上期 {{ v.previous_period.start }} 至 {{ v.previous_period.end }}）</template>
      </p>
      <p v-if="props.report.data_as_of" class="muted small">数据截取于 {{ dateTime(props.report.data_as_of) }}（北京时间）；之后的人工校正不影响本报告</p>
    </header>

    <template v-if="v">
      <div class="grid grid-4 kpis">
        <StatTile label="提及率" :rate="v.metrics.rates.mention_rate" hint="AI 回答里提到品牌的比例" />
        <StatTile label="平均排名" :value="rank(v.metrics.avg_rank.value)" :hint="`被提及时排在第几位，越小越好；上期 ${rank(v.metrics.avg_rank.previous)}`" />
        <StatTile label="Top3 率" :rate="v.metrics.rates.top3_rate" hint="排进前三的比例" />
        <StatTile label="负面率" :rate="v.metrics.rates.negative_rate" :up-is-good="false" hint="被提及的回答里评价负面的比例" />
      </div>
      <p class="muted small basis">
        有效回答 {{ v.metrics.answers }} 条（上期 {{ v.metrics.previous_answers }} 条），覆盖 {{ v.platforms.map((p) => p.name).join("、") || "—" }}。
        <template v-if="v.control">对照组基线（不做优化的同类问题）提及率 {{ rate(v.control.mention_rate) }}，上期 {{ rate(v.control.previous_mention_rate) }}，变化 {{ pp(v.control.change_pp) }}。</template>
        <template v-else>本期对照组没有数据，无法扣除大盘波动。</template>
      </p>
      <p v-if="v.metrics.incomplete" class="notice warn small">本期有平台没跑完，数据不完整，结论仅供参考</p>
    </template>

    <section v-for="(sec, i) in parts" :key="i" class="doc-section">
      <h2 v-if="sec.heading">{{ sec.heading }}</h2>
      <template v-for="(b, j) in sec.blocks" :key="j">
        <h3 v-if="b.kind === 'h3'"><template v-for="(s, k) in b.spans" :key="k"><strong v-if="s.bold">{{ s.text }}</strong><template v-else>{{ s.text }}</template></template></h3>
        <p v-else-if="b.kind === 'p' || b.kind === 'h2'"><template v-for="(s, k) in b.spans" :key="k"><strong v-if="s.bold">{{ s.text }}</strong><template v-else>{{ s.text }}</template></template></p>
        <ul v-else-if="b.kind === 'ul'">
          <li v-for="(item, k) in b.items" :key="k"><template v-for="(s, m) in item" :key="m"><strong v-if="s.bold">{{ s.text }}</strong><template v-else>{{ s.text }}</template></template></li>
        </ul>
        <ol v-else-if="b.kind === 'ol'">
          <li v-for="(item, k) in b.items" :key="k"><template v-for="(s, m) in item" :key="m"><strong v-if="s.bold">{{ s.text }}</strong><template v-else>{{ s.text }}</template></template></li>
        </ol>
      </template>
    </section>
    <p v-if="!parts.length" class="muted">还没有正文</p>

    <template v-if="v">
      <h2 class="appendix">数据明细</h2>
      <div v-if="points.length" class="card block">
        <h3>提及率趋势</h3>
        <TrendChart :points="points" :format="(x) => pct(x, 0)" :domain="[0, 1]" :ticks="[0, 0.25, 0.5, 0.75, 1]" :breaks="v.breaks" label="提及率趋势" />
        <p class="muted small">粗线是 7 日滚动值，浅色点是单日值；看趋势以粗线为准<template v-if="v.breaks.length">。{{ v.breaks.join("、") }} 数据口径调整，前后数值不宜直接比较</template></p>
      </div>

      <div v-if="v.by_platform.length" class="card block table-wrap">
        <h3>按平台拆分</h3>
        <table class="data">
          <thead><tr><th>AI 平台</th><th class="r">有效回答</th><th class="r">提及率</th><th class="r">Top3 率</th><th class="r">负面率</th><th class="r">平均排名</th></tr></thead>
          <tbody>
            <tr v-for="p in [...v.by_platform, ...(v.control ? [{ ...v.control, name: '对照组（基线）' }] : [])]" :key="p.code" :class="{ baseline: p.code === 'control' }">
              <td>{{ p.name }}<div v-if="p.incomplete" class="xn">数据不完整</div></td>
              <td class="r">{{ p.answers }}</td>
              <td v-for="(r, i) in [p.mention_rate, p.top3_rate, p.negative_rate]" :key="i" class="r">{{ val(r) }}<div class="xn">{{ xn(r) }}</div></td>
              <td class="r">{{ rank(p.avg_rank) }}</td>
            </tr>
          </tbody>
        </table>
      </div>

      <div v-if="v.competitors.length" class="card block table-wrap">
        <h3>竞品排名</h3>
        <table class="data">
          <thead><tr><th>名次</th><th>品牌</th><th class="r">出现在回答里</th><th class="r">平均排名</th><th class="r">排第一</th><th class="r">排前三</th></tr></thead>
          <tbody>
            <tr v-for="(c, i) in v.competitors" :key="c.name" :class="{ own: c.kind === 'own' }">
              <td>{{ i + 1 }}</td><td>{{ c.name }}<div v-if="c.kind === 'own'" class="xn">本品</div></td>
              <td class="r">{{ val(c.appearance) }}<div class="xn">{{ xn(c.appearance) }}</div></td><td class="r">{{ rank(c.avg_rank) }}</td><td class="r">{{ c.top1 }}</td><td class="r">{{ c.top3 }}</td>
            </tr>
          </tbody>
        </table>
      </div>

      <div class="card block table-wrap">
        <h3>本期发布的内容</h3>
        <p v-if="!v.actions.length" class="muted">本期没有发布内容</p>
        <table v-else class="data">
          <thead><tr><th>标题</th><th>发布日期</th><th class="r">本期被 AI 引用</th></tr></thead>
          <tbody>
            <tr v-for="a in v.actions" :key="a.url">
              <td><a :href="a.url" target="_blank" rel="noopener noreferrer nofollow">{{ a.title || a.url }}</a></td>
              <td class="nowrap">{{ a.published }}</td><td class="r">{{ cited.get(a.url)?.cited ?? 0 }}</td>
            </tr>
          </tbody>
        </table>
      </div>

      <div v-if="v.effects.length" class="card block table-wrap">
        <h3>效果：发文前后对比（已扣除对照组）</h3>
        <table class="data">
          <thead><tr><th>标题</th><th class="r">发文前</th><th class="r">发文后</th><th class="r">净变化</th><th>置信度</th></tr></thead>
          <tbody>
            <template v-for="e in v.effects" :key="e.url">
              <tr :class="{ joined: e.confidence !== 'high' }">
                <td class="t">{{ e.title || e.url }}<div class="xn">{{ e.published }} 发布</div></td>
                <td class="r">{{ val(e.before) }}<div class="xn">{{ xn(e.before) }}</div></td>
                <td class="r">{{ val(e.after) }}<div class="xn">{{ xn(e.after) }}</div></td>
                <td class="r">{{ pp(e.net_change_pp) }}<div class="xn">对照组 {{ pp(e.control_change_pp) }}</div></td>
                <td class="nowrap">{{ CONFIDENCE[e.confidence] }}</td>
              </tr>
              <tr v-if="e.confidence !== 'high'" class="reasons"><td colspan="5" class="muted small">{{ e.reasons.join("；") }}</td></tr>
            </template>
          </tbody>
        </table>
        <p class="muted small">发文前 7 天对比发文后 14 天；净变化 = 提及率变化 − 对照组同期变化</p>
      </div>

      <div v-if="v.cited.length" class="card block table-wrap">
        <h3>被 AI 搜到和引用的内容</h3>
        <table class="data">
          <thead><tr><th>标题</th><th class="r">被搜到</th><th class="r">被引用</th><th class="r">带出品牌</th></tr></thead>
          <tbody>
            <tr v-for="c in v.cited" :key="c.url">
              <td><a :href="c.url" target="_blank" rel="noopener noreferrer nofollow">{{ c.title || c.url }}</a></td>
              <td class="r">{{ c.referenced }}</td><td class="r">{{ c.cited }}</td><td class="r">{{ c.cited_with_mention }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>
  </article>
</template>

<style scoped>
.report-doc { max-width: 960px; margin: 0 auto; }
.doc-head { margin-bottom: 16px; }
.doc-head h1 { margin: 4px 0 6px; font-size: 24px; }
.eyebrow { color: var(--accent); font-weight: 600; font-size: 13px; }
.sub { color: var(--ink-2); margin: 0 0 4px; }
.small { font-size: 12px; }
.nowrap { white-space: nowrap; }
.grid-4 { grid-template-columns: repeat(4, minmax(0, 1fr)); }
.basis { margin: 10px 0 0; }
.doc-section { margin-top: 20px; line-height: 1.75; }
.doc-section h2 { font-size: 18px; margin: 0 0 8px; padding-bottom: 6px; border-bottom: 1px solid var(--grid); }
.doc-section h3 { font-size: 15px; margin: 12px 0 4px; }
.doc-section p { margin: 6px 0; }
.doc-section ul, .doc-section ol { margin: 6px 0; padding-left: 22px; }
.appendix { font-size: 18px; margin: 28px 0 8px; }
.block { margin-top: 12px; }
.block h3 { margin: 0 0 8px; font-size: 15px; }
tr.own td, tr.baseline td { background: var(--surface-2); }
.xn { color: var(--muted); font-size: 12px; white-space: nowrap; }
td.t { min-width: 140px; }
tr.joined td { border-bottom: 0; padding-bottom: 2px; }
tr.reasons td { padding-top: 0; }
@media (max-width: 960px) { .grid-4 { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
@media (max-width: 480px) { .grid-4 { grid-template-columns: minmax(0, 1fr); } }
@media print {
  .report-doc { max-width: none; }
  .block, .doc-section, .kpis { break-inside: avoid; }
  .doc-section h2, .appendix { break-after: avoid; }
}
</style>
