<script setup lang="ts">
// D-01 跨客户总览：每天第一眼看的页面。数字都由后端按《技术方案》§9 算好，前端只渲染。
import { ref } from "vue";
import { useRouter } from "vue-router";
import { api, unwrap, type Schemas } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import HealthBadge from "../components/HealthBadge.vue";
import SentimentBar from "../components/SentimentBar.vue";
import { useAsync } from "../lib/async";
import { REASON_LABEL, frac, money, pct, pp, rank } from "../lib/format";

const router = useRouter();
const days = ref(7);
const s = useAsync(() => unwrap(api.GET("/api/admin/overview/cross-workspace", { params: { query: { days: days.value } } })), [days]);

function open(row: Schemas["OverviewRow"]) {
  void router.push({ name: "dashboard", params: { ws: row.workspace_id, brand: row.brand_id } });
}
const TODO_LABEL: Record<string, string> = {
  failed_tasks: "失败任务", overdue_tasks: "超时任务", service_expiring: "服务期到期",
  pending_review: "待审核", to_schedule: "待排期", publish_overdue: "未回填链接",
};
</script>

<template>
  <div>
    <div class="page-head spread">
      <div>
        <h1>跨客户总览</h1>
        <p v-if="s.data.value" class="sub">{{ s.data.value.window.start }} — {{ s.data.value.window.end }} · 环比对比前 {{ days }} 日 · 只有显著变化才标 ▲▼</p>
      </div>
      <div class="row">
        <span class="muted">窗口</span>
        <select v-model.number="days"><option :value="7">近 7 日</option><option :value="14">近 14 日</option><option :value="30">近 30 日</option></select>
      </div>
    </div>
    <AsyncState :s="s" :empty="!s.data.value?.rows.length" :rows="6">
      <template #empty>
        <p>还没有可看的客户。</p>
        <RouterLink v-if="$route" to="/system/workspaces">去新建客户</RouterLink>
      </template>
      <template v-if="s.data.value">
        <div class="card table-wrap">
          <table class="data">
            <thead>
              <tr>
                <th>客户 / 品牌</th><th>状态</th><th class="r">提及率</th><th>环比</th><th class="r">平均排名</th>
                <th class="r">Top1 / 3 / 10</th><th class="hide-sm">情感</th><th class="r">本月用量 / 配额</th><th class="r">待办</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="r in s.data.value.rows" :key="r.brand_id" class="clickable" tabindex="0" @click="open(r)" @keydown.enter="open(r)">
                <td><div>{{ r.workspace_name }}</div><div class="muted">{{ r.brand_name }}</div></td>
                <td><HealthBadge :health="r.health" :reasons="r.health_reasons" /><div v-for="x in r.health_reasons" :key="x" class="muted reason">{{ x }}</div></td>
                <td class="r"><div>{{ pct(r.mention_rate.value) }}</div><div class="muted">n={{ frac(r.mention_rate.x, r.mention_rate.n) }}</div></td>
                <td>
                  <span v-if="r.mention_rate.significant" :class="r.mention_rate.direction === 'up' ? 'up' : 'down'">{{ r.mention_rate.direction === "up" ? "▲" : "▼" }} {{ pp(r.mention_rate.change_pp) }}</span>
                  <span v-else class="muted">{{ REASON_LABEL[r.mention_rate.reason] }}</span>
                </td>
                <td class="r">{{ rank(r.avg_rank.value) }}<div class="muted">上期 {{ rank(r.avg_rank.previous) }}</div></td>
                <td class="r">{{ pct(r.top1_rate.value, 0) }} / {{ pct(r.top3_rate.value, 0) }} / {{ pct(r.top10_rate.value, 0) }}</td>
                <td class="hide-sm senti"><SentimentBar :sentiment="r.sentiment" /><span v-if="r.negative_alert" class="tag"><span class="dot" style="background: var(--critical)" />负面超阈值</span></td>
                <td class="r">{{ r.month_calls }}{{ r.monthly_quota ? ` / ${r.monthly_quota}` : "" }}<div v-if="r.month_cost !== null" class="muted">{{ money(r.month_cost) }}</div></td>
                <td class="r">{{ r.todo_count || "—" }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="grid grid-2" style="margin-top: 12px">
          <div class="card">
            <h2>今日异动 TOP5</h2>
            <p class="muted small">只取显著变化：两个窗口样本都 ≥ {{ s.data.value.thresholds.min_samples }}、|z| ≥ {{ s.data.value.thresholds.min_z }}、变化 ≥ {{ s.data.value.thresholds.min_change_pp }} 个百分点</p>
            <p v-if="!s.data.value.anomalies.length" class="muted">没有显著变化。单问题样本小，多数波动都在噪声范围内。</p>
            <div v-for="a in s.data.value.anomalies" :key="`${a.brand_id}-${a.question_id}`" class="anomaly">
              <div><b :class="a.mention_rate.direction === 'up' ? 'up' : 'down'">{{ a.mention_rate.direction === "up" ? "▲" : "▼" }} {{ pp(a.mention_rate.change_pp) }}</b> <RouterLink :to="{ name: 'operation-question', params: { ws: a.workspace_id, brand: a.brand_id, question: a.question_id } }">{{ a.question }}</RouterLink></div>
              <div class="muted small">{{ a.workspace_name }} · {{ a.brand_name }} · 近期 {{ frac(a.mention_rate.x, a.mention_rate.n) }}，前期 {{ frac(a.mention_rate.previous.x, a.mention_rate.previous.n) }}</div>
            </div>
          </div>
          <div class="card">
            <h2>待办</h2>
            <p v-if="!s.data.value.todos.length" class="muted">没有待处理事项</p>
            <div v-for="(t, i) in s.data.value.todos" :key="i" class="anomaly">
              <div><span class="tag">{{ TODO_LABEL[t.kind] ?? t.kind }} · {{ t.count }}</span> {{ t.workspace_name }}</div>
              <div class="muted small">{{ t.detail }}</div>
            </div>
          </div>
          <div v-if="s.data.value.cost" class="card">
            <h2>本月成本</h2>
            <div class="row"><span class="big">{{ money(s.data.value.cost.month_total) }}</span><span class="muted">预计月底 {{ money(s.data.value.cost.projected_month_total) }}</span></div>
            <table class="data" style="margin-top: 8px">
              <thead><tr><th>客户</th><th class="r">消耗</th><th class="r">占比</th><th class="r">成本 / 服务费</th></tr></thead>
              <tbody>
                <tr v-for="c in s.data.value.cost.by_workspace" :key="c.workspace_id">
                  <td>{{ c.workspace_name }}</td><td class="r">{{ money(c.amount) }}</td><td class="r">{{ pct(c.share) }}</td>
                  <td class="r">{{ c.cost_to_fee === null ? "未填服务费" : pct(c.cost_to_fee) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      </template>
    </AsyncState>
  </div>
</template>

<style scoped>
.up { color: var(--good-text); }
.down { color: var(--critical); }
.reason { font-size: 12px; }
.senti { min-width: 160px; }
.anomaly { padding: 8px 0; border-bottom: 1px solid var(--grid); }
.small { font-size: 12px; }
.big { font-size: 24px; font-weight: 600; }
</style>
