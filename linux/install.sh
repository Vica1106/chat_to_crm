#!/bin/bash
# 钉钉 CRM 监听器：Linux 服务器（DGX Spark，Ubuntu 24.04 ARM64）安装 / 更新脚本。
# 用 agent 专用账号运行，不要用 root、不要加 sudo。可以重复运行：更新代码时再跑一次即可。
#   bash linux/install.sh              # 有桌面（显示器 / 远程桌面，自动登录）时：CRM 浏览器带窗口
#   bash linux/install.sh --headless   # 没有桌面时：CRM 浏览器无窗口运行
# 需要 sudo 的系统准备（只做一次）见 部署说明.md 第 2 步。
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
SRC="$REPO/文件"
LINUX="$REPO/linux"
DEST="${CHAT_TO_CRM_HOME:-$HOME/chat-to-crm}"
SKILL_DIR="${CODEX_HOME:-$HOME/.codex}/skills/chat-to-bundor-crm"
CODEX_CONFIG="${CODEX_HOME:-$HOME/.codex}/config.toml"
CONF_DIR="$HOME/.config/chat-to-crm"
UNIT_DIR="$HOME/.config/systemd/user"
MCP_VERSION="0.0.87"   # Playwright MCP 固定版本；升级前先在测试单上验证
CDP_PORT=9222
HEADLESS=0
[ "${1:-}" = "--headless" ] && HEADLESS=1

say() { printf '\n== %s\n' "$*"; }
die() { printf '\n!! %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -ne 0 ] || die "不要用 root 运行。请用 agent 专用账号运行（不加 sudo）。"

say "检查前提"
command -v python3 >/dev/null || die "没有 python3（见 部署说明.md 第 2 步）。"
python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' || die "Python 需要 3.11 以上。"
python3 -c 'import venv, ensurepip' 2>/dev/null || die "缺 python3-venv：sudo apt install python3-venv（见 部署说明.md 第 2 步）。"
NODE="$(command -v node || true)"
[ -n "$NODE" ] || die "没有 Node.js。请装 22 或 24（见 部署说明.md 第 2 步）。"
"$NODE" -e 'process.exit(+process.versions.node.split(".")[0] >= 20 ? 0 : 1)' || die "Node.js 太旧（$("$NODE" -v)），Playwright MCP 需要 20 以上。"
CODEX="$(command -v codex || true)"
[ -n "$CODEX" ] || die "没有 codex 命令：npm install -g @openai/codex"
if ! "$CODEX" login status >/dev/null 2>&1; then
  echo "注意：Codex 还没登录。装完后由夏总本人在这个账号下运行：codex login（没有浏览器时用 codex login --device-auth）"
fi
CHROME=""
for c in /opt/google/chrome/chrome /usr/bin/google-chrome-stable /usr/bin/google-chrome; do
  [ -x "$c" ] && { CHROME="$c"; break; }
done
echo "Google Chrome：${CHROME:-没装，改用 Playwright 自带的 Chromium}"
[ "$(cat /etc/timezone 2>/dev/null || true)" = "Asia/Shanghai" ] || \
  echo "注意：系统时区不是 Asia/Shanghai。监听器服务里已单独设了时区，但建议 sudo timedatectl set-timezone Asia/Shanghai。"

if systemctl --user is-active --quiet crm-listener 2>/dev/null; then
  die "监听器正在运行。等手上的单处理完（看 journalctl --user -u crm-listener -f），再 systemctl --user stop crm-listener，然后重新运行本脚本。"
fi

say "复制程序到 $DEST"
mkdir -p "$DEST"
chmod 700 "$DEST"
if [ -f "$DEST/listener.py" ]; then
  BACKUP="$DEST/备份-$(date +%Y%m%d-%H%M%S)"
  mkdir -p "$BACKUP"
  cp -p "$DEST/listener.py" "$BACKUP/"
  [ -f "$DEST/销售轮转.txt" ] && cp -p "$DEST/销售轮转.txt" "$BACKUP/"
  [ -d "$DEST/wangwang_web" ] && cp -Rp "$DEST/wangwang_web" "$BACKUP/"
  [ -d "$SKILL_DIR" ] && cp -Rp "$SKILL_DIR" "$BACKUP/已安装的技能"
  echo "旧文件已备份到 $BACKUP"
fi
cp "$SRC/listener.py" "$DEST/listener.py"
mkdir -p "$DEST/wangwang_web"
cp -R "$SRC/wangwang_web/." "$DEST/wangwang_web/"
if [ -f "$DEST/销售轮转.txt" ]; then echo "保留已有的 销售轮转.txt。"; else cp "$SRC/销售轮转.txt" "$DEST/"; fi
cp "$LINUX/crm_chrome.sh" "$LINUX/登录旺旺.sh" "$LINUX/自动登录旺旺.sh" "$DEST/"
chmod +x "$DEST/crm_chrome.sh" "$DEST/登录旺旺.sh" "$DEST/自动登录旺旺.sh"
mkdir -p "$SKILL_DIR"
cp -R "$SRC/chat-to-bundor-crm/." "$SKILL_DIR/"
mkdir -p -m 700 "$DEST/crm-runs"

say "Python 环境（$DEST/.venv）"
[ -x "$DEST/.venv/bin/python" ] || python3 -m venv "$DEST/.venv"
"$DEST/.venv/bin/python" -m pip install -q --disable-pip-version-check --upgrade pip
"$DEST/.venv/bin/python" -m pip install -q --disable-pip-version-check -r "$LINUX/requirements.txt"
if [ -z "$CHROME" ]; then
  "$DEST/.venv/bin/python" -m playwright install chromium
  echo "如果 Chromium 启动时报缺少系统库，运行一次：sudo $DEST/.venv/bin/python -m playwright install-deps chromium"
fi
"$DEST/.venv/bin/python" -c 'import ast,sys; ast.parse(open(sys.argv[1],encoding="utf-8").read())' "$DEST/listener.py"

say "Playwright MCP $MCP_VERSION（$DEST/mcp）"
npm install --prefix "$DEST/mcp" --no-fund --no-audit --silent "@playwright/mcp@$MCP_VERSION"
MCP_CLI="$DEST/mcp/node_modules/@playwright/mcp/cli.js"
[ -f "$MCP_CLI" ] || die "Playwright MCP 没装上：$MCP_CLI"

say "写入 Codex 配置（$CODEX_CONFIG 里的 [mcp_servers.crm_browser]）"
mkdir -p "$(dirname "$CODEX_CONFIG")"
"$DEST/.venv/bin/python" - "$CODEX_CONFIG" "$NODE" "$MCP_CLI" "$CDP_PORT" "$DEST/crm-runs/browser-output" <<'PY'
import json, pathlib, re, sys, tomllib
config, node, cli, port, outdir = pathlib.Path(sys.argv[1]), *sys.argv[2:]
BEGIN, END = "# >>> chat-to-crm（linux/install.sh 生成，重装时整段替换，不要手改）", "# <<< chat-to-crm"
# 只开放 CRM 和百度用得到的工具，并预先批准：codex exec 没人在场，需要批准的工具调用会直接被取消。
# 不开放 browser_close（会断开共用的浏览器）、browser_run_code_unsafe、上传文件、cookie / 存储 / 网络类工具。
tools = ["browser_tabs", "browser_navigate", "browser_navigate_back", "browser_snapshot", "browser_take_screenshot",
         "browser_click", "browser_hover", "browser_type", "browser_fill_form", "browser_select_option",
         "browser_press_key", "browser_wait_for", "browser_handle_dialog", "browser_evaluate",
         "browser_mouse_click_xy", "browser_mouse_wheel"]
args = [cli, "--cdp-endpoint", f"http://127.0.0.1:{port}", "--caps", "vision", "--snapshot-boxes", "--timeout-action", "15000",
        "--output-dir", outdir]
q = lambda v: json.dumps(v, ensure_ascii=False)
block = "\n".join([
    BEGIN,
    "[mcp_servers.crm_browser]",
    f"command = {q(node)}",
    f"args = [{', '.join(map(q, args))}]",
    "startup_timeout_sec = 60",
    "tool_timeout_sec = 120",
    'default_tools_approval_mode = "approve"',
    f"enabled_tools = [{', '.join(map(q, tools))}]",
    END,
])
text = config.read_text(encoding="utf-8") if config.exists() else ""
text = re.sub(re.escape(BEGIN) + r".*?" + re.escape(END) + r"\n?", "", text, flags=re.S).rstrip()
data = tomllib.loads(text)  # 原有配置本身要能解析
if "crm_browser" in data.get("mcp_servers", {}):
    sys.exit(f"{config} 里已经有别处写的 [mcp_servers.crm_browser]，请先删掉那一段再运行。")
text = (text + "\n\n" if text else "") + block + "\n"
tomllib.loads(text)
config.write_text(text, encoding="utf-8")
print("已写入。")
PY
mkdir -p -m 700 "$DEST/crm-runs/browser-output"

say "监听器配置（$CONF_DIR/listener.env）"
mkdir -p -m 700 "$CONF_DIR"
if [ ! -f "$CONF_DIR/listener.env" ]; then
  (umask 077; cp "$LINUX/listener.env.example" "$CONF_DIR/listener.env")
  echo "已生成模板。请填入钉钉机器人的 Client ID / Secret 和允许发单的同事（见 部署说明.md 第 4 步）。"
else
  echo "保留已有的 listener.env。"
fi
chmod 600 "$CONF_DIR/listener.env"

say "systemd 用户服务"
mkdir -p "$UNIT_DIR"
PATH_LINE="$(dirname "$NODE"):$(dirname "$CODEX"):/usr/local/bin:/usr/bin:/bin"
if [ "$HEADLESS" = 1 ]; then
  CHROME_UNIT_EXTRA="Environment=CRM_CHROME_HEADLESS=1"; CHROME_TARGET="default.target"; CHROME_PARTOF=""
else
  CHROME_UNIT_EXTRA=""; CHROME_TARGET="graphical-session.target"; CHROME_PARTOF="PartOf=graphical-session.target"
fi
sed -e "s|@DEST@|$DEST|g" -e "s|@EXTRA@|$CHROME_UNIT_EXTRA|" -e "s|@TARGET@|$CHROME_TARGET|g" -e "s|@PARTOF@|$CHROME_PARTOF|" \
  "$LINUX/systemd/crm-chrome.service" > "$UNIT_DIR/crm-chrome.service"
sed -e "s|@DEST@|$DEST|g" -e "s|@PATH@|$PATH_LINE|" -e "s|@CONF@|$CONF_DIR|g" \
  "$LINUX/systemd/crm-listener.service" > "$UNIT_DIR/crm-listener.service"
systemctl --user daemon-reload
# 换了有窗口 / 无窗口模式时，先撤掉旧的挂载点再按新的启用。
systemctl --user disable --quiet crm-chrome.service 2>/dev/null || true
systemctl --user enable --quiet crm-chrome.service
systemctl --user enable --quiet crm-listener.service
if ! loginctl show-user "$USER" -p Linger 2>/dev/null | grep -q yes; then
  echo "注意：本账号没有开启 linger，没登录时监听器不会运行。请执行一次：sudo loginctl enable-linger $USER"
fi
if [ "$HEADLESS" = 1 ] || [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then
  systemctl --user restart crm-chrome.service || true
fi

say "检查网页版旺旺登录状态（约 20 秒）"
if CHECK="$("$DEST/.venv/bin/python" "$DEST/wangwang_web/ww_extract.py" check 2>/dev/null)"; then
  echo "网页版旺旺已登录：$(printf '%s' "$CHECK" | "$DEST/.venv/bin/python" -c 'import json,sys; print(json.load(sys.stdin).get("account") or "")')"
else
  echo "网页版旺旺还没登录。在服务器桌面的终端里运行：$DEST/登录旺旺.sh"
  echo "（登录时 Chrome 问是否保存密码，选「保存」：以后登录过期，监听器会自动重新登录。）"
fi

cat <<MSG

安装完成。还没做的事见 部署说明.md 第 4–7 步，简要：
  1. 填好 $CONF_DIR/listener.env
  2. Codex 登录（夏总本人）：codex login
  3. 在 CRM 浏览器里登录 admin.bundor.cn；在桌面终端运行 $DEST/登录旺旺.sh 登录旺旺（让 Chrome 保存密码）
  4. 先停掉 Mac 上的监听器，再启动：systemctl --user start crm-listener
     看日志：journalctl --user -u crm-listener -f
MSG
