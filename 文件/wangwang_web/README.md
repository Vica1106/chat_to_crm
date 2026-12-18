# 1688 网页版旺旺会话提取（只读）

从 1688 网页版旺旺（`air.1688.com` 上的聊天页）读取会话和消息，输出 JSON。
钉钉 CRM 监听器（`listener.py`）每单开始前用它读出要处理的会话。
不经过监听器、直接在 Codex 里用技能时，Codex 按技能里的「Read 网页版旺旺 yourself」一节自己运行它。

- 只读：不往输入框写字，不点发送。
- 打开一个会话，等于人工点开它：这个会话里的未读消息会变成已读，人工客服那边的红点会消失。
- 默认在后台运行（不显示浏览器窗口），不用坐标，不怕窗口被挡住、最小化、在别的桌面空间或锁屏。

## 安装

和监听器共用一个 Python 环境（服务器上是 `~/chat-to-crm/.venv`），由 `linux/install.sh` 复制到 `~/chat-to-crm/wangwang_web/` 并装好依赖。

浏览器按顺序找：环境变量 `WW_CHROME` 指定的路径 → Linux 的 Google Chrome（`/opt/google/chrome/chrome`）→ Mac 的 Google Chrome → 都没有时用 Playwright 自带的 Chromium（`python -m playwright install chromium`）。不用 Ubuntu 的 snap 版 chromium。

下面的命令都在 `~/chat-to-crm/wangwang_web` 目录下运行，用的是监听器的那个环境 `../.venv/bin/python`。

## 登录（偶尔做一次）

```bash
../.venv/bin/python ww_extract.py login      # 服务器上也可以直接运行 ~/chat-to-crm/登录旺旺.sh
```

要有图形桌面：在服务器的显示器或远程桌面里打开终端运行。通过 SSH 运行会直接报错"没有图形桌面"。

1. 会弹出一个单独的 Chrome 窗口（和平时用的 Chrome 分开），在里面登录 1688，用接收询盘的那个子账号。
2. 如果出现滑块等验证，在窗口里正常完成。
3. 看到旺旺聊天页面后，关掉这个 Chrome 窗口（Linux 上也可以按 Ctrl+Q，Mac 上按 Cmd+Q）。脚本会保存登录状态，并在后台打开一次聊天页确认可用。

为什么这样设计：
- 登录页的滑块会认出脚本控制的浏览器，一直验证失败，所以登录用一个普通的 Chrome 窗口，由人完成。
- 登录期间脚本不连接任何页面，只在浏览器层面每 2 秒读一次 cookie（调试端口只在登录期间、只在本机开放）。
- 1688 的登录 cookie 多是会话 cookie，浏览器一退出就被清掉，所以保存的是退出前最后一次读到的 cookie。

登录状态存在 `~/.ww-web-extractor/state.json`（权限 600）。**这个文件等同于登录凭据**，不要复制、上传或放进代码仓库。
之后每次成功运行都会把刷新过的 cookie 写回这个文件。登录过期时命令会返回 `login_required`，重新运行 `login` 即可。

**自动重新登录**：`login --auto` 打开同一个登录用的 Chrome，等登录页出来后只点一次「登录」，不输入任何内容。账号密码要已由这个 Chrome 记住（手动登录时让 Chrome 保存密码）。出现滑块、短信或身份验证，或登录页提示"请输入账号名 / 请输入登录密码"时停下、关掉窗口，返回 `verification_required` 或 `login_required`，交给人手动登录。脚本只用浏览器层面的调试命令找到按钮、模拟一次鼠标点击，不在页面里执行脚本。Linux 上没有 `DISPLAY` 时（监听器服务、SSH）会借用本账号图形桌面的环境，窗口出现在服务器桌面上。监听器在登录过期时会自动调用它。

## 用法

所有命令在标准输出打印一个 JSON 对象。加 `--out 文件` 写到文件；加 `--show` 显示浏览器窗口，方便排查。

```bash
# 检查登录状态
../.venv/bin/python ww_extract.py check

# 列出会话（默认只看第一屏；--all 往下翻完整个列表；--unread 只要有未读的）
../.venv/bin/python ww_extract.py list --all --unread

# 读取一个会话：按会话名（买家会员名，必须和列表里完全一致）或按 list 输出里的 id
../.venv/bin/python ww_extract.py get --name 买家会员名 --out chat.json
../.venv/bin/python ww_extract.py get --id "2219...#11152@cntaobao" --since 2026-12-01 --images ./imgs --files ./files
```

`get` 的参数：
- `--since 2026-12-01`：往前加载历史，直到出现比这个时间更早的消息。
- `--max-pages N`：最多往前加载几页历史，每页约 15 条，默认 20。`0` 表示只读打开时显示的那一页。
- `--images 文件夹`：把聊天图片下载到这个文件夹（原图），并在消息里记下本地路径。
- `--files 文件夹`：把文件附件（表格、文档等）下载到这个文件夹，并在消息里记下本地路径。文件附件没有直接链接，脚本会在后台浏览器里触发这条消息上的"下载文件"按钮；只下载，不发消息。

### get 的输出

```json
{
  "ok": true,
  "account": "店铺名:子账号",
  "extracted_at": "2026-12-08T22:45:10",
  "conversation": {"id": "2219...#11152@cntaobao", "title": "买家会员名"},
  "history": {"older_pages_loaded": 2, "reached_start": true,
              "oldest_time": "2026-06-09 00:46:02", "newest_time": "2026-12-08 22:04:47", "message_count": 42},
  "messages": [
    {"index": 0, "id": "4432518294044.PNM", "sender": "买家会员名", "side": "customer",
     "time": "2026-06-09 00:46:02", "type": "text", "text": "这种可以报价吗[请喝茶]",
     "images": [], "files": [], "links": []},
    {"index": 5, "id": "...", "sender": "买家会员名", "side": "customer", "time": "2026-12-08 19:03:19",
     "type": "file", "text": "[文件] 询价文件.xlsx", "images": [], "links": [],
     "files": [{"name": "询价文件.xlsx", "size": "13.4KB", "kind": "excel", "downloadable": true,
                "path": "./files/msg0005_询价文件.xlsx", "bytes": 13713}]}
  ]
}
```

- `side`：`customer` 买家，`seller` 你们自己（昵称前缀和当前账号的店铺名相同），`system` 没有发送人的系统消息。
- `type`：`text` 文字（表情会转成 `[请喝茶]` 这样的文字）、`image` 图片、`file` 文件附件、`card` 商品或询价卡片（取卡片上的文字）、`system` 系统提示（如"由 德文 转交给 德华"）、`other` 其他。
- `id`：平台的消息 ID，可用来记录"处理到哪条消息"，比用时间可靠。取自页面内部数据，系统提示没有 ID；平台改版后可能变成 `null`，其他字段不受影响。
- 买家把手机号拆成几条发（比如 `177`、`2018`、`3161`）时，每条是单独一条消息，原文不会有识别误差，拼接交给使用方。
- 下载失败的图片或文件会在对应条目里写 `error`，不会让整个命令失败。
- `reached_start: true` 表示已经加载到这个会话最早的消息。

## 失败时

失败时输出 `{"ok": false, "reason": "...", "detail": "..."}`，退出码对应如下：

| 退出码 | reason | 含义和处理 |
|---|---|---|
| 2 | `login_required` | 没登录或登录过期：重新运行 `login` |
| 3 | `verification_required` | 页面出现安全验证：需要人工处理，脚本不会去点 |
| 4 | `conversation_not_found` | 列表里找不到，或同名会话不止一个（改用 `--id`） |
| 5 | `identity_unconfirmed` | 点开后聊天标题或会话 id 和目标不一致，没有读取 |
| 6 | `page_structure_changed` | 平台改版，选择器失效：更新 `extract_page.js` 里的 `SEL` |
| 7 | `timeout` | 页面或会话列表加载超时（已自动刷新重试一次） |
| 8 | `browser_error` | 浏览器启动失败等 |

这些原因码可以直接对上 listener.py 回执里的原因码。

## 文件

- `extract_page.js`：在聊天页面里执行的读取逻辑。所有页面选择器都在开头的 `SEL` 里，平台改版时改这里。
- `ww_extract.py`：命令行入口，负责开浏览器、找会话、加载历史、下载图片和文件、输出 JSON。下载的 `.xlsx` 会另存一份同名 `.txt`（每行一行表格，制表符分列，记在 `files[].text_path`）。

## 已验证 / 未验证

2026-12-08 在"般德天津"的子账号上验证过：
- `list --all` 读到 53 个会话，名字完整，无重名。
- `get --name`、`get --id` 都能打开正确的会话；一个 42 条消息的会话完整加载到最早一条，文字、图片、卡片都能区分，5 张图片原图都下载成功。
- 找不到的会话名返回 `conversation_not_found`；连续运行 9 次全部成功。
- 文件附件：一个买家发来的 `.xlsx` 询价表下载成功，大小和平台记录一致（13713 字节），能正常读出 43 行内容。

还没验证：
- `.xlsx` 以外的附件（`.xls`、PDF、Word 等），按页面结构应该一样，但没实测。
- 已过期或被撤回的文件（会在 `files[].error` 里报错，具体提示没见过）。
- 语音消息。
- 登录状态能保持多久才需要重新登录。
- 平台对后台自动化浏览器长期、频繁读取的风控反应。建议轮询间隔不要太短，比如几分钟一次。
