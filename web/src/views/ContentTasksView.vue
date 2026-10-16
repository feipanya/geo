<script setup lang="ts">
// 内容任务：运营中心、负面词、检索词缺口一键建出来的待生成任务。「做什么、为什么、对准哪个问题和检索词」
// 都记在任务上，生成文章（F-05）时作为上下文带进去；生成后到文章编辑页改稿
import { computed, reactive, ref } from "vue";
import { RouterLink, useRouter } from "vue-router";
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
const router = useRouter();
const PLATFORM: Record<string, string> = { wechat_mp: "公众号", zhihu: "知乎", baijiahao: "百家号", toutiao: "头条", official_site: "官网", bilibili: "B 站专栏", other: "其他" };
const platformOf = reactive<Record<number, string>>({});
const busy = ref(0);
async function generate(id: number) {
  busy.value = id;
  try {
    await unwrap(api.POST("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/articles/generate", { params: { path: path.value }, body: { article_id: id, platform: (platformOf[id] || null) as "zhihu" | null, keywords: [] } }));
    await router.push({ name: "article", params: { ...router.currentRoute.value.params, id } });
  } catch (e) {
    alert(e instanceof ApiError ? e.message : "提交失败");
  } finally {
    busy.value = 0;
  }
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
    <div class="page-head"><h1>内容任务</h1><p class="sub">从诊断一键建出的待写任务。生成时自动带上任务的诊断结论、目标问题与检索词、知识库与品牌口径</p></div>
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
              <td class="acts">
                <RouterLink v-if="t.generated" :to="{ name: 'article', params: { ...$route.params, id: t.id } }">打开编辑</RouterLink>
                <template v-else-if="canAct">
                  <select v-model="platformOf[t.id]" aria-label="发布平台"><option :value="undefined">平台（可选）</option><option v-for="(l, k) in PLATFORM" :key="k" :value="k">{{ l }}</option></select>
                  <button class="primary" :disabled="busy === t.id" @click="generate(t.id)">生成文章</button>
                  <button class="danger" @click="cancel(t.id)">取消</button>
                </template>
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
.acts { white-space: nowrap; }
.acts > * + * { margin-left: 6px; }
</style>
