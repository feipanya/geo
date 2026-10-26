// 异步任务（A-16）：提交后拿到 task_id，轮询 GET /api/admin/tasks/{task_id} 直到成功或失败。
import { api, unwrap } from "../api/client";

export interface JobState {
  status: string;
  error: string | null;
  result: Record<string, unknown> | null;
}

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

export async function waitJob(taskId: string, { intervalMs = 2000, timeoutMs = 300_000 } = {}): Promise<JobState> {
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    const job = await unwrap(api.GET("/api/admin/tasks/{task_id}", { params: { path: { task_id: taskId } } }));
    if (job.status === "succeeded" || job.status === "failed") return job;
    if (Date.now() > deadline) return { status: "timeout", error: "等待超时，任务仍在后台运行，稍后刷新查看", result: null };
    await sleep(intervalMs);
  }
}
