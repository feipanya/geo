"""M4 内容闭环的异步任务：薄壳，逻辑在 services/knowledge 等。"""

from app.llm.base import LLMError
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
    """通用外壳：mark_running → 执行 → finish / fail。
    预期内的失败（模型没配或调用失败、输出不合格、对象已不存在）只记到任务上给用户看；
    意外异常照样抛出，进 Worker 日志与 Sentry。"""
    from app.services.articles.generation import GenerationError
    from app.services.data_export import ExportError
    from app.services.reports import ReportError

    jobs.mark_running(job_id)
    try:
        result = fn()
    except (LLMError, GenerationError, ReportError, ExportError, LookupError) as exc:
        jobs.fail(job_id, str(exc))
        return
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


@celery.task(name="content.generate_article")
def generate_article(job_id: int, workspace_id: int, article_id: int, params: dict, user_id: int | None) -> None:
    """文章生成（F-05）：带上下文调用模型，解析标题、正文、备选标题与配图位；成功后自动排队跑审核前检测。"""
    from app.services.articles import generation

    _run(job_id, lambda: generation.generate(workspace_id, article_id, params, user_id), lambda r: {
        "article_id": r.article_id, "chars": r.chars, "rag_mode": r.rag_mode, "images": r.images})  # fmt: skip
    if jobs.status_of(job_id) == "succeeded":
        start_check(workspace_id, article_id, user_id)


def start_check(workspace_id: int, article_id: int, user_id: int | None) -> str:
    job = jobs.create("article_check", workspace_id=workspace_id, created_by=user_id, params={"article_id": article_id})
    check_article.delay(job.id, workspace_id, article_id)
    return str(job.public_id)


@celery.task(name="content.check_article")
def check_article(job_id: int, workspace_id: int, article_id: int) -> None:
    """审核前自动检测（F-08）：AI 味、查重、敏感词、口径。"""
    from app.services.articles import checks

    _run(job_id, lambda: checks.run(workspace_id, article_id),
         lambda r: {"article_id": article_id, "complete": r.complete, "overall": r.overall})  # fmt: skip


@celery.task(name="content.generate_report")
def generate_report(job_id: int, workspace_id: int, report_id: int) -> None:
    """复盘报告起草（G-01）：算数据快照 → 调用模型 → 写初稿。失败时报告记 failed 与原因。"""
    from app.services import reports

    _run(job_id, lambda: reports.generate(workspace_id, report_id),
         lambda r: {"report_id": r.report_id, "chars": r.chars})  # fmt: skip


@celery.task(name="content.push_report")
def push_report(workspace_id: int, report_id: int, user_id: int | None, email: str | None) -> dict:
    """复盘报告推送给客户（G-06）：发布后自动推一次，或 owner 手动重推。结果写回报告，不建异步任务记录。"""
    from app.services import report_push
    from app.services.audit import Actor

    return report_push.push(workspace_id, report_id, Actor(user_id=user_id, email=email))


@celery.task(name="content.export_workspace")
def export_workspace(job_id: int, export_id: int) -> None:
    """客户数据导出（H-20，M6）：打包成 ZIP 存进对象存储，7 天内可下载。失败时导出记录记 failed 与原因。"""
    from decimal import Decimal

    from app.services import data_export

    _run(job_id, lambda: data_export.run(export_id, beat=lambda p: jobs.beat(job_id, Decimal(str(round(p, 3))))),
         lambda r: r)  # fmt: skip
