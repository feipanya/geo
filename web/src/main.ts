import { createApp } from "vue";
import App from "./App.vue";
import { setUnauthorizedHandler } from "./api/client";
import { bootstrap, session } from "./lib/session";
import { prefetchRoute } from "./lib/prefetch";
import { router } from "./router";
import "./styles.css";

setUnauthorizedHandler(() => {
  session.me = null;
  if (router.currentRoute.value.meta.public) return;
  void router.push({ name: "login", query: { next: router.currentRoute.value.fullPath } });
});

prefetchRoute(router, window.location.pathname + window.location.search);

// 先恢复登录态，再等路由解析完首个地址才挂载：否则首帧拿不到 route.meta，登录页会误渲染成后台外壳
void bootstrap().finally(async () => {
  if (session.me?.user_type === "client") {
    window.location.replace("/c/"); // 客户账号走客户视图；挂载前就跳，免得路由守卫中断首次导航
    return;
  }
  const app = createApp(App).use(router);
  await router.isReady();
  app.mount("#app");
});
