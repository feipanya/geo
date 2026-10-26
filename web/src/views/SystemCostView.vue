<script setup lang="ts">
// C-08「监测成本 / 服务费」占比：按客户拆分监测与大模型成本，当月按已过天数外推到月底，对比月服务费，
// 标出亏钱（预计成本 ≥ 服务费）与利润偏薄（≥ 一半）的客户。比例条旁始终写出两个金额。
import { computed, ref } from "vue";
import { api, unwrap } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import MeterBar from "../components/MeterBar.vue";
import { useAsync } from "../lib/async";
import { money } from "../lib/format";

const thisMonth = new Date().toLocaleDateString("sv-SE", { timeZone: "Asia/Shanghai" }).slice(0, 7);
const month = ref(thisMonth);
const s = useAsync(() => unwrap(api.GET("/api/system/cost/summary", { params: { query: { month: month.value || null } } })), [month]);
const VERDICT: Record<string, { label: string; color: string }> = {
  loss: { label: "亏钱", color: "var(--critical)" },
  thin: { label: "利润偏薄", color: "var(--warning)" },
  ok: { label: "正常", color: "var(--good)" },
  no_fee: { label: "未填服务费", color: "var(--muted)" },
};
const counts = computed(() => {
  const out: Record<string, number> = {};
  for (const r of s.data.value?.rows ?? []) out[r.verdict] = (out[r.verdict] ?? 0) + 1;
  return out;
});
function share(projected: string, fee: string | null): number | null {
  return fee && Number(fee) > 0 ? Number(projected) / Number(fee) : null;
}
</script>

<template>
  <div>
    <div class="page-head spread">
      <div>
        <h1>成本与服务费</h1>
        <p class="sub">成本 = 检测接口费用 + 大模型费用（同一个成本中心）。当月数字按已过天数线性外推到月底，往月是实际数。</p>
      </div>
      <input v-model="month" type="month" aria-label="月份" />
    </div>
    <AsyncState :s="s" :rows="5" :empty="!s.data.value?.rows.length" empty-text="这个月没有客户产生成本">
      <template v-if="s.data.value">
        <div class="grid grid-4" style="margin-bottom: 12px">
          <div class="card"><div class="muted small">本月成本合计</div><div class="big num">{{ money(s.data.value.total_cost) }}</div><div class="muted small">已过 {{ s.data.value.elapsed_days }}/{{ s.data.value.days_in_month }} 天</div></div>
          <div class="card"><div class="muted small">月服务费合计</div><div class="big num">{{ money(s.data.value.total_fee) }}</div></div>
          <div v-for="v in ['loss', 'thin']" :key="v" class="card">
            <div class="muted small"><span class="dot" :style="{ background: VERDICT[v].color }" /> {{ VERDICT[v].label }}的客户</div>
            <div class="big num">{{ counts[v] ?? 0 }}</div>
          </div>
        </div>
        <div class="card table-wrap">
          <table class="data">
            <thead>
              <tr><th>客户</th><th class="r">检测（次 / 元）</th><th class="r">大模型（次 / 元）</th><th class="r">合计</th><th class="r">预计月底</th><th class="r">月服务费</th><th>预计成本 / 服务费</th><th>判断</th></tr>
            </thead>
            <tbody>
              <tr v-for="r in s.data.value.rows" :key="r.workspace_id">
                <td>{{ r.workspace_name }}</td>
                <td class="r">{{ r.geo_calls }} / {{ money(r.geo_cost) }}</td>
                <td class="r">{{ r.llm_calls }} / {{ money(r.llm_cost) }}</td>
                <td class="r">{{ money(r.total) }}</td>
                <td class="r">{{ money(r.projected) }}</td>
                <td class="r">{{ r.service_fee ? money(r.service_fee) : "—" }}</td>
                <td>
                  <MeterBar v-if="r.service_fee" :value="share(r.projected, r.service_fee)" :label="`${Math.round((share(r.projected, r.service_fee) ?? 0) * 100)}%`" :color="VERDICT[r.verdict].color" />
                  <span v-else class="muted small">填了服务费才能算</span>
                </td>
                <td><span class="tag"><span class="dot" :style="{ background: VERDICT[r.verdict].color }" />{{ VERDICT[r.verdict].label }}</span></td>
              </tr>
            </tbody>
          </table>
        </div>
        <p class="muted small" style="margin-top: 8px">服务费在「客户与套餐」里填。比例超过 100% 的条画满，具体数字以右侧文字为准。</p>
      </template>
    </AsyncState>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
.big { font-size: 22px; font-weight: 600; margin: 4px 0; }
</style>
