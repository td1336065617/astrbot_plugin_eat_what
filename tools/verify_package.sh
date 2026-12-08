#!/usr/bin/env bash
# 产物门禁：对一个已打好的 .tgz 做「禁止项 / 必含项 / 权限 / 密钥扫描」四项断言。
#
# 用法：bash tools/verify_package.sh <package.tgz>
# 退出码：0 = 通过；1 = 有禁止项/缺件/权限不合规/疑似凭据；2 = 用法错误或归档坏了。
#
# 为什么单独成文件：打包段（release.sh）与自检段各自可测——
# 审计实测过「黑名单打包漏出 data/cmd_config.json」，这条自检就是第二种网。
set -euo pipefail

if [ $# -lt 1 ] || [ $# -gt 2 ]; then
  echo "用法: verify_package.sh <package.tgz> [期望的顶层目录名]" >&2
  exit 2
fi
ARCHIVE="$1"
#: 期望的归档顶层目录名。由调用方（release.sh）从 metadata.yaml 的 name: 传进来；
#: 单独调用时留空，则只断言「恰好一个以 astrbot_plugin_ 开头的顶层目录」。
EXPECTED_PLUGIN_NAME="${2:-}"
[ -f "$ARCHIVE" ] || { echo "✗ 归档不存在：$ARCHIVE" >&2; exit 2; }

VERIFY_DIR="$(mktemp -d)"
trap 'rm -rf "$VERIFY_DIR"' EXIT

if ! tar xzf "$ARCHIVE" -C "$VERIFY_DIR" 2>/dev/null; then
  echo "✗ 归档无法解包：$ARCHIVE" >&2
  exit 2
fi

# ── 清单（与 release.sh 的白名单互为校验） ────────────────────────────────
#: 产物里绝不允许出现的路径（相对包根，匹配等于或作为目录前缀）
FORBIDDEN_PATHS=(
  data/cmd_config.json
  data/t2i_templates
  data/temp
  data/dishes_overlay.json
  data/dish_plan.json
  .git
  tests
  tools
)
#: 绝不允许出现的后缀
FORBIDDEN_SUFFIXES=(
  .pyc
  .pyo
  .log
  .bak
)
#: 绝不允许出现的名字（任意层级）
FORBIDDEN_NAMES=(
  __pycache__
  .env
  .env.local
  .env.production
  cmd_config.json
  dishes_overlay.json
  dish_plan.json
)
#: 自检必须存在的条目
MUST_HAVE=(
  data/dishes.json
  data/gallery.json
)
#: 疑似凭据：键名 + 短分隔 + 长值。只报文件名，绝不打印值。
SCAN_PATTERN='(password|passwd|api[_-]?key|secret|access[_-]?token|auth[_-]?token|bearer|private[_-]?key)[^A-Za-z0-9]{0,8}[:=][^A-Za-z0-9]{0,4}[A-Za-z0-9/+_.=-]{16,}'

# ── 顶层目录断言：归档里必须恰好有一个以插件名命名的顶层目录 ───────────────
# 解包到 data/plugins/ 后，插件目录必须还叫插件名。此前打出来的包根直接铺
# main.py / src / pages，`tar xzf -C data/plugins/` 之后 main.py 散落在
# data/plugins/ 下，插件加载不到（audit-gate 建议 15）。
top_levels="$(cd "$VERIFY_DIR" && find . -mindepth 1 -maxdepth 1 -type d -printf '%f\n' | sort)"
top_files="$(cd "$VERIFY_DIR" && find . -mindepth 1 -maxdepth 1 -type f -printf '%f\n' | sort)"
plugin_dirs="$(printf '%s\n' "$top_levels" | grep -c . || true)"

if [ -n "$top_files" ]; then
  echo "✗ 归档根目录直接摊了文件（解包后会散落在 data/plugins/ 下）：" >&2
  printf '%s\n' "$top_files" | sed 's/^/    /' >&2
  exit 1
fi
if [ "$plugin_dirs" -ne 1 ]; then
  echo "✗ 归档顶层目录必须恰好一个（实际 $plugin_dirs 个）：" >&2
  printf '%s\n' "$top_levels" | sed 's/^/    /' >&2
  exit 1
fi
PLUGIN_DIR_NAME="$(printf '%s\n' "$top_levels" | head -1)"
if [ -n "$EXPECTED_PLUGIN_NAME" ]; then
  if [ "$PLUGIN_DIR_NAME" != "$EXPECTED_PLUGIN_NAME" ]; then
    echo "✗ 归档顶层目录是 '$PLUGIN_DIR_NAME'，但 metadata.yaml 里的插件名是 '$EXPECTED_PLUGIN_NAME'" >&2
    exit 1
  fi
  echo "   ✓ 顶层目录：$PLUGIN_DIR_NAME（与 metadata.yaml 的 name 一致）"
else
  case "$PLUGIN_DIR_NAME" in
    astrbot_plugin_*) echo "   ✓ 顶层目录：$PLUGIN_DIR_NAME" ;;
    *)
      echo "✗ 归档顶层目录不是插件名（实际 '$PLUGIN_DIR_NAME'，应以 astrbot_plugin_ 开头）" >&2
      exit 1
      ;;
  esac
fi

# 后续所有断言都相对「插件目录」而不是「解包根」
PKG_ENTRIES_ROOT="$VERIFY_DIR/$PLUGIN_DIR_NAME"
entries="$(cd "$PKG_ENTRIES_ROOT" && find . -mindepth 1 | sed 's|^\./||' | sort)"
file_count="$(printf '%s\n' "$entries" | grep -c . || true)"
echo "   解包条目数：$file_count"

problems=()

for bad in "${FORBIDDEN_PATHS[@]}"; do
  hit="$(printf '%s\n' "$entries" | grep -E "(^|/)${bad//./\\.}(/|\$)" || true)"
  [ -n "$hit" ] && problems+=("产物含禁止路径 ${bad}：$(printf '%s' "$hit" | head -3 | tr '\n' ' ')")
done
for suf in "${FORBIDDEN_SUFFIXES[@]}"; do
  hit="$(printf '%s\n' "$entries" | grep -E "${suf//./\\.}\$" || true)"
  [ -n "$hit" ] && problems+=("产物含禁止后缀 ${suf}：$(printf '%s' "$hit" | head -3 | tr '\n' ' ')")
done
for name in "${FORBIDDEN_NAMES[@]}"; do
  hit="$(printf '%s\n' "$entries" | grep -E "(^|/)${name//./\\.}(/|\$)" || true)"
  [ -n "$hit" ] && problems+=("产物含禁止文件名 ${name}：$(printf '%s' "$hit" | head -3 | tr '\n' ' ')")
done
# 任何以 .env 开头的文件名（.env / .env.local / .env.production / 子目录里的）
env_hits="$(printf '%s\n' "$entries" | grep -E "(^|/)\\.env(\\.[^/]*)?\$" || true)"
[ -n "$env_hits" ] && problems+=("产物含 .env 类文件：$(printf '%s' "$env_hits" | head -3 | tr '\n' ' ')")

for need in "${MUST_HAVE[@]}"; do
  printf '%s\n' "$entries" | grep -qxF "$need" || problems+=("产物缺少必需文件 ${need}")
done

# ── 权限断言：产物里的 .py 必须 other 可读（644 或等价）──────────────────────────────
# 为什么是 .py：插件加载靠 import，Python 只要求读权限；other 不可读的 .py 在「安装
# 用户 ≠ 运行用户」时（容器挂载卷、sudo 安装、产物换账号解开）会直接 ImportError。
# 只看 .py 不看全部文件：其他文件的 other 不可读不影响能否装得上，不该让门禁变吵。
py_count="$(cd "$PKG_ENTRIES_ROOT" && find . -type f -name '*.py' | wc -l | tr -d ' ')"
# 断言用「other 是否可读」而不是枚举 600/700：0400、0500、0640 这类同样装不上，
# 枚举法永远漏（第三轮复审抓的就是 0400 漏放）。下面的文案必须与此口径一致，
# 否则「均非 0600/0700」会让读者以为 0400 能过——文案与断言不符本身就是误导。
perm_hits="$(cd "$PKG_ENTRIES_ROOT" && find . -type f -name '*.py' \
  ! -perm -o=r -printf '%M %p\n' 2>/dev/null | sort || true)"
if [ -n "$perm_hits" ]; then
  while IFS= read -r line; do
    [ -n "$line" ] || continue
    problems+=("产物含 other 不可读的 .py（安装用户≠运行用户时 ImportError）：$line")
  done <<< "$perm_hits"
else
  echo "   ✓ 权限断言：$py_count 个 .py 全部 other 可读"
fi

secret_hits="$(cd "$PKG_ENTRIES_ROOT" && grep -rIlE "$SCAN_PATTERN" . 2>/dev/null | sed 's|^\./||' | sort || true)"
if [ -n "$secret_hits" ]; then
  while IFS= read -r f; do
    [ -n "$f" ] || continue
    problems+=("疑似凭据（仅报文件名，不打印值）：$f")
  done <<< "$secret_hits"
fi

if [ ${#problems[@]} -gt 0 ]; then
  for p in "${problems[@]}"; do
    echo "  ✗ $p" >&2
  done
  exit 1
fi

echo "   ✓ 不含禁止路径/后缀/文件名；含 ${MUST_HAVE[*]}；.py 全部 other 可读；密钥扫描 0 命中"
