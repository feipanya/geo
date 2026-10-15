<script setup lang="ts">
// B-21 客户知识库基础：品牌别名、竞品（含域名，用于信源三色）、自有内容域名清单（四象限的前提）
// F-01（M4）：品牌口径与禁用语、知识库文档（RAG）。三块分页签，页签记在网址上便于从别处直接跳过来
import { computed, reactive, ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { ApiError, api, unwrap } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import GuidelineCard from "../components/GuidelineCard.vue";
import KbDocuments from "../components/KbDocuments.vue";
import { useAsync } from "../lib/async";
import { useBrand } from "../lib/brand";
import { canEditKnowledge } from "../lib/session";

const { path } = useBrand();
const route = useRoute();
const router = useRouter();
const TABS = [["basic", "基本信息"], ["guideline", "品牌口径"], ["docs", "知识库文档"]] as const;
type Tab = (typeof TABS)[number][0];
const tab = computed<Tab>(() => (TABS.some(([k]) => k === route.query.tab) ? (route.query.tab as Tab) : "basic"));
const editable = computed(() => canEditKnowledge(path.value.workspace_id));
const setTab = (k: Tab) => router.replace({ query: { ...route.query, tab: k === "basic" ? undefined : k } });
const P = "/api/admin/workspaces/{workspace_id}/brands/{brand_id}" as const;
const aliases = useAsync(() => unwrap(api.GET(`${P}/aliases`, { params: { path: path.value } })));
const competitors = useAsync(() => unwrap(api.GET(`${P}/competitors`, { params: { path: path.value } })));
const domains = useAsync(() => unwrap(api.GET(`${P}/owned-domains`, { params: { path: path.value } })));
const error = ref("");
const newAlias = ref("");
const comp = reactive({ name: "", domains: "", aliases: "" });
const dom = reactive({ domain: "", platform_type: "official_site", url_prefix: "", account_name: "" });
const split = (s: string) => s.split(/[,，\s]+/).map((x) => x.trim()).filter(Boolean);

async function run(fn: () => Promise<unknown>, after: () => Promise<void>) {
  error.value = "";
  try {
    await fn();
    await after();
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "操作失败";
  }
}
const addAlias = () => run(() => unwrap(api.POST(`${P}/aliases`, { params: { path: path.value }, body: { alias: newAlias.value, is_primary: false } })).then(() => (newAlias.value = "")), aliases.reload);
const delAlias = (id: number) => run(() => unwrap(api.DELETE(`${P}/aliases/{alias_id}`, { params: { path: { ...path.value, alias_id: id } } })), aliases.reload);
const addComp = () =>
  run(
    () => unwrap(api.POST(`${P}/competitors`, { params: { path: path.value }, body: { name: comp.name, domains: split(comp.domains), aliases: split(comp.aliases), intro: null } })).then(() => Object.assign(comp, { name: "", domains: "", aliases: "" })),
    competitors.reload,
  );
const delComp = (id: number) => confirm("删除这个竞品？") && run(() => unwrap(api.DELETE(`${P}/competitors/{competitor_id}`, { params: { path: { ...path.value, competitor_id: id } } })), competitors.reload);
const addDomain = () =>
  run(
    () => unwrap(api.POST(`${P}/owned-domains`, { params: { path: path.value }, body: { domain: dom.domain, platform_type: dom.platform_type as "official_site", url_prefix: dom.url_prefix || null, account_name: dom.account_name || null, note: null } })).then(() => Object.assign(dom, { domain: "", url_prefix: "", account_name: "" })),
    domains.reload,
  );
const delDomain = (id: number) => run(() => unwrap(api.DELETE(`${P}/owned-domains/{domain_id}`, { params: { path: { ...path.value, domain_id: id } } })), domains.reload);
const PLATFORM: Record<string, string> = { official_site: "官网", wechat_mp: "公众号", zhihu: "知乎", baijiahao: "百家号", bilibili: "B 站", toutiao: "头条", other: "其他" };
</script>

<template>
  <div>
    <div class="page-head"><h1>客户知识库</h1><p class="sub">改了竞品域名或自有域名，历史信源的三色会立即重算；品牌口径与知识库文档供文章生成使用</p></div>
    <div class="tabs" role="tablist">
      <button v-for="[k, label] in TABS" :key="k" role="tab" :aria-selected="tab === k" :class="{ on: tab === k }" @click="setTab(k)">{{ label }}</button>
    </div>
    <GuidelineCard v-if="tab === 'guideline'" :can-edit="editable" />
    <KbDocuments v-else-if="tab === 'docs'" :can-edit="editable" />
    <template v-else>
    <p v-if="error" class="notice err" role="alert">{{ error }}</p>
    <div class="grid grid-2">
      <div class="card">
        <h2>品牌别名</h2>
        <p class="muted small">检测时一并识别（英文名、简称、常见错写）</p>
        <AsyncState :s="aliases" :empty="!aliases.data.value?.length" empty-text="还没有别名">
          <div class="row"><span v-for="a in aliases.data.value ?? []" :key="a.id" class="tag">{{ a.alias }} <button class="link" :aria-label="`删除 ${a.alias}`" @click="delAlias(a.id)">×</button></span></div>
        </AsyncState>
        <form class="row" style="margin-top: 10px" @submit.prevent="addAlias"><input v-model="newAlias" placeholder="新别名" required maxlength="100" /><button>添加</button></form>
      </div>
      <div class="card">
        <h2>自有内容域名</h2>
        <p class="muted small">四象限与「我的内容」的判定依据。知乎等公共平台请填账号路径前缀，否则整个平台都会算成你的</p>
        <AsyncState :s="domains" :empty="!domains.data.value?.length" empty-text="还没有自有域名：四象限会全部落在「没被搜到」">
          <table class="data">
            <tbody>
              <tr v-for="d in domains.data.value ?? []" :key="d.id">
                <td>{{ d.domain }}<div v-if="d.url_prefix" class="muted">{{ d.url_prefix }}</div></td>
                <td>{{ PLATFORM[d.platform_type] }}<span v-if="d.account_name" class="muted"> · {{ d.account_name }}</span></td>
                <td class="r"><button class="link danger" @click="delDomain(d.id)">删除</button></td>
              </tr>
            </tbody>
          </table>
        </AsyncState>
        <form class="form-grid" style="margin-top: 10px" @submit.prevent="addDomain">
          <input v-model="dom.domain" placeholder="域名或该站任意链接" required />
          <select v-model="dom.platform_type"><option v-for="(l, k) in PLATFORM" :key="k" :value="k">{{ l }}</option></select>
          <input v-model="dom.url_prefix" placeholder="账号路径前缀（可选）" />
          <input v-model="dom.account_name" placeholder="账号名（可选）" />
          <button>添加</button>
        </form>
      </div>
    </div>
    <div class="card" style="margin-top: 12px">
      <h2>竞品</h2>
      <AsyncState :s="competitors" :empty="!competitors.data.value?.length" empty-text="还没有竞品">
        <div class="table-wrap">
          <table class="data">
            <thead><tr><th>名称</th><th>别名</th><th>域名（信源标为竞品内容）</th><th></th></tr></thead>
            <tbody>
              <tr v-for="c in competitors.data.value ?? []" :key="c.id">
                <td>{{ c.name }}</td><td>{{ c.aliases.join("、") || "—" }}</td><td>{{ c.domains.join("、") || "—" }}</td>
                <td class="r"><button class="link danger" @click="delComp(c.id)">删除</button></td>
              </tr>
            </tbody>
          </table>
        </div>
      </AsyncState>
      <form class="form-grid" style="margin-top: 10px" @submit.prevent="addComp">
        <input v-model="comp.name" placeholder="竞品名称" required />
        <input v-model="comp.aliases" placeholder="别名，逗号分隔" />
        <input v-model="comp.domains" placeholder="域名，逗号分隔" />
        <button>添加竞品</button>
      </form>
    </div>
    </template>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
</style>
