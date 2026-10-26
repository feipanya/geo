<script setup lang="ts">
// B-22 问题与监测配置 + C-03 实时成本预估（改一个参数右侧立即重算）
import { computed, reactive, ref, watch } from "vue";
import { ApiError, api, unwrap, type Schemas } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import DuplicatesPanel from "../components/DuplicatesPanel.vue";
import { useAsync } from "../lib/async";
import { useBrand } from "../lib/brand";
import { canEditKnowledge } from "../lib/session";
import { TIER_LABEL, money } from "../lib/format";

const { path } = useBrand();
const editable = computed(() => canEditKnowledge(path.value.workspace_id));
const P = "/api/admin/workspaces/{workspace_id}/brands/{brand_id}" as const;
type Tier = "core" | "important" | "longtail" | "control";
const TIERS: Tier[] = ["core", "important", "longtail", "control"];
const tierFilter = ref<"" | Tier>("");
const page = ref(1);
const questions = useAsync(() => unwrap(api.GET(`${P}/questions`, { params: { path: path.value, query: { tier: tierFilter.value || null, page: page.value, page_size: 50 } } })), [tierFilter, page]);
const platforms = useAsync(() => unwrap(api.GET("/api/admin/dicts/platforms")));
const saved = useAsync(() => unwrap(api.GET(`${P}/monitor-configs`, { params: { path: path.value } })));
const error = ref("");
const info = ref("");
const selected = ref(new Set<number>());
const newQ = reactive({ text: "", tier: "core" as Tier, use_reasoning: false });
const csv = ref("");

type Cfg = Schemas["MonitorConfigIn"];
const DEFAULT_FREQ: Record<Tier, Pick<Cfg, "frequency_type" | "frequency_detail">> = {
  core: { frequency_type: "daily", frequency_detail: null },
  control: { frequency_type: "daily", frequency_detail: null },
  important: { frequency_type: "weekly", frequency_detail: { weekdays: [1, 4] } },
  longtail: { frequency_type: "monthly", frequency_detail: { days: [1, 15] } },
};
const configs = ref<Record<Tier, Cfg & { enabled: boolean }>>(
  Object.fromEntries(TIERS.map((t) => [t, { tier: t, platform_codes: [], mode: "search", screenshot: 1, dual_device: false, is_active: true, enabled: false, ...DEFAULT_FREQ[t] }])) as never,
);
watch(saved.data, (rows) => {
  for (const c of rows ?? []) configs.value[c.tier as Tier] = { ...c, enabled: true };
});
const activeConfigs = computed(() => TIERS.map((t) => configs.value[t]).filter((c) => c.enabled && c.platform_codes.length).map(({ enabled: _e, ...c }) => c));
const estimate = ref<Schemas["EstimateOut"] | null>(null);
let timer: ReturnType<typeof setTimeout> | undefined;
watch(activeConfigs, (cfgs) => {
  clearTimeout(timer);
  timer = setTimeout(async () => {
    try {
      estimate.value = await unwrap(api.POST(`${P}/monitor-configs/estimate-cost`, { params: { path: path.value }, body: { configs: cfgs } }));
    } catch {
      estimate.value = null;
    }
  }, 250);
}, { deep: true, immediate: true });

async function act(fn: () => Promise<unknown>, done: string, after?: () => Promise<void>) {
  error.value = info.value = "";
  try {
    await fn();
    info.value = done;
    await after?.();
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "操作失败";
  }
}
const addQuestion = () => act(() => unwrap(api.POST(`${P}/questions`, { params: { path: path.value }, body: { ...newQ, region_code: null } })).then(() => (newQ.text = "")), "已添加", questions.reload);
const importCsv = () =>
  act(async () => {
    const r = await unwrap(api.POST(`${P}/questions/import`, { params: { path: path.value }, body: { csv: csv.value } }));
    info.value = `导入 ${r.created} 条，跳过重复 ${r.skipped_duplicates} 条`;
    csv.value = "";
  }, "", questions.reload);
const batchTier = (tier: Tier) =>
  act(() => unwrap(api.POST(`${P}/questions/batch-tier`, { params: { path: path.value }, body: { question_ids: [...selected.value], tier } })).then(() => (selected.value = new Set())), "已调整层级", questions.reload);
const toggleActive = (q: Schemas["QuestionOut"]) => act(() => unwrap(api.PATCH(`${P}/questions/{question_id}`, { params: { path: { ...path.value, question_id: q.id } }, body: { is_active: !q.is_active } })), q.is_active ? "已停用" : "已启用", questions.reload);
const saveConfigs = () => act(() => unwrap(api.PUT(`${P}/monitor-configs`, { params: { path: path.value }, body: activeConfigs.value })), "监测配置已保存，下一次入队生效", saved.reload);
const runNow = (tier: Tier) => confirm(`立即补跑一次${TIER_LABEL[tier]}？会产生检测费用。`) && act(() => unwrap(api.POST(`${P}/monitor/run-now`, { params: { path: path.value }, body: { tier } })), "已入队，结果几分钟后出现在看板");
function toggle(id: number) {
  const next = new Set(selected.value);
  if (next.has(id)) next.delete(id);
  else next.add(id);
  selected.value = next;
}
function togglePlatform(t: Tier, code: string) {
  const c = configs.value[t];
  c.platform_codes = c.platform_codes.includes(code) ? c.platform_codes.filter((x) => x !== code) : [...c.platform_codes, code];
}
const WEEK = ["一", "二", "三", "四", "五", "六", "日"];
</script>

<template>
  <div>
    <div class="page-head"><h1>问题与监测配置</h1><p class="sub">对照组从第一天起就要配：它不投放内容，是效果归因的基线</p></div>
    <p v-if="error" class="notice err" role="alert">{{ error }}</p>
    <p v-if="info" class="notice">{{ info }}</p>
    <div class="layout">
      <div class="card">
        <h2>监测配置</h2>
        <AsyncState :s="saved">
          <div v-for="t in TIERS" :key="t" class="tier">
            <label class="row"><input v-model="configs[t].enabled" type="checkbox" /><b>{{ TIER_LABEL[t] }}</b></label>
            <template v-if="configs[t].enabled">
              <div class="row plats">
                <label v-for="p in platforms.data.value ?? []" :key="p.code" class="tag"><input type="checkbox" :checked="configs[t].platform_codes.includes(p.code)" @change="togglePlatform(t, p.code)" />{{ p.name }}</label>
              </div>
              <div class="row">
                <select v-model="configs[t].mode"><option value="search">联网搜索</option><option value="reasoning_search">深度思考（贵一倍）</option></select>
                <select v-model="configs[t].frequency_type" @change="configs[t].frequency_detail = DEFAULT_FREQ[configs[t].frequency_type === 'weekly' ? 'important' : configs[t].frequency_type === 'monthly' ? 'longtail' : 'core'].frequency_detail">
                  <option value="daily">每天</option><option value="weekly">每周</option><option value="monthly">每月</option>
                </select>
                <span v-if="configs[t].frequency_type === 'weekly'" class="muted">周{{ ((configs[t].frequency_detail?.weekdays as number[]) ?? []).map((d) => WEEK[d - 1]).join("、") }}</span>
                <span v-if="configs[t].frequency_type === 'monthly'" class="muted">每月 {{ ((configs[t].frequency_detail?.days as number[]) ?? []).join("、") }} 日</span>
                <label class="row muted"><input v-model="configs[t].dual_device" type="checkbox" />双端对比</label>
                <button class="link" @click="runNow(t)">立即补跑</button>
              </div>
            </template>
          </div>
          <button class="primary" @click="saveConfigs">保存配置</button>
        </AsyncState>
      </div>
      <div class="card est">
        <h2>成本预估</h2>
        <template v-if="estimate">
          <div class="big">{{ estimate.monthly_cost !== null ? `${money(estimate.monthly_cost)}/月` : `${estimate.monthly_calls} 次/月` }}</div>
          <div class="muted">{{ estimate.monthly_calls }} 次检测 / 月<span v-if="estimate.quota.limit"> · 配额 {{ estimate.quota.limit }}</span></div>
          <p v-if="estimate.quota.will_exceed" class="notice warn">超出本客户月度配额</p>
          <table class="data" style="margin-top: 8px">
            <tbody><tr v-for="b in estimate.breakdown" :key="b.tier"><td>{{ TIER_LABEL[b.tier] }}</td><td class="r">{{ b.calls }} 次</td><td class="r">{{ b.cost ? money(b.cost) : "" }}</td></tr></tbody>
          </table>
          <p v-if="estimate.default_price_used.length" class="muted small">按基础价估算（尚未实测）：{{ estimate.default_price_used.join("、") }}</p>
        </template>
        <p v-else class="muted">勾选层级和平台后显示</p>
      </div>
    </div>
    <div class="card" style="margin-top: 12px">
      <div class="spread">
        <h2>问题（{{ questions.data.value?.total ?? 0 }}）</h2>
        <div class="row">
          <select v-model="tierFilter"><option value="">全部层级</option><option v-for="t in TIERS" :key="t" :value="t">{{ TIER_LABEL[t] }}</option></select>
          <template v-if="selected.size">
            <span class="muted">已选 {{ selected.size }} 条，改为</span>
            <button v-for="t in TIERS" :key="t" @click="batchTier(t)">{{ TIER_LABEL[t] }}</button>
          </template>
        </div>
      </div>
      <form class="row" style="margin: 8px 0" @submit.prevent="addQuestion">
        <input v-model="newQ.text" placeholder="新问题" required maxlength="500" style="flex: 1; min-width: 220px" />
        <select v-model="newQ.tier"><option v-for="t in TIERS" :key="t" :value="t">{{ TIER_LABEL[t] }}</option></select>
        <label class="row muted"><input v-model="newQ.use_reasoning" type="checkbox" />深度思考</label>
        <button>添加</button>
      </form>
      <AsyncState :s="questions" :empty="!questions.data.value?.items.length" empty-text="还没有问题，可逐条添加或批量导入 CSV">
        <div class="table-wrap">
          <table class="data">
            <thead><tr><th></th><th>问题</th><th>层级</th><th>模式</th><th>来源</th><th>状态</th></tr></thead>
            <tbody>
              <tr v-for="q in questions.data.value?.items ?? []" :key="q.id">
                <td><input type="checkbox" :checked="selected.has(q.id)" :aria-label="`选择 ${q.text}`" @change="toggle(q.id)" /></td>
                <td>{{ q.text }}</td><td>{{ TIER_LABEL[q.tier] }}</td><td>{{ q.use_reasoning ? "深度思考" : "按层级配置" }}</td>
                <td class="muted">{{ q.source }}</td>
                <td><button class="link" @click="toggleActive(q)">{{ q.is_active ? "启用中 · 停用" : "已停用 · 启用" }}</button></td>
              </tr>
            </tbody>
          </table>
        </div>
        <div v-if="(questions.data.value?.total ?? 0) > 50" class="row" style="margin-top: 8px">
          <button :disabled="page <= 1" @click="page--">上一页</button><span class="num">{{ page }}</span>
          <button :disabled="page * 50 >= (questions.data.value?.total ?? 0)" @click="page++">下一页</button>
        </div>
      </AsyncState>
      <details style="margin-top: 12px">
        <summary>批量导入 CSV</summary>
        <p class="muted small">表头：text[,tier,use_reasoning,region_code]。全有或全无：任何一行有错整批不导入，并指出是哪一行。</p>
        <textarea v-model="csv" placeholder="text,tier&#10;入门蛋白粉怎么选,core"></textarea>
        <button :disabled="!csv.trim()" @click="importCsv">导入</button>
      </details>
    </div>
    <DuplicatesPanel style="margin-top: 12px" :can-edit="editable" @merged="questions.reload()" />
  </div>
</template>

<style scoped>
.layout { display: grid; grid-template-columns: minmax(0, 2fr) minmax(260px, 1fr); gap: 12px; align-items: start; }
@media (max-width: 960px) { .layout { grid-template-columns: minmax(0, 1fr); } }
.tier { padding: 10px 0; border-bottom: 1px solid var(--grid); }
.plats { margin: 8px 0; }
.plats .tag { cursor: pointer; }
.est { position: sticky; top: 64px; }
.big { font-size: 26px; font-weight: 600; }
.small { font-size: 12px; }
</style>
