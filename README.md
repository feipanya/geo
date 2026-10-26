# geo
geo 运营

GEO（生成式引擎优化）检测与运营系统。设计文档在 [`开发文档/`](开发文档/)，从 [总索引](开发文档/GEO系统-00-总索引.md) 开始读；写代码前先看 [开发执行方案](开发文档/GEO系统-06-开发执行方案.md)。

## 本地开发

需要 Python 3.12、PostgreSQL 16 + pgvector、Redis。

依赖版本（含间接依赖）全部锁在 `constraints.txt`，`pip install -r` 自动带上；新增或升级依赖见《运维手册》§4.4。

```bash
python3.12 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
cp .env.example .env            # 按注释填值，chmod 600 .env
.venv/bin/alembic upgrade head  # 用 MIGRATION_DATABASE_URL（迁移角色）建表、建 geo_app 角色
.venv/bin/python -m app.cli create-owner --email 你的邮箱   # 产生第一个 owner 的邀请 token
.venv/bin/uvicorn app.main:app --reload                       # 接口文档：http://127.0.0.1:8000/api/docs
```

前端（Node 22）：

```bash
cd web && npm ci
npm run dev        # 管理端 http://localhost:5173，客户视图 http://localhost:5173/c/；/api 代理到 127.0.0.1:8000
npm run build      # 类型检查 + 生产构建，产物在 web/dist（由 Nginx 托管）
```

改了后端接口后重新生成前端类型（CI 会检查是否最新）：

```bash
.venv/bin/python scripts/export_openapi.py web/openapi.json && (cd web && npm run gen:api)
```

想要有数据可看：`.venv/bin/python scripts/seed_demo.py --password '<owner 密码>'` 造两个客户、三周 Mock 检测数据（只在非生产、Mock 数据源下可用），会打印 owner 的登录邮箱与 MFA 密钥。

## 检查与测试

```bash
.venv/bin/ruff check . && .venv/bin/ruff format --check .
.venv/bin/python scripts/check_code_rules.py     # 架构纪律
.venv/bin/python scripts/check_doc_sql_sync.py   # 迁移与《数据库设计》一致
.venv/bin/python scripts/check_doc_prompt_sync.py   # prompt 基线与《Prompt 设计规范》一致
.venv/bin/python scripts/check_client_bundle.py  # 先 npm run build：客户入口的包里没有系统名与管理端接口路径
TEST_PG_ADMIN_URL=postgresql+psycopg://postgres:密码@127.0.0.1:5432/postgres .venv/bin/pytest
```

测试会新建 `geo_test` 库并迁移到 head，应用以 `geo_app` 身份连接，与生产一致。CI 跑同样的步骤（`.github/workflows/ci.yml`）。

部署前钩子：`python scripts/idor_test.py`（权限自检 + 越权测试，失败即中止发布）。
