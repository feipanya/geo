<script setup lang="ts">
// D-05 单条详情：原文高亮 · 信源三色（后端算好，前端只渲染）· 证据链 · 人工校正（E-14）
import { ref } from "vue";
import { ApiError, api, unwrap } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import Highlighted from "../components/Highlighted.vue";
import { useAsync } from "../lib/async";
import { useBrand } from "../lib/brand";
import { OWNER_LABEL, QUADRANT_LABEL, SENTIMENT_LABEL, TIER_LABEL, dateTime } from "../lib/format";
import { useRoute } from "vue-router";

const route = useRoute();
const { path } = useBrand();
const id = Number(route.params.answer);
const s = useAsync(() =>
  unwrap(api.GET("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/monitor/answers/{answer_id}", { params: { path: { ...path.value, answer_id: id } } })),
);
const showReasoning = ref(false);
const position = ref<string>("");
const sentiment = ref<string>("");
const note = ref("");
const msg = ref("");

async function correct(field: "mention_position" | "sentiment", raw: string) {
  msg.value = "";
  const value = raw === "" || raw === "none" ? null : field === "mention_position" ? Number(raw) : raw;
  try {
    await unwrap(api.POST("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/monitor/answers/{answer_id}/correct", {
      params: { path: { ...path.value, answer_id: id } },
      body: { field, value, note: note.value || null },
    }));
    msg.value = "已保存，指标已按新判定计算";
    note.value = "";
    await s.reload();
  } catch (e) {
    msg.value = e instanceof ApiError ? e.message : "保存失败";
  }
}
const OWNER_COLOR: Record<string, string> = { own: "var(--series-1)", competitor: "var(--series-2)", third: "var(--deemph)" };
</script>

<template>
  <div>
    <AsyncState :s="s" :rows="8">
      <template v-if="s.data.value">
        <div class="page-head">
          <h1>{{ s.data.value.question }}</h1>
          <p class="sub">{{ s.data.value.run_date }} · {{ s.data.value.platform_name }} · {{ s.data.value.mode === "reasoning_search" ? "深度思考" : "联网搜索" }} · {{ TIER_LABEL[s.data.value.tier] }}<span v-if="s.data.value.region_code"> · {{ s.data.value.region_code }}</span></p>
        </div>
        <div class="layout">
          <div class="stack">
            <div class="card">
              <div class="spread"><h2>回答原文</h2><span class="legend"><mark class="k own">本品牌</mark> <mark class="k comp">竞品</mark></span></div>
              <Highlighted :text="s.data.value.answer_text" :own="s.data.value.highlight_own" :competitors="s.data.value.highlight_competitors" />
              <div v-if="s.data.value.reasoning_text" style="margin-top: 12px">
                <button class="link" @click="showReasoning = !showReasoning">{{ showReasoning ? "收起" : "展开" }}推理过程</button>
                <p v-if="showReasoning" class="muted"><Highlighted :text="s.data.value.reasoning_text" :own="s.data.value.highlight_own" :competitors="s.data.value.highlight_competitors" /></p>
              </div>
            </div>
            <div class="card table-wrap">
              <div class="spread"><h2>信源</h2><span class="tag">本条象限：{{ QUADRANT_LABEL[s.data.value.quadrant] }}</span></div>
              <p v-if="!s.data.value.references.length" class="muted">这条回答没有信源</p>
              <table v-else class="data">
                <thead><tr><th>#</th><th>来源</th><th>标题 / 链接</th><th>被引用</th><th>象限</th></tr></thead>
                <tbody>
                  <tr v-for="r in s.data.value.references" :key="r.url">
                    <td class="num">{{ r.index ?? "" }}</td>
                    <td><span class="tag"><span class="dot" :style="{ background: OWNER_COLOR[r.owner_type ?? 'third'] }" />{{ OWNER_LABEL[r.owner_type ?? "third"] }}</span></td>
                    <td><a :href="r.url" target="_blank" rel="noopener noreferrer nofollow">{{ r.title || r.url }}</a><div class="muted">{{ r.domain }}<span v-if="r.matched_article_id"> · 已登记文章</span></div></td>
                    <td>{{ r.is_cited ? "是" : "否" }}</td>
                    <td>{{ r.quadrant ? QUADRANT_LABEL[r.quadrant] : "—" }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
            <div class="grid grid-2">
              <div class="card">
                <h2>品牌排名</h2>
                <p v-if="!s.data.value.rankings.length" class="muted">无</p>
                <ol class="rank"><li v-for="b in s.data.value.rankings" :key="b.brand_name"><b v-if="b.is_own">{{ b.brand_name }}（本品牌）</b><template v-else>{{ b.brand_name }}<span v-if="b.is_known_competitor" class="muted">（已知竞品）</span></template></li></ol>
              </div>
              <div class="card">
                <h2>检索词与关键词评价</h2>
                <div class="row"><span v-for="k in s.data.value.search_keywords" :key="k" class="tag">{{ k }}</span></div>
                <div class="row" style="margin-top: 8px"><span v-for="k in s.data.value.keyword_evals" :key="k.keyword" class="tag">{{ k.keyword }} · {{ k.nature ? SENTIMENT_LABEL[k.nature] ?? k.nature : "" }}</span></div>
              </div>
            </div>
          </div>
          <div class="stack">
            <div class="card">
              <h2>判定</h2>
              <dl class="kv">
                <dt>提及位置</dt><dd>{{ s.data.value.mention_position ?? "未提及" }}<span v-if="s.data.value.is_corrected" class="muted">（供应商原判：{{ s.data.value.api_mention_position ?? "未提及" }}）</span></dd>
                <dt>情感</dt><dd>{{ s.data.value.sentiment ? SENTIMENT_LABEL[s.data.value.sentiment] : "—" }}<span v-if="s.data.value.is_corrected" class="muted">（原判：{{ s.data.value.api_sentiment ? SENTIMENT_LABEL[s.data.value.api_sentiment] : "—" }}）</span></dd>
                <dt>提及上下文</dt><dd>{{ s.data.value.mention_context ?? "—" }}</dd>
              </dl>
              <h3 style="margin-top: 12px">人工校正</h3>
              <div class="row">
                <select v-model="position" aria-label="改提及位置"><option value="">提及位置…</option><option value="none">未提及</option><option v-for="n in 10" :key="n" :value="String(n)">第 {{ n }} 位</option></select>
                <button :disabled="!position" @click="correct('mention_position', position)">保存</button>
              </div>
              <div class="row" style="margin-top: 6px">
                <select v-model="sentiment" aria-label="改情感"><option value="">情感…</option><option value="positive">正面</option><option value="neutral">中性</option><option value="negative">负面</option><option value="none">无</option></select>
                <button :disabled="!sentiment" @click="correct('sentiment', sentiment)">保存</button>
              </div>
              <input v-model="note" placeholder="备注（可选）" style="margin-top: 6px; width: 100%" />
              <p class="muted small">判定没错也可以选同样的值保存，记为「确认无误」，计入准确率。</p>
              <p v-if="msg" class="notice">{{ msg }}</p>
              <div v-if="s.data.value.corrections.length" style="margin-top: 8px">
                <h3>校正记录</h3>
                <div v-for="c in s.data.value.corrections" :key="c.created_at + c.field" class="muted small">
                  {{ dateTime(c.created_at) }} · {{ c.field === "mention_position" ? "提及位置" : "情感" }}：{{ c.original_value ?? "空" }} → {{ c.corrected_value ?? "空" }}<span v-if="c.note"> · {{ c.note }}</span>
                </div>
              </div>
            </div>
            <div class="card">
              <h2>证据链</h2>
              <dl class="kv">
                <dt>截图</dt>
                <dd>
                  <a v-if="s.data.value.evidence.screenshot_url" :href="s.data.value.evidence.screenshot_url" target="_blank" rel="noopener noreferrer">查看截图（10 分钟内有效）</a>
                  <span v-else class="muted">{{ s.data.value.evidence.screenshot_status === "pending" ? "转存中" : "供应商未提供" }}</span>
                </dd>
                <dt>分享链接</dt><dd><a v-if="s.data.value.evidence.share_url" :href="s.data.value.evidence.share_url" target="_blank" rel="noopener noreferrer nofollow">打开</a><span v-else class="muted">—</span></dd>
                <dt>检测完成</dt><dd>{{ dateTime(s.data.value.evidence.completed_at) }}</dd>
                <dt>数据源</dt><dd>{{ s.data.value.evidence.provider }} / {{ s.data.value.evidence.provider_version ?? "—" }}</dd>
              </dl>
            </div>
          </div>
        </div>
      </template>
    </AsyncState>
  </div>
</template>

<style scoped>
.layout { display: grid; grid-template-columns: minmax(0, 2fr) minmax(280px, 1fr); gap: 12px; align-items: start; }
@media (max-width: 960px) { .layout { grid-template-columns: minmax(0, 1fr); } }
.kv { display: grid; grid-template-columns: 80px 1fr; gap: 6px 10px; margin: 0; }
.kv dt { color: var(--ink-2); }
.kv dd { margin: 0; }
.rank { margin: 0; padding-left: 20px; }
.small { font-size: 12px; }
.legend { font-size: 12px; }
mark.k { padding: 0 4px; border-radius: 3px; color: inherit; }
mark.k.own { background: color-mix(in srgb, var(--series-1) 22%, transparent); }
mark.k.comp { background: color-mix(in srgb, var(--series-2) 20%, transparent); }
</style>
