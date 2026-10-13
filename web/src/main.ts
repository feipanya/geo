import { createApp } from "vue";
import App from "./App.vue";
import { setUnauthorizedHandler } from "./api/client";
import { bootstrap, session } from "./lib/session";
import { router } from "./router";
import "./styles.css";

setUnauthorizedHandler(() => {
  session.me = null;
  if (router.currentRoute.value.meta.public) return;
  void router.push({ name: "login", query: { next: router.currentRoute.value.fullPath } });
});

// 先恢复登录态，再等路由解析完首个地址才挂载：否则首帧拿不到 route.meta，登录页会误渲染成后台外壳
void bootstrap().finally(async () => {
  const app = createApp(App).use(router);
  await router.isReady();
  app.mount("#app");
});
