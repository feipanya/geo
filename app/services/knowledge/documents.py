"""知识库文档的入库流程（F-01）：建文档 → 抽取（链接在任务里抓取）→ 切分 → 嵌入。

- 文档行与切块都按客户作用域写（workspace_session）；服务自己开会话并提交，API 拿到 id 后再派发任务
- 调用 embedding、抓网页期间不持有数据库连接（《部署与运维方案》§3.1）
- 同一品牌下内容相同（哈希一致）的文档只入一次
- 嵌入失败不算入库失败：切块照常可用，检索暂按关键词进行，文档上注明原因；之后「重新处理」或 `reembed` 补上
"""

import hashlib
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import IntegrityError

from app.core import safe_fetch
from app.core.logging import get_logger
from app.core.timeutil import utcnow
from app.db.models import KbChunk, KbDocument
from app.db.session import system_session, workspace_session
from app.llm import gateway
from app.llm.base import LLMError
from app.services.knowledge import chunking, extract

log = get_logger(__name__)
STALE_PROCESSING = timedelta(minutes=10)  # 处理中超过这么久没更新 = Worker 中途退出，允许重新处理
TITLE_MAX = 200


class DuplicateDocument(Exception):
    def __init__(self, document_id: int, title: str) -> None:
        super().__init__(f"与已有文档《{title}》内容相同")
        self.document_id = document_id
        self.title = title


def content_hash(content: str) -> str:
    return hashlib.sha256(content.encode()).hexdigest()


def _find_duplicate(s, brand_id: int, digest: str) -> KbDocument | None:
    return s.scalar(select(KbDocument).where(KbDocument.brand_id == brand_id, KbDocument.content_hash == digest))


def create(workspace_id: int, brand_id: int, *, source_type: str, title: str | None, content: str | None = None,
           url: str | None = None, created_by: int | None) -> KbDocument:  # fmt: skip
    """upload / manual：content 已抽取好，先查重；url：内容在任务里抓取，抓到后再查重。"""
    truncated = False
    digest = None
    if content is not None:
        content, truncated = extract.finish(content)
        digest = content_hash(content)
    with workspace_session(workspace_id) as s, s.begin():
        if digest and (dup := _find_duplicate(s, brand_id, digest)):
            raise DuplicateDocument(dup.id, dup.title)
        doc = KbDocument(
            workspace_id=workspace_id, brand_id=brand_id, title=(title or url or "未命名文档")[:TITLE_MAX],
            source_type=source_type, url=url, content=content, content_hash=digest, created_by=created_by,
            error=_truncated_note(content) if truncated else None,
        )  # fmt: skip
        s.add(doc)
        try:
            s.flush()
        except IntegrityError as exc:  # 并发上传同一份资料
            raise DuplicateDocument(0, "（同时上传的另一份）") from exc
        s.expunge(doc)
    return doc


def _truncated_note(content: str | None) -> str | None:
    if content is not None and len(content) >= extract.MAX_CHARS:
        return f"内容超过 {extract.MAX_CHARS} 字，只收录了前 {extract.MAX_CHARS} 字"
    return None


def can_reprocess(doc: KbDocument) -> bool:
    if doc.status not in ("pending", "processing"):
        return True
    return doc.updated_at < utcnow() - STALE_PROCESSING


def mark_pending(workspace_id: int, document_id: int) -> None:
    with workspace_session(workspace_id) as s, s.begin():
        s.execute(update(KbDocument).where(KbDocument.id == document_id)
                  .values(status="pending", error=None, updated_at=utcnow()))  # fmt: skip


def mark_failed(workspace_id: int, document_id: int, error: str) -> None:
    with workspace_session(workspace_id) as s, s.begin():
        s.execute(update(KbDocument).where(KbDocument.id == document_id)
                  .values(status="failed", error=error[:1000], updated_at=utcnow()))  # fmt: skip


@dataclass
class IngestOutcome:
    status: str  # ready / failed / missing
    chunks: int = 0
    embedded: bool = False
    error: str | None = None


def embed_text(title: str, heading: str | None, content: str) -> str:
    """嵌入时带上「《文档名》标题路径」：切块离开原文后仍知道自己在讲什么。"""
    return f"《{title}》{heading or ''}\n{content}"


def ingest(workspace_id: int, document_id: int, beat=lambda: None) -> IngestOutcome:
    with workspace_session(workspace_id) as s, s.begin():
        doc = s.get(KbDocument, document_id)
        if doc is None:
            return IngestOutcome("missing")
        doc.status, doc.updated_at = "processing", utcnow()
        title, url, content, brand_id = doc.title, doc.url, doc.content, doc.brand_id
    note = _truncated_note(content)
    try:
        if content is None:
            title, content, note = _fetch_url(workspace_id, document_id, brand_id, url or "", title)
        beat()
        pieces = chunking.split(content)
        if not pieces:
            raise extract.ExtractError("没有可切分的文字")
    except (safe_fetch.FetchError, extract.ExtractError, DuplicateDocument) as exc:
        mark_failed(workspace_id, document_id, str(exc))
        return IngestOutcome("failed", error=str(exc))

    with workspace_session(workspace_id) as s, s.begin():
        s.execute(delete(KbChunk).where(KbChunk.document_id == document_id))
        rows = [KbChunk(workspace_id=workspace_id, document_id=document_id, chunk_index=c.index, heading=c.heading,
                        content=c.content, token_count=c.token_count) for c in pieces]  # fmt: skip
        s.add_all(rows)
        s.flush()
        chunk_ids = [r.id for r in rows]
        s.execute(update(KbDocument).where(KbDocument.id == document_id)
                  .values(chunk_count=len(rows), updated_at=utcnow()))  # fmt: skip
    beat()

    embedded = False
    if gateway.embedding_model_id() is not None:
        texts = [embed_text(title, c.heading, c.content) for c in pieces]
        try:
            result = gateway.embed(texts, workspace_id=workspace_id, ref=("kb_document", document_id))
        except LLMError as exc:
            note = f"向量化失败（{exc}），暂按关键词检索；稍后点「重新处理」补上"
            log.warning("kb_embed_failed", document_id=document_id, error=str(exc))
        else:
            with workspace_session(workspace_id) as s, s.begin():
                save_vectors(s, chunk_ids, result.vectors, result.model_id)
            embedded = True
    with workspace_session(workspace_id) as s, s.begin():
        s.execute(update(KbDocument).where(KbDocument.id == document_id)
                  .values(status="ready", error=note, updated_at=utcnow()))  # fmt: skip
    return IngestOutcome("ready", chunks=len(pieces), embedded=embedded, error=note)


def _fetch_url(workspace_id: int, document_id: int, brand_id: int, url: str, title: str) -> tuple[str, str, str | None]:
    fetched = safe_fetch.fetch(url)
    if fetched.content_type.startswith("text/plain"):
        page_title, raw = "", fetched.text
    else:
        page_title, raw = extract.extract_html(fetched.text)
    content, _ = extract.finish(raw)
    digest = content_hash(content)
    note = _truncated_note(content)
    with workspace_session(workspace_id) as s, s.begin():
        dup = _find_duplicate(s, brand_id, digest)
        if dup is not None and dup.id != document_id:
            raise DuplicateDocument(dup.id, dup.title)
        doc = s.get(KbDocument, document_id)
        if title == url[:TITLE_MAX] and page_title:  # 没手填标题时用网页标题
            title = page_title[:TITLE_MAX]
        doc.title, doc.content, doc.content_hash, doc.error = title, content, digest, note
    return title, content, note


def save_vectors(s, chunk_ids: list[int], vectors: list[list[float]], model_id: str) -> None:
    s.execute(
        text("UPDATE kb_chunk SET embedding = CAST(:v AS vector), embedding_model = :m WHERE id = :id"),
        [{"id": cid, "v": "[" + ",".join(f"{x:.7g}" for x in vec) + "]", "m": model_id}
         for cid, vec in zip(chunk_ids, vectors, strict=True)],
    )  # fmt: skip


# ---- reembed：换了同维度的 embedding 模型、或之前嵌入失败的，补上向量 -------------------------


@dataclass
class ReembedOutcome:
    model_id: str | None
    documents: int = 0
    chunks: int = 0
    failed: int = 0


def reembed(limit_documents: int | None = None) -> ReembedOutcome:
    """跨客户的后台流程：找出向量缺失或不是当前模型的切块，按文档逐个补嵌。"""
    model_id = gateway.embedding_model_id()
    out = ReembedOutcome(model_id)
    if model_id is None:
        return out
    with system_session() as s:
        q = (
            select(KbDocument.workspace_id, KbDocument.id)
            .join(KbChunk, KbChunk.document_id == KbDocument.id)
            .where(KbDocument.status == "ready", KbChunk.embedding_model.is_distinct_from(model_id))
            .group_by(KbDocument.workspace_id, KbDocument.id)
            .order_by(KbDocument.id)
        )
        if limit_documents:
            q = q.limit(limit_documents)
        targets = s.execute(q).all()
    for workspace_id, document_id in targets:
        with workspace_session(workspace_id) as s:
            title = s.scalar(select(KbDocument.title).where(KbDocument.id == document_id)) or ""
            chunks = s.execute(
                select(KbChunk.id, KbChunk.heading, KbChunk.content)
                .where(KbChunk.document_id == document_id, KbChunk.embedding_model.is_distinct_from(model_id))
                .order_by(KbChunk.chunk_index)
            ).all()
        if not chunks:
            continue
        try:
            result = gateway.embed([embed_text(title, h, c) for _, h, c in chunks], workspace_id=workspace_id,
                                   ref=("kb_document", document_id))  # fmt: skip
        except LLMError as exc:
            log.warning("kb_reembed_failed", document_id=document_id, error=str(exc))
            out.failed += 1
            continue
        with workspace_session(workspace_id) as s, s.begin():
            save_vectors(s, [cid for cid, _, _ in chunks], result.vectors, result.model_id)
            remaining = s.scalar(select(func.count()).select_from(KbChunk).where(
                KbChunk.document_id == document_id, KbChunk.embedding_model.is_distinct_from(model_id)))  # fmt: skip
            if not remaining:
                s.execute(update(KbDocument).where(KbDocument.id == document_id, KbDocument.error.like("向量化失败%"))
                          .values(error=None, updated_at=utcnow()))  # fmt: skip
        out.documents += 1
        out.chunks += len(chunks)
    return out
