#!/bin/bash
# 常驻的 CRM 浏览器。Codex 通过 Playwright MCP（~/.codex/config.toml 里的 crm_browser）连到它，
# 在这里操作 admin.bundor.cn 和百度。人也可以在服务器显示器 / 远程桌面上看到它，用来登录 CRM、过百度滑块。
# 由 systemd 用户服务 crm-chrome 启动；不要手动再开一个（同一个配置目录只能有一个 Chrome）。
#   CRM_CHROME_HEADLESS=1  无窗口运行（服务器没有桌面时）。这时没法在屏幕上登录 CRM，见 部署说明.md。
#   CRM_CDP_PORT           调试端口，默认 9222，只开在 127.0.0.1。改了要同步改 config.toml 和 listener.env。
set -euo pipefail

APP="$(cd "$(dirname "$0")" && pwd)"
PROFILE="${CRM_CHROME_PROFILE:-$HOME/.crm-chrome}"
PORT="${CRM_CDP_PORT:-9222}"

CHROME=""
for c in "${WW_CHROME:-}" /opt/google/chrome/chrome /usr/bin/google-chrome-stable /usr/bin/google-chrome; do
  if [ -n "$c" ] && [ -x "$c" ]; then CHROME="$c"; break; fi
done
EXTRA=()
if [ -z "$CHROME" ]; then
  # 没装 Google Chrome 时用 Playwright 自带的 Chromium（install.sh 已下载）。
  # Ubuntu 24.04 限制了它的沙箱，只能关掉沙箱运行；装上 ARM64 版 Google Chrome 后会自动改用 Chrome。
  CHROME="$("$APP/.venv/bin/python" -c 'from playwright.sync_api import sync_playwright as s
p = s().start(); print(p.chromium.executable_path); p.stop()')"
  EXTRA+=(--no-sandbox)
fi
[ -x "$CHROME" ] || { echo "找不到 Chrome：$CHROME" >&2; exit 1; }

if [ "${CRM_CHROME_HEADLESS:-0}" = "1" ]; then
  EXTRA+=(--headless=new --window-size=1440,1000)
elif [ -z "${DISPLAY:-}" ] && [ -z "${WAYLAND_DISPLAY:-}" ]; then
  echo "没有图形桌面（DISPLAY 为空）。要无窗口运行，用 install.sh --headless 重装服务。" >&2
  exit 1
fi

# 第一次启动打开 CRM；以后恢复上次的标签页（等人确认的分配弹窗所在的标签页也会回来，但弹窗不会）。
if [ -d "$PROFILE/Default" ]; then START=(--restore-last-session); else START=(https://admin.bundor.cn); fi
mkdir -p "$PROFILE"
chmod 700 "$PROFILE"
exec "$CHROME" --user-data-dir="$PROFILE" --remote-debugging-port="$PORT" --remote-debugging-address=127.0.0.1 \
  --no-first-run --no-default-browser-check --disable-features=Translate --lang=zh-CN \
  "${EXTRA[@]}" "${START[@]}"
