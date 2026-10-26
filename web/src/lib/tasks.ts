// 一键动作的产物是「内容任务」（正文为空的 draft 文章，带诊断上下文），M4 在任务上生成正文。
// 各页面的「建任务」按钮共用这里：调用后告诉用户「已建 / 已有」，并可跳到内容任务页。
import { ref } from "vue";
import { ApiError } from "../api/client";

export interface TaskResult {
  article_id: number;
  title: string;
  created: boolean;
}

export function useTaskAction() {
  const busy = ref("");
  const message = ref("");
  const error = ref("");
  async function run(key: string, call: () => Promise<TaskResult>): Promise<TaskResult | null> {
    busy.value = key;
    message.value = error.value = "";
    try {
      const r = await call();
      message.value = r.created ? `已建内容任务：${r.title}` : `已有同一任务，未重复创建：${r.title}`;
      return r;
    } catch (e) {
      error.value = e instanceof ApiError ? e.message : "操作失败";
      return null;
    } finally {
      busy.value = "";
    }
  }
  return { busy, message, error, run };
}
