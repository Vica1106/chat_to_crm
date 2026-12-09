#!/bin/bash
# 钉钉 CRM 监听器更新（2026-12-04，12-07、12-08 补充）
# 用法：先停掉监听器，再在终端运行
#   bash 安装更新.sh                       # 默认目录 ~/Downloads/DingTalk-CRM-Mac
#   bash 安装更新.sh /其他/目录/DingTalk-CRM-Mac
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
SRC="$HERE/文件"
DEST="${1:-$HOME/Downloads/DingTalk-CRM-Mac}"
SKILL_DIR="$HOME/.codex/skills/chat-to-bundor-crm"

if [ ! -f "$DEST/listener.py" ]; then
  echo "找不到 $DEST/listener.py。请把 DingTalk-CRM-Mac 所在目录作为参数传入，例如："
  echo "  bash 安装更新.sh /Users/你的用户名/Downloads/DingTalk-CRM-Mac"
  exit 1
fi

# 监听器运行时会锁住 crm-runs/listener.lock；拿不到锁说明它还在运行。
LOCK="$DEST/crm-runs/listener.lock"
if [ -f "$LOCK" ] && ! python3 -c 'import fcntl,sys; fcntl.flock(open(sys.argv[1],"a"), fcntl.LOCK_EX|fcntl.LOCK_NB)' "$LOCK" 2>/dev/null; then
  echo "监听器还在运行。请先在运行它的终端窗口按 Ctrl+C 停止（正在处理的单会被中断，等它处理完再停），然后重新运行本脚本。"
  exit 1
fi

BACKUP="$DEST/备份-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$BACKUP"
cp -p "$DEST/listener.py" "$BACKUP/"
[ -f "$DEST/销售轮转.txt" ] && cp -p "$DEST/销售轮转.txt" "$BACKUP/"
[ -d "$DEST/chat-to-bundor-crm" ] && cp -Rp "$DEST/chat-to-bundor-crm" "$BACKUP/安装包里的技能"
[ -d "$SKILL_DIR" ] && cp -Rp "$SKILL_DIR" "$BACKUP/已安装的技能"
echo "已备份旧文件到：$BACKUP"

cp "$SRC/listener.py" "$DEST/listener.py"
if [ -f "$DEST/销售轮转.txt" ]; then
  echo "保留已有的 销售轮转.txt（没有覆盖）。"
else
  cp "$SRC/销售轮转.txt" "$DEST/销售轮转.txt"
fi
# 已安装的技能和安装包里的副本都换成同一份，避免以后重装时把旧名单装回来。
mkdir -p "$SKILL_DIR" "$DEST/chat-to-bundor-crm"
cp -R "$SRC/chat-to-bundor-crm/." "$SKILL_DIR/"
cp -R "$SRC/chat-to-bundor-crm/." "$DEST/chat-to-bundor-crm/"

python3 -c 'import ast,sys; ast.parse(open(sys.argv[1],encoding="utf-8").read())' "$DEST/listener.py"
echo "listener.py 语法检查通过。"

ROTATION="$(sed 's/#.*//' "$DEST/销售轮转.txt" | awk 'NF {$1=$1; print}' | paste -sd '>' - | sed 's/>/ → /g' || true)"
echo "当前轮转名单：${ROTATION:-（为空，监听器会使用技能里的默认顺序）}"

PID="$(ps -axww -o pid=,comm= | awk '/\/Wrapper\/Alibaba\.app\// && !pid {pid=$1} END {print pid}')"
if [ -n "$PID" ]; then
  echo "检测到旺旺（阿里巴巴）正在运行，监听器预检能找到它。"
  # 用新版 listener.py 里的同一个函数检查窗口在不在当前桌面；导入失败（例如缺依赖）就不显示。
  ON_SCREEN="$(python3 -c 'import importlib.util,sys; s=importlib.util.spec_from_file_location("listener",sys.argv[1]); m=importlib.util.module_from_spec(s); s.loader.exec_module(m); print(m.wangwang_window_on_screen(int(sys.argv[2])))' "$DEST/listener.py" "$PID" 2>/dev/null || true)"
  case "$ON_SCREEN" in
    True) echo "旺旺窗口在当前显示的桌面上。" ;;
    False) echo "注意：旺旺窗口现在不在当前显示的桌面上（在另一个桌面或被最小化）。这样监听器会跳过新单并回执原因。"
           echo "      请把旺旺窗口放到当前桌面，建议在 Dock 里右键旺旺 →「选项」→「分配给：所有桌面」。" ;;
  esac
else
  echo "注意：现在没有检测到旺旺进程。监听器会在每单开始时自动打开它；也可以现在手动打开「阿里巴巴」。"
fi

echo
echo "安装完成。请用原来的方式重新启动监听器，例如：  python3 start.py --crm"
echo "需要回滚时，把 $BACKUP 里的文件复制回原位置即可（见 更新说明.md）。"
