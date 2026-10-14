<script setup lang="ts">
// 内容任务：运营中心、负面词、检索词缺口一键建出来的待生成任务。M4 的文章生成在这里接入；
// 现在先把「做什么、为什么、对准哪个问题和检索词」记下来，不让诊断结论停在页面上。
import { computed } from "vue";
import { ApiError, api, unwrap } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import { useAsync } from "../lib/async";
import { useBrand } from "../lib/brand";
import { dateTime } from "../lib/format";
import { canCreateTasks } from "../lib/session";

const { path, ws } = useBrand();
const s = useAsync(() => unwrap(api.GET("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/content-tasks", { params: { path: path.value } })));
const canAct = computed(() => canCreateTasks(ws.value));
const SOURCE: Record<string, string> = { operation_suggestion: "运营中心建议", negative_keyword: "负面词应对", keyword_gap: "检索词缺口" };
function why(ref: Record<string, unknown>): string {
  const sg = ref.suggestion as { text?: string } | undefined;
  if (sg?.text) return sg.text;
  if (ref.from === "negative_keyword") return `负面词「${ref.keyword}」出现在 ${ref.answers ?? "?"} 条回答里`;
  if (ref.from === "keyword_gap") return `模型用「${ref.keyword}」检索了 ${ref.occurrence ?? "?"} 次，信源里从没出现过我的内容`;
  return "";
}
async function cancel(id: number) {
  if (!confirm("取消这个内容任务？")) return;
  try {
    await unwrap(api.DELETE("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/content-tasks/{article_id}", { params: { path: { ...path.value, article_id: id } } }));
    await s.reload();
  } catch (e) {
    alert(e instanceof ApiError ? e.message : "取消失败");
  }
}
</script>

<template>
  <div>
    <div class="page-head"><h1>内容任务</h1><p class="sub">从诊断一键建出的待生成任务。文章生成（M4）上线后在这里直接生成正文；在此之前可按任务上下文手工写稿，发布后到「作品引用追踪」登记</p></div>
    <AsyncState :s="s" :empty="!s.data.value?.length">
      <template #empty><p>还没有内容任务。</p><p class="muted">在运营中心、竞品与口碑（负面词）、检索词图谱（覆盖缺口）里点「一键」按钮即可创建。</p></template>
      <div v-if="s.data.value" class="card table-wrap">
        <table class="data">
          <thead><tr><th>任务</th><th>来源</th><th>目标问题 / 检索词</th><th>创建时间</th><th /></tr></thead>
          <tbody>
            <tr v-for="t in s.data.value" :key="t.id">
              <td>{{ t.title }}<div class="muted small">{{ why(t.source_ref) }}</div></td>
              <td><span class="tag">{{ SOURCE[t.source_type] ?? t.source_type }}</span></td>
              <td class="small">{{ t.target_question ?? "—" }}<div v-if="t.target_keywords.length" class="muted">检索词：{{ t.target_keywords.join("、") }}</div></td>
              <td class="num small">{{ dateTime(t.created_at) }}</td>
              <td><button v-if="canAct" class="danger" @click="cancel(t.id)">取消</button></td>
            </tr>
          </tbody>
        </table>
      </div>
    </AsyncState>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
</style>
