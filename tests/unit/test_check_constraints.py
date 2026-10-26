"""依赖锁定检查（M7 第 1 批）：scripts/check_constraints.py 的各项检查与 wheel 判定。"""

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("check_constraints", ROOT / "scripts" / "check_constraints.py")
cc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cc)


class FakeDist:
    def __init__(self, name: str, version: str, requires: tuple[str, ...] = ()) -> None:
        self.metadata = {"Name": name}
        self.version = version
        self.requires = list(requires)


DISTS = {
    "fastapi": FakeDist("fastapi", "1.0", ("starlette>=1", "uvloop; platform_machine == 'aarch64'")),
    "starlette": FakeDist("starlette", "2.0", ("anyio",)),
    "anyio": FakeDist("anyio", "4.0"),
    "uvloop": FakeDist("uvloop", "0.2"),
    "celery": FakeDist("celery", "5.0", ('redis>=5; extra == "redis"',)),
    "redis": FakeDist("redis", "6.0"),
    "pytest": FakeDist("pytest", "9.0"),
    "unrelated": FakeDist("unrelated", "1.0"),  # 开发时顺手装的，不该进锁定
}
GOOD_CONSTRAINTS = "# 文件头\n" + "".join(
    f"{n}=={v}\n" for n, v in [("anyio", "4.0"), ("celery", "5.0"), ("fastapi", "1.0"), ("pytest", "9.0"),
                                ("redis", "6.0"), ("starlette", "2.0"), ("uvloop", "0.2")]
)  # fmt: skip


def make_root(tmp_path: Path, *, req: str | None = None, constraints: str = GOOD_CONSTRAINTS) -> Path:
    (tmp_path / "requirements.txt").write_text(
        req if req is not None else "# 运行时依赖\n-c constraints.txt\nfastapi==1.0\ncelery[redis]==5.0\n",
        encoding="utf-8",
    )
    (tmp_path / "requirements-dev.txt").write_text("-r requirements.txt\npytest==9.0\n", encoding="utf-8")
    (tmp_path / "constraints.txt").write_text(constraints, encoding="utf-8")
    return tmp_path


def test_consistent_lock_passes(tmp_path: Path) -> None:
    assert cc.check(make_root(tmp_path), DISTS) == ([], [])


def test_requirements_must_include_constraints(tmp_path: Path) -> None:
    problems, _ = cc.check(make_root(tmp_path, req="fastapi==1.0\ncelery[redis]==5.0\n"), DISTS)
    assert any("-c constraints.txt" in p for p in problems)


def test_direct_pin_must_match(tmp_path: Path) -> None:
    root = make_root(tmp_path, constraints=GOOD_CONSTRAINTS.replace("fastapi==1.0", "fastapi==0.9"))
    problems, _ = cc.check(root, DISTS)
    assert any("fastapi：requirements 写 1.0，constraints.txt 写 0.9" in p for p in problems)


def test_direct_dependency_must_use_exact_pin(tmp_path: Path) -> None:
    root = make_root(tmp_path, req="-c constraints.txt\nfastapi>=1.0\ncelery[redis]==5.0\n")
    problems, _ = cc.check(root, DISTS)
    assert any("fastapi 没有用 == 锁定版本" in p for p in problems)


def test_transitive_dependency_must_be_locked(tmp_path: Path) -> None:
    problems, _ = cc.check(make_root(tmp_path, constraints=GOOD_CONSTRAINTS.replace("anyio==4.0\n", "")), DISTS)
    assert any("anyio 在当前环境要装" in p for p in problems)


def test_server_only_dependency_must_be_locked(tmp_path: Path) -> None:
    # uvloop 只在 aarch64 上要装：本机（x86_64 等）展开不到它，按服务器环境展开才发现漏锁
    problems, _ = cc.check(make_root(tmp_path, constraints=GOOD_CONSTRAINTS.replace("uvloop==0.2\n", "")), DISTS)
    assert any("uvloop 在服务器（aarch64、3.12）要装" in p for p in problems)


def test_extra_dependency_is_followed(tmp_path: Path) -> None:
    problems, _ = cc.check(make_root(tmp_path, constraints=GOOD_CONSTRAINTS.replace("redis==6.0\n", "")), DISTS)
    assert any("redis 在" in p for p in problems)


def test_stale_constraint_rejected(tmp_path: Path) -> None:
    problems, _ = cc.check(make_root(tmp_path, constraints=GOOD_CONSTRAINTS + "oldlib==1.0\n"), DISTS)
    assert any("oldlib 没有包需要它" in p for p in problems)


@pytest.mark.parametrize(
    ("line", "expected"),
    [("anyio==4.0", "重复"), ("oldlib>=1.0", "只能写"), ("oldlib[x]==1.0", "只能写"), ("==1.0", "写法不对")],
)
def test_constraint_line_format(tmp_path: Path, line: str, expected: str) -> None:
    problems, _ = cc.check(make_root(tmp_path, constraints=GOOD_CONSTRAINTS + line + "\n"), DISTS)
    assert any(expected in p for p in problems)


def test_server_only_package_not_installed_is_warned(tmp_path: Path) -> None:
    dists = {k: v for k, v in DISTS.items() if k != "uvloop"}
    problems, warnings = cc.check(make_root(tmp_path), dists)
    assert problems == []
    assert any("uvloop 只在服务器上要装" in w for w in warnings)


@pytest.mark.parametrize(
    ("filename", "ok"),
    [
        ("lxml-6.1.3-cp312-cp312-manylinux2014_aarch64.manylinux_2_17_aarch64.whl", True),
        ("gevent-26.9.0-cp312-cp312-manylinux_2_28_aarch64.whl", True),
        ("cryptography-50.0.2-cp311-abi3-manylinux_2_28_aarch64.whl", True),
        ("six-1.17.0-py2.py3-none-any.whl", True),
        ("newlib-1.0-cp312-cp312-manylinux_2_34_aarch64.whl", False),  # glibc 要求高于服务器
        ("lxml-6.1.3-cp312-cp312-manylinux_2_28_x86_64.whl", False),
        ("lxml-6.1.3-cp313-cp313-manylinux_2_28_aarch64.whl", False),  # Python 版本不对
        ("lxml-6.1.3-cp312-cp312-musllinux_1_2_aarch64.whl", False),
        ("crcmod-1.7.tar.gz", False),  # 只有源码包：服务器上要现场编译
    ],
)
def test_wheel_ok(filename: str, ok: bool) -> None:
    assert cc.wheel_ok(filename, cc.supported_tags((2, 28))) is ok


def test_glibc_can_be_relaxed() -> None:
    assert cc.wheel_ok("newlib-1.0-cp312-cp312-manylinux_2_34_aarch64.whl", cc.supported_tags((2, 35)))


def test_update_writes_closure_only(tmp_path: Path) -> None:
    root = make_root(tmp_path, constraints="")
    assert cc.update(root, DISTS) == 0
    text = (root / "constraints.txt").read_text(encoding="utf-8")
    assert text.startswith(cc.HEADER)
    assert "unrelated" not in text
    assert cc.check(root, DISTS) == ([], [])
