"""部署前钩子：权限自检 + 越权测试（A-10，《运维手册》§4.1）。任一失败即中止发布。

在一个独立的测试库（geo_test）里迁移到 head 后运行，不读写生产库的数据；测试不读项目根目录的 .env。
需要环境变量 TEST_PG_ADMIN_URL（超级用户连接串，如 postgresql+psycopg://postgres:***@127.0.0.1:5432/postgres）。
部署脚本（deploy/deploy.sh）用与生产同镜像的临时 PostgreSQL 容器提供它：角色是集群级对象，不在生产集群里建测试库。

用法：python scripts/idor_test.py
"""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    return subprocess.call(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "tests/security",
            "tests/integration/test_tenant_isolation.py",
            "tests/integration/test_migrations.py::test_privilege_selfcheck_passes",
        ],
        cwd=ROOT,
    )


if __name__ == "__main__":
    sys.exit(main())
