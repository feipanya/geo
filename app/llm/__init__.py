"""大模型网关（《开发执行方案》§4）：所有 LLM 调用只走 gateway.run()。

分层：llm 与 providers、core 同层，只依赖 db 与 core，不 import services。
"""
