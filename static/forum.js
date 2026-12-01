/* 论坛交互：引用回复 + 正文插图 */
(function () {
  // 深色模式切换
  var savedTheme = null;
  try { savedTheme = localStorage.getItem("forum_theme"); } catch (e) {}
  if (savedTheme === "dark") document.documentElement.dataset.theme = "dark";
  var themeBtn = document.querySelector(".theme-toggle");
  function syncThemeBtn() {
    if (!themeBtn) return;
    var dark = document.documentElement.dataset.theme === "dark";
    themeBtn.textContent = dark ? "☀️" : "🌙";
    themeBtn.title = dark ? "切换浅色模式" : "切换深色模式";
  }
  syncThemeBtn();
  if (themeBtn) {
    themeBtn.addEventListener("click", function () {
      var dark = document.documentElement.dataset.theme === "dark";
      if (dark) {
        delete document.documentElement.dataset.theme;
        try { localStorage.setItem("forum_theme", "light"); } catch (e) {}
      } else {
        document.documentElement.dataset.theme = "dark";
        try { localStorage.setItem("forum_theme", "dark"); } catch (e) {}
      }
      syncThemeBtn();
    });
  }

  document.addEventListener("click", function (e) {
    var quoteBtn = e.target.closest("[data-quote]");
    if (quoteBtn) {
      var box = document.getElementById("reply-content") ||
                document.querySelector("textarea[name=content]");
      if (!box) return;
      var quoted = quoteBtn.getAttribute("data-quote") || "";
      var body = quoted.split("\n").map(function (line) {
        return "> " + line;
      }).join("\n");
      box.value = body + "\n\n" + box.value;
      box.focus();
      if (box.scrollIntoView) {
        box.scrollIntoView({ behavior: "smooth", block: "center" });
      }
      return;
    }

    var insertBtn = e.target.closest(".insert-image-btn");
    if (insertBtn) {
      var tools = insertBtn.closest(".image-tools");
      var input = tools && tools.querySelector(".image-input");
      if (input) input.click();
    }
  });

  document.addEventListener("change", function (e) {
    if (!e.target.matches(".image-input")) return;
    var input = e.target;
    var file = input.files && input.files[0];
    if (!file) return;
    var tools = input.closest(".image-tools");
    var box = tools && tools.querySelector("textarea");
    var hint = tools && tools.querySelector(".upload-hint");
    if (!box) return;
    if (hint) hint.textContent = "图片上传中…";

    var fd = new FormData();
    fd.append("file", file);
    fetch("/upload/image", { method: "POST", body: fd })
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (data.error) {
          if (hint) hint.textContent = data.error;
          return;
        }
        box.value += "![" + file.name.replace(/[\[\]]/g, "") + "](" + data.url + ")\n";
        box.focus();
        if (hint) hint.textContent = "图片已插入正文 ✅";
        input.value = "";
      })
      .catch(function () {
        if (hint) hint.textContent = "上传失败了，稍后再试";
      });
  });
  // 发帖草稿：只在新帖页面自动保存，提交成功后清空
  var draft = document.getElementById("post-content");
  if (draft && location.pathname === "/new") {
    var uid = document.body.getAttribute("data-uid") || "anon";
    var key = "forum_draft_" + uid;
    try {
      var saved = localStorage.getItem(key);
      if (saved) draft.value = saved;
    } catch (e) {}
    draft.addEventListener("input", function () {
      try { localStorage.setItem(key, draft.value); } catch (e) {}
    });
    var form = draft.closest("form");
    if (form) {
      form.addEventListener("submit", function () {
        try { localStorage.removeItem(key); } catch (e) {}
      });
    }
  }
  // 回复草稿：按帖子分别保存，刷新不丢字
  var replyBox = document.getElementById("reply-content");
  if (replyBox && location.pathname.indexOf("/thread/") === 0) {
    var ruid = document.body.getAttribute("data-uid") || "anon";
    var rkey = "forum_reply_draft_" + ruid + "_" + location.pathname;
    try {
      var savedReply = localStorage.getItem(rkey);
      if (savedReply) replyBox.value = savedReply;
    } catch (e) {}
    replyBox.addEventListener("input", function () {
      try { localStorage.setItem(rkey, replyBox.value); } catch (e) {}
    });
    var replyForm = replyBox.closest("form");
    if (replyForm) {
      replyForm.addEventListener("submit", function () {
        try { localStorage.removeItem(rkey); } catch (e) {}
      });
    }
  }
  // 图片灯箱：点正文图片放大，再点关闭
  document.addEventListener("click", function (e) {
    var img = e.target.closest(".post-img");
    if (img) {
      var box = document.createElement("div");
      box.className = "lightbox";
      var big = document.createElement("img");
      big.src = img.getAttribute("src");
      big.alt = "图片预览";
      box.appendChild(big);
      box.addEventListener("click", function () { box.remove(); });
      document.body.appendChild(box);
      return;
    }
    if (e.target.classList && e.target.classList.contains("lightbox")) {
      e.target.remove();
    }
  });

  // 表情选择器
  var EMOJIS = ["😀", "😂", "😍", "😭", "😎", "🤔", "😅", "🥹",
                "👍", "👎", "🙏", "👏", "🎉", "🔥", "💪", "❤️", "🚀", "✨"];
  var panel = null;
  document.addEventListener("click", function (e) {
    var btn = e.target.closest(".emoji-btn");
    if (btn) {
      if (panel) { panel.remove(); panel = null; return; }
      panel = document.createElement("div");
      panel.className = "emoji-panel";
      EMOJIS.forEach(function (em) {
        var b = document.createElement("button");
        b.type = "button";
        b.textContent = em;
        b.addEventListener("click", function () {
          var tools = btn.closest(".image-tools");
          var box = tools && tools.querySelector("textarea");
          if (box) { box.value += em; box.focus(); }
        });
        panel.appendChild(b);
      });
      document.body.appendChild(panel);
      var rect = btn.getBoundingClientRect();
      panel.style.left = Math.max(8, Math.min(rect.left, window.innerWidth - 250)) + "px";
      panel.style.top = (window.scrollY + rect.bottom + 6) + "px";
      return;
    }
    if (panel && !e.target.closest(".emoji-panel")) {
      panel.remove();
      panel = null;
    }
  });

  // 只看楼主：按楼层 data-author 过滤
  var ownerBox = document.getElementById("only-owner");
  if (ownerBox) {
    ownerBox.addEventListener("change", function () {
      var section = ownerBox.closest(".replies");
      var owner = section && section.getAttribute("data-owner");
      if (!section || !owner) return;
      section.querySelectorAll(".reply").forEach(function (el) {
        var show = !ownerBox.checked || el.getAttribute("data-author") === owner;
        el.style.display = show ? "" : "none";
      });
    });
  }

  // 一键复制帖子链接
  function fallbackCopy(text, done) {
    var ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand("copy"); done(); } catch (e) {}
    document.body.removeChild(ta);
  }
  document.addEventListener("click", function (e) {
    var btn = e.target.closest(".share-btn");
    if (!btn) return;
    var url = window.location.href.split("#")[0];
    function done() {
      var old = btn.textContent;
      btn.textContent = "✓ 已复制";
      setTimeout(function () { btn.textContent = old; }, 1800);
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(url).then(done).catch(function () {
        fallbackCopy(url, done);
      });
    } else {
      fallbackCopy(url, done);
    }
  });
})();

// @提及自动补全：输入 @ 后弹出用户建议
(function () {
  var boxes = document.querySelectorAll('textarea[name="content"]');
  if (!boxes.length) return;
  var panel = null, timer = null, atStart = -1;

  function closePanel() {
    if (panel) { panel.remove(); panel = null; }
  }
  function insert(box, username) {
    var pos = box.selectionStart;
    var before = box.value.slice(0, pos);
    var m = before.match(/@([\w\u4e00-\u9fff]*)$/);
    if (!m) return;
    var start = pos - m[0].length;
    box.value = box.value.slice(0, start) + '@' + username + ' ' + box.value.slice(pos);
    var caret = start + username.length + 2;
    box.focus();
    box.setSelectionRange(caret, caret);
    box.dispatchEvent(new Event('input', { bubbles: true }));
    closePanel();
  }
  function showPanel(box, users) {
    closePanel();
    if (!users.length) return;
    if (box.parentNode.style.position !== 'relative') box.parentNode.style.position = 'relative';
    panel = document.createElement('div');
    panel.className = 'mention-panel';
    users.forEach(function (u) {
      var item = document.createElement('button');
      item.type = 'button';
      item.className = 'mention-item';
      var strong = document.createElement('strong');
      strong.textContent = '@' + u.username;
      item.appendChild(strong);
      if (u.bio) {
        var em = document.createElement('em');
        em.textContent = u.bio;
        item.appendChild(em);
      }
      item.addEventListener('mousedown', function (e) {
        e.preventDefault();
        insert(box, u.username);
      });
      panel.appendChild(item);
    });
    panel.style.top = (box.offsetTop + box.offsetHeight + 4) + 'px';
    panel.style.left = box.offsetLeft + 'px';
    box.parentNode.appendChild(panel);
  }

  boxes.forEach(function (box) {
    box.addEventListener('input', function () {
      clearTimeout(timer);
      var pos = box.selectionStart;
      var m = box.value.slice(0, pos).match(/@([\w\u4e00-\u9fff]{0,20})$/);
      if (!m) { closePanel(); return; }
      var q = m[1];
      timer = setTimeout(function () {
        fetch('/api/users?q=' + encodeURIComponent(q))
          .then(function (r) { return r.json(); })
          .then(function (data) { showPanel(box, data.users || []); })
          .catch(function () { closePanel(); });
      }, 120);
    });
    box.addEventListener('blur', function () { setTimeout(closePanel, 200); });
    box.addEventListener('keydown', function (e) {
      if (e.key === 'Escape') closePanel();
      if (e.key === 'Enter' && panel) {
        e.preventDefault();
        var first = panel.querySelector('.mention-item');
        if (first) first.click();
      }
    });
  });
})();
