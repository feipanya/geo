"""依赖锁定检查（I-08，《开发执行方案》§6 M7 第 1 批）。CI 的测试任务装完依赖后跑。

requirements.txt 只写直接依赖；constraints.txt 锁住全部依赖（含间接依赖）的精确版本。requirements.txt 开头的
`-c constraints.txt` 让任何 `pip install -r requirements*.txt` 都自动带上它——CI、服务器、新人都不用记得加 `-c`。

检查：
- requirements.txt 里有 `-c constraints.txt` 这一行
- constraints.txt 每行都是 `名称==版本`、没有重复；requirements 里直接依赖的版本与它一致
- 按已装包的元数据展开依赖关系，在当前环境与服务器环境（Linux aarch64、CPython 3.12）下分别求出要装的包：
  要装的都锁了，锁了的都有包要装（删依赖后留下的旧行要清掉）
- `--wheels`：查 PyPI 的版本信息（不下载包），每个锁定版本都有服务器能装的预编译 wheel

用法：
  python scripts/check_constraints.py             # 检查
  python scripts/check_constraints.py --wheels    # 另外核对 aarch64 预编译 wheel（要能访问 pypi.org）
  python scripts/check_constraints.py --update    # 按当前虚拟环境重新生成 constraints.txt（升级流程见《运维手册》§4.4）
"""

import argparse
import sys
from concurrent.futures import ThreadPoolExecutor
from importlib.metadata import Distribution, distributions
from pathlib import Path

import httpx
from packaging.requirements import InvalidRequirement, Requirement
from packaging.tags import Tag, compatible_tags, cpython_tags
from packaging.utils import InvalidWheelFilename, canonicalize_name, parse_wheel_filename

ROOT = Path(__file__).resolve().parents[1]
CONSTRAINT_LINE = "-c constraints.txt"
# 服务器环境（《部署与运维方案》§1：Ampere A1，aarch64；Python 版本与 CI 一致）。环境标记按它求值
TARGET_ENV = {
    "implementation_name": "cpython",
    "implementation_version": "3.12.0",
    "os_name": "posix",
    "platform_machine": "aarch64",
    "platform_python_implementation": "CPython",
    "platform_release": "",
    "platform_system": "Linux",
    "platform_version": "",
    "python_full_version": "3.12.0",
    "python_version": "3.12",
    "sys_platform": "linux",
}
DEFAULT_GLIBC = (2, 28)  # Oracle Linux 8、Ubuntu 20.04 起都满足
HEADER = """\
# 全部依赖（含间接依赖）的精确版本（《开发执行方案》§6 M7 第 1 批）。requirements.txt 开头的
# `-c constraints.txt` 让任何 `pip install -r requirements*.txt` 都自动带上它。
# 不要手改：升级流程见《运维手册》§4.4，改完用 `python scripts/check_constraints.py --update` 重新生成，
# `--wheels` 核对服务器（aarch64）都有预编译 wheel。
"""


def read_requirements(path: Path) -> tuple[list[Requirement], list[str], list[str]]:
    """展开 `-r`，返回（直接依赖、`-c` 引用、问题）。"""
    reqs: list[Requirement] = []
    includes: list[str] = []
    problems: list[str] = []
    for n, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("-r "):
            sub, sub_includes, sub_problems = read_requirements(path.parent / line[3:].strip())
            reqs += sub
            includes += sub_includes
            problems += sub_problems
        elif line.startswith("-c "):
            includes.append(line)
        else:
            try:
                req = Requirement(line)
            except InvalidRequirement as exc:
                problems.append(f"{path.name}:{n} 写法不对：{exc}")
                continue
            if len(req.specifier) != 1 or next(iter(req.specifier)).operator != "==":
                problems.append(f"{path.name}:{n} {req.name} 没有用 == 锁定版本")
            reqs.append(req)
    return reqs, includes, problems


def read_constraints(path: Path) -> tuple[dict[str, str], list[str]]:
    pins: dict[str, str] = {}
    problems: list[str] = []
    for n, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        try:
            req = Requirement(line)
        except InvalidRequirement as exc:
            problems.append(f"{path.name}:{n} 写法不对：{exc}")
            continue
        spec = list(req.specifier)
        if req.extras or req.marker or len(spec) != 1 or spec[0].operator != "==":
            problems.append(f"{path.name}:{n} 只能写「名称==版本」：{line}")
            continue
        name = canonicalize_name(req.name)
        if name in pins:
            problems.append(f"{path.name}:{n} {req.name} 重复")
        pins[name] = spec[0].version
    return pins, problems


def pinned_version(req: Requirement) -> str | None:
    spec = list(req.specifier)
    return spec[0].version if len(spec) == 1 and spec[0].operator == "==" else None


def installed() -> dict[str, Distribution]:
    return {canonicalize_name(d.metadata["Name"]): d for d in distributions()}


def needed(
    roots: list[Requirement], dists: dict[str, Distribution], env: dict[str, str] | None
) -> tuple[set[str], set[str]]:
    """按已装包的元数据展开依赖。env 为 None 时按当前环境求值环境标记。返回（要装的包、要装但本机没装的包）。"""
    seen: set[tuple[str, frozenset[str]]] = set()
    names: set[str] = set()
    missing: set[str] = set()
    todo = [(canonicalize_name(r.name), frozenset(r.extras)) for r in roots if applies(r, env, frozenset())]
    while todo:
        name, extras = todo.pop()
        if (name, extras) in seen:
            continue
        seen.add((name, extras))
        names.add(name)
        dist = dists.get(name)
        if dist is None:
            missing.add(name)
            continue
        for spec in dist.requires or []:
            req = Requirement(spec)
            if applies(req, env, extras):
                todo.append((canonicalize_name(req.name), frozenset(req.extras)))
    return names, missing


def applies(req: Requirement, env: dict[str, str] | None, extras: frozenset[str]) -> bool:
    if req.marker is None:
        return True
    return any(req.marker.evaluate({**(env or {}), "extra": e}) for e in (extras or {""}))


def check(root: Path, dists: dict[str, Distribution]) -> tuple[list[str], list[str]]:
    """返回（问题、提醒）。"""
    reqs, _, problems = read_requirements(root / "requirements-dev.txt")
    _, top_includes, _ = read_requirements(root / "requirements.txt")
    if CONSTRAINT_LINE not in top_includes:
        problems.append(f"requirements.txt 里没有「{CONSTRAINT_LINE}」：pip install 不会带上锁定")
    pins, constraint_problems = read_constraints(root / "constraints.txt")
    problems += constraint_problems
    for req in reqs:
        name, version = canonicalize_name(req.name), pinned_version(req)
        if name not in pins:
            problems.append(f"{req.name} 是直接依赖，constraints.txt 里没有")
        elif version and pins[name] != version:
            problems.append(f"{req.name}：requirements 写 {version}，constraints.txt 写 {pins[name]}")
    here, here_missing = needed(reqs, dists, None)
    target, target_missing = needed(reqs, dists, TARGET_ENV)
    for name in sorted((here | target) - pins.keys()):
        where = "服务器（aarch64、3.12）" if name not in here else "当前环境"
        problems.append(f"{name} 在{where}要装，constraints.txt 里没锁")
    for name in sorted(pins.keys() - here - target):
        problems.append(f"constraints.txt 里的 {name} 没有包需要它（删依赖后留下的旧行？）")
    problems += [f"{name} 没装：先 pip install -r requirements-dev.txt" for name in sorted(here_missing)]
    warnings = [
        f"{name} 只在服务器上要装，本机读不到它的依赖：它的依赖是否都锁了，要在服务器上装好后再检查一次"
        for name in sorted(target_missing - here_missing)
    ]
    return problems, warnings


def supported_tags(glibc: tuple[int, int]) -> set[Tag]:
    platforms = [f"manylinux_2_{minor}_aarch64" for minor in range(glibc[1], 16, -1)] + ["manylinux2014_aarch64"]
    return set(cpython_tags((3, 12), abis=["cp312"], platforms=platforms)) | set(
        compatible_tags((3, 12), "cp312", platforms)
    )


def wheel_ok(filename: str, tags: set[Tag]) -> bool:
    try:
        _, _, _, wheel_tags = parse_wheel_filename(filename)
    except InvalidWheelFilename:
        return False  # 源码包或别的格式
    return not wheel_tags.isdisjoint(tags)


def pypi_files(client: httpx.Client, name: str, version: str) -> list[str]:
    resp = client.get(f"https://pypi.org/pypi/{name}/{version}/json")
    resp.raise_for_status()
    return [f["filename"] for f in resp.json()["urls"]]


def check_wheels(pins: dict[str, str], glibc: tuple[int, int]) -> list[str]:
    tags = supported_tags(glibc)
    with httpx.Client(timeout=20) as client, ThreadPoolExecutor(8) as pool:
        files = dict(zip(pins, pool.map(lambda kv: pypi_files(client, *kv), pins.items()), strict=True))
    return [
        f"{name}=={pins[name]} 没有 aarch64（glibc ≤ 2.{glibc[1]}）可用的预编译 wheel：{', '.join(names) or '无文件'}"
        for name, names in sorted(files.items())
        if not any(wheel_ok(f, tags) for f in names)
    ]


def update(root: Path, dists: dict[str, Distribution]) -> int:
    """当前环境与服务器环境要装的包都写进去：只在服务器上要装的包本机也得装着，才知道锁哪个版本。"""
    reqs, _, problems = read_requirements(root / "requirements-dev.txt")
    here, here_missing = needed(reqs, dists, None)
    target, target_missing = needed(reqs, dists, TARGET_ENV)
    problems += [f"{n} 没装：先 pip install -r requirements-dev.txt" for n in sorted(here_missing)]
    problems += [f"{n} 只在服务器上要装，本机没装、不知道锁哪个版本：手动 pip install 后再生成" for n in
                 sorted(target_missing - here_missing)]  # fmt: skip
    if problems:
        print("\n".join(problems))
        return 1
    names = here | target
    lines = sorted((f"{dists[n].metadata['Name']}=={dists[n].version}" for n in names), key=str.lower)
    (root / "constraints.txt").write_text(HEADER + "\n".join(lines) + "\n", encoding="utf-8")
    print(f"constraints.txt：{len(lines)} 个包")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--update", action="store_true", help="按当前虚拟环境重新生成 constraints.txt")
    parser.add_argument("--wheels", action="store_true", help="另外查 PyPI，核对 aarch64 预编译 wheel")
    parser.add_argument("--glibc", default="2.28", help="服务器的 glibc 版本（ldd --version），默认 2.28")
    args = parser.parse_args(argv)
    dists = installed()
    if args.update:
        return update(ROOT, dists)
    problems, warnings = check(ROOT, dists)
    for w in warnings:
        print(f"提醒：{w}")
    pins, _ = read_constraints(ROOT / "constraints.txt")
    if args.wheels and not problems:
        major, minor = (int(x) for x in args.glibc.split("."))
        problems += check_wheels(pins, (major, minor))
    if problems:
        print("依赖锁定检查失败：\n" + "\n".join(f"  - {p}" for p in problems))
        return 1
    extra = "，服务器都有预编译 wheel" if args.wheels else ""
    print(f"依赖锁定一致（{len(pins)} 个包{extra}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
