"""权限矩阵到功能点（H-06，《管理端功能设计》§7.2）。

角色只是功能点的集合；端点声明它需要的功能点，不直接判断角色名。
operator 看不到成本是刻意的：将来招人做运营时，报价和成本结构不该外泄。
"""

from enum import StrEnum


class Role(StrEnum):
    OWNER = "owner"
    OPERATOR = "operator"
    REVIEWER = "reviewer"
    CLIENT = "client"


class Perm(StrEnum):
    VIEW_MONITOR = "view_monitor"  # 查看监测数据
    EDIT_KNOWLEDGE = "edit_knowledge"  # 知识库、品牌、竞品、自有域名
    EDIT_MONITOR_CONFIG = "edit_monitor_config"  # 修改问题配置（影响成本，operator 受配额限制）
    CORRECT_ANSWER = "correct_answer"  # 人工校正
    GENERATE_ARTICLE = "generate_article"
    REVIEW_ARTICLE = "review_article"
    SCHEDULE_PUBLISH = "schedule_publish"
    EXPORT_DATA = "export_data"  # operator / client 受限流
    VIEW_COST = "view_cost"  # 成本与单价
    MANAGE_CLIENTS = "manage_clients"  # 客户与套餐、用户与邀请
    SYSTEM_CONFIG = "system_config"  # 系统配置、Prompt、数据源
    VIEW_AUDIT = "view_audit"


MATRIX: dict[Role, frozenset[Perm]] = {
    Role.OWNER: frozenset(Perm),
    Role.OPERATOR: frozenset(
        {
            Perm.VIEW_MONITOR,
            Perm.EDIT_KNOWLEDGE,
            Perm.EDIT_MONITOR_CONFIG,
            Perm.CORRECT_ANSWER,
            Perm.GENERATE_ARTICLE,
            Perm.SCHEDULE_PUBLISH,
            Perm.EXPORT_DATA,
        }
    ),
    Role.REVIEWER: frozenset({Perm.VIEW_MONITOR, Perm.CORRECT_ANSWER, Perm.REVIEW_ARTICLE}),
    Role.CLIENT: frozenset({Perm.VIEW_MONITOR, Perm.EXPORT_DATA}),
}


def allowed(roles: set[str], perm: Perm) -> bool:
    return any(perm in MATRIX.get(Role(r), frozenset()) for r in roles if r in Role._value2member_map_)
