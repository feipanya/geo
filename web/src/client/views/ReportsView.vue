<script setup lang="ts">
// 复盘报告列表：只有服务方审阅并发布过的报告
import { RouterLink } from "vue-router";
import { api, unwrap } from "../../api/client";
import AsyncState from "../../components/AsyncState.vue";
import { useAsync } from "../../lib/async";
import { dateTime } from "../../lib/format";
import { ctx } from "../session";

const s = useAsync(() => unwrap(api.GET("/api/client/reports", { params: { query: { brand_id: ctx.brandId! } } })), [() => ctx.brandId]);
</script>

<template>
  <div>
    <div class="page-head"><h1>复盘报告</h1><p class="sub">每期的结论、做了什么、效果与下期计划。可在线查看、下载 PPT 或打印成 PDF</p></div>
    <AsyncState :s="s" :empty="!s.data.value?.items.length" empty-text="还没有发布的报告" :rows="4">
      <div v-if="s.data.value" class="card table-wrap">
        <table class="data">
          <thead><tr><th>报告</th><th>周期</th><th class="hide-sm">发布</th></tr></thead>
          <tbody>
            <tr v-for="r in s.data.value.items" :key="r.id">
              <td><RouterLink :to="{ name: 'report', params: { id: r.id } }">{{ r.title }}</RouterLink></td>
              <td class="num nowrap">{{ r.period_start }} 至 {{ r.period_end }}</td>
              <td class="hide-sm num small nowrap">{{ dateTime(r.published_at) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </AsyncState>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
.nowrap { white-space: nowrap; }
</style>
