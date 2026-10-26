<script setup lang="ts">
// Prompt 与模型（H-13 – H-15，仅 owner）：任务 → 模型路由可改；prompt 在线编辑即新建版本（不原地改），
// 两版对比；多个版本同时启用即按权重分流做 A/B，版本可绑定模型（国产模型 A/B 走这里）；「只用这一版」= 回滚。
// 打回率与修改量来自审核记录（跨全部客户），样本少于 20 次只作参考
import { computed, reactive, ref, watch } from "vue";
import { ApiError, api, unwrap, type Schemas } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import DiffView from "../components/DiffView.vue";
import { useAsync } from "../lib/async";
import { dateTime, frac, money, pct } from "../lib/format";
import { TASK_LABEL, taskLabel } from "../lib/llm";

type Version = Schemas["PromptVersionOut"];
type Route = Schemas["LlmRouteOut"];

const error = ref("");
const info = ref("");
const busy = ref(false);
async function act(fn: () => Promise<unknown>, done = "") {
  busy.value = true;
  error.value = "";
  info.value = "";
  try {
    const msg = await fn();
    info.value = typeof msg === "string" ? msg : done; // 回调可以返回带结果的提示（如新建出的版本号）
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "操作失败";
  } finally {
    busy.value = false;
  }
}

const routes = useAsync(() => unwrap(api.GET("/api/system/llm-routes")));
const prices = useAsync(() => unwrap(api.GET("/api/system/llm-prices")));
const priced = computed(() => (prices.data.value ?? []).map((p) => p.key).filter((k) => !k.includes("embedding")));
const split = (key: string) => {
  const i = key.indexOf("/");
  return [key.slice(0, i), key.slice(i + 1)] as const;
};

// ---- 路由（H-14） -----------------------------------------------------------------------------
const editing = ref<string | null>(null);
const rf = reactive({ primary: "", fallback: "", max_tokens: 8000, temperature: "", effort: "", web_search: 0 });
function editRoute(r: Route) {
  editing.value = r.task_type;
  const opts = (r.options ?? {}) as { effort?: string; web_search?: { max_uses?: number } };
  Object.assign(rf, {
    primary: `${r.provider}/${r.model}`,
    fallback: r.fallback_model ? `${r.fallback_provider}/${r.fallback_model}` : "",
    max_tokens: r.max_tokens ?? 8000,
    temperature: r.temperature === null ? "" : String(r.temperature),
    effort: opts.effort ?? "",
    web_search: opts.web_search?.max_uses ?? 0,
  });
}
function saveRoute(task: string) {
  const [provider, model] = split(rf.primary);
  const [fp, fm] = rf.fallback ? split(rf.fallback) : [null, null];
  act(async () => {
    await unwrap(api.PUT("/api/system/llm-routes/{task_type}", {
      params: { path: { task_type: task } },
      body: {
        provider, model, fallback_provider: fp, fallback_model: fm, max_tokens: rf.max_tokens || null,
        temperature: rf.temperature === "" ? null : rf.temperature,
        options: { effort: (rf.effort || null) as "low" | null, web_search: rf.web_search ? { max_uses: rf.web_search } : null },
      },
    }));
    editing.value = null;
    await routes.reload();
  }, `已保存「${taskLabel(task)}」的路由`);
}

// ---- 单价 -------------------------------------------------------------------------------------
const pf = reactive<Schemas["ModelPriceIn"]>({ provider: "", model: "", input: "", output: "", currency: "CNY" });
function savePrice() {
  act(async () => {
    await unwrap(api.PUT("/api/system/llm-prices", { body: { ...pf, provider: pf.provider.trim(), model: pf.model.trim() } }));
    Object.assign(pf, { model: "", input: "", output: "" });
    await prices.reload();
  }, "已保存单价");
}

// ---- prompt 版本（H-13 / H-15） ---------------------------------------------------------------
const tasks = computed(() => (routes.data.value ?? []).map((r) => r.task_type));
const task = ref("article_gen");
const versions = useAsync(() => unwrap(api.GET("/api/system/prompts", { params: { query: { task_type: task.value } } })), [task]);
const weights = reactive<Record<number, number>>({});
watch(versions.data, (rows) => {
  for (const v of rows ?? []) weights[v.id] = v.ab_weight;
});
const activeCount = computed(() => (versions.data.value ?? []).filter((v) => v.is_active).length);
const isArticle = computed(() => task.value === "article_gen");

async function setActive(v: Version, body: Schemas["ActivateIn"] | null, msg: string) {
  await act(async () => {
    if (body) await unwrap(api.POST("/api/system/prompts/{prompt_id}/activate", { params: { path: { prompt_id: v.id } }, body }));
    else await unwrap(api.POST("/api/system/prompts/{prompt_id}/deactivate", { params: { path: { prompt_id: v.id } } }));
    await Promise.all([versions.reload(), routes.reload()]);
  }, msg);
}

const panel = reactive({ mode: "" as "" | "view" | "edit", base: null as Version | null, content: "", note: "", bind: "" });
async function openVersion(v: Version, mode: "view" | "edit") {
  await act(async () => {
    const d = await unwrap(api.GET("/api/system/prompts/{prompt_id}", { params: { path: { prompt_id: v.id } } }));
    Object.assign(panel, { mode, base: v, content: d.content, note: "", bind: v.model ? `${v.provider}/${v.model}` : "" });
  });
}
function saveVersion() {
  const [provider, model] = panel.bind ? split(panel.bind) : [null, null];
  act(async () => {
    const created = await unwrap(api.POST("/api/system/prompts", { body: { task_type: task.value, content: panel.content, note: panel.note.trim(), provider, model } }));
    panel.mode = "";
    await versions.reload();
    return `已新建 ${created.version}（未启用）：确认无误后在列表里启用或加入分流`;
  });
}

const picked = ref<number[]>([]);
watch(task, () => {
  picked.value = [];
  panel.mode = "";
  diff.value = null;
});
const diff = ref<Schemas["CompareOut"] | null>(null);
function compare() {
  const [a, b] = [...picked.value].sort((x, y) => x - y);
  act(async () => {
    diff.value = await unwrap(api.GET("/api/system/prompts/compare", { params: { query: { a, b } } }));
  });
}
</script>

<template>
  <div>
    <div class="page-head"><h1>Prompt 与模型</h1><p class="sub">改路由、改 prompt 都不改代码；在线编辑即新建版本，多版同时启用按权重分流做 A/B，「只用这一版」即回滚。所有改动进审计日志</p></div>
    <p v-if="error" class="notice err" role="alert">{{ error }}</p>
    <p v-if="info" class="notice" role="status">{{ info }}</p>

    <div class="card table-wrap">
      <h2>模型路由</h2>
      <p class="muted small">主模型失败或拒答时切到备用模型。模型必须先在下方单价表里有价，否则成本中心记不了账。prompt 版本绑定了模型时，抽中该版本就用它的模型</p>
      <AsyncState :s="routes" :rows="3" :empty="!routes.data.value?.length" empty-text="还没有路由配置">
        <table class="data">
          <thead><tr><th>任务</th><th>主模型</th><th>备用模型</th><th class="r">输出上限</th><th>参数</th><th>启用的 prompt</th><th /></tr></thead>
          <tbody>
            <template v-for="r in routes.data.value ?? []" :key="r.task_type">
              <tr>
                <td>{{ taskLabel(r.task_type) }}</td>
                <td class="small">{{ r.provider }} / {{ r.model }}</td>
                <td class="small">{{ r.fallback_model ? `${r.fallback_provider} / ${r.fallback_model}` : "—" }}</td>
                <td class="r small">{{ r.max_tokens ?? "—" }}</td>
                <td class="small">{{ r.options ? Object.entries(r.options).map(([k, v]) => `${k}=${typeof v === "object" ? JSON.stringify(v) : v}`).join("，") : "—" }}<span v-if="r.temperature !== null">，temperature={{ r.temperature }}</span></td>
                <td class="small">{{ r.prompt_versions.join("、") || "未导入（sync-prompts）" }}</td>
                <td class="r"><button v-if="editing !== r.task_type" @click="editRoute(r)">修改</button></td>
              </tr>
              <tr v-if="editing === r.task_type" class="edit-row">
                <td colspan="7">
                  <div class="form-grid">
                    <label class="field">主模型<select v-model="rf.primary"><option v-for="k in priced" :key="k" :value="k">{{ k }}</option></select></label>
                    <label class="field">备用模型<select v-model="rf.fallback"><option value="">不设</option><option v-for="k in priced" :key="k" :value="k">{{ k }}</option></select></label>
                    <label class="field">输出上限（token）<input v-model.number="rf.max_tokens" type="number" min="256" max="64000" step="256" /></label>
                    <label class="field">temperature（空 = 模型默认）<input v-model="rf.temperature" type="number" min="0" max="1" step="0.1" /></label>
                    <label class="field">思考深浅（effort）<select v-model="rf.effort"><option value="">不设</option><option value="low">low</option><option value="medium">medium</option><option value="high">high</option></select></label>
                    <label class="field">联网搜索次数（0 = 不联网）<input v-model.number="rf.web_search" type="number" min="0" max="10" /></label>
                  </div>
                  <div class="row" style="margin-top: 8px">
                    <button class="primary" :disabled="busy || !rf.primary" @click="saveRoute(r.task_type)">保存</button>
                    <button @click="editing = null">取消</button>
                  </div>
                </td>
              </tr>
            </template>
          </tbody>
        </table>
      </AsyncState>
    </div>

    <div class="card" style="margin-top: 12px">
      <div class="spread">
        <h2>Prompt 版本</h2>
        <select v-model="task" aria-label="任务"><option v-for="t in tasks" :key="t" :value="t">{{ TASK_LABEL[t] ?? t }}</option></select>
      </div>
      <p class="muted small">
        新版本默认不启用。同时启用多版时按权重分流；同一任务至少保留一个启用版本。
        <template v-if="isArticle">打回率与平均修改量来自近 90 天的审核记录（跨全部客户），样本少于 20 次只作参考。</template>
      </p>
      <AsyncState :s="versions" :rows="3" :empty="!versions.data.value?.length" empty-text="这个任务还没有 prompt：先在服务器上跑 sync-prompts">
        <div class="table-wrap">
          <table class="data">
            <thead>
              <tr>
                <th><span class="sr-only">对比</span></th><th>版本与改动</th><th>状态与模型</th>
                <th v-if="isArticle" class="r">打回率 · 平均修改量</th><th class="r">近 30 天调用 · 平均成本</th><th />
              </tr>
            </thead>
            <tbody>
              <tr v-for="v in versions.data.value ?? []" :key="v.id" :class="{ off: !v.is_active }">
                <td><input v-model="picked" type="checkbox" :value="v.id" :disabled="picked.length >= 2 && !picked.includes(v.id)" :aria-label="`选 ${v.version} 做对比`" /></td>
                <td class="ver">
                  <b>{{ v.version }}</b> <span class="muted small">{{ dateTime(v.created_at).slice(0, 10) }}<template v-if="v.created_by"> · {{ v.created_by }}</template></span>
                  <div v-if="v.note" class="small">{{ v.note }}</div>
                </td>
                <td class="small">
                  <span v-if="v.is_active" class="tag">启用 · 权重 {{ v.ab_weight }}</span><span v-else class="muted">未启用</span>
                  <div class="muted">{{ v.model ? `${v.provider}/${v.model}` : "模型按路由" }}</div>
                </td>
                <td v-if="isArticle" class="r small nowrap">
                  <template v-if="v.reviewed">{{ pct(v.reject_rate) }} <span class="muted">{{ frac(v.rejected, v.reviewed) }}</span><div class="muted">{{ v.avg_chars_changed === null ? "—" : `改 ${v.avg_chars_changed} 字` }}{{ v.reference_only ? " · 样本少" : "" }}</div></template>
                  <span v-else class="muted">还没审核</span>
                </td>
                <td class="r small nowrap">{{ v.calls }} 次<span v-if="v.failed" class="bad">（失败 {{ v.failed }}）</span><div class="muted">{{ v.avg_cost === null ? "—" : `${money(v.avg_cost)} / 次` }}</div></td>
                <td class="actions">
                  <div class="acts">
                    <button @click="openVersion(v, 'view')">查看</button>
                    <button @click="openVersion(v, 'edit')">基于此版改</button>
                    <template v-if="v.is_active && activeCount > 1">
                      <span class="weight"><input v-model.number="weights[v.id]" type="number" min="1" max="100" :aria-label="`${v.version} 权重`" /><button :disabled="busy || weights[v.id] === v.ab_weight" @click="setActive(v, { ab_weight: weights[v.id], exclusive: false }, `已调整 ${v.version} 的权重`)">改权重</button></span>
                      <button :disabled="busy" @click="setActive(v, { exclusive: true }, `已回滚：只用 ${v.version}`)">只用这一版</button>
                      <button class="danger" :disabled="busy" @click="setActive(v, null, `已停用 ${v.version}`)">停用</button>
                    </template>
                    <template v-else-if="!v.is_active">
                      <button :disabled="busy" @click="setActive(v, { ab_weight: 50, exclusive: false }, `${v.version} 已加入分流（权重 50）`)">加入分流</button>
                      <button class="primary" :disabled="busy" @click="setActive(v, { exclusive: true }, `已切换为只用 ${v.version}`)">只用这一版</button>
                    </template>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="row" style="margin-top: 8px">
          <button :disabled="busy || picked.length !== 2" @click="compare">对比勾选的两版</button>
          <span class="muted small">勾两个版本，按创建先后显示改动</span>
        </div>
      </AsyncState>
    </div>

    <div v-if="diff" class="card" style="margin-top: 12px">
      <div class="spread"><h2>对比 {{ diff.a.version }} → {{ diff.b.version }}</h2><button class="link" @click="diff = null">收起</button></div>
      <DiffView :diff="diff.diff" />
    </div>

    <div v-if="panel.mode && panel.base" class="card" style="margin-top: 12px">
      <div class="spread">
        <h2>{{ panel.mode === "view" ? `${panel.base.version} 全文` : `基于 ${panel.base.version} 新建版本` }}</h2>
        <button class="link" @click="panel.mode = ''">收起</button>
      </div>
      <p v-if="panel.mode === 'edit'" class="muted small">保存后版本号由系统顺延，front matter 里的 version 不用改；变量只能用 variables 里声明过的。新版本默认不启用</p>
      <textarea v-model="panel.content" class="prompt" :readonly="panel.mode === 'view'" aria-label="prompt 全文" spellcheck="false" />
      <template v-if="panel.mode === 'edit'">
        <div class="form-grid" style="margin-top: 8px">
          <label class="field">这一版改了什么 *<input v-model="panel.note" maxlength="500" placeholder="例：开头先给结论；禁止「综上所述」" /></label>
          <label class="field">绑定模型（A/B 用）<select v-model="panel.bind"><option value="">不绑定，按路由</option><option v-for="k in priced" :key="k" :value="k">{{ k }}</option></select></label>
        </div>
        <div style="margin-top: 8px"><button class="primary" :disabled="busy || !panel.note.trim() || panel.content.length < 20" @click="saveVersion">保存为新版本</button></div>
      </template>
    </div>

    <div class="card table-wrap" style="margin-top: 12px">
      <h2>模型单价</h2>
      <p class="muted small">每百万 token；外币按汇率折人民币。路由与版本绑定只能选这里有价的模型。国产模型做 A/B 前先在这里补价，并确认服务器 .env 的 LLM_OPENAI_COMPAT 里已配好地址</p>
      <AsyncState :s="prices" :rows="3" :empty="!prices.data.value?.length" empty-text="还没有单价">
        <table class="data">
          <thead><tr><th>provider / model</th><th class="r">输入</th><th class="r">输出</th><th>币种</th></tr></thead>
          <tbody>
            <tr v-for="p in prices.data.value ?? []" :key="p.key"><td class="small">{{ p.key }}</td><td class="r num">{{ p.input }}</td><td class="r num">{{ p.output }}</td><td>{{ p.currency }}</td></tr>
          </tbody>
        </table>
      </AsyncState>
      <div class="row add">
        <input v-model="pf.provider" placeholder="provider，如 deepseek" aria-label="provider" />
        <input v-model="pf.model" placeholder="model，如 deepseek-chat" aria-label="model" />
        <input v-model="pf.input" class="n" type="number" min="0" step="0.01" placeholder="输入单价" aria-label="输入单价" />
        <input v-model="pf.output" class="n" type="number" min="0" step="0.01" placeholder="输出单价" aria-label="输出单价" />
        <select v-model="pf.currency" aria-label="币种"><option value="CNY">CNY</option><option value="USD">USD</option></select>
        <button :disabled="busy || !pf.provider.trim() || !pf.model.trim() || pf.input === '' || pf.output === ''" @click="savePrice">保存单价</button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
.nowrap { white-space: nowrap; }
.ver { min-width: 180px; }
tr.off td { color: var(--ink-2); }
.edit-row td { background: var(--surface-2); }
.acts { display: flex; flex-wrap: wrap; gap: 4px; justify-content: flex-end; }
.weight { display: inline-flex; gap: 4px; align-items: center; }
.weight input { width: 64px; }
.bad { color: var(--critical); }
.prompt { width: 100%; min-height: 420px; box-sizing: border-box; font: 12px/1.6 ui-monospace, SFMono-Regular, Menlo, monospace; }
.add { margin-top: 10px; flex-wrap: wrap; }
.n { width: 110px; }
.sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); }
</style>
