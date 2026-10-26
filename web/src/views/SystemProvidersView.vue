<script setup lang="ts">
// H-11 数据源：当前 Provider、能力矩阵（缺失字段由本地模型补算）、近 7 日按平台成功率、单价表与单价实测；
// H-12 口径变更登记：趋势图在这些日期标断层。换 Provider / 版本、开始补算由系统自动识别，不用登记。
import { computed, reactive, ref } from "vue";
import { ApiError, api, unwrap } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import MeterBar from "../components/MeterBar.vue";
import { useAsync } from "../lib/async";
import { dateTime } from "../lib/format";
import { waitJob } from "../lib/jobs";
import { usePlatformNames } from "../lib/platforms";

const p = useAsync(() => unwrap(api.GET("/api/system/providers")));
const prices = useAsync(() => unwrap(api.GET("/api/system/price-table")));
const breaks = useAsync(() => unwrap(api.GET("/api/system/metric-breaks")));
const platformName = usePlatformNames();
const MODE_LABEL: Record<string, string> = { search: "联网搜索", reasoning_search: "深度思考 + 联网" };
const FLAG_LABEL: Record<string, string> = {
  lookup_by_consumer_task_id: "提交超时后可按任务号查回", callback: "完成回调", balance: "余额查询", reconciliation: "对账汇总",
};

function rate(h: { completed: number; failed: number }): number | null {
  const n = h.completed + h.failed;
  return n ? h.completed / n : null;
}

// 单价表：改过的格子才提交
const edits = reactive<Record<string, string>>({});
const priceMsg = ref("");
const priceErr = ref("");
const key = (code: string, mode: string) => `${code}|${mode}`;
const changed = computed(() =>
  Object.entries(edits)
    .filter(([k, v]) => v.trim() && prices.data.value?.find((r) => key(r.platform_code, r.mode) === k)?.unit_price !== v.trim())
    .map(([k, v]) => ({ platform_code: k.split("|")[0], mode: k.split("|")[1] as "search" | "reasoning_search", unit_price: v.trim() })),
);
async function savePrices() {
  priceMsg.value = priceErr.value = "";
  try {
    await unwrap(api.PUT("/api/system/price-table", { body: { items: changed.value } }));
    for (const k of Object.keys(edits)) delete edits[k];
    priceMsg.value = "已保存，改动前后的值记入审计日志";
    await prices.reload();
  } catch (e) {
    priceErr.value = e instanceof ApiError ? e.message : "保存失败";
  }
}

// 单价实测（异步，会产生真实费用）
const measure = reactive({ platforms: [] as string[], modes: ["search", "reasoning_search"] as ("search" | "reasoning_search")[], busy: false });
const platforms = computed(() => [...new Set((prices.data.value ?? []).map((r) => r.platform_code))]);
async function runMeasure() {
  if (!measure.platforms.length || !measure.modes.length) return;
  const n = measure.platforms.length * measure.modes.length;
  if (!confirm(`实测 ${n} 条样本（${measure.platforms.length} 个平台 × ${measure.modes.length} 种模式）？会按真实单价扣费，且不计入任何客户成本。`)) return;
  measure.busy = true;
  priceMsg.value = priceErr.value = "";
  try {
    const { task_id } = await unwrap(api.POST("/api/system/providers/measure-price", { body: { platforms: measure.platforms, modes: measure.modes } }));
    priceMsg.value = "实测进行中，通常要几分钟…";
    const job = await waitJob(task_id, { intervalMs: 5000, timeoutMs: 1_800_000 });
    if (job.status === "succeeded") priceMsg.value = "实测完成，单价表已更新";
    else priceErr.value = job.error ?? "实测失败";
    await prices.reload();
  } catch (e) {
    priceErr.value = e instanceof ApiError ? e.message : "实测失败";
  } finally {
    measure.busy = false;
  }
}

// 口径变更
const brk = reactive({ date: "", label: "", error: "" });
async function addBreak() {
  brk.error = "";
  try {
    await unwrap(api.POST("/api/system/metric-breaks", { body: { date: brk.date, label: brk.label } }));
    Object.assign(brk, { date: "", label: "" });
    await breaks.reload();
  } catch (e) {
    brk.error = e instanceof ApiError ? e.message : "登记失败";
  }
}
async function removeBreak(d: string) {
  if (!confirm(`删除 ${d} 的口径变更登记？趋势图上的断层标注会随之消失。`)) return;
  await unwrap(api.DELETE("/api/system/metric-breaks/{break_date}", { params: { path: { break_date: d } } }));
  await breaks.reload();
}
</script>

<template>
  <div>
    <div class="page-head">
      <h1>数据源与单价</h1>
      <p class="sub">不同数据源的判定口径不同：换数据源或版本、开始本地补算时，趋势图会自动标断层；口径本身改了（如提及判定升级）在页面底部登记。</p>
    </div>

    <AsyncState :s="p" :rows="5">
      <div v-if="p.data.value" class="grid grid-2" style="margin-bottom: 12px">
        <div class="card">
          <div class="spread"><h2>当前数据源</h2><span class="tag">{{ p.data.value.name }} / {{ p.data.value.version ?? "-" }}</span></div>
          <p class="small">提交限流 {{ p.data.value.qps }} 次/秒（多进程共享）<template v-if="p.data.value.balance"> · 余额 ¥{{ p.data.value.balance.amount }}（{{ dateTime(p.data.value.balance.checked_at as string) }}）</template></p>
          <p v-if="p.data.value.submission_paused" class="notice err small">提交已暂停：{{ p.data.value.submission_paused.reason }}</p>
          <ul class="flags small">
            <li v-for="(on, k) in p.data.value.flags" :key="k"><span :class="on ? 'yes' : 'no'">{{ on ? "✓" : "✗" }}</span> {{ FLAG_LABEL[k] ?? k }}</li>
          </ul>
          <h3>近 {{ p.data.value.health_days }} 日子任务成功率</h3>
          <p v-if="!p.data.value.health.length" class="muted small">这段时间没有检测任务</p>
          <table v-else class="data">
            <tbody>
              <tr v-for="h in p.data.value.health" :key="h.platform_code">
                <td>{{ platformName(h.platform_code) }}</td>
                <td><MeterBar :value="rate(h)" :label="h.success_rate ?? '—'" :color="rate(h) !== null && rate(h)! < 0.95 ? 'var(--critical)' : 'var(--accent)'" /></td>
                <td class="r small muted">{{ h.pending ? `进行中 ${h.pending}` : "" }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="card table-wrap">
          <h2>能力矩阵</h2>
          <table class="data">
            <thead><tr><th>字段</th><th>数据源提供</th></tr></thead>
            <tbody>
              <tr v-for="f in p.data.value.fields" :key="f.field">
                <td>{{ f.label }}</td>
                <td><span v-if="f.provided" class="yes">✓ 提供</span><span v-else-if="f.llm_filled" class="warn">✗ 缺失 · 本地模型补算</span><span v-else class="no">✗ 缺失</span></td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </AsyncState>

    <div class="card" style="margin-bottom: 12px">
      <div class="spread">
        <div><h2>单价表</h2><p class="muted small">所有成本预估的基准。接入初期必须实测校准；标「默认」的是没实测过、也没手工填的格子。</p></div>
        <button class="primary" :disabled="!changed.length" @click="savePrices">保存 {{ changed.length }} 处修改</button>
      </div>
      <p v-if="priceMsg" class="notice small">{{ priceMsg }}</p>
      <p v-if="priceErr" class="notice err small">{{ priceErr }}</p>
      <AsyncState :s="prices" :rows="4">
        <div class="table-wrap">
          <table class="data">
            <thead><tr><th>平台</th><th>模式</th><th class="r">单价（元 / 条）</th><th>来源</th><th>备注</th></tr></thead>
            <tbody>
              <tr v-for="r in prices.data.value" :key="key(r.platform_code, r.mode)">
                <td>{{ platformName(r.platform_code) }}</td>
                <td>{{ MODE_LABEL[r.mode] ?? r.mode }}</td>
                <td class="r"><input v-model="edits[key(r.platform_code, r.mode)]" class="price num" inputmode="decimal" :placeholder="r.unit_price" :aria-label="`${r.platform_code} ${r.mode} 单价`" /></td>
                <td class="small">{{ r.is_default ? "默认" : r.measured_at ? `实测 ${dateTime(r.measured_at)}` : "手工填写" }}</td>
                <td class="small muted">{{ r.note ?? "" }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </AsyncState>
      <form class="stack measure" @submit.prevent="runMeasure">
        <h3>单价实测</h3>
        <p class="muted small">每个平台 × 模式跑一条样本，按实际扣费写回单价表（覆盖手工值）。会产生真实费用，不计入任何客户成本，当天对账会多出这部分差异。</p>
        <div class="row small">
          <span class="muted">平台：</span>
          <label v-for="code in platforms" :key="code" class="row"><input v-model="measure.platforms" type="checkbox" :value="code" />{{ platformName(code) }}</label>
        </div>
        <div class="row small">
          <span class="muted">模式：</span>
          <label v-for="(label, m) in MODE_LABEL" :key="m" class="row"><input v-model="measure.modes" type="checkbox" :value="m" />{{ label }}</label>
        </div>
        <div><button :disabled="measure.busy || !measure.platforms.length || !measure.modes.length">{{ measure.busy ? "实测中…" : "开始实测" }}</button></div>
      </form>
    </div>

    <div class="card">
      <h2>口径变更登记</h2>
      <p class="muted small">指标定义或判定逻辑改了，在生效日期登记一条：所有客户的趋势图都会在这天标断层，断层两侧的数据不可直接比较。</p>
      <form class="row" style="margin: 8px 0" @submit.prevent="addBreak">
        <input v-model="brk.date" type="date" required aria-label="生效日期" />
        <input v-model="brk.label" required maxlength="200" placeholder="说明，如：提及判定只认品牌全称" class="grow" aria-label="说明" />
        <button class="primary">登记</button>
        <span v-if="brk.error" class="notice err small">{{ brk.error }}</span>
      </form>
      <AsyncState :s="breaks" :rows="2" :empty="!breaks.data.value?.length" empty-text="还没有登记过口径变更">
        <table class="data">
          <tbody>
            <tr v-for="b in breaks.data.value" :key="b.date">
              <td class="nowrap">{{ b.date }}</td><td>{{ b.label }}</td><td class="small muted">{{ b.created_by }} · {{ dateTime(b.created_at) }}</td>
              <td class="r"><button class="link danger" @click="removeBreak(b.date)">删除</button></td>
            </tr>
          </tbody>
        </table>
      </AsyncState>
    </div>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
.nowrap { white-space: nowrap; }
.flags { list-style: none; padding: 0; margin: 8px 0 12px; display: grid; grid-template-columns: repeat(auto-fill, minmax(200px, 1fr)); gap: 4px; }
.yes { color: var(--good-text); }
.no { color: var(--muted); }
.warn { color: var(--ink-2); }
.price { width: 96px; text-align: right; }
.measure { margin-top: 16px; padding-top: 12px; border-top: 1px solid var(--grid); }
.grow { flex: 1; min-width: 200px; }
h3 { font-size: 14px; margin: 12px 0 6px; }
</style>
