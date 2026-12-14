#!/bin/bash
# 重新登录 1688 网页版旺旺（登录过期、或监听器回执说要安全验证时）。
# 要在服务器桌面（显示器或远程桌面）里的终端运行：会弹出一个单独的 Chrome 窗口。
cd "$(dirname "$0")"
exec .venv/bin/python wangwang_web/ww_extract.py login "$@"
