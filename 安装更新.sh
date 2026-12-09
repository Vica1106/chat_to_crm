#!/bin/bash
# 钉钉 CRM 监听器更新（2026-12-04，12-07、12-08 补充；web-im-reader 分支：网页版旺旺读取）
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

# 网页版旺旺读取要用 playwright 和 websocket-client，装进监听器自己的 Python 环境。
# 先装依赖再换文件：装不上时旧版监听器原样不动。
PY="$DEST/.venv/bin/python"
if [ ! -x "$PY" ]; then
  PY="$(command -v python3)"
  echo "没有找到 $DEST/.venv，依赖装到 $PY。如果监听器用的是别的 Python，请在那个环境里再装一次 wangwang_web/requirements.txt。"
fi
if ! "$PY" -m pip install -q --disable-pip-version-check -r"$SRC/wangwang_web/requirements.txt"; then
  echo "网页版旺旺的依赖没装上（见上面的报错，多半是网络问题）。什么都没改，处理好后重新运行本脚本。"
  exit 1
fi
echo "网页版旺旺的依赖已装好（$PY）。"
if [ ! -d "/Applications/Google Chrome.app" ] && [ ! -d "$HOME/Applications/Google Chrome.app" ]; then
  echo "注意：没有找到 Google Chrome。网页版旺旺读取要用本机的 Chrome，请先安装。"
fi

BACKUP="$DEST/备份-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$BACKUP"
cp -p "$DEST/listener.py" "$BACKUP/"
[ -f "$DEST/销售轮转.txt" ] && cp -p "$DEST/销售轮转.txt" "$BACKUP/"
[ -d "$DEST/chat-to-bundor-crm" ] && cp -Rp "$DEST/chat-to-bundor-crm" "$BACKUP/安装包里的技能"
[ -d "$SKILL_DIR" ] && cp -Rp "$SKILL_DIR" "$BACKUP/已安装的技能"
[ -d "$DEST/wangwang_web" ] && cp -Rp "$DEST/wangwang_web" "$BACKUP/wangwang_web"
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
mkdir -p "$DEST/wangwang_web"
cp -R "$SRC/wangwang_web/." "$DEST/wangwang_web/"

python3 -c 'import ast,sys; ast.parse(open(sys.argv[1],encoding="utf-8").read())' "$DEST/listener.py"
echo "listener.py 语法检查通过。"

ROTATION="$(sed 's/#.*//' "$DEST/销售轮转.txt" | awk 'NF {$1=$1; print}' | paste -sd '>' - | sed 's/>/ → /g' || true)"
echo "当前轮转名单：${ROTATION:-（为空，监听器会使用技能里的默认顺序）}"

# 网页版旺旺登录状态：在后台打开一次聊天页看看（只读，不打开任何会话）。
echo "正在检查网页版旺旺登录状态（约 20 秒）……"
if CHECK="$("$PY" "$DEST/wangwang_web/ww_extract.py" check 2>/dev/null)"; then
  ACCOUNT="$(printf '%s' "$CHECK" | "$PY" -c 'import json,sys; print(json.load(sys.stdin).get("account") or "")' 2>/dev/null || true)"
  echo "网页版旺旺已登录${ACCOUNT:+：$ACCOUNT}。请确认这是接收询盘的那个子账号。"
else
  echo "网页版旺旺还没登录（或登录已过期）。重新启动监听器之前，先登录一次："
  echo "  cd \"$DEST/wangwang_web\" && \"$PY\" ww_extract.py login"
  echo "  在弹出的 Chrome 窗口里登录接收询盘的子账号，有滑块就自己完成，看到聊天页后按 Cmd+Q 退出。"
fi

# 旺旺 app 的窗口检查只对旧方式（CHAT_SOURCE=app）有意义，默认的网页版不用旺旺 app，所以只在有问题时提示。
PID="$(ps -axww -o pid=,comm= | awk '/\/Wrapper\/Alibaba\.app\// && !pid {pid=$1} END {print pid}')"
if [ -n "$PID" ]; then
  # 用新版 listener.py 里的同一个函数检查窗口在不在当前桌面；导入失败（例如缺依赖）就不显示。
  ON_SCREEN="$("$PY" -c 'import importlib.util,sys; s=importlib.util.spec_from_file_location("listener",sys.argv[1]); m=importlib.util.module_from_spec(s); s.loader.exec_module(m); print(m.wangwang_window_on_screen(int(sys.argv[2])))' "$DEST/listener.py" "$PID" 2>/dev/null || true)"
  if [ "$ON_SCREEN" = "False" ]; then
    echo "（只影响旧方式）旺旺窗口现在不在当前显示的桌面上。用 CHAT_SOURCE=app 时，监听器会跳过新单并回执原因；"
    echo "      要用旧方式，请把旺旺窗口放到当前桌面（Dock 里右键旺旺 →「选项」→「分配给：所有桌面」）。"
  fi
fi

echo
echo "安装完成。请用原来的方式重新启动监听器，例如：  .venv/bin/python start.py --crm"
echo "默认用网页版旺旺读会话；要回到旧方式（操作旺旺 app），启动时加 CHAT_SOURCE=app，例如：  CHAT_SOURCE=app .venv/bin/python start.py --crm"
echo "需要回滚时，把 $BACKUP 里的文件复制回原位置即可（见 更新说明.md）。"
