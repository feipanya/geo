import { createRouter, createWebHistory, type RouteRecordRaw } from "vue-router";
import { lastContext, session } from "./lib/session";

const brand = (path: string, name: string, component: () => Promise<unknown>, title: string): RouteRecordRaw =>
  ({
    path: `/w/:ws(\\d+)/b/:brand(\\d+)/${path}`,
    name,
    component,
    meta: { title, brandScoped: true },
  }) as RouteRecordRaw;

const routes: RouteRecordRaw[] = [
  { path: "/login", name: "login", component: () => import("./views/LoginView.vue"), meta: { public: true, title: "登录" } },
  { path: "/invite", name: "invite", component: () => import("./views/InviteView.vue"), meta: { public: true, title: "接受邀请" } },
  { path: "/", name: "overview", component: () => import("./views/OverviewView.vue"), meta: { title: "跨客户总览" } },
  { path: "/system/workspaces", name: "workspaces", component: () => import("./views/WorkspacesView.vue"), meta: { title: "客户与套餐", owner: true } },
  { path: "/system/workspaces/:ws(\\d+)/data", name: "sys-ws-data", component: () => import("./views/SystemWorkspaceDataView.vue"), meta: { title: "客户数据", owner: true } },
  { path: "/system/users", name: "sys-users", component: () => import("./views/SystemUsersView.vue"), meta: { title: "用户与权限", owner: true } },
  { path: "/system/audit", name: "sys-audit", component: () => import("./views/SystemAuditView.vue"), meta: { title: "审计日志", owner: true } },
  { path: "/system/delivery", name: "sys-delivery", component: () => import("./views/SystemDeliveryView.vue"), meta: { title: "交付与白标", owner: true } },
  { path: "/system/tasks", name: "sys-tasks", component: () => import("./views/SystemTasksView.vue"), meta: { title: "任务与队列", owner: true } },
  { path: "/system/alerts", name: "sys-alerts", component: () => import("./views/SystemAlertsView.vue"), meta: { title: "告警规则", owner: true } },
  { path: "/system/providers", name: "sys-providers", component: () => import("./views/SystemProvidersView.vue"), meta: { title: "数据源与单价", owner: true } },
  { path: "/system/cost", name: "sys-cost", component: () => import("./views/SystemCostView.vue"), meta: { title: "成本与服务费", owner: true } },
  { path: "/system/health", name: "sys-health", component: () => import("./views/SystemHealthView.vue"), meta: { title: "系统健康与大模型", owner: true } },
  { path: "/system/prompts", name: "sys-prompts", component: () => import("./views/SystemPromptsView.vue"), meta: { title: "Prompt 与模型", owner: true } },
  { path: "/system/maintenance", name: "sys-maintenance", component: () => import("./views/SystemMaintenanceView.vue"), meta: { title: "备份与分区", owner: true } },
  { path: "/system/corrections", name: "sys-corrections", component: () => import("./views/SystemCorrectionsView.vue"), meta: { title: "跨客户校正队列", owner: true } },
  { path: "/system/dicts", name: "sys-dicts", component: () => import("./views/SystemDictsView.vue"), meta: { title: "字典维护", owner: true } },
  { path: "/w/:ws(\\d+)", name: "workspace", component: () => import("./views/WorkspaceHome.vue"), meta: { title: "客户" } },
  brand("dashboard", "dashboard", () => import("./views/DashboardView.vue"), "指标看板"),
  brand("trends", "trends", () => import("./views/TrendsView.vue"), "趋势分析"),
  brand("answers", "answers", () => import("./views/AnswersView.vue"), "问答明细"),
  brand("answers/:answer(\\d+)", "answer", () => import("./views/AnswerDetailView.vue"), "问答详情"),
  brand("quadrants", "quadrants", () => import("./views/QuadrantsView.vue"), "四象限诊断"),
  brand("keywords", "keywords", () => import("./views/KeywordsView.vue"), "检索词图谱"),
  brand("tracking", "tracking", () => import("./views/TrackingView.vue"), "作品引用追踪"),
  brand("tracking/:tracked(\\d+)", "tracked", () => import("./views/TrackedArticleView.vue"), "作品详情"),
  brand("operation", "operation", () => import("./views/OperationView.vue"), "运营中心"),
  brand("operation/:question(\\d+)", "operation-question", () => import("./views/OperationDetailView.vue"), "运营中心 · 问题"),
  brand("content-tasks", "tasks", () => import("./views/ContentTasksView.vue"), "内容任务"),
  brand("competitors", "competitors", () => import("./views/CompetitorsView.vue"), "竞品与口碑"),
  brand("videos", "videos", () => import("./views/VideosView.vue"), "视频统计"),
  brand("sources", "sources", () => import("./views/SourcesView.vue"), "信源平台权重"),
  brand("candidates", "candidates", () => import("./views/CandidatesView.vue"), "候选问题池"),
  brand("corrections", "corrections", () => import("./views/CorrectionsView.vue"), "人工校正"),
  brand("knowledge", "knowledge", () => import("./views/KnowledgeView.vue"), "客户知识库"),
  brand("questions", "questions", () => import("./views/QuestionsView.vue"), "问题与监测配置"),
  brand("articles", "articles", () => import("./views/ArticlesView.vue"), "文章"),
  brand("articles/:id(\\d+)", "article", () => import("./views/ArticleEditorView.vue"), "文章编辑"),
  brand("articles/:id(\\d+)/review", "article-review", () => import("./views/ArticleEditorView.vue"), "审核台"),
  brand("review", "review", () => import("./views/ReviewView.vue"), "审核"),
  brand("publish", "publish", () => import("./views/PublishView.vue"), "发布排期"),
  brand("direction", "direction", () => import("./views/DirectionView.vue"), "方向分析"),
  brand("lexicon", "lexicon", () => import("./views/LexiconView.vue"), "核心词与扩展"),
  brand("reports", "reports", () => import("./views/ReportsView.vue"), "复盘报告"),
  brand("reports/:id(\\d+)", "report", () => import("./views/ReportEditorView.vue"), "复盘报告编辑"),
  { path: "/:rest(.*)*", redirect: "/" },
];

export const router = createRouter({ history: createWebHistory(), routes });

router.beforeEach((to) => {
  if (to.meta.public) return true;
  if (!session.me) return { name: "login", query: to.fullPath !== "/" ? { next: to.fullPath } : {} };
  // 客户账号只走客户视图（独立入口 /c/，后端对客户账号的管理端接口一律 403）
  if (session.me.user_type !== "internal") {
    window.location.assign("/c/");
    return false;
  }
  if (to.meta.owner && !session.me.is_owner) return { name: "overview" };
  if (to.name === "overview" && to.query.resume !== undefined) {
    const last = lastContext();
    if (last) return { name: "dashboard", params: { ws: last.ws, brand: last.brand } };
  }
  return true;
});

router.afterEach((to) => {
  document.title = `${(to.meta.title as string) ?? ""} · GEO 运营后台`;
});
