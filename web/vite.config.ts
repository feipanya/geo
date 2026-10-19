import { defineConfig, type Connect, type Plugin } from "vite";
import vue from "@vitejs/plugin-vue";
import { resolve } from "node:path";

// 客户视图是独立入口（M5）：/c/* 由 client.html 承载，管理端的代码与路由名不进客户的包。
// 生产由 Nginx 的 location /c/ 指到 client.html；开发与预览靠这个小插件做同样的事
const toClientEntry: Connect.NextHandleFunction = (req, _res, next) => {
  if (req.url && /^\/c(\/|\?|$)/.test(req.url) && !/\.\w+(\?|$)/.test(req.url)) req.url = "/client.html";
  next();
};
const clientEntry: Plugin = {
  name: "client-entry",
  configureServer: (server) => void server.middlewares.use(toClientEntry),
  configurePreviewServer: (server) => void server.middlewares.use(toClientEntry),
};

// 生产由 Nginx 托管 dist/ 静态文件并反代 /api（《部署与运维方案》，I-02：无 Node 常驻进程）
export default defineConfig({
  plugins: [vue(), clientEntry],
  server: {
    port: 5173,
    proxy: { "/api": { target: process.env.GEO_API ?? "http://127.0.0.1:8000", changeOrigin: false } },
  },
  build: {
    target: "es2022",
    sourcemap: false,
    chunkSizeWarningLimit: 300,
    rollupOptions: { input: { main: resolve(__dirname, "index.html"), client: resolve(__dirname, "client.html") } },
  },
});
