#!/usr/bin/env python3
"""1688 网页版旺旺会话提取（只读）。

用法：
  python ww_extract.py login                       # 打开 Chrome 窗口人工登录，只需偶尔做一次
  python ww_extract.py login --auto                # 登录过期时自动点一次「登录」（Chrome 已记住账号密码）
  python ww_extract.py check                       # 检查登录状态，输出当前账号
  python ww_extract.py list [--unread] [--all]     # 列出会话
  python ww_extract.py get --name 买家会员名 [--since 2026-12-01] [--images DIR] [--files DIR] [--out FILE]
  python ww_extract.py get --id 会话ID

所有命令都在标准输出打印一个 JSON 对象，ok=true 表示成功；失败时 ok=false，
reason 是固定的原因码，进程退出码也对应（见 README）。

本脚本只读：不往输入框写字，不点发送。打开一个会话等于人工点开它，
会把这个会话的未读消息标记为已读。
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import json
import mimetypes
import os
import pathlib
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

from playwright.sync_api import Error as PWError
from playwright.sync_api import TimeoutError as PWTimeout
from playwright.sync_api import sync_playwright

IM_URL = "https://air.1688.com/app/ocms-fusion-components-1688/def_cbu_web_im/index.html"
CORE_FRAME_MARK = "def_cbu_web_im_core"
LOGIN_HOSTS = ("login.taobao.com", "login.1688.com", "passport.alibaba.com")
VERIFY_MARKS = ("_____tmd_____", "/punish")
HOME_DIR = pathlib.Path.home() / ".ww-web-extractor"
DEFAULT_PROFILE = HOME_DIR / "chrome-profile"   # 登录用的 Chrome 配置目录
DEFAULT_STATE = HOME_DIR / "state.json"         # 导出的登录状态（含会话 cookie），等同于登录凭据
# 按顺序找本机的 Google Chrome。WW_CHROME 可以指定别的路径。都找不到时用 Playwright 自带的 Chromium
# （python -m playwright install chromium）。不用 Ubuntu 的 snap 版 chromium：它读不到 snap 外面的配置目录。
CHROME_CANDIDATES = (
    "/opt/google/chrome/chrome",                                   # Linux（含 ARM64）deb 版
    "/usr/bin/google-chrome-stable",
    "/usr/bin/google-chrome",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",  # Mac
)
QUIT_HINT = "按 Cmd+Q 退出 Chrome" if sys.platform == "darwin" else "关掉这个 Chrome 窗口（或按 Ctrl+Q）"
LOGIN_DEBUG_PORT = 9333                         # 只在 login 期间、只在本机开放
PAGE_JS = (pathlib.Path(__file__).with_name("extract_page.js")).read_text("utf-8")

# 原因码 -> 退出码
REASONS = {
    "login_required": 2,          # 没登录或登录过期：运行 login 重新扫码
    "verification_required": 3,   # 出现滑块等安全验证：需要人工处理，脚本不会去点
    "conversation_not_found": 4,  # 会话列表里找不到，或同名会话不止一个
    "identity_unconfirmed": 5,    # 点开后聊天标题和目标不一致
    "page_structure_changed": 6,  # 页面结构变了，选择器失效，需要更新 extract_page.js
    "timeout": 7,                 # 页面加载超时
    "browser_error": 8,           # 浏览器启动失败、配置目录被占用等
}


class Fail(Exception):
    def __init__(self, reason: str, detail: str = ""):
        super().__init__(f"{reason}: {detail}")
        self.reason = reason
        self.detail = detail


def emit(obj: dict, out: str | None = None) -> None:
    text = json.dumps(obj, ensure_ascii=False, indent=2)
    if out:
        pathlib.Path(out).write_text(text + "\n", "utf-8")
        print(json.dumps({"ok": obj.get("ok"), "written": out}, ensure_ascii=False))
    else:
        print(text)


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


# ---------------------------------------------------------------- 浏览器与页面


def save_state(ctx, state: pathlib.Path) -> None:
    state.parent.mkdir(parents=True, exist_ok=True)
    tmp = state.with_suffix(".tmp")
    tmp.touch(mode=0o600, exist_ok=True)
    tmp.chmod(0o600)
    ctx.storage_state(path=str(tmp))
    tmp.replace(state)


def find_chrome() -> pathlib.Path | None:
    """本机 Google Chrome 的路径；没有时返回 None（改用 Playwright 自带的 Chromium）。"""
    for c in (os.environ.get("WW_CHROME"), *CHROME_CANDIDATES):
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return pathlib.Path(c)
    return None


def launch_options() -> dict:
    chrome = find_chrome()
    return {"executable_path": str(chrome)} if chrome else {}


@contextlib.contextmanager
def browser(state: pathlib.Path, headless: bool):
    """用导出的登录状态开一个浏览器。正常结束时把刷新过的 cookie 写回去。"""
    if not state.exists():
        raise Fail("login_required", f"还没有登录状态文件 {state}，请先运行 login")
    with sync_playwright() as p:
        try:
            b = p.chromium.launch(headless=headless, **launch_options())  # 优先用本机装的 Google Chrome
            ctx = b.new_context(storage_state=str(state), viewport={"width": 1280, "height": 900}, locale="zh-CN")
        except PWError as e:
            raise Fail("browser_error", str(e).splitlines()[0]) from e
        ok = False
        try:
            yield ctx
            ok = True
        finally:
            if ok:
                with contextlib.suppress(PWError):
                    save_state(ctx, state)
            b.close()


def first_page(ctx):
    return ctx.pages[0] if ctx.pages else ctx.new_page()


def check_blockers(page) -> None:
    urls = [page.url] + [f.url for f in page.frames]
    if any(h in page.url for h in LOGIN_HOSTS):
        raise Fail("login_required", "页面跳到了登录页，请运行 login 重新扫码登录")
    hit = next((u for u in urls for m in VERIFY_MARKS if m in u), None)
    if hit:
        where = hit.split("?")[0]
        raise Fail("verification_required", f"页面出现安全验证（{where}），脚本不会去点，需要人工处理")


def core_frame(page, timeout_s: float = 25):
    """等聊天 iframe 加载好，注入 extract_page.js，返回这个 frame。"""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        check_blockers(page)
        for f in page.frames:
            if CORE_FRAME_MARK not in f.url:
                continue
            try:
                f.wait_for_selector(".ww_conversation_list", timeout=2000)
                f.evaluate(PAGE_JS)
                if f.evaluate("() => window.__wwx.me()"):
                    return f
            except (PWTimeout, PWError):
                pass
        page.wait_for_timeout(500)
    check_blockers(page)
    if not any(CORE_FRAME_MARK in f.url for f in page.frames):
        raise Fail("timeout", "聊天页面没有加载出来")
    raise Fail("page_structure_changed", "找到聊天页面，但读不到当前账号或会话列表")


def open_im(ctx, url: str = IM_URL):
    page = first_page(ctx)
    # 会话列表要过几秒才渲染出来，名字还要再晚一点才填上。
    # 连续运行时偶尔整个列表加载不出来，这时刷新一次再等。
    for attempt in range(2):
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
        except PWTimeout as e:
            raise Fail("timeout", "打开网页版旺旺超时") from e
        frame = core_frame(page)
        convs = []
        for _ in range(40):
            convs = frame.evaluate("() => window.__wwx.listConversations()")
            if convs and all(c["name"] for c in convs[:5]):
                return page, frame
            page.wait_for_timeout(500)
        if convs:  # 有会话，只是部分名字还没填上，不影响使用
            return page, frame
        log(f"会话列表没有加载出来，刷新重试（第 {attempt + 1} 次）")
    raise Fail("timeout", "会话列表没有加载出来（已刷新重试）")


# ---------------------------------------------------------------- 会话列表


def collect_conversations(frame, page, max_rounds: int) -> list[dict]:
    """会话列表是滚动时才渲染的，这里边滚边按 id 收集。"""
    seen: dict[str, dict] = {}
    idle = 0
    for _ in range(max_rounds):
        fresh = 0
        for c in frame.evaluate("() => window.__wwx.listConversations()"):
            if not c["id"]:
                continue
            if c["id"] not in seen:
                seen[c["id"]] = c
                fresh += 1
            else:  # 名字等字段是异步填上的：后来读到非空值就补上
                old = seen[c["id"]]
                for k, v in c.items():
                    if v and not old.get(k):
                        old[k] = v
        idle = 0 if fresh else idle + 1
        if idle >= 3:
            break
        frame.evaluate("() => window.__wwx.scrollConversationList()")
        page.wait_for_timeout(1000)
    return list(seen.values())


def find_and_open(frame, page, conv_id: str | None, name: str | None, max_rounds: int) -> None:
    idle = 0
    seen: set[str] = set()
    for _ in range(max_rounds):
        hits = frame.evaluate("([id, name]) => window.__wwx.openConversation(id, name)", [conv_id, name])
        if hits == 1:
            return
        if hits > 1:
            raise Fail("conversation_not_found", f"有 {hits} 个同名会话，请改用 --id 指定")
        ids = {c["id"] for c in frame.evaluate("() => window.__wwx.listConversations()")}
        idle = 0 if ids - seen else idle + 1
        seen |= ids
        if idle >= 3:
            break
        frame.evaluate("() => window.__wwx.scrollConversationList()")
        page.wait_for_timeout(1000)
    target = conv_id or name
    raise Fail("conversation_not_found", f"会话列表里找不到 {target}（翻了约 {len(seen)} 个会话）")


# ---------------------------------------------------------------- 消息


def parse_time(s: str) -> dt.datetime | None:
    s = (s or "").strip()
    for fmt, n in (("%Y-%m-%d %H:%M:%S", 19), ("%Y-%m-%d %H:%M", 16), ("%Y-%m-%d", 10)):
        try:
            return dt.datetime.strptime(s[:n], fmt)
        except ValueError:
            continue
    return None


def wait_conversation_ready(frame, page, expect_title: str | None, expect_id: str | None,
                            timeout_s: float = 15) -> None:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        st = frame.evaluate("() => window.__wwx.status()")
        if (st["hasOpenConversation"] and (not expect_title or st["title"] == expect_title)
                and (not expect_id or st["activeId"] == expect_id)):
            # 等第一页消息渲染完：连续两次条数不变
            last = -1
            for _ in range(10):
                page.wait_for_timeout(500)
                n = frame.evaluate("() => window.__wwx.messageCount()")
                if n == last and n > 0:
                    break
                last = n
            return
        page.wait_for_timeout(400)
    st = frame.evaluate("() => window.__wwx.status()")
    if not st["hasOpenConversation"]:
        raise Fail("page_structure_changed", "点开会话后没有找到消息区")
    raise Fail("identity_unconfirmed",
               f"打开的会话是 {st['title']!r}（{st['activeId']}），与目标 {expect_title or expect_id!r} 不一致")


def load_history(frame, page, since: dt.datetime | None, max_pages: int) -> dict:
    """滚到顶部加载更早的消息，直到早于 since、没有更多、或达到页数上限。"""
    pages = 0
    reached_start = False
    while pages < max_pages:
        oldest = parse_time(frame.evaluate("() => window.__wwx.oldestTime()"))
        if since and oldest and oldest < since:
            break
        before = frame.evaluate("() => window.__wwx.messageCount()")
        frame.evaluate("() => window.__wwx.loadOlder()")
        grew = False
        for _ in range(10):  # 最多等 4 秒
            page.wait_for_timeout(400)
            if frame.evaluate("() => window.__wwx.messageCount()") > before:
                grew = True
                break
        if not grew:
            # 再试一次，排除偶发的加载慢
            frame.evaluate("() => window.__wwx.loadOlder()")
            page.wait_for_timeout(2000)
            if frame.evaluate("() => window.__wwx.messageCount()") <= before:
                reached_start = True
                break
        pages += 1
    return {"older_pages_loaded": pages, "reached_start": reached_start}


def download_images(ctx, messages: list[dict], folder: pathlib.Path) -> int:
    folder.mkdir(parents=True, exist_ok=True)
    n = 0
    for m in messages:
        m["image_files"] = []
        for k, url in enumerate(m.get("images", [])):
            try:
                r = ctx.request.get(url, headers={"Referer": "https://air.1688.com/"}, timeout=20000)
            except PWError as e:
                m["image_files"].append({"url": url, "error": str(e).splitlines()[0]})
                continue
            if not r.ok:
                m["image_files"].append({"url": url, "error": f"HTTP {r.status}"})
                continue
            ctype = r.headers.get("content-type", "").split(";")[0]
            ext = mimetypes.guess_extension(ctype) or ".img"
            path = folder / f"msg{m['index']:04d}_{k}{ext}"
            path.write_bytes(r.body())
            m["image_files"].append({"url": url, "path": str(path)})
            n += 1
    return n


def safe_filename(name: str) -> str:
    keep = "".join(ch if ch not in '/\\:*?"<>|\0' else "_" for ch in name).strip(". ")
    return keep[:150] or "file"


def download_files(page, frame, messages: list[dict], folder: pathlib.Path) -> int:
    """文件附件没有直接链接：在后台浏览器里点这条消息上的"下载文件"，接住下载。只下载，不发消息。"""
    folder.mkdir(parents=True, exist_ok=True)
    lines = frame.locator(".message-item-line")
    n = 0
    for m in messages:
        for f in m.get("files", []):
            if not f.get("downloadable"):
                f["error"] = "页面上没有下载按钮"
                continue
            button = lines.nth(m["index"]).locator(".J_downloadFile")
            try:
                # 后台浏览器每次都是新开的，页面会盖一层"新手引导"弹窗挡住按钮。
                # 不去点那个弹窗（里面有"开启智能询盘"），直接给下载按钮发点击事件。
                with page.expect_download(timeout=30000) as info:
                    button.dispatch_event("click")
                dl = info.value
                path = folder / f"msg{m['index']:04d}_{safe_filename(dl.suggested_filename or f['name'])}"
                dl.save_as(str(path))
                if dl.failure():
                    f["error"] = dl.failure()
                    continue
                f["path"] = str(path)
                f["bytes"] = path.stat().st_size
                n += 1
                if path.suffix.lower() == ".xlsx":
                    try:
                        text_path = path.with_name(path.name + ".txt")
                        text_path.write_text(xlsx_to_text(path), "utf-8")
                        f["text_path"] = str(text_path)
                    except (OSError, ValueError, KeyError, zipfile.BadZipFile, ET.ParseError) as e:
                        f["text_error"] = f"表格转文字失败：{type(e).__name__}"
            except (PWTimeout, PWError) as e:
                f["error"] = str(e).splitlines()[0]
    return n


XLSX_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
XLSX_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


def xlsx_to_text(path: pathlib.Path) -> str:
    """把 .xlsx 的每个工作表转成文字：一行一行，单元格之间用制表符隔开，空行跳过。只用标准库。"""
    z = zipfile.ZipFile(path)
    names = set(z.namelist())
    shared = []
    if "xl/sharedStrings.xml" in names:
        for si in ET.fromstring(z.read("xl/sharedStrings.xml")).iter(XLSX_NS + "si"):
            shared.append("".join(t.text or "" for t in si.iter(XLSX_NS + "t")))
    # 工作表名 -> 文件路径（通过 workbook.xml.rels 对应，不假定 sheet1、sheet2 的顺序）
    rels = {}
    if "xl/_rels/workbook.xml.rels" in names:
        for r in ET.fromstring(z.read("xl/_rels/workbook.xml.rels")):
            target = r.get("Target", "").lstrip("/")
            rels[r.get("Id")] = target if target.startswith("xl/") else "xl/" + target
    out = []
    for i, sheet in enumerate(ET.fromstring(z.read("xl/workbook.xml")).iter(XLSX_NS + "sheet"), 1):
        part = rels.get(sheet.get(XLSX_REL + "id")) or f"xl/worksheets/sheet{i}.xml"
        if part not in names:
            continue
        out.append(f"## 工作表：{sheet.get('name')}")
        for row in ET.fromstring(z.read(part)).iter(XLSX_NS + "row"):
            cells: list[str] = []
            for c in row.iter(XLSX_NS + "c"):
                v, t = c.find(XLSX_NS + "v"), c.get("t")
                if t == "s" and v is not None:
                    value = shared[int(v.text)]
                elif t == "inlineStr":
                    value = "".join(x.text or "" for x in c.iter(XLSX_NS + "t"))
                else:
                    value = v.text if v is not None and v.text else ""
                # 空单元格在文件里是省略的，按单元格地址（如 C5）放到对应的列，避免错位
                letters = "".join(ch for ch in (c.get("r") or "") if ch.isalpha())
                col = 0
                for ch in letters.upper():
                    col = col * 26 + ord(ch) - 64
                col = col - 1 if col else len(cells)
                cells.extend([""] * (col + 1 - len(cells)))
                cells[col] = value
            if any(x.strip() for x in cells):
                out.append("\t".join(x.replace("\t", " ").replace("\n", " ").strip() for x in cells))
        out.append("")
    return "\n".join(out)


# ---------------------------------------------------------------- 命令


LOGIN_COOKIES = {"unb", "cookie17", "lid", "_nk_", "sgcookie"}  # 只有登录后才会出现的 cookie


def browser_cookies(ws, msg_id: int) -> list[dict]:
    """在浏览器层面读全部 cookie（Storage.getCookies），不连接任何页面。"""
    ws.send(json.dumps({"id": msg_id, "method": "Storage.getCookies"}))
    while True:
        m = json.loads(ws.recv())
        if m.get("id") == msg_id:
            return m.get("result", {}).get("cookies", [])


def cookies_to_state(cookies: list[dict]) -> dict:
    """把浏览器的 cookie 转成 Playwright 的 storage_state 格式，会话 cookie 也保留。"""
    out = []
    for c in cookies:
        same_site = c.get("sameSite")
        out.append({
            "name": c["name"], "value": c["value"], "domain": c["domain"], "path": c.get("path", "/"),
            "expires": -1 if c.get("session") else c.get("expires", -1),
            "httpOnly": bool(c.get("httpOnly")), "secure": bool(c.get("secure")),
            "sameSite": same_site if same_site in ("Strict", "Lax", "None") else "Lax",
        })
    return {"cookies": out, "origins": []}


def write_state(data: dict, state: pathlib.Path) -> None:
    state.parent.mkdir(parents=True, exist_ok=True)
    tmp = state.with_suffix(".tmp")
    tmp.touch(mode=0o600, exist_ok=True)
    tmp.chmod(0o600)
    tmp.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
    tmp.replace(state)


# 登录用的 Chrome 开在服务器桌面上。监听器（systemd 用户服务）和 SSH 里没有桌面的环境变量，
# 从本账号图形桌面的环境里借：窗口才能显示，Chrome 也才能用桌面的钥匙环读出它记住的密码。
DESKTOP_ENV = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR",
               "XDG_CURRENT_DESKTOP", "XDG_SESSION_TYPE", "XDG_SESSION_DESKTOP", "DESKTOP_SESSION")
# 自动登录（login --auto）只认这几个元素。登录页是 login.taobao.com 的顶层页面（不在 iframe 里），
# 2026-12-18 看过：账号 #fm-login-id、密码 #fm-login-password、「登录」按钮 button.fm-submit。
SUBMIT_SELECTORS = ("#login-form button.fm-submit.password-login", "#login-form button.fm-submit")
# 点了「登录」之后出现这些，就是要人工验证（滑块、验证弹窗），不去碰它们。
VERIFY_SELECTORS = ("#nocaptcha-password", "#nocaptcha", ".nc-container", "#baxia-dialog-content", ".baxia-dialog")
IDENTITY_MARKS = ("/iv/", "passport.taobao.com", "identity")  # 登录后跳去短信、身份验证
ERROR_SELECTOR = ".login-error-msg"  # 登录页的红字报错，例如「请输入账号名」「请输入登录密码」
SESSION_COOKIES = {"unb", "cookie17"}  # 登录时才写、浏览器一关就清掉的 cookie：有它们才算真的登录了
AUTO_PAGE_WAIT = 40   # 等登录页出现「登录」按钮，最多几秒
AUTO_CLICK_WAIT = 45  # 点了「登录」后等登录成功，最多几秒


class CdpError(Exception):
    pass


def desktop_session() -> bool:
    """有没有可用的图形桌面。Linux 上没有 DISPLAY 时，先从 systemctl --user show-environment 里借。"""
    if not sys.platform.startswith("linux"):
        return True
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        try:
            out = subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True,
                                 text=True, timeout=10, check=False).stdout
        except (OSError, subprocess.TimeoutExpired):
            out = ""
        for line in out.splitlines():
            key, _, value = line.partition("=")
            if key in DESKTOP_ENV and value and not os.environ.get(key):
                os.environ[key] = value
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def login_chrome_running(profile: pathlib.Path) -> bool:
    """登录用的 Chrome 是不是已经开着（有人正在手动登录，或上次没关）。同一个配置目录只能开一个 Chrome。"""
    with contextlib.suppress(OSError):
        with urllib.request.urlopen(f"http://127.0.0.1:{LOGIN_DEBUG_PORT}/json/version", timeout=2):
            return True
    lock = profile / "SingletonLock"  # 指向「主机名-进程号」
    if lock.is_symlink():
        pid = os.readlink(lock).rpartition("-")[2]
        if pid.isdigit():
            try:
                os.kill(int(pid), 0)
                return True
            except PermissionError:
                return True
            except OSError:
                return False
    return False


def start_login_chrome(profile: pathlib.Path) -> subprocess.Popen:
    """打开登录专用的普通 Chrome 窗口（不是脚本控制的浏览器），调试端口只开在 127.0.0.1。"""
    if not desktop_session():
        raise Fail("browser_error", "没有图形桌面：服务器桌面要保持登录（自动登录），或在显示器 / 远程桌面里打开终端再运行")
    if login_chrome_running(profile):
        raise Fail("browser_error", "登录用的 Chrome 已经开着（可能有人正在登录）：先关掉那个窗口再运行")
    chrome = find_chrome()
    if chrome is None:
        with sync_playwright() as p:
            chrome = pathlib.Path(p.chromium.executable_path)
        if not chrome.exists():
            raise Fail("browser_error", "没找到 Chrome，也没有装 Playwright 自带的 Chromium（python -m playwright install chromium）")
    profile.mkdir(parents=True, exist_ok=True)
    return subprocess.Popen(
        [str(chrome), f"--user-data-dir={profile}", f"--remote-debugging-port={LOGIN_DEBUG_PORT}",
         "--remote-debugging-address=127.0.0.1", "--no-first-run", "--no-default-browser-check",
         "--new-window", IM_URL],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


def stop_login_chrome(proc: subprocess.Popen, cdp: "Cdp | None" = None) -> None:
    """正常关掉登录用的 Chrome（让它把配置存好）；关不掉再结束进程。"""
    if cdp is not None:
        with contextlib.suppress(Exception):
            cdp.call("Browser.close")
        cdp.close()
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=15)
    if proc.poll() is None:
        proc.terminate()
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=15)


class Cdp:
    """浏览器层面的一条 CDP 连接：只发命令、按编号取回复，其余消息（页面事件）一律忽略。
    不在页面里执行脚本（不用 Runtime），只用 Target、Storage、DOM、Input 这几类命令。"""

    def __init__(self, proc: subprocess.Popen, wait: float = 20):
        import websocket  # websocket-client

        deadline = time.time() + wait
        while True:
            if proc.poll() is not None:
                raise Fail("browser_error", "登录用的 Chrome 没打开就退出了")
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{LOGIN_DEBUG_PORT}/json/version", timeout=2) as r:
                    url = json.load(r)["webSocketDebuggerUrl"]
                self.ws = websocket.create_connection(url, timeout=10, suppress_origin=True)
                break
            except (OSError, ValueError, KeyError, websocket.WebSocketException):
                if time.time() > deadline:
                    raise Fail("browser_error", "连不上登录用的 Chrome")
                time.sleep(1)
        self.n = 0

    def call(self, method: str, session: str | None = None, **params) -> dict:
        self.n += 1
        msg = {"id": self.n, "method": method, "params": params}
        if session:
            msg["sessionId"] = session
        self.ws.send(json.dumps(msg))
        while True:
            m = json.loads(self.ws.recv())
            if m.get("id") == self.n and m.get("sessionId") == session:
                if "error" in m:
                    raise CdpError(m["error"].get("message", "CDP error"))
                return m.get("result") or {}

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self.ws.close()


def host_of(url: str) -> str:
    return urllib.parse.urlsplit(url or "").hostname or ""


def element_center(cdp: Cdp, session: str, selector: str) -> tuple[float, float] | None:
    """元素在窗口里的中心坐标；找不到、没显示出来时返回 None。"""
    try:
        root = cdp.call("DOM.getDocument", session, depth=0)["root"]["nodeId"]
        node = cdp.call("DOM.querySelector", session, nodeId=root, selector=selector).get("nodeId")
        if not node:
            return None
        with contextlib.suppress(CdpError):
            cdp.call("DOM.scrollIntoViewIfNeeded", session, nodeId=node)
        quad = cdp.call("DOM.getBoxModel", session, nodeId=node)["model"]["content"]
    except (CdpError, KeyError, TypeError):
        return None
    xs, ys = quad[0::2], quad[1::2]
    if max(xs) - min(xs) < 2 or max(ys) - min(ys) < 2:
        return None
    return sum(xs) / 4, sum(ys) / 4


def element_text(cdp: Cdp, session: str, selector: str) -> str:
    """显示出来的元素的文字（最多 40 个字）；没有时返回空字符串。"""
    if not element_center(cdp, session, selector):
        return ""
    try:
        root = cdp.call("DOM.getDocument", session, depth=0)["root"]["nodeId"]
        node = cdp.call("DOM.querySelector", session, nodeId=root, selector=selector).get("nodeId")
        html = cdp.call("DOM.getOuterHTML", session, nodeId=node).get("outerHTML", "") if node else ""
    except (CdpError, KeyError, TypeError):
        return ""
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()[:40]


def click_at(cdp: Cdp, session: str, x: float, y: float) -> None:
    """在窗口里点一下（和人点鼠标一样经过浏览器的输入通道）。"""
    for kind, extra in (("mouseMoved", {}),
                        ("mousePressed", {"button": "left", "buttons": 1, "clickCount": 1}),
                        ("mouseReleased", {"button": "left", "buttons": 0, "clickCount": 1})):
        cdp.call("Input.dispatchMouseEvent", session, type=kind, x=x, y=y, **extra)
        time.sleep(0.08)


def click_login_once(cdp: Cdp, proc: subprocess.Popen) -> list[dict]:
    """等登录页出现，点一次「登录」，等登录成功，返回登录后的全部 cookie。
    账号和密码由这个 Chrome 记住（第一次手动登录时让 Chrome 保存密码），这里不输入任何内容。
    出现滑块、验证弹窗、短信或身份验证就停下，交给人处理。"""
    session, session_target, button_seen, clicked_at, im_since = None, None, None, None, None
    deadline = time.time() + AUTO_PAGE_WAIT
    while time.time() < deadline:
        if proc.poll() is not None:
            raise Fail("browser_error", "登录用的 Chrome 被关掉了")
        pages = [t for t in cdp.call("Target.getTargets").get("targetInfos", []) if t.get("type") == "page"]
        urls = [t.get("url", "") for t in pages]
        hit = next((u for u in urls for m in VERIFY_MARKS if m in u), None)
        if hit:
            raise Fail("verification_required", f"出现安全验证（{hit.split('?')[0]}），不会自动处理，需要人工登录")
        if clicked_at and any(m in u for u in urls for m in IDENTITY_MARKS):
            raise Fail("verification_required", "登录时要求短信或身份验证，不会自动处理，需要人工登录")

        cookies = cdp.call("Storage.getCookies").get("cookies", [])
        on_im = any(host_of(u) == "air.1688.com" for u in urls)
        if on_im and any(c["name"] in SESSION_COOKIES and c.get("value") for c in cookies):
            im_since = im_since or time.time()
            if time.time() - im_since >= 3:  # 停在聊天页几秒没被跳去登录页，再让它把其余 cookie 写完
                return cdp.call("Storage.getCookies").get("cookies", [])
        else:
            im_since = None

        login_page = next((t for t in pages if host_of(t.get("url", "")) in LOGIN_HOSTS), None)
        if login_page and login_page["targetId"] != session_target:
            session = cdp.call("Target.attachToTarget", targetId=login_page["targetId"], flatten=True)["sessionId"]
            session_target = login_page["targetId"]
        if login_page and not clicked_at:
            button = next(filter(None, (element_center(cdp, session, s) for s in SUBMIT_SELECTORS)), None)
            if button and button_seen is None:
                button_seen = time.time()  # 按钮刚出来：等一下，让 Chrome 把记住的账号密码填好
            elif button and time.time() - button_seen >= 2:
                log("登录页已打开：点一次「登录」（账号密码由这个 Chrome 记住，不输入任何内容）。")
                click_at(cdp, session, *button)
                clicked_at = time.time()
                deadline = clicked_at + AUTO_CLICK_WAIT
        elif login_page and clicked_at:
            if any(element_center(cdp, session, s) for s in VERIFY_SELECTORS):
                raise Fail("verification_required", "点了「登录」后出现滑块或验证，不会自动处理，需要人工登录")
            error = element_text(cdp, session, ERROR_SELECTOR) if time.time() - clicked_at >= 3 else ""
            if error:  # 例如「请输入账号名」「请输入登录密码」：这个 Chrome 没记住账号密码
                raise Fail("login_required", f"点了「登录」，登录页提示「{error}」：需要人工登录一次，并让 Chrome 保存密码")
        time.sleep(1)
    if clicked_at:
        raise Fail("login_required", f"点了「登录」，{AUTO_CLICK_WAIT} 秒内没登录成功：可能这个 Chrome 没记住密码，"
                                     "或者要人工验证。请手动登录一次，并让 Chrome 保存密码")
    raise Fail("login_required", "登录页上没找到可点的「登录」按钮（页面没加载出来，或默认是扫码登录），需要人工登录")


def login_automatically(proc: subprocess.Popen) -> list[dict]:
    import websocket  # websocket-client

    cdp = None
    try:
        cdp = Cdp(proc)
        return click_login_once(cdp, proc)
    except (OSError, ValueError, CdpError, websocket.WebSocketException) as e:
        raise Fail("browser_error", f"和登录用的 Chrome 的连接出错（{type(e).__name__}）") from e
    finally:
        stop_login_chrome(proc, cdp)  # 成功、失败都关掉，下次手动登录才打得开


def login_by_hand(args, proc: subprocess.Popen) -> list[dict]:
    import websocket  # websocket-client

    log("已打开一个单独的 Chrome 窗口（和你平时用的 Chrome 分开）。")
    log("1. 在这个窗口里登录 1688，用接收询盘的那个子账号。Chrome 问要不要保存密码时选「保存」，以后监听器就能自动重新登录。")
    log("2. 如果出现滑块或其他验证，在窗口里正常完成。")
    log(f"3. 确认能看到旺旺聊天页面后，{QUIT_HINT}。")
    ws, msg_id, snapshot, told = None, 0, None, False
    deadline = time.time() + args.timeout
    try:
        while proc.poll() is None and time.time() < deadline:
            try:
                if ws is None:
                    with urllib.request.urlopen(f"http://127.0.0.1:{LOGIN_DEBUG_PORT}/json/version", timeout=2) as r:
                        ws = websocket.create_connection(json.load(r)["webSocketDebuggerUrl"], timeout=5,
                                                         suppress_origin=True)
                msg_id += 1
                cookies = browser_cookies(ws, msg_id)
                if any(c["name"] in LOGIN_COOKIES and c.get("value") for c in cookies):
                    snapshot = cookies
                    if not told:
                        log(f"已检测到登录。完成验证、看到聊天页面后，{QUIT_HINT}。")
                        told = True
            except (OSError, ValueError, KeyError, websocket.WebSocketException):
                ws = None  # Chrome 还在启动或正在退出
            time.sleep(2)
    finally:
        if ws is not None:
            with contextlib.suppress(Exception):
                ws.close()
        if proc.poll() is None:  # 超时：正常退出这个登录专用的 Chrome
            proc.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=15)
    if snapshot is None:
        raise Fail("login_required", "没有检测到登录，请重新运行 login")
    return snapshot


def cmd_login(args) -> dict:
    """打开一个普通的 Chrome 窗口登录 1688，然后保存登录状态。

    - 不用脚本控制的浏览器登录：登录页的滑块会认出自动化浏览器，一直验证失败。
    - 手动（默认）：由人登录，包括可能出现的滑块验证。登录期间脚本不连接任何页面，
      只在浏览器层面每 2 秒读一次 cookie，不会干扰登录和验证。
    - 自动（--auto）：账号密码已由这个 Chrome 记住时，脚本只点一次「登录」按钮，不输入任何内容；
      出现滑块、短信或身份验证就停下、关掉窗口，报 verification_required，交给人手动登录。
    - 1688 的登录 cookie 多是会话 cookie，浏览器一退出就会被清掉，所以保存的是
      退出前最后一次读到的、已登录状态的 cookie。
    """
    proc = start_login_chrome(args.profile)
    snapshot = login_automatically(proc) if args.auto else login_by_hand(args, proc)
    write_state(cookies_to_state(snapshot), args.state)
    result = cmd_check(args)  # 用保存的登录状态在后台实际打开一次聊天页
    result["state"] = str(args.state)
    result["auto"] = bool(args.auto)
    return result


def cmd_check(args) -> dict:
    with browser(args.state, headless=not args.show) as ctx:
        _, frame = open_im(ctx)
        st = frame.evaluate("() => window.__wwx.status()")
        return {"ok": True, "account": st["account"], "conversations_on_screen": st["conversationCount"]}


def cmd_list(args) -> dict:
    with browser(args.state, headless=not args.show) as ctx:
        page, frame = open_im(ctx)
        convs = collect_conversations(frame, page, max_rounds=args.max_rounds if args.all else 1)
        if args.unread:
            convs = [c for c in convs if c["unread"] > 0]
        return {
            "ok": True,
            "account": frame.evaluate("() => window.__wwx.me()"),
            "extracted_at": dt.datetime.now().isoformat(timespec="seconds"),
            "conversations": convs,
        }


def cmd_get(args) -> dict:
    since = parse_time(args.since) if args.since else None
    if args.since and not since:
        raise SystemExit("--since 格式应为 2026-12-01 或 2026-12-01 10:00")
    with browser(args.state, headless=not args.show) as ctx:
        page, frame = open_im(ctx)
        find_and_open(frame, page, args.id, args.name, max_rounds=args.max_rounds)
        wait_conversation_ready(frame, page, expect_title=args.name, expect_id=args.id)
        history = load_history(frame, page, since, max_pages=args.max_pages)
        data = frame.evaluate("() => window.__wwx.readMessages()")
        if args.name and data["title"] != args.name:
            raise Fail("identity_unconfirmed", f"聊天标题是 {data['title']!r}，与目标 {args.name!r} 不一致")
        if args.id and data["conversationId"] != args.id:
            raise Fail("identity_unconfirmed", f"当前打开的会话是 {data['conversationId']!r}，不是 {args.id!r}")
        msgs = data["messages"]
        if args.images:
            download_images(ctx, msgs, pathlib.Path(args.images))
        if args.files:
            download_files(page, frame, msgs, pathlib.Path(args.files))
        oldest =next((m["time"] for m in msgs if m["time"]), "")
        newest = next((m["time"] for m in reversed(msgs) if m["time"]), "")
        return {
            "ok": True,
            "account": data["account"],
            "extracted_at": dt.datetime.now().isoformat(timespec="seconds"),
            "conversation": {"id": data["conversationId"], "title": data["title"]},
            "history": {**history, "oldest_time": oldest, "newest_time": newest, "message_count": len(msgs)},
            "messages": msgs,
        }


def main(argv=None) -> int:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--state", type=pathlib.Path, default=DEFAULT_STATE,
                        help=f"登录状态文件，等同于登录凭据（默认 {DEFAULT_STATE}）")
    common.add_argument("--profile", type=pathlib.Path, default=DEFAULT_PROFILE,
                        help=f"login 用的 Chrome 配置目录（默认 {DEFAULT_PROFILE}）")
    common.add_argument("--show", action="store_true", help="显示浏览器窗口（默认后台运行）")
    common.add_argument("--out", help="把 JSON 写到文件，而不是打印出来")

    ap = argparse.ArgumentParser(description="1688 网页版旺旺会话提取（只读）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("login", parents=[common], help="打开一个普通 Chrome 窗口登录（默认人工登录）")
    p.add_argument("--timeout", type=int, default=600, help="人工登录最多等待秒数（默认 600）")
    p.add_argument("--auto", action="store_true",
                   help="自动点一次「登录」：账号密码要已由这个 Chrome 记住；出现滑块或验证就停下，交给人处理")

    sub.add_parser("check", parents=[common], help="检查登录状态")

    p = sub.add_parser("list", parents=[common], help="列出会话")
    p.add_argument("--unread", action="store_true", help="只列有未读消息的会话")
    p.add_argument("--all", action="store_true", help="往下翻完整个会话列表（默认只看第一屏）")
    p.add_argument("--max-rounds", type=int, default=60, help="--all 时最多翻几次（默认 60）")

    p = sub.add_parser("get", parents=[common], help="读取一个会话的消息")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--name", help="会话名（买家会员名），必须与列表里完全一致")
    g.add_argument("--id", help="会话 ID（list 输出里的 id）")
    p.add_argument("--since", help="加载历史直到这个时间之前，例如 2026-12-01")
    p.add_argument("--max-pages", type=int, default=20, help="最多往前加载几页历史，每页约 15 条（默认 20）")
    p.add_argument("--max-rounds", type=int, default=60, help="找会话时最多翻几次列表（默认 60）")
    p.add_argument("--images", help="把聊天图片下载到这个文件夹")
    p.add_argument("--files", help="把文件附件（表格、文档等）下载到这个文件夹")

    args = ap.parse_args(argv)
    handler = {"login": cmd_login, "check": cmd_check, "list": cmd_list, "get": cmd_get}[args.cmd]
    try:
        result = handler(args)
    except Fail as e:
        emit({"ok": False, "reason": e.reason, "detail": e.detail}, args.out)
        return REASONS.get(e.reason, 1)
    except PWError as e:  # 比如浏览器窗口被手动关掉
        emit({"ok": False, "reason": "browser_error", "detail": str(e).splitlines()[0]}, args.out)
        return REASONS["browser_error"]
    emit(result, args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
