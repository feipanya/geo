"""知识库检索（RAG，《开发执行方案》§4.3）：文章生成与「试检索」用同一套。

- 品牌下全部可用切块都有当前模型的向量 → 向量检索（余弦距离，顺序扫描；数据量小，结果精确）
- 否则（没配 embedding、还有切块没向量、查询向量化失败）→ 关键词检索：按问题里的词与目标词的命中覆盖率打分。
  不混用两种结果：部分切块没有向量时用向量检索会把它们整片漏掉
"""

import re
from dataclasses import dataclass, field

from sqlalchemy import Integer, case, func, or_, select, text

from app.db.models import KbChunk, KbDocument
from app.llm import gateway
from app.llm.base import LLMError

TOP_K = 6
_CJK_RUN = re.compile(r"[㐀-鿿豈-﫿]+")
_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+#-]*")
_LIKE_ESCAPE = str.maketrans({"%": r"\%", "_": r"\_", "\\": r"\\"})


@dataclass(frozen=True)
class Hit:
    chunk_id: int
    document_id: int
    title: str
    heading: str | None
    content: str
    score: float  # 0–1：向量为余弦相似度，关键词为命中覆盖率


@dataclass
class SearchResult:
    mode: str  # vector / keyword / empty
    hits: list[Hit] = field(default_factory=list)
    note: str | None = None


@dataclass(frozen=True)
class Coverage:
    total: int  # 可用（ready）文档的切块数
    embedded: int  # 其中带当前模型向量的
    model_id: str | None

    @property
    def vector_ready(self) -> bool:
        return self.model_id is not None and self.total > 0 and self.embedded == self.total


def coverage(s, brand_id: int) -> Coverage:
    model_id = gateway.embedding_model_id()
    total, embedded = s.execute(
        select(func.count(KbChunk.id),
               func.coalesce(func.sum(case((KbChunk.embedding_model == model_id, 1), else_=0)), 0).cast(Integer))
        .join(KbDocument, KbDocument.id == KbChunk.document_id)
        .where(KbDocument.brand_id == brand_id, KbDocument.status == "ready")
    ).one()  # fmt: skip
    return Coverage(int(total), int(embedded), model_id)


def terms(query: str, keywords: list[str] | tuple[str, ...] = ()) -> dict[str, float]:
    """检索词与权重：目标词整词 3 分；问题里的中文按相邻两字、英文与数字按词，各 1 分。"""
    out: dict[str, float] = {}
    for kw in keywords:
        if kw := kw.strip().lower():
            out[kw] = 3.0
    for run in _CJK_RUN.findall(query):
        grams = [run] if len(run) < 2 else [run[i : i + 2] for i in range(len(run) - 1)]
        for g in grams:
            out.setdefault(g, 1.0)
    for w in _WORD.findall(query.lower()):
        if len(w) >= 2:
            out.setdefault(w, 1.0)
    return out


def keyword_search(s, brand_id: int, query: str, keywords=(), k: int = TOP_K) -> list[Hit]:
    weighted = terms(query, keywords)
    if not weighted:
        return []
    patterns = [f"%{t.translate(_LIKE_ESCAPE)}%" for t in weighted]
    rows = s.execute(
        select(KbChunk.id, KbChunk.document_id, KbDocument.title, KbChunk.heading, KbChunk.content)
        .join(KbDocument, KbDocument.id == KbChunk.document_id)
        .where(KbDocument.brand_id == brand_id, KbDocument.status == "ready",
               or_(*[KbChunk.content.ilike(p) for p in patterns], *[KbChunk.heading.ilike(p) for p in patterns]))
    ).all()  # fmt: skip
    total = sum(weighted.values())
    scored = []
    for r in rows:
        haystack = f"{r.heading or ''}\n{r.content}".lower()
        hit = sum(w for t, w in weighted.items() if t in haystack)
        occurrences = sum(haystack.count(t) for t in weighted)
        scored.append((hit / total, occurrences, r))
    scored.sort(key=lambda x: (-x[0], -x[1], x[2].id))
    return [Hit(r.id, r.document_id, r.title, r.heading, r.content, round(score, 3)) for score, _, r in scored[:k]]


def vector_search(s, brand_id: int, vector: list[float], model_id: str, k: int = TOP_K) -> list[Hit]:
    literal = "[" + ",".join(f"{x:.7g}" for x in vector) + "]"
    rows = s.execute(
        text("""
            SELECT c.id, c.document_id, d.title, c.heading, c.content,
                   1 - (c.embedding <=> CAST(:v AS vector)) AS score
            FROM kb_chunk c JOIN kb_document d ON d.id = c.document_id AND d.workspace_id = c.workspace_id
            WHERE d.brand_id = :b AND d.status = 'ready' AND c.embedding_model = :m AND c.embedding IS NOT NULL
            ORDER BY c.embedding <=> CAST(:v AS vector), c.id
            LIMIT :k
        """),
        {"v": literal, "b": brand_id, "m": model_id, "k": k},
    ).all()
    return [Hit(r.id, r.document_id, r.title, r.heading, r.content, round(float(r.score), 3)) for r in rows]


def query_text(query: str, keywords=()) -> str:
    return query + ("\n" + "、".join(keywords) if keywords else "")


def search(s, brand_id: int, query: str, *, keywords=(), k: int = TOP_K, workspace_id: int,
           query_vector: list[float] | None = None) -> SearchResult:  # fmt: skip
    """query_vector 可预先算好（后台任务里先在会话外嵌入查询，再开会话检索）；
    不传时这里现算——只有「试检索」端点这样用：单条短文本，在请求事务内多占连接一秒以内。"""
    cov = coverage(s, brand_id)
    if cov.total == 0:
        return SearchResult("empty", note="知识库里还没有可用的文档")
    note = None
    if cov.vector_ready:
        if query_vector is None:
            try:
                query_vector = gateway.embed([query_text(query, keywords)], workspace_id=workspace_id,
                                             ref=("brand", brand_id)).vectors[0]  # fmt: skip
            except LLMError as exc:
                note = f"查询向量化失败（{exc}），本次按关键词检索"
        if query_vector is not None:
            return SearchResult("vector", vector_search(s, brand_id, query_vector, cov.model_id or "", k))
    elif cov.model_id is None:
        note = "未配置向量检索，按关键词检索"
    else:
        note = f"还有 {cov.total - cov.embedded} 个切块没有向量，暂按关键词检索"
    return SearchResult("keyword", keyword_search(s, brand_id, query, keywords, k), note)


def search_detached(workspace_id: int, brand_id: int, query: str, *, keywords=(), k: int = TOP_K) -> SearchResult:
    """后台任务用：先短会话查覆盖情况，关掉会话再嵌入查询，最后再开会话检索——调用模型期间不持有连接。"""
    from app.db.session import workspace_session

    with workspace_session(workspace_id) as s:
        cov = coverage(s, brand_id)
    vector = None
    if cov.vector_ready:
        try:
            vector = gateway.embed([query_text(query, keywords)], workspace_id=workspace_id,
                                   ref=("brand", brand_id)).vectors[0]  # fmt: skip
        except LLMError:
            vector = None  # search 里会退化为关键词并注明原因
    with workspace_session(workspace_id) as s:
        if vector is None and cov.vector_ready:
            result = SearchResult(
                "keyword", keyword_search(s, brand_id, query, keywords, k), "查询向量化失败，本次按关键词检索"
            )
            return result
        return search(s, brand_id, query, keywords=keywords, k=k, workspace_id=workspace_id, query_vector=vector)
