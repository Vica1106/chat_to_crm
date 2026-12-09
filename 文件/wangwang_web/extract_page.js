// 1688 网页版旺旺的只读提取逻辑。
// 在聊天 iframe（地址含 def_cbu_web_im_core）里执行，定义 window.__wwx。
// 只读页面内容：不往输入框写字，不点发送按钮。
// 注意：本文件里不要用反引号和 ${，测试时会整体放进 String.raw 模板里执行。
(function () {
  var SEL = {
    me: '.ww_user_panel .ww_name',
    convList: '.ww_conversation_list',
    convItem: '.conversation-item',
    convName: '.name',
    convTime: '.time',
    convDesc: '.desc',
    convUnread: '.avatar-unread',
    header: '.conversation-header',
    msgView: '.message-list .rc-scrollbars-view',
    msgLine: '.message-item-line',
    nick: '.first-line .nick',
    time: '.first-line .time',
    body: '.content-row .content',
    text: 'pre.edit',
    image: 'img.imui-msg-img',
    card: '.dx-msg-wrap, .im-template-msg',
    file: '.file-msg',
    fileName: '.file-name',
    fileSize: '.file-size',
    fileSuffix: '.file-suffix',
    fileDownload: '.J_downloadFile',
    system: '.message-item-system'
  };

  // 页面内部数据里的消息 ID（React 组件属性）。拿不到就返回 null，不影响其他字段。
  function messageIdOf(el) {
    try {
      var key = Object.keys(el).filter(function (k) { return k.indexOf('__reactFiber') === 0; })[0];
      var f = key ? el[key] : null;
      for (var i = 0; f && i < 15; i++, f = f.return) {
        var p = f.memoizedProps;
        var m = p && p.message;
        if (m && m.code && m.code.messageId) return { id: m.code.messageId, msgType: m.msgType };
      }
    } catch (e) { /* 页面内部结构变了，忽略 */ }
    return null;
  }

  function clean(s) {
    return (s || '').replace(/ /g, ' ').replace(/[ \t]+$/gm, '').trim();
  }

  // 聊天气泡里的文字：表情图片换成 [请喝茶] 这样的文字，<br> 换成换行
  function editorText(pre) {
    var c = pre.cloneNode(true);
    c.querySelectorAll('img[data-title]').forEach(function (img) {
      img.replaceWith('[' + img.getAttribute('data-title') + ']');
    });
    c.querySelectorAll('br').forEach(function (br) { br.replaceWith('\n'); });
    c.querySelectorAll('img').forEach(function (img) { img.remove(); });
    return clean(c.textContent);
  }

  function me() {
    var el = document.querySelector(SEL.me);
    return el ? clean(el.textContent) : '';
  }

  // 页面结构自检：平台改版、选择器失效时尽早发现
  function status() {
    var active = document.querySelector(SEL.convItem + '.active');
    return {
      account: me(),
      hasConversationList: !!document.querySelector(SEL.convList),
      conversationCount: document.querySelectorAll(SEL.convItem).length,
      // 没点开会话时消息区也存在，所以要同时看列表里有没有选中的会话
      hasOpenConversation: !!active && !!document.querySelector(SEL.msgView),
      activeId: active ? active.id : null,
      title: clean((document.querySelector(SEL.header) || {}).textContent)
    };
  }

  function listConversations() {
    return Array.prototype.map.call(document.querySelectorAll(SEL.convItem), function (el) {
      var q = function (s) { var x = el.querySelector(s); return x ? clean(x.textContent) : ''; };
      return {
        id: el.id,
        name: q(SEL.convName),
        time: q(SEL.convTime),
        preview: q(SEL.convDesc),
        unread: parseInt(q(SEL.convUnread), 10) || 0,
        active: el.classList.contains('active')
      };
    });
  }

  // 找到 root 里真正在滚动的元素（滚动高度最大的那个）
  function scrollableIn(root) {
    if (!root) return null;
    var best = null, bestExtra = 0;
    [root].concat(Array.prototype.slice.call(root.querySelectorAll('*'))).forEach(function (el) {
      var extra = el.scrollHeight - el.clientHeight;
      if (extra > bestExtra) {
        var oy = getComputedStyle(el).overflowY;
        if (oy === 'auto' || oy === 'scroll') { best = el; bestExtra = extra; }
      }
    });
    return best;
  }

  // 会话列表往下翻一屏，返回是否还能继续翻
  function scrollConversationList() {
    var s = scrollableIn(document.querySelector(SEL.convList));
    if (!s) return false;
    var before = s.scrollTop;
    s.scrollTop = before + s.clientHeight;
    return s.scrollTop > before;
  }

  // 按会话 id 或名字找到会话并点开（只是打开，等于人工点了一下这个会话）
  function openConversation(id, name) {
    var items = Array.prototype.slice.call(document.querySelectorAll(SEL.convItem));
    var hits = items.filter(function (el) {
      if (id) return el.id === id;
      var n = el.querySelector(SEL.convName);
      return n && clean(n.textContent) === name;
    });
    if (hits.length !== 1) return hits.length;
    hits[0].scrollIntoView({ block: 'center' });
    hits[0].click();
    return 1;
  }

  function sideOf(nick, myPrefix) {
    if (!nick) return 'system';
    return nick.split(':')[0] === myPrefix ? 'seller' : 'customer';
  }

  function parseLine(line, index, myPrefix) {
    var nickEl = line.querySelector(SEL.nick);
    var timeEl = line.querySelector(SEL.time);
    var nick = nickEl ? clean(nickEl.textContent) : '';
    var body = line.querySelector(SEL.body) || line;
    var parts = [], images = [], links = [], files = [];

    var fileEl = body.querySelector(SEL.file);
    if (fileEl) {
      var fq = function (s) { var x = fileEl.querySelector(s); return x ? clean(x.textContent) : ''; };
      var suffixEl = fileEl.querySelector(SEL.fileSuffix);
      var suffix = suffixEl ? (String(suffixEl.className).match(/suffix-(\w+)/) || [])[1] || '' : '';
      files.push({
        name: fq(SEL.fileName),
        size: fq(SEL.fileSize),
        kind: suffix,
        downloadable: !!fileEl.querySelector(SEL.fileDownload)
      });
      parts.push('[文件] ' + fq(SEL.fileName));
    }

    var pre = body.querySelector(SEL.text);
    if (pre) { var t = editorText(pre); if (t) parts.push(t); }

    body.querySelectorAll(SEL.image).forEach(function (img) {
      var u = img.currentSrc || img.getAttribute('src');
      if (u) images.push(u);
    });

    var card = body.querySelector(SEL.card);
    if (card) { var ct = clean(card.innerText); if (ct) parts.push(ct); }

    body.querySelectorAll('a[href]').forEach(function (a) {
      if (/^https?:/.test(a.href)) links.push(a.href);
    });

    var type = files.length ? 'file' : card ? 'card' : (parts.length ? 'text' : (images.length ? 'image' : 'other'));
    if (!parts.length && !images.length) {
      var rest = clean(body.innerText);
      if (rest) parts.push(rest);
      if (line.querySelector(SEL.system)) type = 'system';
    }
    var mid = messageIdOf(body.firstElementChild || body);
    return {
      index: index,
      id: mid ? mid.id : null,
      sender: nick,
      side: sideOf(nick, myPrefix),
      time: timeEl ? clean(timeEl.textContent) : '',
      type: type,
      text: parts.join('\n'),
      images: images,
      files: files,
      links: links
    };
  }

  function readMessages() {
    var account = me();
    var myPrefix = account.split(':')[0];
    var active = document.querySelector(SEL.convItem + '.active');
    var lines = Array.prototype.slice.call(document.querySelectorAll(SEL.msgLine));
    return {
      account: account,
      title: clean((document.querySelector(SEL.header) || {}).textContent),
      conversationId: active ? active.id : null,
      messages: lines.map(function (l, i) { return parseLine(l, i, myPrefix); })
    };
  }

  function messageCount() {
    return document.querySelectorAll(SEL.msgLine).length;
  }

  // 消息区滚到顶部，触发加载更早的一页（每页约 15 条）
  function loadOlder() {
    var v = document.querySelector(SEL.msgView);
    if (!v) return false;
    v.scrollTop = 0;
    v.dispatchEvent(new Event('scroll', { bubbles: true }));
    return true;
  }

  function oldestTime() {
    var t = document.querySelector(SEL.msgLine + ' ' + SEL.time);
    return t ? clean(t.textContent) : '';
  }

  window.__wwx = {
    version: 1,
    SEL: SEL,
    me: me,
    status: status,
    listConversations: listConversations,
    scrollConversationList: scrollConversationList,
    openConversation: openConversation,
    readMessages: readMessages,
    messageCount: messageCount,
    loadOlder: loadOlder,
    oldestTime: oldestTime
  };
  return window.__wwx.version;
})();
