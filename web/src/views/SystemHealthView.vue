<script setup lang="ts">
// H-18 系统健康：磁盘、内存、数据库、Redis 与队列、轮询与提交，每项给出状态与一句说明；
// 大模型：近 30 天的调用、失败、token 与成本；路由与 prompt 版本在「Prompt 与模型」页改。
import { ref } from "vue";
import { RouterLink } from "vue-router";
import { api, unwrap } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import MeterBar from "../components/MeterBar.vue";
import { useAsync } from "../lib/async";
import { CHECK_COLOR, CHECK_LABEL, compact, dateTime, money } from "../lib/format";
import { taskLabel } from "../lib/llm";

const h = useAsync(() => unwrap(api.GET("/api/system/health")));
const days = ref(30);
const usage = useAsync(() => unwrap(api.GET("/api/system/llm-usage", { params: { query: { days: days.value } } })), [days]);
</script>

<template>
  <div>
    <div class="page-head spread">
      <div>
        <h1>系统健康与大模型</h1>
        <p class="sub">备份与计划任务是否按时执行由外部心跳服务盯着（服务器宕机时这台机器发不出告警），这里不重复。</p>
      </div>
      <button @click="h.reload()">重新检查</button>
    </div>
    <AsyncState :s="h" :rows="4">
      <div v-if="h.data.value" class="grid grid-3" style="margin-bottom: 12px">
        <div v-for="c in h.data.value.checks" :key="c.key" class="card">
          <div class="spread"><strong>{{ c.title }}</strong><span class="tag"><span class="dot" :style="{ background: CHECK_COLOR[c.status] }" />{{ CHECK_LABEL[c.status] }}</span></div>
          <MeterBar v-if="c.key.startsWith('disk') || c.key === 'memory'" :value="(c.value ?? 0) / 100" :label="`${c.value ?? '—'}%`" :color="CHECK_COLOR[c.status]" :width="160" style="margin: 8px 0" />
          <p class="small detail">{{ c.detail }}</p>
        </div>
      </div>
      <p v-if="h.data.value" class="muted small">检查时间 {{ dateTime(h.data.value.checked_at) }}</p>
    </AsyncState>

    <p class="notice" style="margin-top: 12px">模型路由、prompt 版本与 A/B、模型单价在 <RouterLink to="/system/prompts">Prompt 与模型</RouterLink> 页查看与修改</p>

    <div class="card table-wrap" style="margin-top: 12px">
      <div class="spread">
        <h2>调用与成本</h2>
        <select v-model.number="days" aria-label="时间范围"><option :value="7">近 7 天</option><option :value="30">近 30 天</option><option :value="90">近 90 天</option></select>
      </div>
      <AsyncState :s="usage" :rows="3" :empty="!usage.data.value?.rows.length" empty-text="这段时间没有大模型调用">
        <template v-if="usage.data.value">
          <p class="small">合计 {{ usage.data.value.total_calls }} 次调用，{{ money(usage.data.value.total_cost) }}（每次尝试都算，含重试与切备用模型）</p>
          <table class="data">
            <thead><tr><th>任务</th><th>模型</th><th class="r">调用</th><th class="r">失败</th><th class="r">输入 / 输出 token</th><th class="r">平均耗时</th><th class="r">成本</th></tr></thead>
            <tbody>
              <tr v-for="r in usage.data.value.rows" :key="`${r.task_type}-${r.model}`">
                <td>{{ taskLabel(r.task_type) }}</td>
                <td class="small">{{ r.provider }} / {{ r.model }}</td>
                <td class="r">{{ r.calls }}</td>
                <td class="r" :class="{ bad: r.failed }">{{ r.failed }}</td>
                <td class="r small">{{ compact(r.input_tokens) }} / {{ compact(r.output_tokens) }}</td>
                <td class="r small">{{ r.avg_latency_ms === null ? "—" : `${(r.avg_latency_ms / 1000).toFixed(1)} 秒` }}</td>
                <td class="r">{{ money(r.cost) }}</td>
              </tr>
            </tbody>
          </table>
        </template>
      </AsyncState>
    </div>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
.detail { margin: 6px 0 0; color: var(--ink-2); }
.bad { color: var(--critical); }
</style>
