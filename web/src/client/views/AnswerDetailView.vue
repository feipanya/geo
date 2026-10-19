<script setup lang="ts">
// 单条回答：原文（品牌与竞品高亮）、信源三色（我方 / 竞品 / 第三方）、品牌排名、截图
import { useRoute } from "vue-router";
import { api, unwrap } from "../../api/client";
import AsyncState from "../../components/AsyncState.vue";
import Highlighted from "../../components/Highlighted.vue";
import { useAsync } from "../../lib/async";
import { OWNER_LABEL, QUADRANT_LABEL, SENTIMENT_LABEL, dateTime } from "../../lib/format";
import { ctx } from "../session";

const route = useRoute();
const id = Number(route.params.id);
const s = useAsync(() =>
  unwrap(api.GET("/api/client/monitor/answers/{answer_id}", { params: { path: { answer_id: id }, query: { brand_id: ctx.brandId! } } })),
);
const OWNER_COLOR: Record<string, string> = { own: "var(--series-1)", competitor: "var(--series-2)", third: "var(--deemph)" };
</script>

<template>
  <div>
    <RouterLink :to="{ name: 'answers' }" class="back">← 问答明细</RouterLink>
    <AsyncState :s="s" :rows="8">
      <template v-if="s.data.value">
        <div class="page-head">
          <h1>{{ s.data.value.question }}</h1>
          <p class="sub">{{ s.data.value.run_date }} · {{ s.data.value.platform_name }}</p>
        </div>
        <div class="layout">
          <div class="stack">
            <div class="card">
              <div class="spread"><h2>回答原文</h2><span class="legend"><mark class="k own">本品牌</mark> <mark class="k comp">竞品</mark></span></div>
              <Highlighted :text="s.data.value.answer_text" :own="s.data.value.highlight_own" :competitors="s.data.value.highlight_competitors" />
            </div>
            <div class="card table-wrap">
              <div class="spread"><h2>引用的信源</h2><span class="tag">{{ QUADRANT_LABEL[s.data.value.quadrant] }}</span></div>
              <p v-if="!s.data.value.references.length" class="muted">这条回答没有列出信源</p>
              <table v-else class="data">
                <thead><tr><th>#</th><th>来源</th><th>标题</th><th>被引用</th></tr></thead>
                <tbody>
                  <tr v-for="r in s.data.value.references" :key="r.url">
                    <td class="num">{{ r.index ?? "" }}</td>
                    <td class="nowrap"><span class="tag"><span class="dot" :style="{ background: OWNER_COLOR[r.owner] }" />{{ OWNER_LABEL[r.owner] }}</span></td>
                    <td><a :href="r.url" target="_blank" rel="noopener noreferrer nofollow">{{ r.title || r.url }}</a><div class="muted small">{{ r.site || r.domain }}</div></td>
                    <td>{{ r.is_cited ? "是" : "否" }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>
          <div class="stack">
            <div class="card">
              <h2>品牌在这条回答里</h2>
              <dl class="kv">
                <dt>位置</dt><dd>{{ s.data.value.mention_position ? `第 ${s.data.value.mention_position} 位` : "未提及" }}</dd>
                <dt>评价</dt><dd>{{ s.data.value.sentiment ? SENTIMENT_LABEL[s.data.value.sentiment] : "—" }}</dd>
                <dt>原话</dt><dd>{{ s.data.value.mention_context ?? "—" }}</dd>
              </dl>
            </div>
            <div class="card">
              <h2>推荐排名</h2>
              <p v-if="!s.data.value.rankings.length" class="muted">这条回答没有列出品牌</p>
              <ol class="rank">
                <li v-for="b in s.data.value.rankings" :key="b.brand_name"><b v-if="b.is_own">{{ b.brand_name }}（本品牌）</b><template v-else>{{ b.brand_name }}<span v-if="b.is_competitor" class="muted">（竞品）</span></template></li>
              </ol>
            </div>
            <div class="card">
              <h2>截图</h2>
              <a v-if="s.data.value.screenshot_url" :href="s.data.value.screenshot_url" target="_blank" rel="noopener noreferrer">查看回答截图（链接 10 分钟内有效）</a>
              <p v-else class="muted">{{ s.data.value.screenshot_status === "pending" ? "截图处理中" : "这条回答没有截图" }}</p>
              <p class="muted small">采集于 {{ dateTime(s.data.value.completed_at) }}</p>
            </div>
          </div>
        </div>
      </template>
    </AsyncState>
  </div>
</template>

<style scoped>
.back { display: inline-block; margin-bottom: 8px; font-size: 13px; }
.layout { display: grid; grid-template-columns: minmax(0, 2fr) minmax(260px, 1fr); gap: 12px; align-items: start; }
@media (max-width: 960px) { .layout { grid-template-columns: minmax(0, 1fr); } }
.kv { display: grid; grid-template-columns: 48px 1fr; gap: 6px 10px; margin: 0; }
.kv dt { color: var(--ink-2); }
.kv dd { margin: 0; }
.rank { margin: 0; padding-left: 20px; }
.small { font-size: 12px; }
.nowrap { white-space: nowrap; }
.legend { font-size: 12px; }
mark.k { padding: 0 4px; border-radius: 3px; color: inherit; }
mark.k.own { background: color-mix(in srgb, var(--series-1) 22%, transparent); }
mark.k.comp { background: color-mix(in srgb, var(--series-2) 20%, transparent); }
</style>
