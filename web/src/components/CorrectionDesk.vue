<script setup lang="ts">
// E-14 一屏校正 + 快捷键：一次只看一条，原文高亮本品与竞品，判定对就按 Enter，错了按数字 / 字母改完再 Enter。
// 需要点五次才能改一个判定的界面最终没人会用，数据质量就烂掉了（《管理端功能设计》§7.8）。
// 所有快捷键都有对应的按钮；焦点在输入框里时快捷键不生效。
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from "vue";
import { ApiError } from "../api/client";
import { SENTIMENT_LABEL } from "../lib/format";
import Highlighted from "./Highlighted.vue";

export interface DeskItem {
  id: number;
  run_date: string;
  question: string;
  platform_name: string;
  answer_text: string | null;
  mention_position: number | null;
  sentiment: string | null;
  llm_filled: string[] | null;
  highlight_own: string[];
  highlight_competitors: string[];
  context?: string; // 跨客户队列：客户 / 品牌
}
type Field = "mention_position" | "sentiment";

const props = defineProps<{
  items: DeskItem[];
  submit: (item: DeskItem, field: Field, value: number | string | null) => Promise<unknown>;
}>();
const emit = defineEmits<{ saved: [] }>();

const index = ref(0);
const staged = reactive<{ position?: number | null; sentiment?: string | null }>({});
const done = ref(new Map<number, "confirmed" | "changed">());
const busy = ref(false);
const error = ref("");
const help = ref(false);
const current = computed(() => props.items[index.value]);
const doneCount = computed(() => props.items.filter((it) => done.value.has(it.id)).length);
watch(() => props.items, () => {
  index.value = 0;
  done.value = new Map();
  clearStaged();
});

function clearStaged() {
  delete staged.position;
  delete staged.sentiment;
}
function go(i: number) {
  if (!props.items.length) return;
  index.value = (i + props.items.length) % props.items.length;
  clearStaged();
  error.value = "";
}
function nextUndone() {
  const n = props.items.length;
  for (let step = 1; step <= n; step++) {
    const i = (index.value + step) % n;
    if (!done.value.has(props.items[i].id)) return go(i);
  }
  go(index.value + 1);
}
const changed = computed(() => staged.position !== undefined || staged.sentiment !== undefined);
const shownPosition = computed(() => (staged.position !== undefined ? staged.position : current.value?.mention_position ?? null));
const shownSentiment = computed(() => (staged.sentiment !== undefined ? staged.sentiment : current.value?.sentiment ?? null));

async function save() {
  const it = current.value;
  if (!it || busy.value) return;
  busy.value = true;
  error.value = "";
  try {
    // 两个字段都提交：没改的按原值提交 = 确认无误，计入准确率
    await props.submit(it, "mention_position", shownPosition.value);
    await props.submit(it, "sentiment", shownPosition.value === null ? null : shownSentiment.value);
    done.value = new Map(done.value).set(it.id, changed.value ? "changed" : "confirmed");
    emit("saved");
    nextUndone();
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "保存失败";
  } finally {
    busy.value = false;
  }
}

const SENTIMENT_KEYS: Record<string, string | null> = { p: "positive", u: "neutral", n: "negative", "-": null };
function onKey(ev: KeyboardEvent) {
  if (ev.ctrlKey || ev.metaKey || ev.altKey || !current.value) return;
  const t = ev.target as HTMLElement | null;
  if (t && (t.isContentEditable || ["INPUT", "SELECT", "TEXTAREA"].includes(t.tagName))) return;
  const k = ev.key.length === 1 ? ev.key.toLowerCase() : ev.key;
  let handled = true;
  if (k === "Enter" || k === "y") void save();
  else if (k === "j" || k === "ArrowDown") go(index.value + 1);
  else if (k === "k" || k === "ArrowUp") go(index.value - 1);
  else if (k === "s") nextUndone();
  else if (k === "Escape") clearStaged();
  else if (/^[0-9]$/.test(k)) staged.position = k === "0" ? null : Number(k);
  else if (k in SENTIMENT_KEYS) staged.sentiment = SENTIMENT_KEYS[k];
  else if (k === "?") help.value = !help.value;
  else handled = false;
  if (handled) ev.preventDefault();
}
onMounted(() => window.addEventListener("keydown", onKey));
onBeforeUnmount(() => window.removeEventListener("keydown", onKey));

const posLabel = (p: number | null) => (p === null ? "未提及" : `第 ${p} 位`);
const senLabel = (s: string | null) => (s ? SENTIMENT_LABEL[s] ?? s : "无情感");
</script>

<template>
  <div class="desk">
    <div class="spread">
      <span class="muted small">已处理 <b class="num">{{ doneCount }}/{{ props.items.length }}</b> · 第 {{ index + 1 }} 条</span>
      <button class="link small" @click="help = !help">{{ help ? "收起快捷键" : "快捷键（?）" }}</button>
    </div>
    <div v-if="help" class="notice small keys">
      <span><kbd>Enter</kbd> / <kbd>Y</kbd> 保存（没改 = 确认判定正确）</span>
      <span><kbd>1</kbd>–<kbd>9</kbd> 改为第 n 位 · <kbd>0</kbd> 未提及</span>
      <span><kbd>P</kbd> 正面 · <kbd>U</kbd> 中性 · <kbd>N</kbd> 负面 · <kbd>-</kbd> 无情感</span>
      <span><kbd>J</kbd> / <kbd>↓</kbd> 下一条 · <kbd>K</kbd> / <kbd>↑</kbd> 上一条 · <kbd>S</kbd> 跳过 · <kbd>Esc</kbd> 撤销改动</span>
    </div>

    <div v-if="current" class="card item" :class="{ done: done.has(current.id) }">
      <div class="spread">
        <b>{{ current.question }}</b>
        <span class="muted small">{{ current.context ? current.context + " · " : "" }}{{ current.run_date }} · {{ current.platform_name }}</span>
      </div>
      <div class="answer"><Highlighted :text="current.answer_text" :own="current.highlight_own" :competitors="current.highlight_competitors" /></div>
      <div class="judge">
        <div>
          <span class="muted small">{{ current.llm_filled?.includes("mention_position") ? "本地模型补算" : "供应商判定" }}：</span>
          <b>{{ posLabel(current.mention_position) }}</b> · <b>{{ senLabel(current.sentiment) }}</b>
        </div>
        <div v-if="changed" class="staged">改为：<b>{{ posLabel(shownPosition) }}</b> · <b>{{ senLabel(shownPosition === null ? null : shownSentiment) }}</b></div>
        <span v-if="done.has(current.id)" class="tag"><span class="dot" :style="{ background: done.get(current.id) === 'changed' ? 'var(--warning)' : 'var(--good)' }" />{{ done.get(current.id) === "changed" ? "已改判" : "已确认" }}</span>
      </div>
      <div class="row actions">
        <button class="primary" :disabled="busy" @click="save">{{ changed ? "保存改判" : "判定正确" }} <kbd>Enter</kbd></button>
        <select :value="staged.position === undefined ? '' : String(staged.position ?? 'none')" aria-label="改提及位置" @change="(e) => { const v = (e.target as HTMLSelectElement).value; if (v === '') delete staged.position; else staged.position = v === 'none' ? null : Number(v); }">
          <option value="">改提及位置…</option><option value="none">未提及（0）</option><option v-for="n in 10" :key="n" :value="String(n)">第 {{ n }} 位</option>
        </select>
        <select :value="staged.sentiment === undefined ? '' : (staged.sentiment ?? 'none')" aria-label="改情感" @change="(e) => { const v = (e.target as HTMLSelectElement).value; if (v === '') delete staged.sentiment; else staged.sentiment = v === 'none' ? null : v; }">
          <option value="">改情感…</option><option value="positive">正面（P）</option><option value="neutral">中性（U）</option><option value="negative">负面（N）</option><option value="none">无（-）</option>
        </select>
        <button :disabled="busy" @click="nextUndone">跳过 <kbd>S</kbd></button>
        <button v-if="changed" class="link" @click="clearStaged">撤销改动</button>
      </div>
      <p v-if="error" class="notice err small">{{ error }}</p>
    </div>

    <ol class="list">
      <li v-for="(it, i) in props.items" :key="it.id" :class="{ on: i === index }">
        <button class="link row-btn" @click="go(i)">
          <span class="dot" :title="done.get(it.id) === 'changed' ? '已改判' : done.has(it.id) ? '已确认' : '待处理'" :style="{ background: done.get(it.id) === 'changed' ? 'var(--warning)' : done.has(it.id) ? 'var(--good)' : 'var(--grid)' }" />
          <span class="q">{{ it.question }}</span><span class="muted small">{{ it.platform_name }}{{ it.context ? " · " + it.context : "" }}</span>
        </button>
      </li>
    </ol>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
.keys { display: flex; flex-wrap: wrap; gap: 6px 18px; margin: 8px 0; }
kbd { font: 11px ui-monospace, monospace; border: 1px solid var(--axis); border-bottom-width: 2px; border-radius: 4px; padding: 0 4px; background: var(--surface); color: var(--ink-2); }
button.primary kbd { background: transparent; color: inherit; border-color: rgba(255, 255, 255, 0.5); }
.item { margin: 10px 0; }
.item.done { border-color: var(--axis); }
.answer { max-height: 320px; overflow: auto; background: var(--surface-2); padding: 10px 12px; border-radius: 6px; margin: 8px 0; line-height: 1.7; white-space: pre-wrap; }
.judge { display: flex; flex-wrap: wrap; gap: 8px 16px; align-items: center; }
.staged { color: var(--ink); }
.actions { margin-top: 10px; }
.list { list-style: none; padding: 0; margin: 0; display: grid; gap: 2px; max-height: 280px; overflow: auto; }
.list li.on { background: var(--accent-wash); border-radius: 6px; }
.row-btn { display: flex; gap: 8px; align-items: center; width: 100%; padding: 6px 8px; color: var(--ink); text-align: left; }
.row-btn .q { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
</style>
