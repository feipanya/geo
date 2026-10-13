import { defineConfig } from "vite";
import vue from "@vitejs/plugin-vue";

// 生产由 Nginx 托管 dist/ 静态文件并反代 /api（《部署与运维方案》，I-02：无 Node 常驻进程）
export default defineConfig({
  plugins: [vue()],
  server: {
    port: 5173,
    proxy: { "/api": { target: process.env.GEO_API ?? "http://127.0.0.1:8000", changeOrigin: false } },
  },
  build: { target: "es2022", sourcemap: false, chunkSizeWarningLimit: 300 },
});
