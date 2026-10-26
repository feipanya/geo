import type { Router } from "vue-router";

/**
 * 首屏：恢复登录态（刷新令牌，跨境一个往返）的同时就下载当前地址的页面代码，不等登录态确认后再串行下载。
 * 模拟跨境网络（往返 250 ms）实测，冷启动首屏少了约半秒（I-01，《开发执行方案》M7 第 5 批）。
 * 只是提前触发懒加载；路由稍后加载同一个模块时直接复用。失败不要紧，路由会自己再加载并报错。
 */
export function prefetchRoute(router: Router, path: string): void {
  for (const record of router.resolve(path).matched) {
    const load = record.components?.default;
    if (typeof load !== "function") continue;
    try {
      const pending = (load as () => unknown)();
      if (pending instanceof Promise) pending.catch(() => undefined);
    } catch {
      // 不是懒加载的组件：什么也不用做
    }
  }
}
