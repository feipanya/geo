<script setup lang="ts">
// B-20 推荐追问候选池：平台给出的追问是真实用户路径，比大模型编的准。人工采纳后才进正式问题库（默认长尾层，先低频跑）。
import { reactive, ref } from "vue";
import { ApiError, api, unwrap } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import { useAsync } from "../lib/async";
import { useBrand } from "../lib/brand";
import { TIER_LABEL, dateTime } from "../lib/format";
import { usePlatformNames } from "../lib/platforms";

const { path } = useBrand();
const platformName = usePlatformNames();
type Status = "pending" | "adopted" | "rejected";
const status = ref<Status>("pending");
const s = useAsync(
  () => unwrap(api.GET("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/question-candidates", { params: { path: path.value, query: { status: status.value, page_size: 200 } } })),
  [status],
);
const tierOf = reactive<Record<number, "core" | "important" | "longtail" | "control">>({});
const busy = ref(0);
const error = ref("");
async function act(id: number, kind: "adopt" | "reject") {
  busy.value = id;
  error.value = "";
  try {
    const p = { path: { ...path.value, candidate_id: id } };
    if (kind === "adopt") {
      await unwrap(api.POST("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/question-candidates/{candidate_id}/adopt", { params: p, body: { tier: tierOf[id] ?? "longtail" } }));
    } else {
      await unwrap(api.POST("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/question-candidates/{candidate_id}/reject", { params: p }));
    }
    await s.reload();
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "操作失败";
  } finally {
    busy.value = 0;
  }
}
const TABS: [Status, string][] = [["pending", "待处理"], ["adopted", "已采纳"], ["rejected", "已拒绝"]];
</script>

<template>
  <div>
    <div class="page-head"><h1>候选问题池</h1><p class="sub">AI 平台在回答后推荐的追问，按出现次数排序。采纳后进入正式问题库并开始监测</p></div>
    <div class="tabs" role="tablist">
      <button v-for="[k, label] in TABS" :key="k" role="tab" :aria-selected="status === k" :class="{ on: status === k }" @click="status = k">
        {{ label }}<span v-if="s.data.value" class="muted count">{{ s.data.value.counts[k] }}</span>
      </button>
    </div>
    <div v-if="error" class="notice err" style="margin-bottom: 8px">{{ error }}</div>
    <AsyncState :s="s" :empty="!s.data.value?.items.length" :empty-text="status === 'pending' ? '没有待处理的候选问题。检测结果入库时会自动回流' : '暂无'">
      <div v-if="s.data.value" class="card table-wrap">
        <table class="data">
          <thead><tr><th>问题</th><th class="r">出现次数</th><th>来源平台</th><th>最近出现</th><th v-if="status === 'pending'">处理</th></tr></thead>
          <tbody>
            <tr v-for="c in s.data.value.items" :key="c.id">
              <td>{{ c.text }}</td>
              <td class="r">{{ c.occurrence_count }}</td>
              <td class="small">{{ c.platforms.map(platformName).join("、") }}</td>
              <td class="num small">{{ dateTime(c.last_seen_at) }}</td>
              <td v-if="status === 'pending'">
                <div class="actions">
                <select v-model="tierOf[c.id]" aria-label="采纳到哪一层">
                  <option :value="undefined">长尾层</option>
                  <option v-for="t in ['core', 'important', 'control'] as const" :key="t" :value="t">{{ TIER_LABEL[t] }}</option>
                </select>
                <button class="primary" :disabled="busy === c.id" @click="act(c.id, 'adopt')">采纳</button>
                <button :disabled="busy === c.id" @click="act(c.id, 'reject')">拒绝</button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </AsyncState>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
.actions { display: flex; gap: 6px; white-space: nowrap; }
.count { margin-left: 4px; }
</style>
