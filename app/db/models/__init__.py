"""ORM 模型。表结构以迁移（即《数据库设计》）为准，这里只映射代码要用到的列，不建表。"""

from app.db.models.base import Base
from app.db.models.brand import Brand
from app.db.models.content import (
    Article,
    ArticleReview,
    ArticleRevision,
    ArticleUrl,
    AttributionAnalysis,
    Correction,
    PublishAccount,
    PublishPlan,
    Report,
)
from app.db.models.knowledge import (
    BrandAlias,
    BrandGuideline,
    Competitor,
    CompetitorAlias,
    DirectionAnalysis,
    KbChunk,
    KbDocument,
    Keyword,
    OwnedDomain,
    Question,
    QuestionCandidate,
)
from app.db.models.monitor import (
    AnswerBrandRanking,
    AnswerKeywordEval,
    AnswerReference,
    AnswerVideo,
    CostRecord,
    DailyCostSummary,
    MonitorConfig,
    PlatformDict,
    PriceTable,
    ProviderSubtask,
    ProviderTask,
    RawAnswer,
    ReconciliationLog,
)
from app.db.models.system import (
    AlertLog,
    AlertRule,
    AsyncJob,
    BackupRecord,
    LlmCallLog,
    LlmRouteConfig,
    PromptTemplate,
    SystemSetting,
)
from app.db.models.tenant import (
    AppUser,
    AuditLog,
    DeliverySetting,
    Invitation,
    MfaRecoveryCode,
    UserSession,
    UserWorkspaceRole,
    Workspace,
    WorkspaceExport,
)

__all__ = [
    "AlertLog", "AlertRule", "AnswerBrandRanking", "AnswerKeywordEval", "AnswerReference", "AnswerVideo", "AppUser",
    "Article", "ArticleReview", "ArticleRevision", "ArticleUrl", "AsyncJob", "AttributionAnalysis", "AuditLog",
    "BackupRecord", "Base", "Brand", "BrandAlias", "BrandGuideline", "Competitor", "CompetitorAlias", "Correction",
    "CostRecord", "DailyCostSummary", "DeliverySetting", "DirectionAnalysis", "Invitation", "KbChunk", "KbDocument",
    "Keyword",
    "LlmCallLog", "LlmRouteConfig", "MfaRecoveryCode", "MonitorConfig", "OwnedDomain", "PlatformDict", "PriceTable",
    "PromptTemplate", "ProviderSubtask", "ProviderTask", "PublishAccount", "PublishPlan", "Question",
    "QuestionCandidate", "RawAnswer", "ReconciliationLog", "Report", "SystemSetting", "UserSession",
    "UserWorkspaceRole", "Workspace", "WorkspaceExport",
]  # fmt: skip
