import { createApp } from "vue";
import { setUnauthorizedHandler } from "../api/client";
import "../styles.css";
import App from "./App.vue";
import { router } from "./router";
import { bootstrap, ctx } from "./session";
import { prefetchRoute } from "../lib/prefetch";

setUnauthorizedHandler(() => {
  ctx.me = null;
  if (router.currentRoute.value.meta.public) return;
  void router.push({ name: "login", query: { next: router.currentRoute.value.fullPath } });
});

prefetchRoute(router, window.location.pathname + window.location.search);

// 先恢复登录态，再等路由解析完首个地址才挂载：首帧就知道该显示登录页还是带页头的页面
void bootstrap().finally(async () => {
  if (ctx.internal) {
    window.location.replace("/"); // 内部账号走管理端；挂载前就跳，免得路由守卫中断首次导航
    return;
  }
  const app = createApp(App).use(router);
  await router.isReady();
  app.mount("#app");
});
