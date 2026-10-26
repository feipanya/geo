"""模力指数适配器（B-02）。

⚠️ 尚未实现：开发环境的网络策略拦截了 doc.molizhishu.com 与 business-api.molizhishu.com，
拿不到官方 API 的请求 / 响应格式与错误码。按「不凭猜测编造接口格式」的原则，这里先不写。

实现时按《开发执行方案》§3：
- client.py：HTTP 调用，令牌、超时、错误码 → base.ProviderError 子类的映射
- mapper.py：响应 → NormalizedAnswer，是全系统唯一允许出现模力指数字段名的地方
- 用 `python -m app.cli record-fixture` 录制真实响应（脱敏）进 tests/fixtures/molizhishu/，
  映射逻辑全部用回放测试覆盖
"""


class MolizhishuProvider:
    name = "molizhishu"
    version = "unimplemented"

    def __init__(self) -> None:
        raise NotImplementedError(
            "模力指数适配器尚未实现：需要官方 API 文档或录制的真实响应。开发与测试请用 GEO_PROVIDER=mock。"
        )
