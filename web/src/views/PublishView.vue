<script setup lang="ts">
// 发布排期（F-12 – F-15）：日历看各账号的节奏；新建 / 改期时即时预检节奏限流（后端强校验）；
// 到点的排期复制正文发到平台，回填链接即完成发布并自动进引用追踪——不存在另去追踪页填链接的环节
import { computed, nextTick, reactive, ref, watch } from "vue";
import { RouterLink, useRoute } from "vue-router";
import { ApiError, api, unwrap, type Schemas } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import { useAsync } from "../lib/async";
import { useBrand } from "../lib/brand";
import { ARTICLE_STATUS, PUBLISH_PLATFORM } from "../lib/content";
import { copyText } from "../lib/files";
import { bizDay, bizTime, dateTime, fromBizInput, toBizInput } from "../lib/format";

type Plan = Schemas["PlanOut"];
type Account = Schemas["AccountOut"];
type RateCheck = Schemas["RateCheckOut"];

const route = useRoute();
const { path } = useBrand();
const B = "/api/admin/workspaces/{workspace_id}/brands/{brand_id}" as const;
const error = ref("");
const info = ref("");
const busy = ref(false);

async function act(fn: () => Promise<unknown>, done = "") {
  busy.value = true;
  error.value = "";
  info.value = "";
  try {
    await fn();
    info.value = done;
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "操作失败";
  } finally {
    busy.value = false;
  }
}

const accLabel = (a: { platform_type: string; account_name: string }) => `${PUBLISH_PLATFORM[a.platform_type] ?? a.platform_type} · ${a.account_name}`;
const nextHour = () => toBizInput(new Date(Math.ceil(Date.now() / 3_600_000) * 3_600_000));

// ---- 数据 ----------------------------------------------------------------------------------
const accounts = useAsync(() => unwrap(api.GET(`${B}/publish-accounts`, { params: { path: path.value } })));
const activeAccounts = computed(() => (accounts.data.value ?? []).filter((a) => a.is_active));
const articles = useAsync(() =>
  unwrap(api.GET(`${B}/articles`, { params: { path: path.value, query: { status: "approved,scheduled,published" } } })),
);
const due = useAsync(() => unwrap(api.GET(`${B}/publish-plans/due`, { params: { path: path.value } })));

const month = ref(bizDay(new Date()).slice(0, 7)); // "YYYY-MM"，北京时间
const days = computed(() => {
  // 周一开头的 6 周；纯日历计算，用 UTC 避免浏览器时区干扰
  const [y, m] = month.value.split("-").map(Number);
  const first = new Date(Date.UTC(y, m - 1, 1));
  const start = first.getTime() - ((first.getUTCDay() + 6) % 7) * 86_400_000;
  return Array.from({ length: 42 }, (_, i) => new Date(start + i * 86_400_000).toISOString().slice(0, 10));
});
const range = computed(() => ({ from: days.value[0], to: days.value[41] }));
const plans = useAsync(() => unwrap(api.GET(`${B}/publish-plans`, { params: { path: path.value, query: range.value } })), [range]);
const byDay = computed(() => {
  const out: Record<string, Plan[]> = {};
  for (const p of plans.data.value ?? []) (out[bizDay(p.scheduled_at)] ??= []).push(p);
  return out;
});
const today = bizDay(new Date());
function shiftMonth(n: number) {
  const [y, m] = month.value.split("-").map(Number);
  const d = new Date(Date.UTC(y, m - 1 + n, 1));
  month.value = d.toISOString().slice(0, 7);
}
const rev = ref(0); // 数据变了（排期、发布、改期）之后限流预检要重算
const reloadAll = () => Promise.all([plans.reload(), due.reload(), accounts.reload(), articles.reload()]).then(() => rev.value++);

// 排期状态：文字为主，状态色只表达「已发布 / 待回填 / 过点未回填」
function planState(p: Plan): [string, string | null] {
  if (p.status === "published") return ["已发布", "var(--good)"];
  if (p.overdue) return ["过点未回填", "var(--critical)"];
  if (p.due) return ["待回填", "var(--warning)"];
  return [p.status === "scheduled" ? "待发布" : p.status, null];
}

// ---- 节奏限流预检（与后端同一套规则，后端强校验） ---------------------------------------------
function useRateCheck(body: () => Schemas["ValidateIn"] | null) {
  const result = ref<RateCheck | null>(null);
  const err = ref("");
  let timer: ReturnType<typeof setTimeout> | undefined;
  let seq = 0;
  watch(
    () => `${JSON.stringify(body())}#${rev.value}`,
    () => {
      clearTimeout(timer);
      result.value = null;
      err.value = "";
      const b = body();
      if (!b) return;
      const mine = ++seq;
      timer = setTimeout(async () => {
        try {
          const r = await unwrap(api.POST(`${B}/publish-plans/validate`, { params: { path: path.value }, body: b }));
          if (mine === seq) result.value = r;
        } catch (e) {
          if (mine === seq) err.value = e instanceof ApiError ? e.message : "校验失败";
        }
      }, 300);
    },
    { immediate: true },
  );
  return { result, err };
}

// ---- 新建排期 -----------------------------------------------------------------------------
const form = reactive({ article_id: Number(route.query.article) || 0, account_id: 0, at: nextHour() });
watch(activeAccounts, (list) => {
  if (!form.account_id && list.length) form.account_id = list[0].id;
});
const newCheck = useRateCheck(() =>
  form.article_id && form.account_id && form.at ? { article_id: form.article_id, account_id: form.account_id, scheduled_at: fromBizInput(form.at) } : null,
);
function createPlan() {
  act(async () => {
    const p = await unwrap(api.POST(`${B}/publish-plans`, { params: { path: path.value }, body: { article_id: form.article_id, account_id: form.account_id, scheduled_at: fromBizInput(form.at) } }));
    form.article_id = 0;
    month.value = bizDay(p.scheduled_at).slice(0, 7);
    await reloadAll();
  }, "已排期：到点会提醒，发出后在这里回填链接");
}

// ---- 选中的排期：复制、回填、改期、取消 ------------------------------------------------------
const selectedId = ref<number | null>(null);
const selected = computed(() => [...(due.data.value ?? []), ...(plans.data.value ?? [])].find((p) => p.id === selectedId.value) ?? null);
const done = reactive({ url: "", published_at: "" });
const move = reactive({ at: "", account_id: 0 });
const panel = ref<HTMLElement | null>(null);
async function select(p: Plan) {
  selectedId.value = p.id;
  Object.assign(done, { url: "", published_at: toBizInput(new Date()) });
  Object.assign(move, { at: toBizInput(p.scheduled_at), account_id: p.account_id });
  await nextTick();
  panel.value?.scrollIntoView({ behavior: "smooth", block: "nearest" });
}
const moved = computed(() => !!selected.value && (fromBizInput(move.at) !== fromBizInput(toBizInput(selected.value.scheduled_at)) || move.account_id !== selected.value.account_id));
const moveCheck = useRateCheck(() =>
  selected.value?.status === "scheduled" && moved.value && move.at
    ? { article_id: selected.value.article_id, account_id: move.account_id, scheduled_at: fromBizInput(move.at), plan_id: selected.value.id }
    : null,
);
const planPath = (p: Plan) => ({ ...path.value, plan_id: p.id });
function complete(p: Plan) {
  act(async () => {
    await unwrap(api.POST(`${B}/publish-plans/{plan_id}/complete`, { params: { path: planPath(p) }, body: { url: done.url.trim(), published_at: fromBizInput(done.published_at) } }));
    await reloadAll();
  }, "已完成发布，链接已进入引用追踪");
}
function reschedule(p: Plan) {
  act(async () => {
    await unwrap(api.PATCH(`${B}/publish-plans/{plan_id}`, { params: { path: planPath(p) }, body: { scheduled_at: fromBizInput(move.at), account_id: move.account_id } }));
    await reloadAll();
  }, "已改期，到点重新提醒");
}
function cancel(p: Plan) {
  if (!confirm(`取消《${p.article_title}》在「${accLabel(p)}」上的排期？`)) return;
  act(async () => {
    await unwrap(api.POST(`${B}/publish-plans/{plan_id}/cancel`, { params: { path: planPath(p) } }));
    selectedId.value = null;
    await reloadAll();
  }, "已取消排期");
}
function copy(p: Plan, format: "markdown" | "text" | "wechat") {
  const E = `${B}/articles/{article_id}/export` as const;
  const ap = { ...path.value, article_id: p.article_id };
  act(async () => {
    const out = await unwrap(api.GET(E, { params: { path: ap, query: { format } } }));
    if (format === "wechat") {
      const text = await unwrap(api.GET(E, { params: { path: ap, query: { format: "text" } } }));
      await copyText((text as Schemas["ExportOut"]).content, (out as Schemas["ExportOut"]).content);
    } else await copyText((out as Schemas["ExportOut"]).content);
  }, { markdown: "已复制 Markdown", text: "已复制纯文本", wechat: "已复制公众号格式，直接粘进公众号编辑器" }[format]);
}

// ---- 发布账号与节奏 -------------------------------------------------------------------------
const newAcc = reactive<Schemas["AccountIn"]>({ platform_type: "zhihu", account_name: "", daily_limit: 3, min_interval_minutes: 120 });
const limits = reactive<Record<number, { daily_limit: number; min_interval_minutes: number }>>({});
watch(accounts.data, (rows) => {
  for (const a of rows ?? []) limits[a.id] = { daily_limit: a.daily_limit, min_interval_minutes: a.min_interval_minutes };
});
const limitsChanged = (a: Account) => !!limits[a.id] && (limits[a.id].daily_limit !== a.daily_limit || limits[a.id].min_interval_minutes !== a.min_interval_minutes);
function addAccount() {
  act(async () => {
    await unwrap(api.POST(`${B}/publish-accounts`, { params: { path: path.value }, body: { ...newAcc, account_name: newAcc.account_name.trim() } }));
    newAcc.account_name = "";
    await accounts.reload();
  }, "已添加账号");
}
function patchAccount(a: Account, body: Schemas["AccountPatch"], msg: string) {
  act(async () => {
    await unwrap(api.PATCH(`${B}/publish-accounts/{account_id}`, { params: { path: { ...path.value, account_id: a.id } }, body }));
    await accounts.reload();
  }, msg);
}
</script>

<template>
  <div>
    <div class="page-head"><h1>发布排期</h1><p class="sub">到点提醒；复制正文发到平台后回填链接，回填即完成发布并自动进入引用追踪</p></div>
    <p v-if="error" class="notice err" role="alert">{{ error }}</p>
    <p v-if="info" class="notice" role="status">{{ info }}</p>

    <div class="grid grid-2">
      <div class="card table-wrap">
        <h2>到点待回填（{{ due.data.value?.length ?? 0 }}）</h2>
        <AsyncState :s="due" :empty="!due.data.value?.length" empty-text="没有到点待发布的排期">
          <table class="data">
            <thead><tr><th>计划时间</th><th>文章</th><th>账号</th><th /></tr></thead>
            <tbody>
              <tr v-for="p in due.data.value ?? []" :key="p.id" :class="{ on: p.id === selectedId }">
                <td class="num nowrap small">{{ dateTime(p.scheduled_at).slice(0, -3) }}<div><span class="dot" :style="{ background: planState(p)[1] ?? undefined }" /> {{ planState(p)[0] }}</div></td>
                <td class="t">{{ p.article_title }}</td>
                <td class="small nowrap">{{ accLabel(p) }}</td>
                <td class="r"><button class="primary" @click="select(p)">发布 / 回填</button></td>
              </tr>
            </tbody>
          </table>
        </AsyncState>
      </div>

      <div class="card">
        <h2>新建排期</h2>
        <p v-if="accounts.data.value && !activeAccounts.length" class="muted small">先在下方「发布账号与节奏」里添加账号</p>
        <div class="stack">
          <label class="field">文章（审核通过的）
            <select v-model.number="form.article_id">
              <option :value="0">选择文章</option>
              <option v-for="a in articles.data.value ?? []" :key="a.id" :value="a.id">{{ a.title }}（{{ ARTICLE_STATUS[a.status] ?? a.status }}）</option>
            </select>
          </label>
          <div class="form-grid">
            <label class="field">账号<select v-model.number="form.account_id"><option :value="0">选择账号</option><option v-for="a in activeAccounts" :key="a.id" :value="a.id">{{ accLabel(a) }}</option></select></label>
            <label class="field">时间（北京时间）<input v-model="form.at" type="datetime-local" /></label>
          </div>
          <div v-if="newCheck.result.value" :class="['notice', newCheck.result.value.ok ? '' : 'warn']" role="status">
            <template v-if="newCheck.result.value.ok">这个账号当天已排 {{ newCheck.result.value.day_count }} / {{ newCheck.result.value.daily_limit }}，最小间隔 {{ newCheck.result.value.min_interval_minutes }} 分钟：可以排</template>
            <ul v-else class="plain"><li v-for="r in newCheck.result.value.reasons" :key="r">{{ r }}</li></ul>
          </div>
          <p v-else-if="newCheck.err.value" class="notice warn" role="status">{{ newCheck.err.value }}</p>
          <div><button class="primary" :disabled="busy || !newCheck.result.value?.ok" @click="createPlan">排期</button></div>
        </div>
      </div>
    </div>

    <div v-if="selected" ref="panel" class="card" style="margin-top: 12px">
      <div class="spread">
        <h2>《{{ selected.article_title }}》 · {{ accLabel(selected) }}</h2>
        <button class="link" @click="selectedId = null">收起</button>
      </div>
      <p class="small">
        <span class="dot" :style="{ background: planState(selected)[1] ?? undefined }" /> {{ planState(selected)[0] }} · 计划 {{ dateTime(selected.scheduled_at).slice(0, -3) }}
        · <RouterLink :to="{ name: 'article', params: { ...$route.params, id: selected.article_id } }">查看文章</RouterLink>
      </p>
      <template v-if="selected.status === 'published'">
        <p class="small">已于 {{ dateTime(selected.executed_at).slice(0, -3) }} 发布：<a :href="selected.published_url ?? undefined" target="_blank" rel="noopener noreferrer">{{ selected.published_url }}</a></p>
        <RouterLink v-if="selected.article_url_id" :to="{ name: 'tracked', params: { ...$route.params, tracked: selected.article_url_id } }">在作品引用追踪里查看 →</RouterLink>
      </template>
      <div v-else class="steps">
        <section>
          <h3>① 复制正文，发到平台</h3>
          <div class="row">
            <button :disabled="busy" @click="copy(selected, 'markdown')">复制 Markdown</button>
            <button :disabled="busy" @click="copy(selected, 'text')">复制纯文本</button>
            <button :disabled="busy" @click="copy(selected, 'wechat')">复制公众号格式</button>
          </div>
          <p class="muted small">配图位保留「此处插入配图」提示，请在平台编辑器里上传图片</p>
        </section>
        <section>
          <h3>② 回填发布链接</h3>
          <div class="form-grid">
            <label class="field">原文链接（展开后的，不收短链）<input v-model="done.url" type="url" placeholder="https://" /></label>
            <label class="field">实际发布时间（北京时间）<input v-model="done.published_at" type="datetime-local" /></label>
          </div>
          <div style="margin-top: 8px"><button class="primary" :disabled="busy || done.url.trim().length < 8 || !done.published_at" @click="complete(selected)">完成发布</button></div>
          <p class="muted small">回填后自动登记进引用追踪，收录滞后期从发布时间算起，请填准</p>
        </section>
        <section>
          <h3>改期 / 取消</h3>
          <div class="form-grid">
            <label class="field">账号<select v-model.number="move.account_id"><option v-for="a in activeAccounts" :key="a.id" :value="a.id">{{ accLabel(a) }}</option></select></label>
            <label class="field">时间（北京时间）<input v-model="move.at" type="datetime-local" /></label>
          </div>
          <div v-if="moveCheck.result.value && !moveCheck.result.value.ok" class="notice warn" role="status"><ul class="plain"><li v-for="r in moveCheck.result.value.reasons" :key="r">{{ r }}</li></ul></div>
          <p v-else-if="moveCheck.err.value" class="notice warn" role="status">{{ moveCheck.err.value }}</p>
          <div class="row" style="margin-top: 8px">
            <button :disabled="busy || !moved || !moveCheck.result.value?.ok" @click="reschedule(selected)">保存改期</button>
            <button class="danger" :disabled="busy" @click="cancel(selected)">取消排期</button>
          </div>
        </section>
      </div>
    </div>

    <div class="card" style="margin-top: 12px">
      <div class="spread">
        <h2>排期日历 · {{ month.replace("-", " 年 ") }} 月</h2>
        <div class="row">
          <button aria-label="上个月" @click="shiftMonth(-1)">‹</button>
          <button @click="month = today.slice(0, 7)">本月</button>
          <button aria-label="下个月" @click="shiftMonth(1)">›</button>
        </div>
      </div>
      <AsyncState :s="plans">
        <div class="month" role="grid" aria-label="排期日历">
          <div v-for="w in ['一', '二', '三', '四', '五', '六', '日']" :key="w" class="dow muted small" role="columnheader">周{{ w }}</div>
          <div v-for="d in days" :key="d" class="day" :class="{ other: d.slice(0, 7) !== month, today: d === today }" role="gridcell">
            <div class="dnum num small">{{ Number(d.slice(8)) }}</div>
            <button v-for="p in byDay[d] ?? []" :key="p.id" class="chip" :class="{ on: p.id === selectedId }" :title="`${bizTime(p.scheduled_at)} ${accLabel(p)}《${p.article_title}》 ${planState(p)[0]}`" @click="select(p)">
              <span v-if="planState(p)[1]" class="dot" :style="{ background: planState(p)[1] ?? undefined }" />
              <span class="num">{{ bizTime(p.scheduled_at) }}</span> {{ PUBLISH_PLATFORM[p.platform_type] ?? p.platform_type }} · {{ p.article_title }}
            </button>
          </div>
        </div>
        <ul class="agenda">
          <template v-for="d in days.filter((x) => x.slice(0, 7) === month && byDay[x])" :key="d">
            <li class="agenda-day muted small">{{ Number(d.slice(5, 7)) }} 月 {{ Number(d.slice(8)) }} 日<span v-if="d === today">（今天）</span></li>
            <li v-for="p in byDay[d]" :key="p.id">
              <button class="chip wide" :class="{ on: p.id === selectedId }" @click="select(p)">
                <span class="num">{{ bizTime(p.scheduled_at) }}</span> {{ accLabel(p) }} · {{ p.article_title }}
                <span class="state small"><span v-if="planState(p)[1]" class="dot" :style="{ background: planState(p)[1] ?? undefined }" /> {{ planState(p)[0] }}</span>
              </button>
            </li>
          </template>
          <li v-if="!days.some((x) => x.slice(0, 7) === month && byDay[x])" class="muted small">这个月还没有排期</li>
        </ul>
        <p class="muted small" style="margin-top: 8px">已取消的排期不显示；状态点：<span class="dot" style="background: var(--warning)" /> 待回填 <span class="dot" style="background: var(--critical)" /> 过点 24 小时未回填 <span class="dot" style="background: var(--good)" /> 已发布</p>
      </AsyncState>
    </div>

    <div class="card table-wrap" style="margin-top: 12px">
      <h2>发布账号与节奏</h2>
      <p class="muted small">同一账号同一天（北京时间）最多发几条、两次发布至少隔多久。短时间发太多会触发平台风控降权；改限流只影响之后的排期</p>
      <AsyncState :s="accounts" :empty="!accounts.data.value?.length" empty-text="还没有发布账号">
        <table class="data">
          <thead><tr><th>平台 · 账号</th><th class="r">日上限</th><th class="r">最小间隔（分钟）</th><th class="r">待发布 / 已发布</th><th>状态</th><th /></tr></thead>
          <tbody>
            <tr v-for="a in accounts.data.value ?? []" :key="a.id" :class="{ off: !a.is_active }">
              <td>{{ accLabel(a) }}</td>
              <td class="r"><input v-if="limits[a.id]" v-model.number="limits[a.id].daily_limit" class="n" type="number" min="1" max="50" :aria-label="`${accLabel(a)} 日上限`" /></td>
              <td class="r"><input v-if="limits[a.id]" v-model.number="limits[a.id].min_interval_minutes" class="n" type="number" min="0" max="1440" step="10" :aria-label="`${accLabel(a)} 最小间隔`" /></td>
              <td class="r num">{{ a.upcoming }} / {{ a.published }}</td>
              <td>{{ a.is_active ? "启用" : "已停用" }}</td>
              <td class="r nowrap">
                <button v-if="limitsChanged(a)" class="primary" :disabled="busy" @click="patchAccount(a, limits[a.id], '已保存限流')">保存</button>
                <button :disabled="busy" @click="patchAccount(a, { is_active: !a.is_active }, a.is_active ? '已停用，已有排期照常提醒' : '已启用')">{{ a.is_active ? "停用" : "启用" }}</button>
              </td>
            </tr>
          </tbody>
        </table>
      </AsyncState>
      <div class="row add">
        <select v-model="newAcc.platform_type" aria-label="平台"><option v-for="(l, k) in PUBLISH_PLATFORM" :key="k" :value="k">{{ l }}</option></select>
        <input v-model="newAcc.account_name" maxlength="100" placeholder="账号名" aria-label="账号名" />
        <label class="small">日上限 <input v-model.number="newAcc.daily_limit" class="n" type="number" min="1" max="50" /></label>
        <label class="small">间隔 <input v-model.number="newAcc.min_interval_minutes" class="n" type="number" min="0" max="1440" step="10" /> 分钟</label>
        <button :disabled="busy || !newAcc.account_name.trim()" @click="addAccount">添加账号</button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
.t { min-width: 160px; }
tr.on td { background: var(--accent-wash); }
tr.off td { color: var(--muted); }
.plain { margin: 0; padding-left: 16px; }
.steps { display: grid; gap: 4px; }
.steps section { border-top: 1px solid var(--grid); padding: 10px 0 4px; }
h3 { font-size: 13px; margin: 0 0 8px; }
.n { width: 72px; text-align: right; }
.add { margin-top: 10px; flex-wrap: wrap; }
.month { display: grid; grid-template-columns: repeat(7, minmax(0, 1fr)); gap: 2px; }
.dow { padding: 4px 6px; }
.day { min-height: 88px; padding: 4px; border-radius: 4px; background: var(--surface-2); display: flex; flex-direction: column; gap: 2px; min-width: 0; }
.day.other { opacity: 0.5; }
.day.today { box-shadow: inset 0 0 0 2px var(--accent); }
.dnum { color: var(--ink-2); }
.chip {
  display: flex; align-items: center; gap: 4px; width: 100%; min-width: 0; padding: 2px 4px; font-size: 12px; text-align: left;
  border: 1px solid var(--border); border-radius: 4px; background: var(--surface); color: var(--ink);
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.chip.on { border-color: var(--accent); background: var(--accent-wash); }
.agenda { display: none; list-style: none; margin: 0; padding: 0; }
.agenda li { margin-bottom: 4px; }
.agenda-day { margin-top: 8px; }
.chip.wide { white-space: normal; padding: 6px 8px; flex-wrap: wrap; }
.chip .state { margin-left: auto; display: inline-flex; align-items: center; gap: 4px; color: var(--ink-2); }
@media (max-width: 720px) {
  .month { display: none; }
  .agenda { display: block; }
}
</style>
