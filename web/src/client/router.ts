// 客户视图的路由，挂在 /c/ 下（独立入口 client.html）。内部账号打开这里会被送回管理端
import { createRouter, createWebHistory, type RouteRecordRaw } from "vue-router";
import { ctx, deliveryName } from "./session";

const routes: RouteRecordRaw[] = [
  { path: "/login", name: "login", component: () => import("./views/LoginView.vue"), meta: { public: true, title: "登录" } },
  { path: "/invite", name: "invite", component: () => import("./views/InviteView.vue"), meta: { public: true, title: "接受邀请" } },
  { path: "/", name: "overview", component: () => import("./views/OverviewView.vue"), meta: { title: "概览" } },
  { path: "/dashboard", name: "dashboard", component: () => import("./views/DashboardView.vue"), meta: { title: "指标看板" } },
  { path: "/trends", name: "trends", component: () => import("./views/TrendsView.vue"), meta: { title: "趋势" } },
  { path: "/answers", name: "answers", component: () => import("./views/AnswersView.vue"), meta: { title: "问答明细" } },
  { path: "/answers/:id(\\d+)", name: "answer", component: () => import("./views/AnswerDetailView.vue"), meta: { title: "问答详情" } },
  { path: "/competitors", name: "competitors", component: () => import("./views/CompetitorsView.vue"), meta: { title: "竞品与口碑" } },
  { path: "/articles", name: "articles", component: () => import("./views/ArticlesView.vue"), meta: { title: "内容效果" } },
  { path: "/reports", name: "reports", component: () => import("./views/ReportsView.vue"), meta: { title: "复盘报告" } },
  { path: "/reports/:id(\\d+)", name: "report", component: () => import("./views/ReportDetailView.vue"), meta: { title: "复盘报告" } },
  { path: "/:rest(.*)*", redirect: "/" },
];

export const router = createRouter({ history: createWebHistory("/c/"), routes });

router.beforeEach((to) => {
  if (to.meta.public) return true;
  if (ctx.internal) {
    window.location.assign("/"); // 内部账号走管理端
    return false;
  }
  if (!ctx.me) return { name: "login", query: to.fullPath !== "/" ? { next: to.fullPath } : {} };
  return true;
});

router.afterEach((to) => {
  const name = deliveryName();
  document.title = [to.meta.title as string, name].filter(Boolean).join(" · ");
});
