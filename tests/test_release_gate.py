"""发布门禁测试：tools/check_version.py 与 tools/verify_package.sh。

根因背景（审计发现）：tools/ 长期零覆盖，于是 check_version.py 因为
`VERSION = __version__` 是间接引用、正则只认字面量而永远红着，没人发现，
发布门禁整体不可用。本文件把门禁本身变成被测对象。

两个硬约束：
1. **不依赖真实仓库当前状态**——每个用例用 tmp_path 造最小仓库。
   （否则真实 CHANGELOG 的审计行一改，测试就跟着红/绿。）
2. **失败分支必须走到**——每个必须失败的用例都断言了"具体哪里红"，
   而不是只断言退出码非 0，避免门禁因为别的原因红着却被当成通过。
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parent.parent / "tools"
CHECK_VERSION = TOOLS / "check_version.py"
RELEASE_SH = TOOLS / "release.sh"
VERIFY_PACKAGE = TOOLS / "verify_package.sh"

GOOD_AUDIT = "> 审计：release-gate · 可发布"
BAD_AUDIT = "> 审计：release-gate · 需先修"


# ── 夹具：最小仓库 ─────────────────────────────────────────────────────────


def make_repo(
    root: Path,
    *,
    meta: str | None = "0.1.0",
    main_py: str | None = None,
    changelog_version: str | None = "0.1.0",
    audit_line: str | None = GOOD_AUDIT,
) -> Path:
    """造一个只含三处版本来源的最小仓库。参数传 None 表示"这个文件不写/不写该段"。"""
    root.mkdir(parents=True, exist_ok=True)

    if meta is not None:
        (root / "metadata.yaml").write_text(
            # 插件名必须是 astrbot_plugin_ 前缀：AstrBot 靠这个前缀发现插件目录
            f"name: {PLUGIN_DIR}\nversion: {meta}\n", encoding="utf-8"
        )

    if main_py is None:
        main_py = '__version__ = "0.1.0"\nVERSION = __version__\n'
    if main_py is not False:  # type: ignore[comparison-overlap]
        (root / "main.py").write_text(main_py, encoding="utf-8")

    if changelog_version is not None:
        lines = [
            "# 更新日志",
            "",
            "每个版本段必须有一行审计结论。",
            "",
            f"## [{changelog_version}] - 2026-12-08",
            "",
            "首个版本。",
            "",
            "### 新增",
            "- 某个功能。",
            "",
        ]
        if audit_line is not None:
            lines.extend([audit_line, ""])
        (root / "CHANGELOG.md").write_text("\n".join(lines), encoding="utf-8")

    return root


def copy_tools(repo: Path) -> None:
    """release.sh 用 BASH_SOURCE 定位仓库根，所以必须把工具脚本复制进临时仓库再调用。"""
    (repo / "tools").mkdir(exist_ok=True)
    for name in ("release.sh", "verify_package.sh", "check_test_count.py"):
        shutil.copy2(TOOLS / name, repo / "tools" / name)


def run_check(root: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(CHECK_VERSION), str(root)],
        capture_output=True,
        text=True,
    )


# ── check_version.py：VERSION 解析 ─────────────────────────────────────────


def test_version_literal_passes(tmp_path: Path):
    """main.py 用字面量 → 通过。"""
    root = make_repo(tmp_path, main_py='VERSION = "0.1.0"\n')
    proc = run_check(root)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "0.1.0" in proc.stdout


def test_version_indirect_reference_passes(tmp_path: Path):
    """`VERSION = __version__` + 正确的 __version__ → 通过（这就是本仓库的真实写法）。"""
    root = make_repo(
        tmp_path,
        main_py='__version__ = "0.1.0"\n\n# 注释\nVERSION = __version__\n',
    )
    proc = run_check(root)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    # 必须把"实际解析到的值"说清楚，而不是只说通过
    assert "VERSION = __version__" in proc.stdout
    assert '__version__ = "0.1.0"' in proc.stdout


def test_version_indirect_reference_is_reported_with_value(tmp_path: Path):
    """间接引用时，输出必须给出实际解析到的值与链路（不只报错）。"""
    root = make_repo(tmp_path, meta="9.9.9", main_py='__version__ = "0.1.0"\nVERSION = __version__\n')
    proc = run_check(root)
    assert proc.returncode == 1
    assert "9.9.9" in proc.stdout and "0.1.0" in proc.stdout
    assert "版本不一致" in proc.stdout


def test_version_fallback_to_dunder_when_no_version(tmp_path: Path):
    """没有 VERSION 时回落 __version__（要求里明确允许的第二口径）。"""
    root = make_repo(tmp_path, main_py='__version__ = "0.1.0"\n')
    proc = run_check(root)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "回落" in proc.stdout


def test_version_mismatch_between_meta_and_main_is_red(tmp_path: Path):
    """两处版本不一致 → 红。"""
    root = make_repo(tmp_path, meta="0.2.0", main_py='VERSION = "0.1.0"\n')
    proc = run_check(root)
    assert proc.returncode == 1
    assert "版本不一致" in proc.stdout


def test_version_mismatch_between_version_and_dunder_is_red(tmp_path: Path):
    """main.py 内部 VERSION 与 __version__ 互相矛盾 → 红，且不猜哪个对。"""
    root = make_repo(tmp_path, main_py='__version__ = "0.1.0"\nVERSION = "0.2.0"\n')
    proc = run_check(root)
    assert proc.returncode == 1
    assert "内部版本号不一致" in proc.stdout


def test_version_missing_everywhere_is_red(tmp_path: Path):
    """main.py 里两处都没有 → 红。"""
    root = make_repo(tmp_path, main_py='PLUGIN_NAME = "demo"\n')
    proc = run_check(root)
    assert proc.returncode == 1
    assert "找不到 VERSION" in proc.stdout


def test_version_indirect_chain_broken_is_red(tmp_path: Path):
    """间接引用的链条断了（引用了一个不存在的名字）→ 红，不许猜。"""
    root = make_repo(tmp_path, main_py="VERSION = _UNKNOWN_VERSION\n")
    proc = run_check(root)
    assert proc.returncode == 1
    assert "_UNKNOWN_VERSION" in proc.stdout


def test_version_odd_format_is_red(tmp_path: Path):
    """版本号格式怪（不是 X.Y.Z）→ fail-closed 红。"""
    root = make_repo(tmp_path, meta="1.0", main_py='VERSION = "1.0"\n', changelog_version="1.0.0")
    proc = run_check(root)
    assert proc.returncode == 1
    assert "格式非法" in proc.stdout


def test_missing_metadata_is_red(tmp_path: Path):
    """metadata.yaml 缺失 → 红（不看懂就不给过）。"""
    root = make_repo(tmp_path, meta=None)
    proc = run_check(root)
    assert proc.returncode == 1
    assert "metadata.yaml 不存在" in proc.stdout


def test_usage_error_returns_2(tmp_path: Path):
    """用法错误 → 2，与"版本不一致"的 1 区分开。"""
    proc = subprocess.run(
        [sys.executable, str(CHECK_VERSION)], capture_output=True, text=True
    )
    assert proc.returncode == 2


# ── check_version.py：CHANGELOG 审计行 ─────────────────────────────────────


def test_audit_needs_fix_is_red(tmp_path: Path):
    """审计结论「需先修」→ 红（这是正确行为，必须保留）。"""
    root = make_repo(tmp_path, audit_line=BAD_AUDIT)
    proc = run_check(root)
    assert proc.returncode == 1
    assert "需先修" in proc.stdout


def test_audit_releasable_is_green(tmp_path: Path):
    """审计结论「可发布」→ 绿。"""
    root = make_repo(tmp_path, audit_line=GOOD_AUDIT)
    proc = run_check(root)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_audit_line_missing_is_red(tmp_path: Path):
    """完全没有审计行 → 红。"""
    root = make_repo(tmp_path, audit_line=None)
    proc = run_check(root)
    assert proc.returncode == 1
    assert "缺少审计行" in proc.stdout


def test_audit_unknown_conclusion_is_red(tmp_path: Path):
    """审计结论既非「可发布」也非「需先修」→ fail-closed 红。"""
    root = make_repo(tmp_path, audit_line="> 审计：someone · 待定")
    proc = run_check(root)
    assert proc.returncode == 1
    assert "看不懂" in proc.stdout


def test_audit_only_checks_latest_section(tmp_path: Path):
    """审计行只看最新版本段：旧段写「需先修」不影响当前版本。"""
    root = make_repo(tmp_path, audit_line=GOOD_AUDIT)
    changelog = root / "CHANGELOG.md"
    changelog.write_text(
        "# 更新日志\n\n"
        # 日期必须是「不晚于今天」的真实日期：门禁会拦未来日期（规范 §6.3）。
        # 这里用固定过去日期，避免用例随系统时钟过期。
        "## [0.1.1] - 2026-01-02\n\n新版本。\n\n> 审计：release-gate · 可发布\n\n"
        "## [0.1.0] - 2026-12-08\n\n旧版本。\n\n> 审计：old · 需先修\n",
        encoding="utf-8",
    )
    (root / "metadata.yaml").write_text("version: 0.1.1\n", encoding="utf-8")
    (root / "main.py").write_text('VERSION = "0.1.1"\n', encoding="utf-8")
    proc = run_check(root)
    assert proc.returncode == 0, proc.stdout + proc.stderr


# ── verify_package.sh：产物自检 ────────────────────────────────────────────

GOOD_MANIFEST = (
    "main.py",
    "src/commands.py",
    "data/dishes.json",
    "data/gallery.json",
    "metadata.yaml",
)


#: 归档内必须套一层以插件名命名的目录（AstrBot 是 `tar xzf -C data/plugins/`
#: 整体解包，包根直接摊 main.py 会让插件加载不到）。测试造包也要照这个形状来。
PLUGIN_DIR = "astrbot_plugin_demo"


def build_package(
    tmp_path: Path, files: dict[str, str], name: str = "pkg.tgz", plugin_dir: str | None = PLUGIN_DIR
) -> Path:
    """按 {相对路径: 内容} 打一个 tgz，返回路径。

    ``plugin_dir=None`` 可造出「包根直接摊文件」的坏形状，用来证明门禁会拦住它。
    """
    stage = tmp_path / "stage"
    if stage.exists():
        shutil.rmtree(stage)
    inner = stage if plugin_dir is None else stage / plugin_dir
    for rel, content in files.items():
        target = inner / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    archive = tmp_path / name
    if archive.exists():
        archive.unlink()
    with tarfile.open(archive, "w:gz") as tar:
        if plugin_dir is None:
            for child in sorted(stage.iterdir()):
                tar.add(child, arcname=child.name)
        else:
            tar.add(inner, arcname=plugin_dir)
    return archive


def run_verify(archive: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(VERIFY_PACKAGE), str(archive)], capture_output=True, text=True
    )


def test_clean_package_passes(tmp_path: Path):
    """干净产物 → 绿。"""
    files = {rel: "x\n" for rel in GOOD_MANIFEST}
    files["data/dishes.json"] = '{"version": "1", "dishes": []}\n'
    archive = build_package(tmp_path, files)
    proc = run_verify(archive)
    assert proc.returncode == 0, proc.stdout + proc.stderr


@pytest.mark.parametrize(
    "rel",
    [
        "data/cmd_config.json",
        "data/t2i_templates/base.html",
        "data/temp/tool_images/x.png",
        "data/dishes_overlay.json",
        "data/dish_plan.json",
        "src/__pycache__/commands.cpython-312.pyc",
        "src/commands.pyc",
        ".env",
        ".env.local",
        "src/.env.production",
        "tools/release.sh",
        "tests/test_commands.py",
    ],
)
def test_dirty_package_is_rejected(tmp_path: Path, rel: str):
    """含任一禁止项 → 红，且报错里点名该条目（红要红在正确的原因上）。"""
    files = {name: "x\n" for name in GOOD_MANIFEST}
    files[rel] = "PLACEHOLDER\n"
    archive = build_package(tmp_path, files)
    proc = run_verify(archive)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "✗" in proc.stderr
    assert "cmd_config" in proc.stderr or Path(rel).name in proc.stderr or "禁止路径" in proc.stderr


def test_secret_value_is_reported_by_filename_only(tmp_path: Path):
    """含疑似凭据 → 红；报文件名，绝不打印值。"""
    secret = "sk-" + "A1b2C3d4E5f6G7h8I9j0K1l2"
    files = {name: "x\n" for name in GOOD_MANIFEST}
    files["data/dishes.json"] = '{"version": "1", "dishes": []}\n'
    files["README.md"] = f'示例配置：api_key = "{secret}"\n'
    archive = build_package(tmp_path, files)
    proc = run_verify(archive)
    assert proc.returncode == 1
    assert "README.md" in proc.stderr
    assert secret not in proc.stdout and secret not in proc.stderr


def test_package_missing_required_data_is_rejected(tmp_path: Path):
    """缺 data/gallery.json → 红。"""
    files = {name: "x\n" for name in GOOD_MANIFEST if name != "data/gallery.json"}
    archive = build_package(tmp_path, files)
    proc = run_verify(archive)
    assert proc.returncode == 1
    assert "data/gallery.json" in proc.stderr


def test_verify_bad_archive_returns_2(tmp_path: Path):
    """归档不存在/坏包 → 2（无法判断，不给过）。"""
    proc = subprocess.run(
        ["bash", str(VERIFY_PACKAGE), str(tmp_path / "nope.tgz")],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 2


# ── release.sh：端到端（白名单打包 + 自检 + 删产物） ────────────────────────


def test_release_package_only_green_on_clean_repo(tmp_path: Path):
    """最小仓库跑 PACKAGE_ONLY=1：产物生成、自检通过。"""
    repo = make_repo(tmp_path / "repo")
    copy_tools(repo)
    (repo / "data").mkdir()
    (repo / "data" / "dishes.json").write_text('{"version": "1", "dishes": []}\n', encoding="utf-8")
    (repo / "data" / "gallery.json").write_text('{"version": "1", "images": []}\n', encoding="utf-8")
    for rel in ("src", "pages", "assets"):
        (repo / rel).mkdir()
        (repo / rel / "keep.txt").write_text("x\n", encoding="utf-8")
    for rel in ("_conf_schema.json", "menu.md", "README.md", "CHANGELOG.md", "LICENSE"):
        (repo / rel).write_text("x\n", encoding="utf-8")
    # 这些是真实仓库里存在、但绝不该进分发的东西
    (repo / "data" / "cmd_config.json").write_text('{"password": "deadbeefdeadbeef"}\n', encoding="utf-8")
    (repo / "data" / "dish_plan.json").write_text("{}\n", encoding="utf-8")
    (repo / "data" / "dishes_overlay.json").write_text("{}\n", encoding="utf-8")
    (repo / "data" / "t2i_templates").mkdir()
    (repo / "data" / "t2i_templates" / "base.html").write_text("x\n", encoding="utf-8")
    (repo / "data" / "temp").mkdir()
    (repo / "src" / "__pycache__").mkdir()
    (repo / "src" / "__pycache__" / "a.pyc").write_text("x\n", encoding="utf-8")

    out = tmp_path / "pkg.tgz"
    proc = subprocess.run(
        ["bash", str(repo / "tools" / "release.sh")],
        capture_output=True,
        text=True,
        cwd=str(repo),
        env={
            "PATH": "/usr/bin:/bin:/usr/local/bin",
            "PACKAGE_ONLY": "1",
            "OUT": str(out),
            "HOME": str(tmp_path),
        },
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert out.exists()
    names = tarfile.open(out).getnames()
    joined = "\n".join(names)
    for bad in ("cmd_config.json", "dish_plan.json", "dishes_overlay.json",
                "t2i_templates", "temp/", "__pycache__", ".pyc"):
        assert bad not in joined, f"{bad} 不该出现在产物里：{joined}"
    assert "data/dishes.json" in joined
    assert "data/gallery.json" in joined


def test_release_missing_required_path_aborts(tmp_path: Path):
    """必需路径缺失 → 红且不留产物（fail-closed）。"""
    repo = make_repo(tmp_path / "repo")
    copy_tools(repo)
    out = tmp_path / "pkg.tgz"
    proc = subprocess.run(
        ["bash", str(repo / "tools" / "release.sh")],
        capture_output=True,
        text=True,
        cwd=str(repo),
        env={
            "PATH": "/usr/bin:/bin:/usr/local/bin",
            "PACKAGE_ONLY": "1",
            "OUT": str(out),
            "HOME": str(tmp_path),
        },
    )
    assert proc.returncode == 1
    assert "必需路径不存在" in proc.stderr
    assert not out.exists()


# ── 产物权限：0600 的 .py 会 ImportError（一般问题 3） ──────────────────────
#
# 根因：release.sh 用 cp -a，仓库里 main.py 与 6 个 src/*.py 实测都是 -rw-------
# （pages/ 却是 644）。安装用户与运行用户不同时（容器挂载卷/sudo 安装），
# 0600 的 .py 读不到 → 插件 ImportError 装不上。下面三条各管一段：
#   1. verify_package.sh 必须自己认出 0600 的 .py（红在正确原因上）
#   2. 只有 .py 触发，别的文件 0600 不误报（门禁不该变吵）
#   3. release.sh 的产物必须全部 644（端到端，tar 解出来的真实 mode）


def build_package_with_modes(
    tmp_path: Path, files: dict[str, tuple[str, int]], name: str = "perm.tgz"
) -> Path:
    """按 {相对路径: (内容, 八进制权限)} 打 tgz，用于测权限断言。"""
    stage = tmp_path / "stage_perm"
    if stage.exists():
        shutil.rmtree(stage)
    inner = stage / PLUGIN_DIR
    for rel, (content, mode) in files.items():
        target = inner / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        target.chmod(mode)
    archive = tmp_path / name
    if archive.exists():
        archive.unlink()
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(inner, arcname=PLUGIN_DIR)
    return archive


def _perm_files(mode: int) -> dict[str, tuple[str, int]]:
    """干净清单，但 src/commands.py 用指定权限。"""
    base = {rel: ("x\n", 0o644) for rel in GOOD_MANIFEST}
    base["data/dishes.json"] = ('{"version": "1", "dishes": []}\n', 0o644)
    base["src/commands.py"] = ("PLACEHOLDER\n", mode)
    return base


def test_package_0600_py_is_rejected(tmp_path: Path):
    """产物里 src/commands.py 是 0600 → 红，且报错点名该文件（红在正确原因上）。"""
    archive = build_package_with_modes(tmp_path, _perm_files(0o600))
    proc = run_verify(archive)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "src/commands.py" in proc.stderr
    assert "other 不可读" in proc.stderr
    assert "-rw-------" in proc.stderr


def test_package_0700_py_is_rejected(tmp_path: Path):
    """0700 的 .py 同样拦（执行位不解决"别的用户读不到"）。"""
    archive = build_package_with_modes(tmp_path, _perm_files(0o700))
    proc = run_verify(archive)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "-rwx------" in proc.stderr


def test_package_0600_non_py_is_not_flagged(tmp_path: Path):
    """0600 的**非 .py** 文件不该被权限断言拦（否则门禁变吵，会被绕过）。"""
    files = _perm_files(0o644)
    files["data/dishes.json"] = ('{"version": "1", "dishes": []}\n', 0o600)
    files["README.md"] = ("x\n", 0o600)
    archive = build_package_with_modes(tmp_path, files)
    proc = run_verify(archive)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def _build_release_repo(tmp_path: Path) -> Path:
    """造一个能跑 PACKAGE_ONLY=1 的最小仓库（含真实的 .py 文件结构）。"""
    repo = make_repo(tmp_path / "repo")
    copy_tools(repo)
    (repo / "data").mkdir()
    (repo / "data" / "dishes.json").write_text('{"version": "1", "dishes": []}\n', encoding="utf-8")
    (repo / "data" / "gallery.json").write_text('{"version": "1", "images": []}\n', encoding="utf-8")
    for rel in ("src", "pages", "assets", "pages/manage"):
        (repo / rel).mkdir(parents=True, exist_ok=True)
        (repo / rel / "keep.txt").write_text("x\n", encoding="utf-8")
    (repo / "src" / "commands.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "pages" / "manage" / "index.html").write_text("<html></html>\n", encoding="utf-8")
    for rel in ("_conf_schema.json", "menu.md", "README.md", "CHANGELOG.md", "LICENSE"):
        (repo / rel).write_text("x\n", encoding="utf-8")
    return repo


def _release_env(tmp_path: Path, out: Path, **extra: str) -> dict:
    """打包段专用 env（PACKAGE_ONLY=1）。预检用例必须自己去掉 PACKAGE_ONLY——
    预检被设计成"只要不跳过检查就一定要跑"，带着 PACKAGE_ONLY=1 就测不到它。"""
    env = {
        "PATH": "/usr/bin:/bin:/usr/local/bin",
        "PACKAGE_ONLY": "1",
        "OUT": str(out),
        "HOME": str(tmp_path),
    }
    env.update(extra)
    return env


def _full_run_env(tmp_path: Path, out: Path, **extra: str) -> dict:
    """不跳过任何段（除显式要求跳过的），用于测"预检通过后门禁怎么红"。"""
    env = {
        "PATH": "/usr/bin:/bin:/usr/local/bin",
        "OUT": str(out),
        "HOME": str(tmp_path),
        "PYTHON": sys.executable,
        "SKIP_TESTS": "1",
        "SKIP_PUSH_CHECK": "1",
        # 本 helper 故意同时跳过 1/6 与 4/6，为的是走到下游门禁去测「红在哪」。
        # release.sh 会拒绝「两个 SKIP 同时出现」的组合（防人手绕过全部门禁），
        # 所以这里显式声明意图。
        "ALLOW_ALL_SKIPS": "1",
    }
    env.update(extra)
    return env


def test_release_output_py_is_644(tmp_path: Path):
    """端到端：仓库里 0600 的 .py，产物里必须变成 -rw-r--r--。

    这是本用例存在的理由——直接读 tar 里每个成员的 mode，不看脚本输出。
    """
    repo = _build_release_repo(tmp_path)
    # 造出仓库侧的真实形态：main.py 与 src/*.py 都是 0600
    (repo / "main.py").chmod(0o600)
    (repo / "src" / "commands.py").chmod(0o600)

    out = tmp_path / "pkg.tgz"
    proc = subprocess.run(
        ["bash", str(repo / "tools" / "release.sh")],
        capture_output=True,
        text=True,
        cwd=str(repo),
        env=_release_env(tmp_path, out),
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert out.exists()

    py_modes: dict[str, int] = {}
    dir_modes: dict[str, int] = {}
    with tarfile.open(out) as tar:
        for m in tar.getmembers():
            if m.isdir():
                dir_modes[m.name] = m.mode
            elif m.name.endswith(".py"):
                py_modes[m.name] = m.mode

    assert py_modes, "产物里应当有 .py，否则这个用例没有意义"
    bad = {n: oct(m) for n, m in py_modes.items() if m != 0o644}
    assert not bad, f"产物里的 .py 必须全部 644，实测异常：{bad}"
    bad_dirs = {n: oct(m) for n, m in dir_modes.items() if m != 0o755}
    assert not bad_dirs, f"产物里的目录必须全部 755，实测异常：{bad_dirs}"


def test_release_output_py_passes_verify_package(tmp_path: Path):
    """端到端闭环：release.sh 的产物必须能过 verify_package.sh（含权限断言）。"""
    repo = _build_release_repo(tmp_path)
    (repo / "main.py").chmod(0o600)
    (repo / "src" / "commands.py").chmod(0o600)

    out = tmp_path / "pkg.tgz"
    proc = subprocess.run(
        ["bash", str(repo / "tools" / "release.sh")],
        capture_output=True,
        text=True,
        cwd=str(repo),
        env=_release_env(tmp_path, out),
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    # release.sh 的 5.5 段必须在产物上真的跑过权限断言（不是只有独立调用时才跑）
    assert "权限断言：" in proc.stdout, proc.stdout
    # 5.5 自检段已经在 release.sh 里跑过，这里再独立跑一次（防两段脱钩）
    verify = subprocess.run(
        ["bash", str(VERIFY_PACKAGE), str(out)], capture_output=True, text=True
    )
    assert verify.returncode == 0, verify.stdout + verify.stderr
    assert "权限断言：" in verify.stdout, verify.stdout


# ── 环境预检：pytest 不可用 → 2（环境问题）而不是 1（门禁问题） ────────────
#
# 根因：PYTHON 默认 python3，pytest 只装在 venv 里。裸跑会在第 1 步以
# 「No module named pytest」中止，退出码看起来像门禁不通过，属环境陷阱。
# 两种失败必须区分：2 = 环境没准备好（没执行任何检查），1 = 检查不通过。


def test_release_without_pytest_exits_2_with_clear_hint(tmp_path: Path):
    """给一个没装 pytest 的解释器 → exit 2，且提示怎么设置 PYTHON，且不产生产物。"""
    repo = _build_release_repo(tmp_path)
    out = tmp_path / "pkg.tgz"
    # sys.executable 一定有 pytest（本测试就跑在它下面）；用 bash 自身当"假解释器"，
    # 它执行 `-m pytest --version` 会失败，等价于"这个 python 没装 pytest"。
    proc = subprocess.run(
        ["bash", str(repo / "tools" / "release.sh")],
        capture_output=True,
        text=True,
        cwd=str(repo),
        env=_full_run_env(tmp_path, out, PYTHON="/bin/bash"),
    )
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "PYTHON=" in proc.stderr
    assert "pytest" in proc.stderr
    assert "不是门禁不通过" in proc.stderr
    # 环境预检不过 → 必须一条检查都没跑，也不许留产物
    assert "1/6 全量用例" not in proc.stdout
    assert not out.exists()


def test_release_with_nonexistent_python_exits_2(tmp_path: Path):
    """解释器路径不存在 → 也走 2，提示同样是"设 PYTHON"而不是"门禁红"。"""
    repo = _build_release_repo(tmp_path)
    out = tmp_path / "pkg.tgz"
    proc = subprocess.run(
        ["bash", str(repo / "tools" / "release.sh")],
        capture_output=True,
        text=True,
        cwd=str(repo),
        env=_full_run_env(tmp_path, out, PYTHON=str(tmp_path / "no-such-python")),
    )
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "解释器不可用" in proc.stderr
    assert "PYTHON=" in proc.stderr
    assert not out.exists()


def test_release_preflight_passes_but_gate_still_exits_1(tmp_path: Path):
    """预检通过后门禁红 → 1（证明 2 与 1 真的分开了，不是"全都 2"）。

    仓库缺 data/dishes.json，且不跳过任何检查，所以会走到门禁段。
    """
    repo = make_repo(tmp_path / "repo")
    copy_tools(repo)
    # 2/6 与 3/6 要能过，才能走到 5/6 的缺件判断（否则红在别的原因上，测不到 1 vs 2）
    for name in (
        "check_no_cross_plugin_imports.py",
        "check_version.py",
        "check_test_count.py",
    ):
        shutil.copy2(TOOLS / name, repo / "tools" / name)
    out = tmp_path / "pkg.tgz"
    proc = subprocess.run(
        ["bash", str(repo / "tools" / "release.sh")],
        capture_output=True,
        text=True,
        cwd=str(repo),
        env=_full_run_env(tmp_path, out),
    )
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "环境预检" in proc.stdout
    assert "必需路径不存在" in proc.stderr
    assert not out.exists()


# ---------------------------------------------------------------------------
# 第三轮复审回归：结论词元解析（假绿 / 假红）与「取最后一个审计段」
#
# 这三个用例在旧实现上必须红：旧实现取第一个审计段、且用子串包含判结论。
# ---------------------------------------------------------------------------


def test_gate_uses_last_audit_block_not_first(tmp_path: Path):
    """把新结论追加在旧结论后面时，必须看新的那段，不能被旧「可发布」盖住。

    夹具的**关键**：两段审计之间用**空行**分隔，不是「>」空引用行。
    旧实现把从最后一个「> 审计：」起、连续的「>」行拼成一段；而「>」空引用行
    本身以「>」开头，于是旧实现会把两段拼成一段、结论取到末段「需先修」——
    也就是说「> 空引用行」这个写法下**旧实现也通过**，等于没覆盖（audit-4 实测）。
    换成空行分隔后，旧实现的 break 落在空行上，只看得到第一段「可发布」→ 假绿 exit=0。
    """
    root = make_repo(
        tmp_path,
        audit_line=(
            "> 审计：第一轮 · 可发布\n"
            "\n"
            "> 审计：第三轮（本次改动后）· 需先修（还有必修项）"
        ),
    )
    proc = run_check(root)
    assert proc.returncode == 1, f"旧「可发布」不应把新「需先修」盖住：\n{proc.stdout}"
    assert "需先修" in proc.stdout
    # 红要红在「取到了第二段」，而不是红在「看不懂」之类的别的原因上
    assert "看不懂" not in proc.stdout


def test_gate_last_audit_block_survives_blank_line_separator(tmp_path: Path):
    """对照：空行分隔但**第二段是「可发布」**→ 绿。

    没有这条，上面那条只证明「有第二段就红」，证明不了「取的是最后一段」。
    """
    root = make_repo(
        tmp_path,
        audit_line=(
            "> 审计：第一轮 · 需先修（当时还有必修项）\n"
            "\n"
            "> 审计：第三轮（本次改动后）· 可发布（全部真修复）"
        ),
    )
    proc = run_check(root)
    assert proc.returncode == 0, f"最后一段是「可发布」，不应被旧「需先修」盖住：\n{proc.stdout}"


def test_gate_conclusion_token_with_dots_in_parenthetical_is_green(tmp_path: Path):
    """结论「可发布」后面的括号补充里再出现「·」，不得被判「看不懂」。"""
    root = make_repo(
        tmp_path,
        audit_line="> 审计：audit-4 · 可发布（4 项严重 · 4 项一般均真修复）",
    )
    proc = run_check(root)
    assert proc.returncode == 0, f"括号里的「·」不该把结论词元切错：\n{proc.stdout}"


def test_gate_conclusion_token_with_dots_in_review_list_is_green(tmp_path: Path):
    """结论「可发布」+ 复核项清单（A · B · C）→ 绿。"""
    root = make_repo(
        tmp_path,
        audit_line="> 审计：audit-4 · 可发布（复核项：A · B · C 均通过）",
    )
    proc = run_check(root)
    assert proc.returncode == 0, f"复核项清单里的「·」不该把结论词元切错：\n{proc.stdout}"


def test_gate_conclusion_token_with_multiple_dots_is_green(tmp_path: Path):
    """结论「可发布」+ 括号里连写多个「·」（含第三轮 · 复审结论 · 已闭环）→ 绿。"""
    root = make_repo(
        tmp_path,
        audit_line="> 审计：audit-4 · 可发布（含第三轮 · 复审结论 · 已闭环）",
    )
    proc = run_check(root)
    assert proc.returncode == 0, f"括号里的多个「·」不该把结论词元切错：\n{proc.stdout}"


def test_gate_verdict_token_is_needs_fix_is_red(tmp_path: Path):
    """真的需先修（且不让「可发布」出现在正文里混淆）→ 红。

    与 test_gate_conclusion_mentioning_other_word_is_not_false_red 互为反面：
    那一条证明「正文提到需先修不判红」，这一条证明「结论真是需先修就判红」。
    """
    root = make_repo(tmp_path, audit_line="> 审计：audit-4 · 需先修（还有 2 项一般未修）")
    proc = run_check(root)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "需先修" in proc.stdout
    assert "看不懂" not in proc.stdout


def test_gate_conclusion_mentioning_other_word_is_not_false_red(tmp_path: Path):
    """结论词元是「可发布」，正文提到「需先修」二字不得被判红。"""
    root = make_repo(
        tmp_path,
        audit_line="> 审计：audit-3 · 可发布（前几轮问题已全部真修复，本轮无「需先修」项）",
    )
    proc = run_check(root)
    assert proc.returncode == 0, f"结论词元是「可发布」，不应因正文提到而判红：\n{proc.stdout}"


def test_gate_handles_multiline_audit_block(tmp_path: Path):
    """折行审计行（结论落在续行）必须能解析——第二轮踩过这个坑。"""
    root = make_repo(
        tmp_path,
        audit_line="> 审计：第一轮已完成（若干问题已修复）。\n> 第三轮复审 · 可发布",
    )
    proc = run_check(root)
    assert proc.returncode == 0, f"折行审计行应能解析出「可发布」：\n{proc.stdout}"


def test_package_0400_py_is_rejected(tmp_path: Path):
    """0400 的 .py 同样装不上（安装用户≠运行用户时读不到），必须拦住。

    第三轮复审抓到旧实现只枚举 600/700，0400 会漏放。
    """
    archive = build_package_with_modes(tmp_path, _perm_files(0o400))
    proc = run_verify(archive)
    assert proc.returncode == 1, f"0400 必须被拦：\n{proc.stdout}{proc.stderr}"
    assert "src/commands.py" in proc.stderr
    assert "-r--------" in proc.stderr


def test_package_0644_py_passes(tmp_path: Path):
    """644 是正确形态，必须通过（避免把门禁做成一律红）。"""
    archive = build_package_with_modes(tmp_path, _perm_files(0o644))
    proc = run_verify(archive)
    assert proc.returncode == 0, proc.stdout + proc.stderr


# ── 权限断言的**成功文案**必须与断言口径一致（audit-4 必修 3）───────────────
#
# 根因：断言早已从「枚举 600/700」改成 `! -perm -o=r`（0400/0500/0640 也红），
# 但成功路径还在打印「均非 0600/0700」/「无 0600/0700 的 .py」。文案与断言不符本身
# 就是误导：读者会以为 0400 能过。下面两条锁住文案口径。


def test_verify_success_banner_says_other_readable_not_0600(tmp_path: Path):
    """干净产物的成功文案必须说「other 可读」，不得再出现 0600/0700 的旧口径。"""
    files = {rel: "x\n" for rel in GOOD_MANIFEST}
    files["data/dishes.json"] = '{"version": "1", "dishes": []}\n'
    archive = build_package(tmp_path, files)
    proc = run_verify(archive)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    combined = proc.stdout + proc.stderr
    assert "other 可读" in combined, combined
    assert "0600/0700" not in combined, f"成功文案仍在用旧口径（枚举 600/700）：\n{combined}"
    assert "0700 的 .py" not in combined, f"成功文案仍在用旧口径：\n{combined}"


def test_verify_rejects_0640_py_which_old_wording_would_have_allowed(tmp_path: Path):
    """0640 也 other 不可读 → 必须拦。这条证明「0600/0700」旧口径确实不够。"""
    archive = build_package_with_modes(tmp_path, _perm_files(0o640))
    proc = run_verify(archive)
    assert proc.returncode == 1, f"0640 必须被拦：\n{proc.stdout}{proc.stderr}"
    assert "src/commands.py" in proc.stderr
    assert "-rw-r-----" in proc.stderr


# ---------------------------------------------------------------------------
# 第五轮复审 N2：结论词元必须取「最后一个」符合项，两个方向都不能判错
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "audit_line",
    [
        "> 审计：a · 可发布（4 项严重 · 4 项一般均真修复）",
        "> 审计：a · 可发布（复核项：A · B · C 均通过）",
        "> 审计：a · 可发布（含第三轮 · 复审结论 · 已闭环）",
        "> 审计：a · 需先修项已全部修复 · 可发布",
        "> 审计：a · 需先修（2 项）已修复 · 可发布",
        "> 审计：a · 需先修项已闭环 · 可发布",
    ],
)
def test_gate_green_conclusions_with_dots_anywhere(tmp_path: Path, audit_line: str):
    """括号说明或前置说明里含「·」时，只要是合法可发布结论就必须绿（防假红）。"""
    root = make_repo(tmp_path, audit_line=audit_line)
    proc = run_check(root)
    assert proc.returncode == 0, f"合法结论被判红（假红）：{audit_line}\n{proc.stdout}"


@pytest.mark.parametrize(
    "audit_line",
    [
        "> 审计：a · 可发布（3 项）· 需先修（2 项未修）",
        "> 审计：a · 可发布 · 需先修（2 项未修）",
        "> 审计：a · 需先修（2 项）",
    ],
)
def test_gate_red_conclusions_with_dots_anywhere(tmp_path: Path, audit_line: str):
    """结论里同时出现两个词时，以最后一个为准；声明还有未修项必须拦住（防假绿）。"""
    root = make_repo(tmp_path, audit_line=audit_line)
    proc = run_check(root)
    assert proc.returncode == 1, f"矛盾结论被放行（假绿）：{audit_line}\n{proc.stdout}"


def test_gate_audit_block_stops_at_blank_line(tmp_path: Path):
    """审计段遇到空行必须停。

    构造关键：空行后另起一段以「· 需先修」开头的引用。若实现跨空行继续收集，
    两段会拼成「可发布 · 需先修」，结论词元变成「需先修」→ 误判为红；
    正确实现止于空行，只看第一段，结论是「可发布」。
    """
    root = make_repo(
        tmp_path,
        audit_line=(
            "> 审计：a · 可发布\n"
            "\n"
            "> · 需先修（这是下一轮的计划，不属于本版本结论）"
        ),
    )
    proc = run_check(root)
    assert proc.returncode == 0, f"审计段应止于空行，空行后的引用不得并入结论：\n{proc.stdout}"


# ---------------------------------------------------------------------------
# 参数扫描器回归：可调用实例属性不得被误报成「缺失方法」
# ---------------------------------------------------------------------------
def test_argscan_does_not_flag_callable_instance_attribute(tmp_path: Path):
    """self._clock = rng 之后 self._clock() 是合法调用，扫描器不得报缺失方法。

    这条误报会让真正致命的「调用了已删除的方法」告警被习惯性忽略。
    """
    import subprocess

    plugin = tmp_path / "demo_plugin"
    (plugin / "src").mkdir(parents=True)
    (plugin / "src" / "picker.py").write_text(
        "class P:\n"
        "    def __init__(self, rng=None):\n"
        "        self._clock = rng\n"
        "    def now(self):\n"
        "        return float(self._clock())\n",
        encoding="utf-8",
    )
    argscan = TOOLS / "plugin_argscan.py"
    proc = subprocess.run(
        [sys.executable, str(argscan), "--plugin", plugin.name, "--root", str(tmp_path)],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"可调用实例属性被误报：\n{proc.stdout}{proc.stderr}"
    assert "不存在的方法" not in proc.stdout


def test_argscan_still_catches_truly_missing_method(tmp_path: Path):
    """反向保证：真的调用了不存在的方法，扫描器必须报出来（别把门禁修哑了）。"""
    import subprocess

    plugin = tmp_path / "bad_plugin"
    (plugin / "src").mkdir(parents=True)
    (plugin / "src" / "mod.py").write_text(
        "class P:\n"
        "    def run(self):\n"
        "        return self.this_method_never_exists()\n",
        encoding="utf-8",
    )
    argscan = TOOLS / "plugin_argscan.py"
    proc = subprocess.run(
        [sys.executable, str(argscan), "--plugin", plugin.name, "--root", str(tmp_path)],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 1, f"真缺失方法必须报红：\n{proc.stdout}"
    assert "this_method_never_exists" in proc.stdout


# ---------------------------------------------------------------------------
# 第四轮审计回归：审计行自盖章通道 / 版本段日期 / tag 指向
# （audit-gate 严重 2 与一般 7、严重 1 的复现）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_line, why",
    [
        ("> 审计：audit-4 · 需先修（3 项未修）· 可发布。", "需先修与可发布同段并列"),
        ("> 审计：终审 · 需先修（2 项严重未修）· 可发布", "需先修与可发布同段并列"),
    ],
)
def test_gate_rejects_conflicting_verdict_in_one_block(tmp_path: Path, bad_line: str, why: str):
    """同一审计段里「需先修」和「可发布」并列 = 自盖章，必须红。

    旧实现取「最后一个合格词元」，于是「需先修（3 项未修）· 可发布」被判成
    可发布、exit 0（audit-gate 实测 V7）。
    """
    root = make_repo(tmp_path, audit_line=bad_line)
    proc = run_check(root)
    assert proc.returncode == 1, f"{why} 却被判绿：\n{proc.stdout}"
    assert "自相矛盾" in proc.stdout


def test_gate_rejects_reappended_same_auditor(tmp_path: Path):
    """先写「需先修」，再追加一段同名的「可发布」= 自盖章，必须红。"""
    root = make_repo(
        tmp_path,
        audit_line=(
            "> 审计：audit-4 · 需先修（3 项严重未修）\n"
            "\n"
            "> 审计：audit-4 · 可发布"
        ),
    )
    proc = run_check(root)
    assert proc.returncode == 1, f"同名追加被判绿：\n{proc.stdout}"
    assert "自盖章" in proc.stdout


def test_gate_rejects_same_auditor_as_previous_version(tmp_path: Path):
    """把上一版本段的审计者名抄进新版本段（未派新审计）= 红（规范 §7.2-4）。"""
    root = make_repo(tmp_path)
    (root / "CHANGELOG.md").write_text(
        "# 更新日志\n\n"
        "## [0.1.0] - 2026-01-02\n\n新版本。\n\n"
        "> 审计：audit-4 · 可发布（复用上一版结论，未派新审计）\n\n"
        "## [0.0.9] - 2026-01-01\n\n旧版本。\n\n"
        "> 审计：audit-4 · 可发布\n",
        encoding="utf-8",
    )
    (root / "metadata.yaml").write_text("version: 0.1.0\n", encoding="utf-8")
    (root / "main.py").write_text('VERSION = "0.1.0"\n', encoding="utf-8")
    proc = run_check(root)
    assert proc.returncode == 1, f"复用上一版审计者名被判绿：\n{proc.stdout}"
    assert "复用旧结论" in proc.stdout


@pytest.mark.parametrize(
    "title, why",
    [
        ("## [0.1.0] - 08/12/2026", "日期格式不是 YYYY-MM-DD"),
        ("## [0.1.0] - 2026-13-45", "不是真实日期"),
        ("## [0.1.0]", "完全没有日期"),
        ("## [0.1.0] - 2999-01-01", "日期晚于今天"),
    ],
)
def test_gate_rejects_bad_changelog_date(tmp_path: Path, title: str, why: str):
    """版本段日期必须存在、格式合法、不是未来日期（audit-gate 一般 7）。

    旧实现的正则只认版本号，四种写法全部 exit 0。
    """
    root = make_repo(tmp_path)
    (root / "CHANGELOG.md").write_text(
        f"# 更新日志\n\n{title}\n\n内容。\n\n{GOOD_AUDIT}\n", encoding="utf-8"
    )
    proc = run_check(root)
    assert proc.returncode == 1, f"{why} 却被判绿：{title}\n{proc.stdout}"


# ── check_pushed.py：tag 指向 ──────────────────────────────────────────────
# 用本地 bare 仓库当远端，避免依赖真实 origin。


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args], cwd=str(cwd), capture_output=True, text=True, check=False
    )
    assert proc.returncode == 0, f"git {' '.join(args)} 失败：{proc.stderr}"
    return proc.stdout.strip()


def _pushed_repo(tmp_path: Path) -> tuple:
    """造一个「已推送到本地 bare 远端」的仓库，返回 (work, bare)。"""
    bare = tmp_path / "remote.git"
    bare.mkdir()
    _git(bare, "init", "--bare", "-b", "master")
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "-b", "master")
    _git(work, "config", "user.email", "t@example.com")
    _git(work, "config", "user.name", "t")
    (work / "metadata.yaml").write_text("version: 0.2.0\n", encoding="utf-8")
    (work / "main.py").write_text('VERSION = "0.2.0"\n', encoding="utf-8")
    (work / "CHANGELOG.md").write_text(
        "# 更新日志\n\n## [0.2.0] - 2026-01-02\n\n内容。\n\n"
        "> 审计：t · 可发布\n",
        encoding="utf-8",
    )
    # check_pushed 从 release.sh 解析发布白名单；没有它就无法判断「tag 之后只改了
    # 不发布的东西」，会走 fail-closed 分支。夹具必须带上同形的白名单。
    tools_dir = work / "tools"
    tools_dir.mkdir()
    (tools_dir / "release.sh").write_text(
        "REQUIRED_PATHS=(\n"
        "  main.py\n"
        "  src\n"
        "  pages\n"
        "  assets\n"
        "  data/dishes.json\n"
        "  data/gallery.json\n"
        "  metadata.yaml\n"
        "  _conf_schema.json\n"
        "  menu.md\n"
        "  README.md\n"
        "  CHANGELOG.md\n"
        "  LICENSE\n"
        ")\n"
        "OPTIONAL_PATHS=(\n"
        "  requirements.txt\n"
        "  intro.md\n"
        ")\n",
        encoding="utf-8",
    )
    _git(work, "add", "-A")
    _git(work, "commit", "-m", "init")
    _git(work, "remote", "add", "origin", str(bare))
    _git(work, "push", "-u", "origin", "master")
    return work, bare


def _run_pushed(work: Path, **env_extra: str) -> subprocess.CompletedProcess:
    import os

    env = dict(os.environ)
    env.pop("CHECK_PUSHED_LAZY_TAG", None)
    env.update(env_extra)
    return subprocess.run(
        [sys.executable, str(TOOLS / "check_pushed.py"), "--path", str(work)],
        capture_output=True,
        text=True,
        env=env,
    )


def test_check_pushed_rejects_when_version_tag_missing(tmp_path: Path):
    """提交都推了、但当前版本没打成 tag → 必须红。

    这是仓库真实发生过的状态：metadata 是 0.1.1，HEAD 上却没有 tag，
    旧实现只查 `--points-at HEAD`（空集）就报「可以发布」（audit-gate 严重 1）。
    """
    work, _bare = _pushed_repo(tmp_path)
    proc = _run_pushed(work)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "v0.2.0" in proc.stdout


def test_check_pushed_accepts_when_version_tag_on_head(tmp_path: Path):
    """对照：打了正确 tag 并推送 → 绿。"""
    work, _bare = _pushed_repo(tmp_path)
    _git(work, "tag", "v0.2.0")
    _git(work, "push", "origin", "v0.2.0")
    proc = _run_pushed(work)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_check_pushed_lazy_tag_switch_allows_untagged(tmp_path: Path):
    """中间开发态开关：设了 CHECK_PUSHED_LAZY_TAG=1 才允许没有 tag。"""
    work, _bare = _pushed_repo(tmp_path)
    proc = _run_pushed(work, CHECK_PUSHED_LAZY_TAG="1")
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_check_pushed_accepts_docs_only_commits_after_tag(tmp_path: Path):
    """tag 之后只补了文档/工具 → 仍然放行。

    真实流程就是这样：打包发版、打 tag，然后补 HANDOFF、改 tools/*.py。
    这些都不进产物，产物与 tag 那版逐字节等价，锚点没断。
    旧判据要求 tag 必须**指向 HEAD**，会把这种正常流程判成没发版，
    逼人去挪已发布的 tag（规范禁止）。
    """
    work, _bare = _pushed_repo(tmp_path)
    _git(work, "tag", "v0.2.0")
    _git(work, "push", "origin", "v0.2.0")

    (work / "HANDOFF.md").write_text("交接文档\n", encoding="utf-8")
    (work / "tools" / "helper.py").write_text("# 工具\n", encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "-m", "补文档")
    _git(work, "push", "origin", "master")

    proc = _run_pushed(work)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "不在产物内" in proc.stdout


@pytest.mark.parametrize(
    "path, payload",
    [
        ("src/picker.py", "# 改了选菜逻辑\n"),
        ("main.py", 'VERSION = "0.2.0"\n# 改了入口\n'),
        ("pages/manage/app.js", "// 改了页面\n"),
        ("data/dishes.json", "{}\n"),
    ],
)
def test_check_pushed_rejects_shipped_changes_after_tag(tmp_path: Path, path: str, payload: str):
    """tag 之后改了**会进产物**的文件 → 必须红。

    这是放宽判据真正要守的东西：产物已经不等于 tag 那版，回滚锚点失效。
    """
    work, _bare = _pushed_repo(tmp_path)
    (work / path).parent.mkdir(parents=True, exist_ok=True)
    (work / path).write_text(payload, encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "-m", f"改 {path}")
    _git(work, "tag", "v0.2.0")  # tag 落在这个改动上仍要测：下面再补一个产物内改动
    _git(work, "push", "origin", "v0.2.0")

    # tag 后再改一次产物内文件：tag 已不覆盖当前内容
    (work / path).write_text(payload + "\n// 又改了\n", encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "-m", "tag 之后再改一次")
    _git(work, "push", "origin", "master")

    proc = _run_pushed(work)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert path in proc.stdout


def test_check_pushed_rejects_when_whitelist_missing(tmp_path: Path):
    """解析不出发布白名单 → fail-closed（exit 2），不能默认放行。"""
    work, _bare = _pushed_repo(tmp_path)
    _git(work, "tag", "v0.2.0")
    _git(work, "push", "origin", "v0.2.0")
    (work / "HANDOFF.md").write_text("文档\n", encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "-m", "补文档")
    _git(work, "push", "origin", "master")

    (work / "tools" / "release.sh").unlink()
    proc = _run_pushed(work)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "白名单" in proc.stdout


def test_check_pushed_rejects_unreachable_remote(tmp_path: Path):
    """远端不可达时必须 exit 2，不能因为「空集合 == 空集合」报绿。"""
    work, bare = _pushed_repo(tmp_path)
    _git(work, "tag", "v0.2.0")
    import shutil

    shutil.rmtree(bare)
    proc = _run_pushed(work)
    assert proc.returncode == 2, proc.stdout + proc.stderr


# ------------------------------------------------- 顶层目录约束（audit-gate 建议 15）


def test_package_without_top_level_dir_is_rejected(tmp_path: Path):
    """包根直接摊 main.py / src：必须红。

    这是真实事故形状——`tar xzf -C data/plugins/` 之后 main.py 散落在
    data/plugins/ 下，插件根本加载不到，而「打包成功」的日志照样打印。
    """
    files = {rel: "x\n" for rel in GOOD_MANIFEST}
    files["data/dishes.json"] = '{"version": "1", "dishes": []}\n'
    archive = build_package(tmp_path, files, plugin_dir=None)

    proc = run_verify(archive)

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "归档根目录直接摊了文件" in proc.stderr, proc.stderr


def test_package_with_two_top_level_dirs_is_rejected(tmp_path: Path):
    """两个并列顶层目录：解包后多一层垃圾目录，也必须红。"""
    files = {rel: "x\n" for rel in GOOD_MANIFEST}
    files["data/dishes.json"] = '{"version": "1", "dishes": []}\n'
    archive = build_package(tmp_path, files)

    # 再加一个并列的顶层目录（tar.gz 不能追加，只能整体重打）
    extra = tmp_path / "extra"
    extra.mkdir()
    (extra / "stray.txt").write_text("x\n", encoding="utf-8")
    with tarfile.open(archive, "r:gz") as src:
        members = [(m, src.extractfile(m)) for m in src.getmembers()]
        rebuilt = tmp_path / "rebuilt.tgz"
        with tarfile.open(rebuilt, "w:gz") as dst:
            for member, data in members:
                dst.addfile(member, data)
            dst.add(extra, arcname="another_plugin")
    shutil.move(str(rebuilt), str(archive))

    proc = run_verify(archive)

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "顶层目录必须恰好一个" in proc.stderr, proc.stderr


def test_verify_accepts_expected_plugin_name_argument(tmp_path: Path):
    """传了期望名就必须核对：名字不符时红，相符时绿。"""
    files = {rel: "x\n" for rel in GOOD_MANIFEST}
    files["data/dishes.json"] = '{"version": "1", "dishes": []}\n'
    archive = build_package(tmp_path, files)

    ok = subprocess.run(
        ["bash", str(VERIFY_PACKAGE), str(archive), PLUGIN_DIR],
        capture_output=True,
        text=True,
    )
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert "与 metadata.yaml 的 name 一致" in ok.stdout

    bad = subprocess.run(
        ["bash", str(VERIFY_PACKAGE), str(archive), "astrbot_plugin_other"],
        capture_output=True,
        text=True,
    )
    assert bad.returncode == 1, bad.stdout + bad.stderr
    assert "metadata.yaml 里的插件名" in bad.stderr


def test_check_pushed_gh_fallback_path_does_not_crash(tmp_path: Path, monkeypatch):
    """git fetch 不通、走 gh API 兜底时，最终 OK 分支不能崩（upstream 未定义）。

    真实事故：0.2.0 发布时 git fetch 不通，check_pushed 走 gh 兜底，
    然后在 print 里用了只在 fetch 成功分支赋值的 upstream → UnboundLocalError。
    """
    import importlib.util

    spec = importlib.util.spec_from_file_location("check_pushed_gh_test", TOOLS / "check_pushed.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    work, _bare = _pushed_repo(tmp_path)
    _git(work, "tag", "v0.2.0")
    _git(work, "push", "origin", "v0.2.0")
    _git(work, "remote", "set-url", "origin", "https://github.com/owner/repo.git")

    real_git = mod._git

    def fake_git(*args, cwd=None):
        if args and args[0] == "fetch":
            return 1, "", "fetch failed (network)"
        return real_git(*args, cwd=cwd)

    head = _git(work, "rev-parse", "HEAD")
    monkeypatch.setattr(mod, "_git", fake_git)
    monkeypatch.setattr(mod, "_gh_remote_head", lambda slug, branch: (0, head))
    monkeypatch.setattr(mod, "_remote_tags", lambda remote, cwd: {"v0.2.0"})
    monkeypatch.setattr(sys, "argv", ["check_pushed.py", "--path", str(work)])

    assert mod.main() == 0
