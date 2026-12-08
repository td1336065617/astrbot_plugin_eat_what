#!/usr/bin/env bash
# 发布入口：门禁 → 白名单打包 → 产物自检 → 密钥扫描。任一步失败即停止。
#
# 用法：
#   bash tools/release.sh                 # 完整发布：门禁 + 打包
#   SKIP_PUSH_CHECK=1 bash tools/release.sh   # 本地非 git 仓库时临时跳过「已推送」检查
#   SKIP_TESTS=1 ...                      # 不跳过门禁，只跳过全量用例（不建议）
#   OUT=/path/pkg.tgz ...                 # 指定产物路径
#   PACKAGE_ONLY=1 ...                    # 只跑打包段（调试打包/自检用，不做发布判定）
#   PYTHON=<venv>/bin/python ...          # 指定解释器（必须是装了 pytest 的那个 venv）
#
# 退出码：0 = 全部通过且产物已生成；1 = 门禁不通过（产物会被删除）；
#         2 = 运行环境没准备好（解释器/pytest 不可用），与"门禁不通过"区分开。
set -euo pipefail

# 组合跳过 = 全部门禁失效。曾出现过一行命令里同时带 SKIP_TESTS=1 与
# SKIP_PUSH_CHECK=1 就绕过所有门禁的发布（audit-gate 建议 13）。
# 只有显式声明 ALLOW_ALL_SKIPS=1（例如测试要专门验证「跳过 1/6 与 4/6 后
# 下游门禁是否仍然红」）才放行；人手敲两个 SKIP 直接被拒。
if [ "${SKIP_TESTS:-0}" = "1" ] && [ "${SKIP_PUSH_CHECK:-0}" = "1" ] \
   && [ "${ALLOW_ALL_SKIPS:-0}" != "1" ]; then
  echo "拒绝：SKIP_TESTS=1 与 SKIP_PUSH_CHECK=1 同时出现等于全部门禁失效。" >&2
  echo "只做本地打包自测请用 PACKAGE_ONLY=1；测试需要跳过多个段请显式设 ALLOW_ALL_SKIPS=1。" >&2
  exit 2
fi

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

PYTHON="${PYTHON:-python3}"
VERSION="$(grep -m1 '^version:' metadata.yaml | sed 's/^version:[[:space:]]*//')"
OUT="${OUT:-/tmp/$(basename "$REPO_ROOT")-$VERSION.tgz}"
PKG_DIR="${PKG_DIR:-$(mktemp -d)/pkg}"

# ── 白名单：只打明确要发的东西。黑名单永远会漏，所以这里没有 --exclude。 ──
REQUIRED_PATHS=(
  main.py
  src
  pages
  assets
  data/dishes.json
  data/gallery.json
  metadata.yaml
  _conf_schema.json
  menu.md
  README.md
  CHANGELOG.md
  LICENSE
)
#: 可选路径（存在就带上，不存在不报错）
OPTIONAL_PATHS=(
  requirements.txt
  intro.md
)

die() { echo "✗ $*" >&2; exit 1; }

cleanup_on_fail() {
  local code=$?
  if [ $code -ne 0 ]; then
    if [ -f "$OUT" ]; then
      rm -f "$OUT"
      echo "✗ 已删除产物：$OUT" >&2
    fi
  fi
  exit $code
}
trap cleanup_on_fail EXIT

# ── 0/6 环境预检 ───────────────────────────────────────────────────────────
# 为什么单独一步：默认 PYTHON=python3 而 pytest 只装在 venv 里，裸跑会在第 1 步
# 以「No module named pytest」中止，看起来像门禁不通过，实际是环境没准备好。
# 两种失败必须给不同的退出码（2 vs 1），否则 CI 会把配置问题当代码问题处理。
if [ "${PACKAGE_ONLY:-0}" != "1" ]; then
  echo "== 0/6 环境预检 =="
  if ! command -v "$PYTHON" >/dev/null 2>&1; then
    cat >&2 <<EOF
✗ 解释器不可用：PYTHON=$PYTHON
  这是运行环境问题，不是门禁不通过（退出码 2，未执行任何检查）。
  请设置 PYTHON=<venv>/bin/python，例如：
    PYTHON=$REPO_ROOT/../.venv/bin/python bash tools/release.sh
EOF
    exit 2
  fi
  if ! "$PYTHON" -m pytest --version >/dev/null 2>&1; then
    cat >&2 <<EOF
✗ $PYTHON 里没有可用的 pytest（$("$PYTHON" -m pytest --version 2>&1 | head -1)）
  这是运行环境问题，不是门禁不通过（退出码 2，未执行任何检查）。
  请设置 PYTHON=<venv>/bin/python，例如：
    PYTHON=$REPO_ROOT/../.venv/bin/python bash tools/release.sh
EOF
    exit 2
  fi
  echo "   ✓ $PYTHON（$("$PYTHON" -m pytest --version 2>&1 | head -1)）"
fi

# ── 1/6 门禁 ───────────────────────────────────────────────────────────────
if [ "${PACKAGE_ONLY:-0}" != "1" ]; then
  echo "== 1/6 全量用例 =="
  if [ "${SKIP_TESTS:-0}" = "1" ]; then
    echo "   （SKIP_TESTS=1，已跳过——用例数基线一并跳过，两者是同一步）"
  else
    "$PYTHON" -m pytest tests -q
    echo "== 1.5/6 用例数基线（0 收集时 pytest 也是绿的，必须对数） =="
    "$PYTHON" tools/check_test_count.py .
  fi

  echo "== 2/6 零耦合门禁 =="
  "$PYTHON" tools/check_no_cross_plugin_imports.py .

  echo "== 3/6 版本一致 + 审计行 =="
  "$PYTHON" tools/check_version.py .

  echo "== 4/6 已推送检查（部署 ≠ 发布） =="
  if [ "${SKIP_PUSH_CHECK:-0}" = "1" ]; then
    echo "   ⚠ SKIP_PUSH_CHECK=1：已跳过 check_pushed（仅限本地非 git 仓库自测，正式发布必须去掉）"
  else
    "$PYTHON" tools/check_pushed.py
  fi
fi

# ── 4.5/6 工作区干净检查 ───────────────────────────────────────────────────
# 工作区脏时打出来的包里有「仓库里没有这个提交」的代码——正是 check_pushed 想防的
# 同一件事：线上是新代码、仓库是旧代码，回滚没有依据（audit-gate 严重 6 实测：
# 13 项未提交改动照样打包成功，产物里的 navVersion 在 git show HEAD:app.js 里不存在）。
# SKIP_DIRTY_CHECK=1 只用于本地非 git 仓库自测，正式发布必须去掉。
# ── 4.4/6 进度表未清空 = 拒绝发布 ─────────────────────────────────────────
# PROGRESS.md 是中断恢复用的待办表。它还有 `[ ]` 说明这一版没做完，
# 带着未完成项发版等于把「做了一半」当成品交付。
echo "== 4.4/6 进度表检查 =="
# PACKAGE_ONLY=1 是「只打产物、不做发布判定」，跳过本段；发布判定仍会拦住
if [ "${PACKAGE_ONLY:-0}" = "1" ]; then
  echo "   ⚠ PACKAGE_ONLY=1：跳过进度表门禁（不做发布判定）"
elif [ -f PROGRESS.md ]; then
  # 只数标记线以上的项：线下的（部署、按日志核对版本号、管理页渲染）要拿到
  # 产物才能做，算进来会让「要产物才能勾 / 要勾完才打包」互相卡死。
  if todo_left="$("$PYTHON" tools/progress.py --before-deploy --count 2>/dev/null)"; then
    echo "   ✓ 进度表已全部完成"
  else
    echo "   PROGRESS.md 里还有 ${todo_left:-若干} 项未完成：" >&2
    "$PYTHON" tools/progress.py --before-deploy | sed 's/^/     /' >&2
    die "先做完 PROGRESS.md 里的待办，或确认放弃后删掉该文件"
  fi
else
  echo "   ✓ 无进度表（已收尾）"
fi

echo "== 4.5/6 工作区干净检查 =="
if [ "${SKIP_DIRTY_CHECK:-0}" = "1" ]; then
  echo "   ⚠ SKIP_DIRTY_CHECK=1：已跳过（仅限本地非 git 仓库自测，正式发布必须去掉）"
elif git -C . rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  dirty="$(git -C . status --porcelain)"
  if [ -n "$dirty" ]; then
    echo "$dirty" | sed 's/^/     /' >&2
    die "工作区有未提交改动：先提交再打包（产物里的代码必须能在仓库里找到对应提交）"
  fi
  echo "   ✓ 工作区干净"
else
  echo "   ⚠ 不是 git 仓库，跳过工作区检查"
fi

# ── 5/6 白名单打包 ─────────────────────────────────────────────────────────
echo "== 5/6 白名单打包 =="
# 归档内的顶层目录必须是插件名本身：AstrBot 是 `tar xzf -C data/plugins/` 整体解包。
# 此前打出来是「包根直接铺 main.py / src / pages」，解包后 data/plugins/ 下散落
# main.py，插件加载不到，而「打包成功」的日志照样打印（audit-gate 建议 15）。
# 现在先放一层 $PLUGIN_NAME，归档内是 astrbot_plugin_eat_what/main.py …
# 插件名取自 metadata.yaml 的 name:，不是仓库目录名——两者不一定相同
# （例如仓库目录叫 eat_what，包名却是 astrbot_plugin_eat_what）。
PLUGIN_NAME="$(grep -m1 '^name:' metadata.yaml | sed 's/^name:[[:space:]]*//' | tr -d '[:space:]')"
[ -n "$PLUGIN_NAME" ] || die "无法从 metadata.yaml 读出插件名（name: 字段为空）"
PKG_ROOT="$PKG_DIR"
PKG_DIR="$PKG_ROOT/$PLUGIN_NAME"
rm -rf "$PKG_ROOT"
mkdir -p "$PKG_DIR"

missing=()
for rel in "${REQUIRED_PATHS[@]}"; do
  [ -e "$rel" ] || missing+=("$rel")
done
if [ ${#missing[@]} -gt 0 ]; then
  die "必需路径不存在：${missing[*]}"
fi

copied=0
for rel in "${REQUIRED_PATHS[@]}" "${OPTIONAL_PATHS[@]}"; do
  [ -e "$rel" ] || { echo "   跳过（不存在）：$rel"; continue; }
  mkdir -p "$PKG_DIR/$(dirname "$rel")"
  cp -a "$rel" "$PKG_DIR/$rel"
  copied=$((copied + 1))
done
echo "   已收集 $copied 个顶层条目"

# 在打包目录里再清一遍缓存类垃圾（cp -a 会把 __pycache__ 一起带过来）
find "$PKG_DIR" -type d -name '__pycache__' -prune -exec rm -rf {} + 2>/dev/null || true
find "$PKG_DIR" -type f \( -name '*.pyc' -o -name '*.pyo' \) -delete 2>/dev/null || true
find "$PKG_DIR" -type d -name '.pytest_cache' -prune -exec rm -rf {} + 2>/dev/null || true

# 统一产物权限：文件 644、目录 755。
# 为什么必须做：cp -a 会原样保留仓库里的 0600（本仓库 main.py 与 6 个 src/*.py
# 实测都是 -rw-------，pages/ 却是 644，两者不一致）。安装用户与运行用户不同时
# （容器挂载卷、sudo 安装、CI 产物落到别的账号），0600 的 .py 直接 ImportError。
find "$PKG_DIR" -type d -exec chmod 755 {} +
find "$PKG_DIR" -type f -exec chmod 644 {} +
echo "   权限已统一：文件 644 / 目录 755"

rm -f "$OUT"
# 在「上一层」打包，归档里只有一个以插件名命名的顶层目录
tar czf "$OUT" -C "$PKG_ROOT" "$PLUGIN_NAME"

# ── 5.5 产物自检：解包到干净目录后按清单断言 ───────────────────────────────
echo "== 5.5/6 产物自检 =="
VERIFIER="tools/verify_package.sh"
[ -f "$VERIFIER" ] || die "缺少产物自检脚本 $VERIFIER（门禁不可跳过）"
bash "$VERIFIER" "$OUT" "$PLUGIN_NAME"
file_count="$(tar tzf "$OUT" | grep -cvE '/$' || true)"

# ── 6/6 报告 ───────────────────────────────────────────────────────────────
echo "== 6/6 完成 =="
bytes="$(stat -c %s "$OUT")"
echo "OK：$OUT（版本 $VERSION，$file_count 条目，$bytes 字节）"
echo "下一步：上传部署后，核对线上版本号、进程启动时间、真实输入复现。"
