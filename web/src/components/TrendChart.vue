<script setup lang="ts">
// 趋势图：强调形态——7 日滚动值是主线（强调色 2px），单日值作为背景点（去强调灰）。
// 单问题单日波动大（《技术方案》§9.3），读图的人该看滚动线，单日点只作参照。
// 交互：十字线吸附最近的日期，提示框列出当天全部数值；键盘左右键同样可用。
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { shortDate } from "../lib/format";

export interface TrendPoint {
  date: string;
  value: number | null;
  n: number;
  rolling: number | null;
  rollingN: number;
  incomplete: boolean;
}

const props = defineProps<{
  points: TrendPoint[];
  format: (v: number | null) => string;
  domain?: [number, number];
  ticks?: number[];
  breaks?: string[];
  label: string;
}>();

const wrap = ref<HTMLDivElement | null>(null);
const width = ref(640);
const height = 240;
const pad = { top: 16, right: 16, bottom: 28, left: 48 };
const hover = ref<number | null>(null);
let ro: ResizeObserver | null = null;

onMounted(() => {
  if (!wrap.value) return;
  ro = new ResizeObserver((entries) => (width.value = Math.max(280, entries[0].contentRect.width)));
  ro.observe(wrap.value);
});
onBeforeUnmount(() => ro?.disconnect());

const domain = computed<[number, number]>(() => {
  if (props.domain) return props.domain;
  const vals = props.points.flatMap((p) => [p.value, p.rolling]).filter((v): v is number => v !== null);
  if (!vals.length) return [0, 1];
  const lo = Math.min(...vals);
  const hi = Math.max(...vals);
  return lo === hi ? [lo - 1, hi + 1] : [Math.floor(lo), Math.ceil(hi)];
});
const yTicks = computed(() => {
  if (props.ticks) return props.ticks;
  const [lo, hi] = domain.value;
  const step = (hi - lo) / 4;
  return [0, 1, 2, 3, 4].map((i) => lo + step * i);
});
const innerW = computed(() => width.value - pad.left - pad.right);
const innerH = height - pad.top - pad.bottom;
const x = (i: number) => pad.left + (props.points.length <= 1 ? innerW.value / 2 : (i / (props.points.length - 1)) * innerW.value);
const y = (v: number) => {
  const [lo, hi] = domain.value;
  return pad.top + innerH - ((v - lo) / (hi - lo || 1)) * innerH;
};

const rollingPath = computed(() => {
  let d = "";
  let pen = false;
  props.points.forEach((p, i) => {
    if (p.rolling === null) {
      pen = false;
      return;
    }
    d += `${pen ? "L" : "M"}${x(i).toFixed(1)},${y(p.rolling).toFixed(1)}`;
    pen = true;
  });
  return d;
});
const xLabels = computed(() => {
  const n = props.points.length;
  const every = Math.max(1, Math.ceil(n / Math.max(2, Math.floor(innerW.value / 70))));
  return props.points.map((p, i) => ({ i, text: shortDate(p.date) })).filter(({ i }) => i % every === 0 || i === n - 1);
});
const breakIdx = computed(() =>
  (props.breaks ?? []).map((d) => props.points.findIndex((p) => p.date === d)).filter((i) => i >= 0),
);

function onMove(ev: PointerEvent) {
  const rect = (ev.currentTarget as SVGElement).getBoundingClientRect();
  const px = ev.clientX - rect.left;
  const n = props.points.length;
  if (!n) return;
  const i = Math.round(((px - pad.left) / (innerW.value || 1)) * (n - 1));
  hover.value = Math.min(n - 1, Math.max(0, i));
}
function onKey(ev: KeyboardEvent) {
  const n = props.points.length;
  if (!n) return;
  if (ev.key === "ArrowLeft") hover.value = Math.max(0, (hover.value ?? n) - 1);
  else if (ev.key === "ArrowRight") hover.value = Math.min(n - 1, (hover.value ?? -1) + 1);
  else return;
  ev.preventDefault();
}
const tip = computed(() => (hover.value === null ? null : props.points[hover.value]));
const tipLeft = computed(() => (hover.value === null ? 0 : Math.min(x(hover.value) + 12, width.value - 200)));
</script>

<template>
  <div ref="wrap" class="trend">
    <div class="legend">
      <span><svg width="18" height="8" aria-hidden="true"><line x1="0" y1="4" x2="18" y2="4" stroke="var(--accent)" stroke-width="2" stroke-linecap="round" /></svg> 7 日滚动</span>
      <span><svg width="10" height="10" aria-hidden="true"><circle cx="5" cy="5" r="4" fill="var(--deemph)" /></svg> 单日</span>
      <span><svg width="10" height="10" aria-hidden="true"><circle cx="5" cy="5" r="3.5" fill="var(--surface)" stroke="var(--muted)" stroke-width="1.5" /></svg> 数据不完整（完成率 &lt; 90%）</span>
    </div>
    <svg
      :width="width"
      :height="height"
      role="img"
      :aria-label="props.label"
      tabindex="0"
      @pointermove="onMove"
      @pointerleave="hover = null"
      @keydown="onKey"
      @blur="hover = null"
    >
      <g>
        <line v-for="t in yTicks" :key="t" :x1="pad.left" :x2="width - pad.right" :y1="y(t)" :y2="y(t)" stroke="var(--grid)" />
        <text v-for="t in yTicks" :key="'l' + t" :x="pad.left - 8" :y="y(t) + 4" text-anchor="end" class="tick">{{ props.format(t) }}</text>
        <text v-for="l in xLabels" :key="'x' + l.i" :x="x(l.i)" :y="height - 8" text-anchor="middle" class="tick">{{ l.text }}</text>
      </g>
      <g v-for="i in breakIdx" :key="'b' + i">
        <line :x1="x(i)" :x2="x(i)" :y1="pad.top" :y2="pad.top + innerH" stroke="var(--axis)" stroke-width="1" />
        <text :x="x(i) + 4" :y="pad.top + 10" class="tick">口径断层</text>
      </g>
      <g>
        <template v-for="(p, i) in props.points" :key="'d' + i">
          <circle
            v-if="p.value !== null"
            :cx="x(i)"
            :cy="y(p.value)"
            r="4"
            :fill="p.incomplete ? 'var(--surface)' : 'var(--deemph)'"
            :stroke="p.incomplete ? 'var(--muted)' : 'var(--surface)'"
            :stroke-width="p.incomplete ? 1.5 : 2"
          />
        </template>
      </g>
      <path :d="rollingPath" fill="none" stroke="var(--accent)" stroke-width="2" stroke-linejoin="round" stroke-linecap="round" />
      <g v-if="tip && hover !== null">
        <line :x1="x(hover)" :x2="x(hover)" :y1="pad.top" :y2="pad.top + innerH" stroke="var(--axis)" />
        <circle v-if="tip.rolling !== null" :cx="x(hover)" :cy="y(tip.rolling)" r="4" fill="var(--accent)" stroke="var(--surface)" stroke-width="2" />
      </g>
      <rect :x="pad.left" :y="pad.top" :width="innerW" :height="innerH" fill="transparent" />
    </svg>
    <div v-if="tip" class="tip" :style="{ left: tipLeft + 'px' }" role="status">
      <div class="tip-date">{{ tip.date }}</div>
      <div class="tip-row"><svg width="14" height="6" aria-hidden="true"><line x1="0" y1="3" x2="14" y2="3" stroke="var(--accent)" stroke-width="2" /></svg><b>{{ props.format(tip.rolling) }}</b><span class="muted">7 日滚动 · n={{ tip.rollingN }}</span></div>
      <div class="tip-row"><svg width="14" height="6" aria-hidden="true"><line x1="0" y1="3" x2="14" y2="3" stroke="var(--deemph)" stroke-width="2" /></svg><b>{{ props.format(tip.value) }}</b><span class="muted">单日 · n={{ tip.n }}</span></div>
      <div v-if="tip.incomplete" class="muted">当天数据不完整，不下结论</div>
    </div>
  </div>
</template>

<style scoped>
.trend { position: relative; width: 100%; }
.legend { display: flex; gap: 16px; flex-wrap: wrap; font-size: 12px; color: var(--ink-2); margin-bottom: 6px; }
.legend span { display: inline-flex; align-items: center; gap: 6px; }
svg { display: block; outline: none; }
svg:focus-visible { box-shadow: 0 0 0 2px var(--accent-wash); border-radius: 4px; }
.tick { fill: var(--muted); font-size: 11px; font-variant-numeric: tabular-nums; }
.tip {
  position: absolute; top: 28px; pointer-events: none; min-width: 180px;
  background: var(--surface); border: 1px solid var(--border); border-radius: 6px;
  padding: 8px 10px; font-size: 12px; box-shadow: 0 4px 16px rgba(0, 0, 0, 0.08);
}
.tip-date { color: var(--ink-2); margin-bottom: 4px; }
.tip-row { display: flex; align-items: center; gap: 6px; }
.tip-row b { color: var(--ink); font-variant-numeric: tabular-nums; }
</style>
