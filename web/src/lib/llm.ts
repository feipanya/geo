// 大模型任务的中文名（路由、prompt 版本、用量表共用）
export const TASK_LABEL: Record<string, string> = {
  attribution: "竞品归因", suggestion: "优化建议", answer_fill: "能力降级补算",
  article_gen: "文章生成", ai_detect: "AI 味检测", expand: "语义扩展", classify: "候选分类", direction: "方向分析",
};

export const taskLabel = (t: string): string => (t.startsWith("smoke:") ? `冒烟 · ${TASK_LABEL[t.slice(6)] ?? t.slice(6)}` : TASK_LABEL[t] ?? t);
