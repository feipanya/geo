"""M4 内容闭环的异步任务：薄壳，逻辑在 services/knowledge 等。"""

from app.services import jobs, lexicon
from app.services.knowledge import documents
from app.tasks.celery_app import celery


@celery.task(name="content.ingest_document")
def ingest_document(job_id: int, workspace_id: int, document_id: int) -> str:
    """知识库入库（F-01）：抽取 → 切分 → 嵌入。任务可重放（acks_late）：重跑会删掉旧切块重建。"""
    jobs.mark_running(job_id)
    try:
        outcome = documents.ingest(workspace_id, document_id, beat=lambda: jobs.beat(job_id))
    except Exception as exc:
        documents.mark_failed(workspace_id, document_id, f"处理出错：{type(exc).__name__}")
        jobs.fail(job_id, f"{type(exc).__name__}: {exc}")
        raise
    if outcome.status == "ready":
        jobs.finish(job_id, {"document_id": document_id, "chunks": outcome.chunks, "embedded": outcome.embedded})
    else:
        jobs.fail(job_id, outcome.error or "文档不存在")
    return outcome.status


def _run(job_id: int, fn, done) -> None:
    """通用外壳：mark_running → 执行 → finish / fail。模型没配或调用失败按任务失败处理，写明原因。"""
    jobs.mark_running(job_id)
    try:
        result = fn()
    except Exception as exc:
        jobs.fail(job_id, f"{type(exc).__name__}: {exc}")
        raise
    jobs.finish(job_id, done(result))


@celery.task(name="content.analyze_direction")
def analyze_direction(job_id: int, workspace_id: int, brand_id: int, created_by: int | None) -> None:
    """客户方向分析（F-02）：联网搜索，每次存一个新版本。"""
    _run(job_id, lambda: lexicon.analyze_direction(workspace_id, brand_id, job_id=job_id, created_by=created_by),
         lambda analysis_id: {"analysis_id": analysis_id})  # fmt: skip


@celery.task(name="content.expand_keyword")
def expand_keyword(job_id: int, workspace_id: int, brand_id: int, keyword_id: int, count: int) -> None:
    """语义扩展（F-03）：结果进候选池，入池前去重。"""
    _run(job_id, lambda: lexicon.expand_keyword(workspace_id, brand_id, keyword_id, count),
         lambda r: {"created": r.created, "duplicates": len(r.duplicates), "dropped": r.dropped})  # fmt: skip


@celery.task(name="content.classify_candidates")
def classify_candidates(job_id: int, workspace_id: int, brand_id: int) -> None:
    """候选分类与层级建议（§3.5）：只处理还没有建议的待处理候选。"""
    _run(job_id, lambda: lexicon.classify_candidates(workspace_id, brand_id, beat=lambda: jobs.beat(job_id)),
         lambda r: {"classified": r.classified, "failed_batches": r.failed_batches})  # fmt: skip
