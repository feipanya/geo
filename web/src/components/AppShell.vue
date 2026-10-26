<script setup lang="ts">
// 全局条（每页常驻，《管理端功能设计》§1）：客户切换器 · 品牌切换 · 今日任务进度 · API 余额 · 告警铃铛
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { api, unwrap, type Schemas } from "../api/client";
import { LEVEL_COLOR, LEVEL_LABEL, dateTime, money } from "../lib/format";
import { rememberContext, session, signOut, workspaceById } from "../lib/session";

const route = useRoute();
const router = useRouter();
const bar = ref<Schemas["StatusBarOut"] | null>(null);
const bellOpen = ref(false);
const navOpen = ref(false);
// 仅 owner：系统管理放在侧栏最下面，日常运营的品牌导航在上
const SYSTEM_NAV = [
  { to: "/system/workspaces", label: "客户与套餐" },
  { to: "/system/users", label: "用户与权限" },
  { to: "/system/delivery", label: "交付与白标" },
  { to: "/system/tasks", label: "任务与队列" },
  { to: "/system/alerts", label: "告警规则" },
  { to: "/system/providers", label: "数据源与单价" },
  { to: "/system/corrections", label: "跨客户校正队列" },
  { to: "/system/cost", label: "成本与服务费" },
  { to: "/system/health", label: "系统健康与大模型" },
  { to: "/system/prompts", label: "Prompt 与模型" },
  { to: "/system/maintenance", label: "备份与分区" },
  { to: "/system/dicts", label: "字典维护" },
  { to: "/system/audit", label: "审计日志" },
];
let timer: ReturnType<typeof setInterval> | undefined;

const wsId = computed(() => (route.params.ws ? Number(route.params.ws) : null));
const brandId = computed(() => (route.params.brand ? Number(route.params.brand) : null));
const ws = computed(() => (wsId.value ? workspaceById(wsId.value) : undefined));

async function loadBar() {
  try {
    bar.value = await unwrap(api.GET("/api/admin/status-bar"));
  } catch {
    /* 全局条失败不影响页面本身 */
  }
}
onMounted(() => {
  void loadBar();
  timer = setInterval(loadBar, 60_000);
});
onBeforeUnmount(() => clearInterval(timer));
watch([wsId, brandId], ([w, b]) => w && b && rememberContext(w, b), { immediate: true });

function switchWorkspace(ev: Event) {
  const id = Number((ev.target as HTMLSelectElement).value);
  if (!id) return void router.push({ name: "overview" });
  const target = workspaceById(id);
  const first = target?.brands[0];
  if (first) void router.push({ name: (route.meta.brandScoped ? route.name : "dashboard") as string, params: { ws: id, brand: first.id } });
  else void router.push({ name: "workspace", params: { ws: id } });
}
function switchBrand(ev: Event) {
  const id = Number((ev.target as HTMLSelectElement).value);
  const name = route.meta.brandScoped && !["answer", "tracked", "operation-question", "article", "article-review", "report"].includes(String(route.name)) ? route.name : "dashboard";
  void router.push({ name: name as string, params: { ws: wsId.value, brand: id } });
}
async function logout() {
  await signOut();
  void router.push({ name: "login" });
}

const progress = computed(() => {
  const b = bar.value;
  if (!b || !b.planned) return null;
  return { done: b.fetched, total: b.planned, pct: Math.round((b.fetched / b.planned) * 100) };
});
// 品牌级导航按《管理端功能设计》§1 的信息架构分组：监测 · 运营与内容 · 策略准备
const NAV_GROUPS: [string, [string, string][]][] = [
  ["问题监测", [["dashboard", "指标看板"], ["trends", "趋势分析"], ["answers", "问答明细"], ["competitors", "竞品与口碑"], ["videos", "视频统计"], ["corrections", "人工校正"]]],
  ["运营与内容", [["operation", "运营中心"], ["tasks", "内容任务"], ["articles", "文章"], ["review", "审核"], ["publish", "发布排期"], ["quadrants", "四象限诊断"], ["keywords", "检索词图谱"], ["sources", "信源平台权重"], ["tracking", "作品引用追踪"], ["reports", "复盘报告"]]],
  ["策略准备", [["knowledge", "客户知识库"], ["direction", "方向分析"], ["lexicon", "核心词与扩展"], ["candidates", "候选问题池"], ["questions", "问题与监测配置"]]],
];
// 客户概览页（/w/:ws）路由上没有品牌，导航指向该客户的第一个品牌
const navBrand = computed(() => brandId.value ?? ws.value?.brands[0]?.id ?? null);
const brandNav = computed(() =>
  wsId.value && navBrand.value
    ? NAV_GROUPS.map(([title, items]) => ({
        title,
        items: items.map(([name, label]) => ({ to: { name, params: { ws: wsId.value, brand: navBrand.value } }, label, name })),
      }))
    : [],
);
</script>

<template>
  <div class="shell">
    <header class="topbar no-print">
      <button class="menu" aria-label="菜单" @click="navOpen = !navOpen">☰</button>
      <RouterLink to="/" class="brandmark hide-sm">GEO 运营后台</RouterLink>
      <select class="switcher" :value="wsId ?? 0" aria-label="切换客户" @change="switchWorkspace">
        <option :value="0">全部客户</option>
        <option v-for="w in session.workspaces" :key="w.id" :value="w.id">{{ w.name }}{{ w.status === "suspended" ? "（暂停）" : w.status === "trial" ? "（试用）" : "" }}</option>
      </select>
      <select v-if="ws && ws.brands.length" class="switcher" :value="brandId ?? ws.brands[0].id" aria-label="切换品牌" @change="switchBrand">
        <option v-for="b in ws.brands" :key="b.id" :value="b.id">{{ b.name }}</option>
      </select>
      <div class="spacer" />
      <div v-if="progress" class="progress hide-sm" :title="`今日任务 ${progress.done}/${progress.total}`">
        <span class="muted">今日</span>
        <span class="meter"><span :style="{ width: progress.pct + '%' }" /></span>
        <span class="num">{{ progress.done }}/{{ progress.total }}</span>
        <span v-if="bar?.failed" class="tag">失败 {{ bar.failed }}</span>
      </div>
      <div v-if="bar?.balance" class="balance hide-sm" :title="`检查于 ${dateTime(String(bar.balance.checked_at ?? ''))}`">
        <span class="muted">余额</span> {{ money(String(bar.balance.amount ?? "")) }}
        <span v-if="bar.balance.runway_days && bar.balance.runway_days !== 'None'" class="muted">· 约 {{ bar.balance.runway_days }} 天</span>
      </div>
      <span v-if="bar?.submission_paused" class="tag paused" title="检测提交已暂停">
        <span class="dot" style="background: var(--critical)" />提交已暂停
      </span>
      <div class="bell-wrap">
        <button class="bell" :aria-label="`告警 ${bar?.alerts.length ?? 0} 条`" @click="bellOpen = !bellOpen">
          🔔<span v-if="bar?.alerts.length" class="badge num">{{ bar.alerts.length }}</span>
        </button>
        <div v-if="bellOpen" class="bell-pop card">
          <h3>近 24 小时告警</h3>
          <p v-if="!bar?.alerts.length" class="muted">没有告警</p>
          <div v-for="a in bar?.alerts ?? []" :key="a.id" class="alert">
            <span class="tag"><span class="dot" :style="{ background: LEVEL_COLOR[a.level] }" />{{ LEVEL_LABEL[a.level] ?? a.level }}</span>
            <div>
              <div>{{ a.title }}</div>
              <div class="muted small">{{ dateTime(a.triggered_at) }}</div>
            </div>
          </div>
        </div>
      </div>
      <button class="link user" :title="session.me?.email" @click="logout">退出</button>
    </header>
    <div class="body">
      <nav class="side no-print" :class="{ open: navOpen }" @click="navOpen = false">
        <RouterLink to="/" exact-active-class="on">跨客户总览</RouterLink>
        <template v-if="wsId && ws">
          <div class="side-ws">{{ ws?.name }}</div>
          <RouterLink :to="{ name: 'workspace', params: { ws: wsId } }" exact-active-class="on">客户概览</RouterLink>
          <template v-for="g in brandNav" :key="g.title">
            <div class="side-title">{{ g.title }}</div>
            <RouterLink v-for="n in g.items" :key="n.name" :to="n.to" active-class="on">{{ n.label }}</RouterLink>
          </template>
        </template>
        <template v-if="session.me?.is_owner">
          <div class="side-title">系统管理</div>
          <RouterLink v-for="n in SYSTEM_NAV" :key="n.to" :to="n.to" active-class="on">{{ n.label }}</RouterLink>
        </template>
      </nav>
      <main class="main">
        <slot />
      </main>
    </div>
  </div>
</template>

<style scoped>
.shell { min-height: 100vh; display: flex; flex-direction: column; }
.topbar {
  display: flex; align-items: center; gap: 10px; padding: 8px 16px;
  background: var(--surface); border-bottom: 1px solid var(--border); position: sticky; top: 0; z-index: 10;
}
.brandmark { font-weight: 600; color: var(--ink); white-space: nowrap; }
.switcher { max-width: 220px; }
.spacer { flex: 1; }
.progress, .balance { display: flex; align-items: center; gap: 6px; font-size: 13px; white-space: nowrap; }
.meter { width: 90px; height: 6px; background: var(--accent-wash); border-radius: 3px; overflow: hidden; display: inline-block; }
.meter > span { display: block; height: 100%; background: var(--accent); border-radius: 3px; }
.bell-wrap { position: relative; }
.bell { border: 0; background: none; position: relative; padding: 4px 6px; }
.badge {
  position: absolute; top: -2px; right: -4px; background: var(--critical); color: #fff;
  font-size: 10px; border-radius: 999px; padding: 0 5px; line-height: 16px;
}
.bell-pop { position: absolute; right: 0; top: 36px; width: 340px; max-height: 420px; overflow: auto; z-index: 20; }
.alert { display: flex; gap: 8px; padding: 8px 0; border-bottom: 1px solid var(--grid); font-size: 13px; }
.small { font-size: 12px; }
.body { display: flex; flex: 1; min-height: 0; }
.side {
  width: 200px; flex: none; padding: 12px 8px; border-right: 1px solid var(--border);
  background: var(--surface); display: flex; flex-direction: column; gap: 2px;
}
.side a { color: var(--ink-2); padding: 7px 10px; border-radius: 6px; text-decoration: none; }
.side a:hover { background: var(--surface-2); }
.side a.on { background: var(--accent-wash); color: var(--ink); font-weight: 500; }
.side-ws { margin: 14px 10px 2px; font-size: 13px; font-weight: 600; color: var(--ink); }
.side-title { margin: 12px 10px 2px; font-size: 12px; color: var(--muted); }
.main { flex: 1; min-width: 0; padding: 20px 24px 40px; }
.menu { display: none; }
@media (max-width: 860px) {
  .menu { display: inline-block; }
  .side { position: fixed; top: 49px; bottom: 0; left: 0; transform: translateX(-100%); transition: transform 0.15s; z-index: 15; }
  .side.open { transform: none; }
  .main { padding: 16px; }
  .switcher { max-width: 120px; min-width: 0; }
  .topbar { gap: 6px; padding: 8px 10px; }
}
</style>
