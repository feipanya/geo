"""M4 内容闭环的异步任务：薄壳，逻辑在 services/knowledge 等。"""

from app.services import jobs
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
