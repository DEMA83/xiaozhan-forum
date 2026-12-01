# -*- coding: utf-8 -*-
"""轻量论坛 · Flask + SQLite

功能：注册登录、发帖（可匿名）、回帖、点赞、编辑/删除自己的内容、
按版块筛选、搜索、排序、分页、个人主页、自定义头像。
"""
import os
import io
import re
import html
import json
import math
import sqlite3
import time
from flask import (Flask, request, redirect, url_for, render_template, g,
                   abort, session, jsonify, flash, Response)
from werkzeug.security import generate_password_hash, check_password_hash
from markupsafe import Markup, escape
from PIL import Image, ImageOps

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "forum.db")
UPLOAD_DIR = os.path.join(BASE_DIR, "static", "uploads")
POST_IMG_DIR = os.path.join(BASE_DIR, "static", "uploads", "posts")
os.makedirs(UPLOAD_DIR, exist_ok=True)
os.makedirs(POST_IMG_DIR, exist_ok=True)

ALLOWED_EXT = {"png", "jpg", "jpeg", "gif", "webp", "bmp"}
MAX_AVATAR_BYTES = 5 * 1024 * 1024  # 5MB
PAGE_SIZE = 15

CATEGORIES = ["综合闲聊", "技术交流", "求助问答", "资源分享", "站务公告"]
SORTS = {"active": "最新回复", "new": "最新发布", "hot": "最热"}

app = Flask(__name__)


def load_secret_key():
    """密钥持久化，首次启动随机生成，避免硬编码被猜到伪造会话"""
    path = os.path.join(BASE_DIR, ".secret_key")
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            key = f.read().strip()
        if key:
            return key
    key = os.urandom(32).hex()
    with open(path, "w", encoding="utf-8") as f:
        f.write(key)
    return key


app.secret_key = os.environ.get("FORUM_SECRET") or load_secret_key()


# ---------- 数据库 ----------
def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA journal_mode=WAL")
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


@app.before_request
def touch_last_seen():
    """登录用户每次访问都刷新活跃时间，用于在线人数统计"""
    uid = session.get("uid")
    if not uid:
        return
    try:
        db = get_db()
        db.execute("UPDATE users SET last_seen=? WHERE id=?", (int(time.time()), uid))
        db.commit()
    except Exception:
        pass


def init_db():
    db = sqlite3.connect(DB_PATH)
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            avatar TEXT NOT NULL DEFAULT '',
            avatar_file TEXT NOT NULL DEFAULT '',
            bio TEXT NOT NULL DEFAULT '',
            signature TEXT NOT NULL DEFAULT '',
            last_seen INTEGER NOT NULL DEFAULT 0,
            points INTEGER NOT NULL DEFAULT 0,
            checkin_streak INTEGER NOT NULL DEFAULT 0,
            max_streak INTEGER NOT NULL DEFAULT 0,
            last_checkin TEXT NOT NULL DEFAULT '',
            is_admin INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS threads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            author TEXT NOT NULL DEFAULT '匿名',
            user_id INTEGER,
            category TEXT NOT NULL DEFAULT '综合闲聊',
            content TEXT NOT NULL,
            views INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL,
            edited_at INTEGER,
            is_pinned INTEGER NOT NULL DEFAULT 0,
            is_featured INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS replies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            thread_id INTEGER NOT NULL,
            author TEXT NOT NULL DEFAULT '匿名',
            user_id INTEGER,
            content TEXT NOT NULL,
            created_at INTEGER NOT NULL,
            FOREIGN KEY(thread_id) REFERENCES threads(id)
        );
        CREATE TABLE IF NOT EXISTS likes (
            thread_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            created_at INTEGER NOT NULL,
            UNIQUE(thread_id, user_id)
        );
        CREATE TABLE IF NOT EXISTS favorites (
            user_id INTEGER NOT NULL,
            thread_id INTEGER NOT NULL,
            created_at INTEGER NOT NULL,
            UNIQUE(user_id, thread_id)
        );
        CREATE TABLE IF NOT EXISTS notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            actor_id INTEGER,
            thread_id INTEGER,
            kind TEXT NOT NULL,
            text TEXT NOT NULL DEFAULT '',
            reply_id INTEGER,
            is_read INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_notif_user ON notifications(user_id, is_read);
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sender_id INTEGER NOT NULL,
            receiver_id INTEGER NOT NULL,
            content TEXT NOT NULL,
            is_read INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_msg_pair ON messages(sender_id, receiver_id);
        CREATE TABLE IF NOT EXISTS subscriptions (
            thread_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            created_at INTEGER NOT NULL,
            UNIQUE(thread_id, user_id)
        );
        CREATE TABLE IF NOT EXISTS follows (
            follower_id INTEGER NOT NULL,
            followee_id INTEGER NOT NULL,
            created_at INTEGER NOT NULL,
            UNIQUE(follower_id, followee_id)
        );
        CREATE TABLE IF NOT EXISTS blocks (
            blocker_id INTEGER NOT NULL,
            blocked_id INTEGER NOT NULL,
            created_at INTEGER NOT NULL,
            UNIQUE(blocker_id, blocked_id)
        );
        CREATE TABLE IF NOT EXISTS checkins (
            user_id INTEGER NOT NULL,
            day TEXT NOT NULL,
            points INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL,
            UNIQUE(user_id, day)
        );
        CREATE TABLE IF NOT EXISTS history (
            user_id INTEGER NOT NULL,
            thread_id INTEGER NOT NULL,
            visited_at INTEGER NOT NULL,
            UNIQUE(user_id, thread_id)
        );
        CREATE INDEX IF NOT EXISTS idx_history_user ON history(user_id, visited_at);
        CREATE TABLE IF NOT EXISTS reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            reporter_id INTEGER NOT NULL,
            target_type TEXT NOT NULL,
            target_id INTEGER NOT NULL,
            reason TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending',
            created_at INTEGER NOT NULL,
            UNIQUE(reporter_id, target_type, target_id)
        );
        CREATE INDEX IF NOT EXISTS idx_reports_status ON reports(status);
        CREATE TABLE IF NOT EXISTS polls (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            thread_id INTEGER NOT NULL UNIQUE,
            question TEXT NOT NULL,
            options TEXT NOT NULL,
            multiple INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS poll_votes (
            poll_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            option_index INTEGER NOT NULL,
            created_at INTEGER NOT NULL,
            UNIQUE(poll_id, user_id, option_index)
        );
        CREATE TABLE IF NOT EXISTS sensitive_words (
            word TEXT PRIMARY KEY,
            created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS visitors (
            owner_id INTEGER NOT NULL,
            visitor_id INTEGER NOT NULL,
            visited_at INTEGER NOT NULL,
            UNIQUE(owner_id, visitor_id)
        );
        CREATE INDEX IF NOT EXISTS idx_visitors_owner ON visitors(owner_id, visited_at);
        CREATE TABLE IF NOT EXISTS searches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            keyword TEXT NOT NULL,
            created_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_searches_user ON searches(user_id, created_at);
        CREATE INDEX IF NOT EXISTS idx_replies_thread ON replies(thread_id);
        CREATE INDEX IF NOT EXISTS idx_threads_cat ON threads(category);
        CREATE INDEX IF NOT EXISTS idx_likes_thread ON likes(thread_id);
        """
    )
    # 旧库迁移
    ucols = [r[1] for r in db.execute("PRAGMA table_info(users)").fetchall()]
    if "avatar" not in ucols:
        db.execute("ALTER TABLE users ADD COLUMN avatar TEXT NOT NULL DEFAULT ''")
    if "avatar_file" not in ucols:
        db.execute("ALTER TABLE users ADD COLUMN avatar_file TEXT NOT NULL DEFAULT ''")
    if "bio" not in ucols:
        db.execute("ALTER TABLE users ADD COLUMN bio TEXT NOT NULL DEFAULT ''")
    if "signature" not in ucols:
        db.execute("ALTER TABLE users ADD COLUMN signature TEXT NOT NULL DEFAULT ''")
    if "last_seen" not in ucols:
        db.execute("ALTER TABLE users ADD COLUMN last_seen INTEGER NOT NULL DEFAULT 0")
    if "points" not in ucols:
        db.execute("ALTER TABLE users ADD COLUMN points INTEGER NOT NULL DEFAULT 0")
    if "checkin_streak" not in ucols:
        db.execute("ALTER TABLE users ADD COLUMN checkin_streak INTEGER NOT NULL DEFAULT 0")
    if "max_streak" not in ucols:
        db.execute("ALTER TABLE users ADD COLUMN max_streak INTEGER NOT NULL DEFAULT 0")
    if "last_checkin" not in ucols:
        db.execute("ALTER TABLE users ADD COLUMN last_checkin TEXT NOT NULL DEFAULT ''")
    if "is_admin" not in ucols:
        db.execute("ALTER TABLE users ADD COLUMN is_admin INTEGER NOT NULL DEFAULT 0")

    ncols = [r[1] for r in db.execute("PRAGMA table_info(notifications)").fetchall()]
    if "reply_id" not in ncols:
        db.execute("ALTER TABLE notifications ADD COLUMN reply_id INTEGER")

    tcols = [r[1] for r in db.execute("PRAGMA table_info(threads)").fetchall()]
    if "user_id" not in tcols:
        db.execute("ALTER TABLE threads ADD COLUMN user_id INTEGER")
    if "edited_at" not in tcols:
        db.execute("ALTER TABLE threads ADD COLUMN edited_at INTEGER")
    if "tags" not in tcols:
        db.execute("ALTER TABLE threads ADD COLUMN tags TEXT NOT NULL DEFAULT ''")
    if "is_pinned" not in tcols:
        db.execute("ALTER TABLE threads ADD COLUMN is_pinned INTEGER NOT NULL DEFAULT 0")
    if "is_featured" not in tcols:
        db.execute("ALTER TABLE threads ADD COLUMN is_featured INTEGER NOT NULL DEFAULT 0")
    rcols = [r[1] for r in db.execute("PRAGMA table_info(replies)").fetchall()]
    if "user_id" not in rcols:
        db.execute("ALTER TABLE replies ADD COLUMN user_id INTEGER")
    if "edited_at" not in rcols:
        db.execute("ALTER TABLE replies ADD COLUMN edited_at INTEGER")

    # 首次启动预置两篇示例帖
    if db.execute("SELECT COUNT(*) FROM threads").fetchone()[0] == 0:
        now = int(time.time())
        db.executemany(
            "INSERT INTO threads(title, author, category, content, created_at) VALUES (?,?,?,?,?)",
            [
                ("欢迎来到论坛，先在这里随便聊聊吧", "站长", "站务公告",
                 "大家好！论坛刚开张，规则很简单：友善交流，不吵架。\n"
                 "发帖前记得先登录，勾选「匿名发布」可以不署名。\n"
                 "有任何建议欢迎在「站务公告」版块留言。", now),
                ("大家最近都在看什么书 / 剧 / 游戏？", "路过的旅人", "综合闲聊",
                 "最近把《三体》又翻了一遍，每次看都有新感觉。\n"
                 "你们最近有什么入坑的好东西，评论区见～", now - 3600),
            ],
        )
    # 兜底：若没有任何管理员，把最早注册的用户设为站长
    if db.execute("SELECT COUNT(*) FROM users WHERE is_admin=1").fetchone()[0] == 0:
        first = db.execute("SELECT id FROM users ORDER BY id ASC LIMIT 1").fetchone()
        if first:
            db.execute("UPDATE users SET is_admin=1 WHERE id=?", (first["id"],))
    db.commit()
    db.close()


# ---------- 工具 ----------
def fmt_time(ts):
    delta = int(time.time()) - ts
    if delta < 60:
        return "刚刚"
    if delta < 3600:
        return f"{delta // 60} 分钟前"
    if delta < 86400:
        return f"{delta // 3600} 小时前"
    if delta < 86400 * 30:
        return f"{delta // 86400} 天前"
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def fmt_date(ts):
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def fmt_datetime(ts):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))


def highlight(text, q):
    """搜索词高亮，先转义再插入 mark 标签"""
    if not q or not text:
        return escape(str(text))
    escaped = escape(str(text))
    needle = str(escape(str(q)))
    if not needle:
        return escaped
    pattern = re.compile("(" + re.escape(needle) + ")", re.I)
    return Markup(pattern.sub(
        lambda m: "<mark>" + m.group(0) + "</mark>", str(escaped)))


def render_content(text):
    """轻量 Markdown 渲染：先转义再只放行白名单标签，避免 XSS"""
    if not text:
        return ""
    src = html.escape(str(text))
    chunks = re.split(r"(```[\s\S]*?```)", src)
    pieces = []

    for chunk in chunks:
        if len(chunk) > 6 and chunk.startswith("```") and chunk.endswith("```"):
            code = chunk[3:-3].strip("\n")
            pieces.append(f"<pre><code>{code}</code></pre>")
            continue

        def img_sub(m):
            alt, url = m.group(1), m.group(2)
            if url.startswith("/static/uploads/posts/") and re.search(
                    r"\.(jpg|png|webp|gif)$", url, re.I):
                return f'<img class="post-img" src="{url}" alt="{alt}" loading="lazy">'
            return m.group(0)

        def link_sub(m):
            label, url = m.group(1), m.group(2)
            if re.match(r"^https?://[^\s\"<>]+$", url, re.I):
                return (f'<a href="{url}" target="_blank" rel="noopener noreferrer">'
                        f"{label}</a>")
            return m.group(0)

        def mention_sub(m):
            name = m.group(1)
            return f'<a class="mention" href="/u/{name}">@{name}</a>'

        chunk = re.sub(r"@([\w\u4e00-\u9fff]{1,20})", mention_sub, chunk)
        chunk = re.sub(r"!\[([^\]]*)\]\(([^)]+)\)", img_sub, chunk)
        chunk = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", link_sub, chunk)
        chunk = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", chunk)
        chunk = re.sub(r"\*\*([^*\n]+)\*\*", r"<strong>\1</strong>", chunk)

        lines = []
        for line in chunk.split("\n"):
            if line.startswith("&gt;"):
                lines.append(f"<blockquote>{line[4:].lstrip()}</blockquote>")
            else:
                lines.append(line)
        pieces.append("<p>" + "<br>".join(lines) + "</p>")

    return "".join(pieces)


def parse_tags(raw, content=""):
    """整理话题标签：手动输入 + 正文里的 #标签，去重，最多 5 个"""
    parts = re.split(r"[,，\s]+", (raw or "").strip())
    parts += re.findall(r"#([\w\u4e00-\u9fff]{1,12})", content or "")
    seen, out = set(), []
    for p in parts:
        p = p.strip().lstrip("#")
        if not p or len(p) > 12 or p in seen:
            continue
        seen.add(p)
        out.append(p)
        if len(out) >= 5:
            break
    return ",".join(out)


app.jinja_env.filters["fmt_time"] = fmt_time
app.jinja_env.filters["fmt_date"] = fmt_date
app.jinja_env.filters["fmt_datetime"] = fmt_datetime
app.jinja_env.filters["highlight"] = highlight
app.jinja_env.filters["rich"] = render_content


# ---------- 头像 ----------
AVATAR_PRESETS = ["🐱", "🐶", "🦊", "🐼", "🐻", "🐯", "🐸", "🐵",
                  "🦁", "🐨", "🐷", "🐔", "🐧", "🦄", "🐙", "🦉"]


def avatar_color(name):
    """根据用户名稳定生成配色 class"""
    if not name or name.startswith("匿名"):
        return "av-gray"
    return "av-" + str(sum(ord(c) for c in name) % 8)


app.jinja_env.filters["avatar_color"] = avatar_color


# ---------- 登录状态 ----------
def current_user():
    uid = session.get("uid")
    if not uid:
        return None
    db = get_db()
    return db.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()


@app.context_processor
def inject_user():
    try:
        user = current_user()
    except Exception:
        user = None
    unread = 0
    unread_msg = 0
    unread_reports = 0
    is_admin = bool(user and user["is_admin"])
    if user:
        try:
            unread = get_db().execute(
                "SELECT COUNT(*) FROM notifications WHERE user_id=? AND is_read=0",
                (user["id"],)).fetchone()[0]
            unread_msg = get_db().execute(
                "SELECT COUNT(*) FROM messages WHERE receiver_id=? AND is_read=0",
                (user["id"],)).fetchone()[0]
            if is_admin:
                unread_reports = get_db().execute(
                    "SELECT COUNT(*) FROM reports WHERE status='pending'").fetchone()[0]
        except Exception:
            pass
    return dict(user=user, CATEGORIES=CATEGORIES, SORTS=SORTS,
                is_admin=is_admin, unread_reports=unread_reports,
                unread_notifications=unread, unread_messages=unread_msg)


def notify(user_id, actor_id, thread_id, kind, text="", reply_id=None):
    """给楼主发站内通知；不通知自己"""
    if not user_id or user_id == actor_id:
        return
    get_db().execute(
        "INSERT INTO notifications(user_id, actor_id, thread_id, kind, text, reply_id, created_at) "
        "VALUES (?,?,?,?,?,?,?)",
        (user_id, actor_id, thread_id, kind, text[:80], reply_id, int(time.time())))


def blocked_ids(uid=None):
    """当前用户屏蔽掉的人，未登录返回空集合"""
    if not uid:
        return set()
    return {r["blocked_id"] for r in get_db().execute(
        "SELECT blocked_id FROM blocks WHERE blocker_id=?", (uid,))}


def award_points(user_id, amount):
    """给用户加积分"""
    if not user_id:
        return
    get_db().execute("UPDATE users SET points = points + ? WHERE id=?",
                     (amount, user_id))


def checkin_info(uid):
    """返回 (今日是否已签, 连续天数, 最长连续, 积分)"""
    if not uid:
        return False, 0, 0, 0
    row = get_db().execute(
        "SELECT checkin_streak, max_streak, points, last_checkin "
        "FROM users WHERE id=?", (uid,)).fetchone()
    if not row:
        return False, 0, 0, 0
    today = time.strftime("%Y-%m-%d")
    checked = row["last_checkin"] == today
    return checked, row["checkin_streak"], row["max_streak"], row["points"]


def badge_stats(uid):
    """汇总一个用户的成就统计数据"""
    db = get_db()
    s = {
        "threads": db.execute(
            "SELECT COUNT(*) FROM threads WHERE user_id=?", (uid,)).fetchone()[0],
        "replies": db.execute(
            "SELECT COUNT(*) FROM replies WHERE user_id=?", (uid,)).fetchone()[0],
        "likes": db.execute(
            "SELECT COUNT(*) FROM likes l JOIN threads t ON t.id=l.thread_id "
            "WHERE t.user_id=?", (uid,)).fetchone()[0],
        "favorites": db.execute(
            "SELECT COUNT(*) FROM favorites WHERE user_id=?", (uid,)).fetchone()[0],
        "following": db.execute(
            "SELECT COUNT(*) FROM follows WHERE follower_id=?", (uid,)).fetchone()[0],
    }
    s["max_streak"], s["points"] = checkin_info(uid)[2], checkin_info(uid)[3]
    return s


# 徽章定义：(图标, 名称, 说明, 达成条件函数, 当前值key, 目标)
BADGE_DEFS = [
    ("🐣", "初来乍到", "注册成为论坛一员", "threads", 0, lambda v: True),
    ("✍️", "初次执笔", "发布第 1 篇主题", "threads", 1, lambda v: v >= 1),
    ("📝", "笔下生花", "累计发布 10 篇主题", "threads", 10, lambda v: v >= 10),
    ("💬", "热心回帖", "累计回复 20 次", "replies", 20, lambda v: v >= 20),
    ("🔥", "签到达人", "连续签到 7 天", "max_streak", 7, lambda v: v >= 7),
    ("👑", "签到王者", "连续签到 30 天", "max_streak", 30, lambda v: v >= 30),
    ("❤️", "人气之星", "收获 10 个赞", "likes", 10, lambda v: v >= 10),
    ("⭐", "万众瞩目", "收获 50 个赞", "likes", 50, lambda v: v >= 50),
    ("📚", "收藏家", "收藏 5 个帖子", "favorites", 5, lambda v: v >= 5),
    ("🤝", "社交达人", "关注 5 位用户", "following", 5, lambda v: v >= 5),
    ("💎", "积分富豪", "积分达到 100", "points", 100, lambda v: v >= 100),
    ("🏆", "积分传奇", "积分达到 500", "points", 500, lambda v: v >= 500),
]


def compute_badges(uid):
    """计算徽章列表：[{icon,name,desc,earned,cur,target,key}]"""
    s = badge_stats(uid)
    out = []
    for icon, name, desc, key, target, cond in BADGE_DEFS:
        cur = s.get(key, 0)
        earned = cond(cur)
        out.append(dict(icon=icon, name=name, desc=desc, key=key,
                        cur=min(cur, target), target=target, earned=earned))
    return out


def filter_sensitive(text):
    """把站长配置的敏感词替换为等长星号，避免直接展示违规词"""
    if not text:
        return text
    try:
        words = [r["word"] for r in get_db().execute(
            "SELECT word FROM sensitive_words ORDER BY LENGTH(word) DESC")]
    except Exception:
        return text
    for w in words:
        if w:
            text = text.replace(w, "＊" * len(w))
    return text


def too_fast(user_id, table):
    """3 秒内不允许连续发帖/回复，防手滑也防刷屏"""
    row = get_db().execute(
        f"SELECT created_at FROM {table} WHERE user_id=? ORDER BY created_at DESC LIMIT 1",
        (user_id,)).fetchone()
    return bool(row and int(time.time()) - row["created_at"] < 3)


def can_manage(row, user):
    """判断当前用户能否管理这条内容（老数据没有 user_id 时按用户名兜底）"""
    if not user or row is None:
        return False
    uid = row["user_id"] if "user_id" in row.keys() else None
    if uid:
        return uid == user["id"]
    return row["author"] == user["username"]


app.jinja_env.globals["can_manage"] = can_manage


# ---------- 注册 / 登录 ----------
@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        confirm = request.form.get("confirm", "")
        error = None
        if not (1 <= len(username) <= 20):
            error = "用户名需要 1~20 个字符"
        elif any(c.isspace() for c in username):
            error = "用户名里不能有空格"
        elif len(password) < 6:
            error = "密码至少 6 位"
        elif password != confirm:
            error = "两次输入的密码不一致"
        elif get_db().execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            error = "这个用户名已经被注册啦"
        if not error:
            db = get_db()
            db.execute(
                "INSERT INTO users(username, password_hash, created_at) VALUES (?,?,?)",
                (username, generate_password_hash(password), int(time.time())))
            db.commit()
            uid = db.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()["id"]
            # 第一个注册的用户自动成为站长
            if db.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 1:
                db.execute("UPDATE users SET is_admin=1 WHERE id=?", (uid,))
                db.commit()
            session["uid"] = uid
            return redirect(url_for("index"))
        return render_template("register.html", error=error, username=username)
    return render_template("register.html", error=None, username="")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        row = get_db().execute(
            "SELECT * FROM users WHERE username=?", (username,)).fetchone()
        if row and check_password_hash(row["password_hash"], password):
            session["uid"] = row["id"]
            nxt = request.args.get("next") or url_for("index")
            if not nxt.startswith("/") or nxt.startswith("//"):
                nxt = url_for("index")
            return redirect(nxt)
        return render_template("login.html", error="用户名或密码不对，再试试？",
                               username=username)
    return render_template("login.html", error=None, username="")


@app.route("/logout")
def logout():
    session.pop("uid", None)
    return redirect(url_for("index"))


# ---------- 头像设置 ----------
@app.route("/settings/avatar", methods=["GET", "POST"])
def avatar_settings():
    user = current_user()
    if not user:
        return redirect(url_for("login", next=request.path))
    if request.method == "POST":
        choice = request.form.get("avatar", "")
        if choice == "__keep__":
            return redirect(url_for("avatar_settings", saved="1"))
        if choice not in AVATAR_PRESETS:
            choice = ""  # 空字符串 = 用昵称首字
        db = get_db()
        db.execute("UPDATE users SET avatar=?, avatar_file='' WHERE id=?",
                   (choice, user["id"]))
        db.commit()
        old = user["avatar_file"]
        if old:
            p = os.path.join(UPLOAD_DIR, old)
            if os.path.isfile(p):
                try:
                    os.remove(p)
                except OSError:
                    pass
        return redirect(url_for("avatar_settings", saved="1"))
    return render_template("avatar.html", presets=AVATAR_PRESETS,
                           saved=request.args.get("saved") == "1",
                           err=request.args.get("err", ""))


@app.route("/settings/avatar/upload", methods=["POST"])
def avatar_upload():
    user = current_user()
    if not user:
        return redirect(url_for("login", next=url_for("avatar_settings")))
    f = request.files.get("file")
    if not f or not f.filename:
        return redirect(url_for("avatar_settings", err="先选一张图片再上传吧"))
    ext = f.filename.rsplit(".", 1)[-1].lower() if "." in f.filename else ""
    if ext not in ALLOWED_EXT:
        return redirect(url_for("avatar_settings", err="只支持 png / jpg / gif / webp / bmp 格式"))
    data = f.read(MAX_AVATAR_BYTES + 1)
    if len(data) > MAX_AVATAR_BYTES:
        return redirect(url_for("avatar_settings", err="图片太大了，请控制在 5MB 以内"))
    try:
        probe = Image.open(io.BytesIO(data))
        probe.verify()
        img = Image.open(io.BytesIO(data)).convert("RGB")
        img = ImageOps.fit(img, (240, 240), Image.LANCZOS)
    except Exception:
        return redirect(url_for("avatar_settings", err="这个文件好像不是有效图片"))
    fname = f"u{user['id']}_{int(time.time())}.jpg"
    img.save(os.path.join(UPLOAD_DIR, fname), "JPEG", quality=88)
    old = user["avatar_file"]
    if old:
        p = os.path.join(UPLOAD_DIR, old)
        if os.path.isfile(p):
            try:
                os.remove(p)
            except OSError:
                pass
    db = get_db()
    db.execute("UPDATE users SET avatar_file=? WHERE id=?", (fname, user["id"]))
    db.commit()
    return redirect(url_for("avatar_settings", saved="1"))


@app.route("/settings/avatar/remove", methods=["POST"])
def avatar_remove():
    user = current_user()
    if not user:
        return redirect(url_for("login", next=url_for("avatar_settings")))
    old = user["avatar_file"]
    if old:
        p = os.path.join(UPLOAD_DIR, old)
        if os.path.isfile(p):
            try:
                os.remove(p)
            except OSError:
                pass
    db = get_db()
    db.execute("UPDATE users SET avatar_file='' WHERE id=?", (user["id"],))
    db.commit()
    return redirect(url_for("avatar_settings", saved="1"))


# ---------- 首页 ----------
BASE_LIST_SQL = (
    "SELECT t.*, "
    "  COUNT(r.id) AS reply_count, "
    "  MAX(u.avatar) AS author_avatar, "
    "  MAX(u.avatar_file) AS author_avatar_file, "
    "  (SELECT COUNT(*) FROM likes l WHERE l.thread_id = t.id) AS like_count, "
    "  COALESCE((SELECT MAX(r2.created_at) FROM replies r2 WHERE r2.thread_id = t.id), t.created_at) AS last_active "
    "FROM threads t "
    "LEFT JOIN replies r ON r.thread_id = t.id "
    "LEFT JOIN users u ON u.username = t.author "
)


@app.route("/")
def index():
    cat = request.args.get("cat", "")
    q = request.args.get("q", "").strip()
    tag = request.args.get("tag", "").strip()
    sort = request.args.get("sort", "active")
    # 记录登录用户的搜索词（只保留最近 30 条）
    if q:
        me = current_user()
        if me:
            _db = get_db()
            _db.execute("INSERT INTO searches(user_id, keyword, created_at) VALUES (?,?,?)",
                        (me["id"], q[:60], int(time.time())))
            _db.execute(
                "DELETE FROM searches WHERE user_id=? AND id NOT IN "
                "(SELECT id FROM searches WHERE user_id=? ORDER BY created_at DESC LIMIT 30)",
                (me["id"], me["id"]))
            _db.commit()
    if sort not in SORTS:
        sort = "active"
    page = max(1, request.args.get("page", 1, type=int))

    where = " WHERE 1=1"
    params = []
    if cat and cat in CATEGORIES:
        where += " AND t.category = ?"
        params.append(cat)
    if tag:
        where += " AND (',' || COALESCE(t.tags,'') || ',') LIKE ?"
        params.append(f"%,{tag},%")
    if q:
        where += (" AND (t.title LIKE ? OR t.content LIKE ? OR t.author LIKE ? "
                  "OR EXISTS (SELECT 1 FROM replies rr WHERE rr.thread_id=t.id "
                  "AND rr.content LIKE ?))")
        params += [f"%{q}%"] * 4

    blocked = blocked_ids(session.get("uid"))
    if blocked:
        ph = ",".join("?" * len(blocked))
        where += f" AND t.user_id NOT IN ({ph})"
        params += list(blocked)

    db = get_db()
    total = db.execute("SELECT COUNT(*) FROM threads t" + where, params).fetchone()[0]
    pages = max(1, math.ceil(total / PAGE_SIZE))
    page = min(page, pages)
    offset = (page - 1) * PAGE_SIZE

    order = {
        "active": "last_active DESC",
        "new": "t.created_at DESC",
        "hot": "like_count DESC, reply_count DESC, t.created_at DESC",
    }[sort]
    sql = (BASE_LIST_SQL + where +
           f" GROUP BY t.id ORDER BY t.is_pinned DESC, {order} LIMIT ? OFFSET ?")
    threads = db.execute(sql, params + [PAGE_SIZE, offset]).fetchall()

    liked = set()
    if user_ctx := current_user():
        liked = {r["thread_id"] for r in db.execute(
            "SELECT thread_id FROM likes WHERE user_id=?", (user_ctx["id"],))}

    stats = {
        "threads": db.execute("SELECT COUNT(*) FROM threads").fetchone()[0],
        "replies": db.execute("SELECT COUNT(*) FROM replies").fetchone()[0],
        "users": db.execute("SELECT COUNT(*) FROM users").fetchone()[0],
        "online": db.execute("SELECT COUNT(*) FROM users WHERE last_seen > ?",
                             (int(time.time()) - 300,)).fetchone()[0],
    }
    tag_counter = {}
    for row in db.execute("SELECT tags FROM threads WHERE tags != ''"):
        for tg in (row["tags"] or "").split(","):
            if tg:
                tag_counter[tg] = tag_counter.get(tg, 0) + 1
    hot_tags = sorted(tag_counter.items(), key=lambda x: (-x[1], x[0]))[:15]

    return render_template("index.html", threads=threads, cat=cat, q=q,
                           tag=tag, hot_tags=hot_tags,
                           sort=sort, page=page, pages=pages, total=total,
                           liked=liked, stats=stats)


# ---------- 发帖 / 编辑 / 删除 ----------
@app.route("/new", methods=["GET", "POST"])
def new_thread():
    user = current_user()
    if not user:
        return redirect(url_for("login", next=request.path))
    if request.method == "POST":
        if too_fast(user["id"], "threads"):
            return render_template("new.html", error="发太快啦，歇 3 秒再发～",
                                   form=request.form)
        title = filter_sensitive(request.form.get("title", "").strip())
        anonymous = request.form.get("anonymous") == "1"
        author = "匿名用户" if anonymous else user["username"]
        category = request.form.get("category", "")
        content = filter_sensitive(request.form.get("content", "").strip()[:20000])
        tags_raw = request.form.get("tags", "")
        error = None
        if not title:
            error = "标题不能为空"
        elif not content:
            error = "正文不能为空"
        elif category not in CATEGORIES:
            error = "请选择一个版块"
        if not error:
            db = get_db()
            cur = db.execute(
                "INSERT INTO threads(title, author, user_id, category, content, tags, created_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (title[:100], author, user["id"], category, content,
                 parse_tags(tags_raw, content), int(time.time())))
            new_tid = cur.lastrowid
            # 可选投票：问题 + 每行一个选项（最多 10 个）
            pq = request.form.get("poll_question", "").strip()[:120]
            raw_options = request.form.get("poll_options", "")
            opts = [line.strip()[:60] for line in raw_options.replace("\r", "").split("\n") if line.strip()][:10]
            if pq and len(opts) >= 2:
                db.execute(
                    "INSERT INTO polls(thread_id, question, options, multiple, created_at) "
                    "VALUES (?,?,?,?,?)",
                    (new_tid, pq, json.dumps(opts, ensure_ascii=False),
                     1 if request.form.get("poll_multiple") == "1" else 0,
                     int(time.time())))
            award_points(user["id"], 5)  # 发帖 +5 积分
            # 关注TA的人收到发帖提醒；匿名帖不暴露身份
            followers = db.execute(
                "SELECT follower_id FROM follows WHERE followee_id=?",
                (user["id"],)).fetchall()
            for f in followers:
                if f["follower_id"] != user["id"]:
                    notify(f["follower_id"], None if anonymous else user["id"],
                           new_tid, "follow_post", title[:80])
            # 正文 @到的人也收到提醒
            for name in set(re.findall(r"@([\w\u4e00-\u9fff]{1,20})", content)):
                target = db.execute("SELECT id FROM users WHERE username=?",
                                    (name,)).fetchone()
                if target and target["id"] != user["id"]:
                    notify(target["id"], None if anonymous else user["id"],
                           new_tid, "mention", content[:80])
            db.commit()
            return redirect(url_for("index"))
        return render_template("new.html", error=error, form=request.form)
    return render_template("new.html", error=None, form={})


@app.route("/thread/<int:tid>/edit", methods=["GET", "POST"])
def edit_thread(tid):
    user = current_user()
    db = get_db()
    t = db.execute("SELECT * FROM threads WHERE id=?", (tid,)).fetchone()
    if not t:
        abort(404)
    if not can_manage(t, user):
        abort(403)
    if request.method == "POST":
        title = filter_sensitive(request.form.get("title", "").strip())
        category = request.form.get("category", "")
        content = filter_sensitive(request.form.get("content", "").strip()[:20000])
        tags_raw = request.form.get("tags", "")
        error = None
        if not title:
            error = "标题不能为空"
        elif not content:
            error = "正文不能为空"
        elif category not in CATEGORIES:
            error = "请选择一个版块"
        if not error:
            # 编辑后不再引用的插图，顺手清掉文件
            old_imgs = set(re.findall(
                r"/static/uploads/posts/[A-Za-z0-9_.-]+", t["content"] or ""))
            new_imgs = set(re.findall(r"/static/uploads/posts/[A-Za-z0-9_.-]+", content))
            for url in old_imgs - new_imgs:
                p = os.path.join(BASE_DIR, url.lstrip("/"))
                if os.path.isfile(p):
                    try:
                        os.remove(p)
                    except OSError:
                        pass
            db.execute(
                "UPDATE threads SET title=?, category=?, content=?, tags=?, edited_at=? WHERE id=?",
                (title[:100], category, content, parse_tags(tags_raw, content),
                 int(time.time()), tid))
            db.commit()
            return redirect(url_for("thread", tid=tid))
        return render_template("new.html", error=error, form=request.form,
                               editing=t, categories=CATEGORIES)
    return render_template("new.html", error=None, form={}, editing=t)


@app.route("/thread/<int:tid>/delete", methods=["POST"])
def delete_thread(tid):
    user = current_user()
    db = get_db()
    t = db.execute("SELECT * FROM threads WHERE id=?", (tid,)).fetchone()
    if not t:
        abort(404)
    if not can_manage(t, user):
        abort(403)
    # 清掉正文里上传过的插图，别留垃圾文件
    for url in re.findall(r"/static/uploads/posts/[A-Za-z0-9_.-]+", t["content"] or ""):
        p = os.path.join(BASE_DIR, url.lstrip("/"))
        if os.path.isfile(p):
            try:
                os.remove(p)
            except OSError:
                pass
    db.execute("DELETE FROM replies WHERE thread_id=?", (tid,))
    db.execute("DELETE FROM likes WHERE thread_id=?", (tid,))
    db.execute("DELETE FROM favorites WHERE thread_id=?", (tid,))
    db.execute("DELETE FROM subscriptions WHERE thread_id=?", (tid,))
    db.execute("DELETE FROM notifications WHERE thread_id=?", (tid,))
    db.execute("DELETE FROM poll_votes WHERE poll_id IN (SELECT id FROM polls WHERE thread_id=?)", (tid,))
    db.execute("DELETE FROM polls WHERE thread_id=?", (tid,))
    db.execute("DELETE FROM threads WHERE id=?", (tid,))
    db.commit()
    return redirect(url_for("index"))


@app.route("/reply/<int:rid>/delete", methods=["POST"])
def delete_reply(rid):
    user = current_user()
    db = get_db()
    r = db.execute("SELECT * FROM replies WHERE id=?", (rid,)).fetchone()
    if not r:
        abort(404)
    if not can_manage(r, user):
        abort(403)
    db.execute("DELETE FROM replies WHERE id=?", (rid,))
    db.commit()
    return redirect(url_for("thread", tid=r["thread_id"]))


# ---------- 帖子详情 ----------
@app.route("/reply/<int:rid>/edit", methods=["GET", "POST"])
def edit_reply(rid):
    user = current_user()
    db = get_db()
    r = db.execute("SELECT * FROM replies WHERE id=?", (rid,)).fetchone()
    if not r:
        abort(404)
    if not can_manage(r, user):
        abort(403)
    if request.method == "POST":
        content = filter_sensitive(request.form.get("content", "").strip()[:20000])
        if content:
            old_imgs = set(re.findall(
                r"/static/uploads/posts/[A-Za-z0-9_.-]+", r["content"] or ""))
            new_imgs = set(re.findall(r"/static/uploads/posts/[A-Za-z0-9_.-]+", content))
            for url in old_imgs - new_imgs:
                p = os.path.join(BASE_DIR, url.lstrip("/"))
                if os.path.isfile(p):
                    try:
                        os.remove(p)
                    except OSError:
                        pass
            db.execute("UPDATE replies SET content=?, edited_at=? WHERE id=?",
                       (content, int(time.time()), rid))
            db.commit()
        return redirect(url_for("thread", tid=r["thread_id"]) + "#reply-" + str(rid))
    return render_template("reply_edit.html", r=r)


@app.route("/thread/<int:tid>", methods=["GET", "POST"])
def thread(tid):
    db = get_db()
    row = db.execute("SELECT id, user_id FROM threads WHERE id=?", (tid,)).fetchone()
    if not row:
        abort(404)

    user = current_user()
    if request.method == "POST":
        if not user:
            return redirect(url_for("login", next=request.path))
        if too_fast(user["id"], "replies"):
            flash("回复太快啦，歇 3 秒再发～")
            return redirect(url_for("thread", tid=tid))
        anonymous = request.form.get("anonymous") == "1"
        author = "匿名用户" if anonymous else user["username"]
        content = filter_sensitive(request.form.get("content", "").strip())
        rid = None
        if content:
            if len(content) > 20000:
                content = content[:20000]
            cur = db.execute(
                "INSERT INTO replies(thread_id, author, user_id, content, created_at) "
                "VALUES (?,?,?,?,?)",
                (tid, author, user["id"], content, int(time.time())))
            rid = cur.lastrowid
            award_points(user["id"], 2)  # 回帖 +2 积分
            actor = None if anonymous else user["id"]
            # 楼主收到回复通知
            notify(row["user_id"], actor, tid, "reply", content, reply_id=rid)
            # 关注这个帖子的人也收到
            subs = db.execute(
                "SELECT user_id FROM subscriptions WHERE thread_id=?",
                (tid,)).fetchall()
            sub_ids = {s["user_id"] for s in subs}
            for uid in sub_ids:
                if uid not in (row["user_id"], user["id"]):
                    notify(uid, actor, tid, "follow_reply", content, reply_id=rid)
            # @到的人收到提及通知（匿名回复不暴露身份）
            for name in set(re.findall(r"@([\w\u4e00-\u9fff]{1,20})", content)):
                target = db.execute(
                    "SELECT id FROM users WHERE username=?", (name,)).fetchone()
                if (target and target["id"] != user["id"]
                        and target["id"] != row["user_id"]
                        and target["id"] not in sub_ids):
                    notify(target["id"], actor, tid, "mention", content, reply_id=rid)
            db.commit()
        total = db.execute("SELECT COUNT(*) FROM replies WHERE thread_id=?",
                           (tid,)).fetchone()[0]
        last_page = max(1, math.ceil(total / 20))
        target = url_for("thread", tid=tid, rp=last_page)
        if rid:
            target += "#reply-" + str(rid)
        return redirect(target)

    db.execute("UPDATE threads SET views = views + 1 WHERE id=?", (tid,))
    if user:
        db.execute(
            "INSERT INTO history(user_id, thread_id, visited_at) VALUES (?,?,?) "
            "ON CONFLICT(user_id, thread_id) DO UPDATE SET visited_at=excluded.visited_at",
            (user["id"], tid, int(time.time())))
    db.commit()

    t = db.execute(
        "SELECT t.*, u.avatar AS author_avatar, u.avatar_file AS author_avatar_file, "
        "  u.signature AS author_signature, "
        "  (SELECT COUNT(*) FROM likes l WHERE l.thread_id = t.id) AS like_count "
        "FROM threads t LEFT JOIN users u ON u.username = t.author WHERE t.id=?",
        (tid,)).fetchone()
    blocked = blocked_ids(session.get("uid"))
    reply_sql = (
        "SELECT r.*, u.avatar AS author_avatar, u.avatar_file AS author_avatar_file, "
        "  u.signature AS author_signature "
        "FROM replies r LEFT JOIN users u ON u.username = r.author "
        "WHERE r.thread_id=?")
    reply_params = [tid]
    if blocked:
        ph = ",".join("?" * len(blocked))
        reply_sql += f" AND r.user_id NOT IN ({ph})"
        reply_params += list(blocked)
    total_replies = db.execute(
        "SELECT COUNT(*) FROM replies WHERE thread_id=?", (tid,)).fetchone()[0]
    reply_pages = max(1, math.ceil(total_replies / 20))
    reply_page = max(1, min(request.args.get("rp", 1, type=int), reply_pages))
    replies = db.execute(
        reply_sql + " ORDER BY r.created_at ASC LIMIT 20 OFFSET ?",
        reply_params + [(reply_page - 1) * 20]).fetchall()
    liked = False
    favorited = False
    subscribed = False
    if user:
        liked = bool(db.execute(
            "SELECT 1 FROM likes WHERE thread_id=? AND user_id=?",
            (tid, user["id"])).fetchone())
        favorited = bool(db.execute(
            "SELECT 1 FROM favorites WHERE thread_id=? AND user_id=?",
            (tid, user["id"])).fetchone())
        subscribed = bool(db.execute(
            "SELECT 1 FROM subscriptions WHERE thread_id=? AND user_id=?",
            (tid, user["id"])).fetchone())
    prev_t = db.execute(
        "SELECT id, title FROM threads WHERE created_at < ? "
        "ORDER BY created_at DESC LIMIT 1", (t["created_at"],)).fetchone()
    next_t = db.execute(
        "SELECT id, title FROM threads WHERE created_at > ? "
        "ORDER BY created_at ASC LIMIT 1", (t["created_at"],)).fetchone()

    poll = db.execute("SELECT * FROM polls WHERE thread_id=?", (tid,)).fetchone()
    poll_options, poll_counts, has_voted = [], [], False
    if poll:
        poll_options = json.loads(poll["options"])
        poll_counts = [0] * len(poll_options)
        for v in db.execute(
                "SELECT option_index, COUNT(*) AS c FROM poll_votes "
                "WHERE poll_id=? GROUP BY option_index", (poll["id"],)):
            if 0 <= v["option_index"] < len(poll_counts):
                poll_counts[v["option_index"]] = v["c"]
        if user:
            has_voted = bool(db.execute(
                "SELECT 1 FROM poll_votes WHERE poll_id=? AND user_id=?",
                (poll["id"], user["id"])).fetchone())

    return render_template("thread.html", t=t, replies=replies, liked=liked,
                           favorited=favorited, subscribed=subscribed,
                           prev_t=prev_t, next_t=next_t, poll=poll,
                           poll_options=poll_options, poll_counts=poll_counts,
                           poll_total=sum(poll_counts), has_voted=has_voted,
                           reply_page=reply_page, reply_pages=reply_pages,
                           total_replies=total_replies)


@app.route("/thread/<int:tid>/vote", methods=["POST"])
def vote_poll(tid):
    user = current_user()
    if not user:
        return redirect(url_for("login", next=url_for("thread", tid=tid)))
    db = get_db()
    poll = db.execute("SELECT * FROM polls WHERE thread_id=?", (tid,)).fetchone()
    if not poll:
        abort(404)
    opts = json.loads(poll["options"])
    picked = []
    for raw in request.form.getlist("option"):
        if raw.isdigit() and 0 <= int(raw) < len(opts) and int(raw) not in picked:
            picked.append(int(raw))
    if not picked:
        flash("请至少选择一个选项")
        return redirect(url_for("thread", tid=tid))
    if not poll["multiple"]:
        picked = picked[:1]
    if db.execute("SELECT 1 FROM poll_votes WHERE poll_id=? AND user_id=?",
                  (poll["id"], user["id"])).fetchone():
        flash("你已经投过票啦")
        return redirect(url_for("thread", tid=tid))
    now = int(time.time())
    for idx in picked:
        db.execute(
            "INSERT OR IGNORE INTO poll_votes(poll_id, user_id, option_index, created_at) "
            "VALUES (?,?,?,?)", (poll["id"], user["id"], idx, now))
    award_points(user["id"], 1)
    db.commit()
    flash("投票成功，+1 积分")
    return redirect(url_for("thread", tid=tid))


@app.route("/thread/<int:tid>/like", methods=["POST"])
def like_thread(tid):
    user = current_user()
    if not user:
        return redirect(url_for("login", next=url_for("thread", tid=tid)))
    db = get_db()
    row = db.execute("SELECT user_id FROM threads WHERE id=?", (tid,)).fetchone()
    if not row:
        abort(404)
    exists = db.execute(
        "SELECT 1 FROM likes WHERE thread_id=? AND user_id=?",
        (tid, user["id"])).fetchone()
    if exists:
        db.execute("DELETE FROM likes WHERE thread_id=? AND user_id=?",
                   (tid, user["id"]))
    else:
        db.execute("INSERT INTO likes(thread_id, user_id, created_at) VALUES (?,?,?)",
                   (tid, user["id"], int(time.time())))
        notify(row["user_id"], user["id"], tid, "like", "")
    db.commit()
    return redirect(url_for("thread", tid=tid))


# ---------- 个人简介 ----------
@app.route("/settings/profile", methods=["GET", "POST"])
def profile_settings():
    user = current_user()
    if not user:
        return redirect(url_for("login", next=request.path))
    if request.method == "POST":
        bio = request.form.get("bio", "").strip()[:200]
        signature = request.form.get("signature", "").strip()[:100]
        db = get_db()
        db.execute("UPDATE users SET bio=?, signature=? WHERE id=?",
                   (bio, signature, user["id"]))
        db.commit()
        return redirect(url_for("profile_settings", saved="1"))
    return render_template("profile_settings.html",
                           saved=request.args.get("saved") == "1")


# ---------- @提及补全 ----------
@app.route("/api/users")
def api_users():
    user = current_user()
    if not user:
        return jsonify(users=[])
    q = request.args.get("q", "").strip()[:20]
    db = get_db()
    if q:
        rows = db.execute(
            "SELECT username, bio FROM users WHERE username LIKE ? "
            "AND id != ? ORDER BY username LIMIT 8", (f"%{q}%", user["id"])).fetchall()
    else:
        rows = db.execute(
            "SELECT username, bio FROM users WHERE id != ? "
            "ORDER BY last_seen DESC LIMIT 8", (user["id"],)).fetchall()
    return jsonify(users=[{
        "username": r["username"],
        "bio": (r["bio"] or "")[:40],
    } for r in rows])


# ---------- 正文插图 ----------
@app.route("/upload/image", methods=["POST"])
def upload_image():
    user = current_user()
    if not user:
        return jsonify(error="先登录才能插图哦"), 401
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify(error="没收到图片"), 400
    ext = f.filename.rsplit(".", 1)[-1].lower() if "." in f.filename else ""
    if ext not in ALLOWED_EXT:
        return jsonify(error="只支持常见图片格式"), 400
    data = f.read(MAX_AVATAR_BYTES + 1)
    if len(data) > MAX_AVATAR_BYTES:
        return jsonify(error="图片请小于 5MB"), 400
    try:
        probe = Image.open(io.BytesIO(data))
        probe.verify()
        img = Image.open(io.BytesIO(data)).convert("RGB")
        img.thumbnail((1600, 1600), Image.LANCZOS)
    except Exception:
        return jsonify(error="这个文件好像不是有效图片"), 400
    fname = f"p{user['id']}_{os.urandom(6).hex()}.jpg"
    img.save(os.path.join(POST_IMG_DIR, fname), "JPEG", quality=85)
    return jsonify(url="/static/uploads/posts/" + fname)


# ---------- 通知 ----------
NOTIF_PAGE_SIZE = 20


@app.route("/notifications")
def notifications():
    user = current_user()
    if not user:
        return redirect(url_for("login", next=request.path))
    db = get_db()
    page = max(1, request.args.get("page", 1, type=int))
    total = db.execute("SELECT COUNT(*) FROM notifications WHERE user_id=?",
                       (user["id"],)).fetchone()[0]
    pages = max(1, math.ceil(total / NOTIF_PAGE_SIZE))
    page = min(page, pages)
    rows = db.execute(
        "SELECT n.*, u.username AS actor_name, u.avatar AS actor_avatar, "
        "  u.avatar_file AS actor_avatar_file, t.title AS thread_title "
        "FROM notifications n "
        "LEFT JOIN users u ON u.id = n.actor_id "
        "LEFT JOIN threads t ON t.id = n.thread_id "
        "WHERE n.user_id=? ORDER BY n.created_at DESC LIMIT ? OFFSET ?",
        (user["id"], NOTIF_PAGE_SIZE, (page - 1) * NOTIF_PAGE_SIZE)).fetchall()
    return render_template("notifications.html", rows=rows,
                           page=page, pages=pages, total=total)


@app.route("/notifications/read", methods=["POST"])
def notifications_read():
    user = current_user()
    if not user:
        return redirect(url_for("login", next=request.path))
    db = get_db()
    db.execute("UPDATE notifications SET is_read=1 WHERE user_id=?",
               (user["id"],))
    db.commit()
    return redirect(url_for("notifications"))


# ---------- 关注帖子 ----------
@app.route("/thread/<int:tid>/subscribe", methods=["POST"])
def subscribe_thread(tid):
    user = current_user()
    if not user:
        return redirect(url_for("login", next=url_for("thread", tid=tid)))
    db = get_db()
    if not db.execute("SELECT 1 FROM threads WHERE id=?", (tid,)).fetchone():
        abort(404)
    exists = db.execute(
        "SELECT 1 FROM subscriptions WHERE thread_id=? AND user_id=?",
        (tid, user["id"])).fetchone()
    if exists:
        db.execute("DELETE FROM subscriptions WHERE thread_id=? AND user_id=?",
                   (tid, user["id"]))
    else:
        db.execute(
            "INSERT INTO subscriptions(thread_id, user_id, created_at) VALUES (?,?,?)",
            (tid, user["id"], int(time.time())))
    db.commit()
    return redirect(url_for("thread", tid=tid))


# ---------- 私信 ----------
@app.route("/messages")
def messages():
    user = current_user()
    if not user:
        return redirect(url_for("login", next=request.path))
    db = get_db()
    rows = db.execute(
        "SELECT * FROM messages WHERE sender_id=? OR receiver_id=? ORDER BY id DESC",
        (user["id"], user["id"])).fetchall()
    blocked = blocked_ids(user["id"])
    seen = set()
    chats = []
    for m in rows:
        other_id = m["receiver_id"] if m["sender_id"] == user["id"] else m["sender_id"]
        if other_id in blocked or other_id in seen:
            continue
        seen.add(other_id)
        other = db.execute(
            "SELECT id, username, avatar, avatar_file FROM users WHERE id=?",
            (other_id,)).fetchone()
        if not other:
            continue
        unread = db.execute(
            "SELECT COUNT(*) FROM messages WHERE sender_id=? AND receiver_id=? "
            "AND is_read=0", (other_id, user["id"])).fetchone()[0]
        chats.append(dict(other=other, last=m, unread=unread))
    return render_template("messages.html", chats=chats)


@app.route("/messages/<int:other_id>", methods=["GET", "POST"])
def conversation(other_id):
    user = current_user()
    if not user:
        return redirect(url_for("login", next=request.path))
    db = get_db()
    if other_id == user["id"]:
        abort(404)
    other = db.execute("SELECT * FROM users WHERE id=?", (other_id,)).fetchone()
    if not other or other_id in blocked_ids(user["id"]):
        abort(404)
    if request.method == "POST":
        content = filter_sensitive(request.form.get("content", "").strip()[:1000])
        if content:
            db.execute(
                "INSERT INTO messages(sender_id, receiver_id, content, created_at) "
                "VALUES (?,?,?,?)",
                (user["id"], other_id, content, int(time.time())))
        db.execute(
            "UPDATE messages SET is_read=1 WHERE sender_id=? AND receiver_id=?",
            (other_id, user["id"]))
        db.commit()
        return redirect(url_for("conversation", other_id=other_id))
    msgs = db.execute(
        "SELECT * FROM messages WHERE (sender_id=? AND receiver_id=?) "
        "OR (sender_id=? AND receiver_id=?) ORDER BY id ASC",
        (user["id"], other_id, other_id, user["id"])).fetchall()
    db.execute(
        "UPDATE messages SET is_read=1 WHERE sender_id=? AND receiver_id=? AND is_read=0",
        (other_id, user["id"]))
    db.commit()
    return render_template("conversation.html", other=other, msgs=msgs)


# ---------- 收藏 ----------
@app.route("/thread/<int:tid>/favorite", methods=["POST"])
def favorite_thread(tid):
    user = current_user()
    if not user:
        return redirect(url_for("login", next=url_for("thread", tid=tid)))
    db = get_db()
    if not db.execute("SELECT 1 FROM threads WHERE id=?", (tid,)).fetchone():
        abort(404)
    exists = db.execute(
        "SELECT 1 FROM favorites WHERE thread_id=? AND user_id=?",
        (tid, user["id"])).fetchone()
    if exists:
        db.execute("DELETE FROM favorites WHERE thread_id=? AND user_id=?",
                   (tid, user["id"]))
    else:
        db.execute("INSERT INTO favorites(thread_id, user_id, created_at) VALUES (?,?,?)",
                   (tid, user["id"], int(time.time())))
    db.commit()
    return redirect(url_for("thread", tid=tid))


@app.route("/favorites")
def favorites():
    user = current_user()
    if not user:
        return redirect(url_for("login", next=request.path))
    db = get_db()
    rows = db.execute(
        "SELECT t.id, t.title, t.category, t.author, t.created_at, "
        "  (SELECT COUNT(*) FROM replies r WHERE r.thread_id = t.id) AS reply_count, "
        "  u.avatar AS author_avatar, u.avatar_file AS author_avatar_file "
        "FROM favorites f JOIN threads t ON t.id = f.thread_id "
        "LEFT JOIN users u ON u.username = t.author "
        "WHERE f.user_id=? ORDER BY f.created_at DESC",
        (user["id"],)).fetchall()
    return render_template("favorites.html", rows=rows)


# ---------- 浏览历史 / 手气不错 ----------
@app.route("/history")
def history():
    user = current_user()
    if not user:
        return redirect(url_for("login", next=request.path))
    rows = get_db().execute(
        "SELECT t.id, t.title, t.category, t.author, h.visited_at, "
        "  (SELECT COUNT(*) FROM replies r WHERE r.thread_id = t.id) AS reply_count "
        "FROM history h JOIN threads t ON t.id = h.thread_id "
        "WHERE h.user_id=? ORDER BY h.visited_at DESC LIMIT 100",
        (user["id"],)).fetchall()
    return render_template("history.html", rows=rows)


@app.route("/history/clear", methods=["POST"])
def history_clear():
    user = current_user()
    if not user:
        return redirect(url_for("login", next=request.path))
    get_db().execute("DELETE FROM history WHERE user_id=?", (user["id"],))
    get_db().commit()
    flash("浏览历史已清空")
    return redirect(url_for("history"))


@app.route("/search/history")
def search_history():
    user = current_user()
    if not user:
        return redirect(url_for("login", next=request.path))
    rows = get_db().execute(
        "SELECT keyword, COUNT(*) AS cnt, MAX(created_at) AS last_at "
        "FROM searches WHERE user_id=? GROUP BY keyword ORDER BY last_at DESC LIMIT 50",
        (user["id"],)).fetchall()
    return render_template("search_history.html", rows=rows)


@app.route("/search/history/clear", methods=["POST"])
def search_history_clear():
    user = current_user()
    if not user:
        return redirect(url_for("login", next=request.path))
    db = get_db()
    db.execute("DELETE FROM searches WHERE user_id=?", (user["id"],))
    db.commit()
    flash("搜索历史已清空")
    return redirect(url_for("search_history"))


@app.route("/random")
def random_thread():
    row = get_db().execute("SELECT id FROM threads ORDER BY RANDOM() LIMIT 1").fetchone()
    if not row:
        return redirect(url_for("index"))
    return redirect(url_for("thread", tid=row["id"]))


# ---------- 举报 ----------
REPORT_REASONS = ["垃圾广告", "人身攻击", "色情低俗", "无关灌水", "其他"]


@app.route("/report/<kind>/<int:target_id>", methods=["POST"])
def report(kind, target_id):
    user = current_user()
    if not user:
        return redirect(url_for("login", next=request.path))
    if kind not in ("thread", "reply"):
        abort(400)
    db = get_db()
    table = "threads" if kind == "thread" else "replies"
    target = db.execute(f"SELECT id, user_id FROM {table} WHERE id=?", (target_id,)).fetchone()
    if not target:
        abort(404)
    if target["user_id"] == user["id"]:
        flash("不能举报自己的内容哦")
        return redirect(url_for("index"))
    reason = request.form.get("reason", "其他")
    if reason not in REPORT_REASONS:
        reason = "其他"
    exists = db.execute(
        "SELECT 1 FROM reports WHERE reporter_id=? AND target_type=? AND target_id=?",
        (user["id"], kind, target_id)).fetchone()
    if exists:
        flash("你已经举报过这条内容了，我们会尽快处理")
    else:
        db.execute(
            "INSERT INTO reports(reporter_id, target_type, target_id, reason, created_at) "
            "VALUES (?,?,?,?,?)",
            (user["id"], kind, target_id, reason, int(time.time())))
        db.commit()
        flash("举报已提交，感谢你维护社区氛围")
    if kind == "thread":
        return redirect(url_for("thread", tid=target_id))
    return redirect(request.referrer or url_for("index"))


@app.route("/reports")
def reports():
    user = current_user()
    if not user:
        return redirect(url_for("login", next=request.path))
    db = get_db()
    if user["is_admin"]:
        rows = db.execute(
            "SELECT rp.*, u.username AS reporter_name, "
            "  CASE rp.target_type WHEN 'thread' THEN t.title ELSE "
            "    (SELECT title FROM threads WHERE id=r.thread_id) END AS target_title, "
            "  CASE rp.target_type WHEN 'thread' THEN t.user_id ELSE r.user_id END AS target_owner "
            "FROM reports rp "
            "LEFT JOIN users u ON u.id = rp.reporter_id "
            "LEFT JOIN threads t ON rp.target_type='thread' AND t.id=rp.target_id "
            "LEFT JOIN replies r ON rp.target_type='reply' AND r.id=rp.target_id "
            "ORDER BY rp.status='resolved', rp.created_at DESC").fetchall()
    else:
        rows = db.execute(
            "SELECT rp.*, "
            "  CASE rp.target_type WHEN 'thread' THEN t.title ELSE "
            "    (SELECT title FROM threads WHERE id=r.thread_id) END AS target_title "
            "FROM reports rp "
            "LEFT JOIN threads t ON rp.target_type='thread' AND t.id=rp.target_id "
            "LEFT JOIN replies r ON rp.target_type='reply' AND r.id=rp.target_id "
            "WHERE rp.reporter_id=? ORDER BY rp.created_at DESC", (user["id"],)).fetchall()
    return render_template("reports.html", rows=rows, is_admin=bool(user["is_admin"]),
                           reasons=REPORT_REASONS)


@app.route("/reports/<int:rid>/resolve", methods=["POST"])
def report_resolve(rid):
    user = current_user()
    if not user or not user["is_admin"]:
        abort(403)
    db = get_db()
    db.execute("UPDATE reports SET status='resolved' WHERE id=?", (rid,))
    db.commit()
    return redirect(url_for("reports"))


# ---------- 站长管理 ----------
@app.route("/admin")
def admin_panel():
    user = current_user()
    if not user:
        return redirect(url_for("login", next=request.path))
    if not user["is_admin"]:
        abort(403)
    db = get_db()
    page = max(1, request.args.get("page", 1, type=int))
    total = db.execute("SELECT COUNT(*) FROM threads").fetchone()[0]
    pages = max(1, math.ceil(total / 20))
    page = min(page, pages)
    rows = db.execute(
        BASE_LIST_SQL + " GROUP BY t.id ORDER BY t.is_pinned DESC, t.created_at DESC "
        "LIMIT 20 OFFSET ?", ((page - 1) * 20,)).fetchall()
    words = db.execute("SELECT word FROM sensitive_words ORDER BY word").fetchall()
    return render_template("admin.html", rows=rows, page=page, pages=pages,
                           total=total, words=words)


@app.route("/admin/thread/<int:tid>/<op>", methods=["POST"])
def admin_thread_op(tid, op):
    user = current_user()
    if not user or not user["is_admin"]:
        abort(403)
    if op not in ("pin", "feature"):
        abort(404)
    db = get_db()
    row = db.execute("SELECT is_pinned, is_featured FROM threads WHERE id=?",
                     (tid,)).fetchone()
    if not row:
        abort(404)
    if op == "pin":
        db.execute("UPDATE threads SET is_pinned=? WHERE id=?",
                   (0 if row["is_pinned"] else 1, tid))
        flash("已切换置顶状态")
    else:
        db.execute("UPDATE threads SET is_featured=? WHERE id=?",
                   (0 if row["is_featured"] else 1, tid))
        flash("已切换精华状态")
    db.commit()
    return redirect(request.referrer or url_for("admin_panel"))


@app.route("/admin/words/add", methods=["POST"])
def admin_word_add():
    user = current_user()
    if not user or not user["is_admin"]:
        abort(403)
    word = request.form.get("word", "").strip()[:20]
    if word:
        db = get_db()
        db.execute("INSERT OR IGNORE INTO sensitive_words(word, created_at) VALUES (?,?)",
                   (word, int(time.time())))
        db.commit()
        flash("敏感词已添加")
    return redirect(url_for("admin_panel"))


@app.route("/admin/words/delete", methods=["POST"])
def admin_word_delete():
    user = current_user()
    if not user or not user["is_admin"]:
        abort(403)
    word = request.form.get("word", "")
    db = get_db()
    db.execute("DELETE FROM sensitive_words WHERE word=?", (word,))
    db.commit()
    flash("敏感词已删除")
    return redirect(url_for("admin_panel"))


# ---------- 个人主页 ----------
@app.route("/u/<username>")
def profile(username):
    db = get_db()
    user = current_user()
    person = db.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    if not person:
        abort(404)
    # 记录访客（自己访问自己不记）
    if user and user["id"] != person["id"]:
        db.execute(
            "INSERT INTO visitors(owner_id, visitor_id, visited_at) VALUES (?,?,?) "
            "ON CONFLICT(owner_id, visitor_id) DO UPDATE SET visited_at=excluded.visited_at",
            (person["id"], user["id"], int(time.time())))
        db.commit()
    recent_visitors = db.execute(
        "SELECT u.username, u.avatar, u.avatar_file, v.visited_at "
        "FROM visitors v JOIN users u ON u.id=v.visitor_id "
        "WHERE v.owner_id=? ORDER BY v.visited_at DESC LIMIT 8",
        (person["id"],)).fetchall()
    page = max(1, request.args.get("page", 1, type=int))
    total = db.execute(
        "SELECT COUNT(*) FROM threads WHERE user_id=? AND author=?",
        (person["id"], person["username"])).fetchone()[0]
    pages = max(1, math.ceil(total / PAGE_SIZE))
    page = min(page, pages)
    threads = db.execute(
        BASE_LIST_SQL + " WHERE t.user_id=? AND t.author=? "
        "GROUP BY t.id ORDER BY t.created_at DESC LIMIT ? OFFSET ?",
        (person["id"], person["username"], PAGE_SIZE, (page - 1) * PAGE_SIZE)).fetchall()
    reply_count = db.execute(
        "SELECT COUNT(*) FROM replies WHERE user_id=? AND author=?",
        (person["id"], person["username"])).fetchone()[0]
    like_total = db.execute(
        "SELECT COUNT(*) FROM likes l JOIN threads t ON t.id = l.thread_id "
        "WHERE t.user_id=?", (person["id"],)).fetchone()[0]
    recent_replies = db.execute(
        "SELECT r.*, t.title AS thread_title FROM replies r "
        "JOIN threads t ON t.id = r.thread_id "
        "WHERE r.user_id=? AND r.author=? ORDER BY r.created_at DESC LIMIT 8",
        (person["id"], person["username"])).fetchall()
    activity = db.execute(
        "SELECT (SELECT COUNT(*) FROM threads WHERE user_id=?) + "
        "(SELECT COUNT(*) FROM replies WHERE user_id=?)",
        (person["id"], person["id"])).fetchone()[0]
    level = min(5, 1 + activity // 5)
    _, u_streak, u_max, u_points = checkin_info(person["id"])
    badges = compute_badges(person["id"])
    is_online = bool(person["last_seen"] and
                     int(time.time()) - person["last_seen"] < 300)
    is_following = False
    is_blocked = False
    if user and user["id"] != person["id"]:
        is_following = bool(db.execute(
            "SELECT 1 FROM follows WHERE follower_id=? AND followee_id=?",
            (user["id"], person["id"])).fetchone())
        is_blocked = bool(db.execute(
            "SELECT 1 FROM blocks WHERE blocker_id=? AND blocked_id=?",
            (user["id"], person["id"])).fetchone())
    follower_count = db.execute(
        "SELECT COUNT(*) FROM follows WHERE followee_id=?",
        (person["id"],)).fetchone()[0]
    following_count = db.execute(
        "SELECT COUNT(*) FROM follows WHERE follower_id=?",
        (person["id"],)).fetchone()[0]
    return render_template("profile.html", person=person, threads=threads,
                           page=page, pages=pages, total=total,
                           reply_count=reply_count, like_total=like_total,
                           recent_replies=recent_replies, level=level,
                           streak=u_streak, max_streak=u_max, points=u_points,
                           badges=badges,
                           is_online=is_online, is_following=is_following,
                           is_blocked=is_blocked,
                           follower_count=follower_count,
                           following_count=following_count,
                           recent_visitors=recent_visitors)


# ---------- 每日签到 ----------
@app.route("/checkin", methods=["POST"])
def checkin():
    user = current_user()
    if not user:
        return redirect(url_for("login", next=url_for("index")))
    db = get_db()
    today = time.strftime("%Y-%m-%d")
    yesterday = time.strftime("%Y-%m-%d", time.localtime(time.time() - 86400))
    row = db.execute(
        "SELECT last_checkin, checkin_streak FROM users WHERE id=?",
        (user["id"],)).fetchone()
    if row["last_checkin"] == today:
        flash("今天已经签过到啦，明天再来～")
        return redirect(url_for("checkin_page"))
    streak = row["checkin_streak"] + 1 if row["last_checkin"] == yesterday else 1
    gained = 5 + min(streak, 7)  # 基础 5 分 + 连续奖励（最多 7）
    db.execute(
        "UPDATE users SET checkin_streak=?, max_streak=MAX(max_streak,?), "
        "last_checkin=?, points=points+? WHERE id=?",
        (streak, streak, today, gained, user["id"]))
    db.execute(
        "INSERT OR IGNORE INTO checkins(user_id, day, points, created_at) "
        "VALUES (?,?,?,?)", (user["id"], today, gained, int(time.time())))
    db.commit()
    flash(f"签到成功！连续 {streak} 天，获得 +{gained} 积分 🎉")
    return redirect(url_for("checkin_page"))


@app.route("/checkin")
def checkin_page():
    user = current_user()
    if not user:
        return redirect(url_for("login", next=request.path))
    db = get_db()
    checked, streak, max_streak, points = checkin_info(user["id"])
    days = db.execute(
        "SELECT day, points FROM checkins WHERE user_id=? "
        "ORDER BY day DESC LIMIT 30", (user["id"],)).fetchall()
    # 最近 7 天日历
    import datetime
    today = datetime.date.today()
    calendar = []
    day_map = {d["day"]: d["points"] for d in days}
    for i in range(6, -1, -1):
        d = (today - datetime.timedelta(days=i)).isoformat()
        calendar.append(dict(day=d, points=day_map.get(d, 0)))
    # 积分排行榜
    leaders = db.execute(
        "SELECT id, username, avatar, avatar_file, points, checkin_streak "
        "FROM users ORDER BY points DESC, checkin_streak DESC LIMIT 10").fetchall()
    return render_template("checkin.html", checked=checked, streak=streak,
                           max_streak=max_streak, points=points,
                           calendar=calendar, leaders=leaders)


@app.route("/achievements")
def achievements():
    user = current_user()
    if not user:
        return redirect(url_for("login", next=request.path))
    badges = compute_badges(user["id"])
    s = badge_stats(user["id"])
    earned_count = sum(1 for b in badges if b["earned"])
    return render_template("achievements.html", badges=badges, stats=s,
                           earned_count=earned_count, total=len(badges))


# ---------- 全站统计 ----------
@app.route("/stats")
def stats_page():
    db = get_db()
    now = int(time.time())
    day_ago, week_ago = now - 86400, now - 7 * 86400

    def count(sql, args=()):
        return db.execute(sql, args).fetchone()[0]

    overview = {
        "users": count("SELECT COUNT(*) FROM users"),
        "threads": count("SELECT COUNT(*) FROM threads"),
        "replies": count("SELECT COUNT(*) FROM replies"),
        "likes": count("SELECT COUNT(*) FROM likes"),
        "favorites": count("SELECT COUNT(*) FROM favorites"),
        "today_threads": count("SELECT COUNT(*) FROM threads WHERE created_at>?", (day_ago,)),
        "week_threads": count("SELECT COUNT(*) FROM threads WHERE created_at>?", (week_ago,)),
        "today_replies": count("SELECT COUNT(*) FROM replies WHERE created_at>?", (day_ago,)),
        "online": count("SELECT COUNT(*) FROM users WHERE last_seen>?", (now - 300,)),
    }
    top_users = db.execute(
        "SELECT u.id, u.username, u.avatar, u.avatar_file, u.points, "
        " (SELECT COUNT(*) FROM threads t WHERE t.user_id=u.id) AS thread_count, "
        " (SELECT COUNT(*) FROM replies r WHERE r.user_id=u.id) AS reply_count "
        "FROM users u ORDER BY (thread_count + reply_count) DESC, u.points DESC LIMIT 10").fetchall()
    max_posts = max([r["thread_count"] + r["reply_count"] for r in top_users] or [1]) or 1
    cats = db.execute(
        "SELECT category, COUNT(*) AS c FROM threads GROUP BY category ORDER BY c DESC").fetchall()
    max_cat = max([r["c"] for r in cats] or [1]) or 1
    hot = db.execute(
        BASE_LIST_SQL + " GROUP BY t.id ORDER BY t.is_pinned DESC, like_count DESC, "
        "reply_count DESC LIMIT 10").fetchall()
    hot_keywords = db.execute(
        "SELECT keyword, COUNT(*) AS c FROM searches WHERE created_at>? "
        "GROUP BY keyword ORDER BY c DESC LIMIT 10", (now - 30 * 86400,)).fetchall()
    return render_template("stats.html", overview=overview, top_users=top_users,
                           max_posts=max_posts, cats=cats, max_cat=max_cat,
                           hot=hot, hot_keywords=hot_keywords)


@app.route("/u/<username>/follow", methods=["POST"])
def follow_user(username):
    user = current_user()
    if not user:
        return redirect(url_for("login", next=url_for("profile", username=username)))
    db = get_db()
    person = db.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()
    if not person:
        abort(404)
    if person["id"] == user["id"]:
        return redirect(url_for("profile", username=username))
    exists = db.execute(
        "SELECT 1 FROM follows WHERE follower_id=? AND followee_id=?",
        (user["id"], person["id"])).fetchone()
    if exists:
        db.execute("DELETE FROM follows WHERE follower_id=? AND followee_id=?",
                   (user["id"], person["id"]))
    else:
        db.execute(
            "INSERT INTO follows(follower_id, followee_id, created_at) VALUES (?,?,?)",
            (user["id"], person["id"], int(time.time())))
    db.commit()
    return redirect(url_for("profile", username=username))


def follow_counts(db, uid):
    return dict(
        following_count=db.execute(
            "SELECT COUNT(*) FROM follows WHERE follower_id=?", (uid,)).fetchone()[0],
        follower_count=db.execute(
            "SELECT COUNT(*) FROM follows WHERE followee_id=?", (uid,)).fetchone()[0])


@app.route("/u/<username>/block", methods=["POST"])
def block_user(username):
    user = current_user()
    if not user:
        return redirect(url_for("login", next=url_for("profile", username=username)))
    db = get_db()
    person = db.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()
    if not person:
        abort(404)
    if person["id"] == user["id"]:
        return redirect(url_for("profile", username=username))
    exists = db.execute(
        "SELECT 1 FROM blocks WHERE blocker_id=? AND blocked_id=?",
        (user["id"], person["id"])).fetchone()
    if exists:
        db.execute("DELETE FROM blocks WHERE blocker_id=? AND blocked_id=?",
                   (user["id"], person["id"]))
    else:
        db.execute(
            "INSERT INTO blocks(blocker_id, blocked_id, created_at) VALUES (?,?,?)",
            (user["id"], person["id"], int(time.time())))
    db.commit()
    return redirect(url_for("profile", username=username))


@app.route("/settings/blocks")
def block_settings():
    user = current_user()
    if not user:
        return redirect(url_for("login", next=request.path))
    rows = get_db().execute(
        "SELECT u.* FROM blocks b JOIN users u ON u.id = b.blocked_id "
        "WHERE b.blocker_id=? ORDER BY b.created_at DESC",
        (user["id"],)).fetchall()
    return render_template("blocks.html", rows=rows)


@app.route("/u/<username>/following")
def following(username):
    db = get_db()
    user = current_user()
    person = db.execute("SELECT id, username FROM users WHERE username=?",
                        (username,)).fetchone()
    if not person:
        abort(404)
    rows = db.execute(
        "SELECT u.* FROM follows f JOIN users u ON u.id = f.followee_id "
        "WHERE f.follower_id=? ORDER BY f.created_at DESC",
        (person["id"],)).fetchall()
    following_ids = set()
    if user:
        following_ids = {r["followee_id"] for r in db.execute(
            "SELECT followee_id FROM follows WHERE follower_id=?", (user["id"],))}
    return render_template("follow_list.html", person=person, rows=rows,
                           mode="following", following_ids=following_ids,
                           **follow_counts(db, person["id"]))


@app.route("/u/<username>/followers")
def followers(username):
    db = get_db()
    user = current_user()
    person = db.execute("SELECT id, username FROM users WHERE username=?",
                        (username,)).fetchone()
    if not person:
        abort(404)
    rows = db.execute(
        "SELECT u.* FROM follows f JOIN users u ON u.id = f.follower_id "
        "WHERE f.followee_id=? ORDER BY f.created_at DESC",
        (person["id"],)).fetchall()
    following_ids = set()
    if user:
        following_ids = {r["followee_id"] for r in db.execute(
            "SELECT followee_id FROM follows WHERE follower_id=?", (user["id"],))}
    return render_template("follow_list.html", person=person, rows=rows,
                           mode="followers", following_ids=following_ids,
                           **follow_counts(db, person["id"]))


@app.route("/u/<username>/visitors")
def visitor_list(username):
    db = get_db()
    person = db.execute("SELECT id, username FROM users WHERE username=?",
                        (username,)).fetchone()
    if not person:
        abort(404)
    rows = db.execute(
        "SELECT u.id, u.username, u.avatar, u.avatar_file, v.visited_at "
        "FROM visitors v JOIN users u ON u.id=v.visitor_id "
        "WHERE v.owner_id=? ORDER BY v.visited_at DESC LIMIT 100",
        (person["id"],)).fetchall()
    return render_template("visitors.html", person=person, rows=rows)


# ---------- 关注动态 ----------
@app.route("/feed")
def feed():
    user = current_user()
    if not user:
        return redirect(url_for("login", next=request.path))
    db = get_db()
    page = max(1, request.args.get("page", 1, type=int))
    followees = [r["followee_id"] for r in db.execute(
        "SELECT followee_id FROM follows WHERE follower_id=?", (user["id"],))]
    rows = []
    total = 0
    pages = 1
    if followees:
        ph = ",".join("?" * len(followees))
        where = f" WHERE t.user_id IN ({ph})"
        total = db.execute("SELECT COUNT(*) FROM threads t" + where,
                           followees).fetchone()[0]
        pages = max(1, math.ceil(total / PAGE_SIZE))
        page = min(page, pages)
        rows = db.execute(
            BASE_LIST_SQL + where +
            " GROUP BY t.id ORDER BY t.created_at DESC LIMIT ? OFFSET ?",
            followees + [PAGE_SIZE, (page - 1) * PAGE_SIZE]).fetchall()
    return render_template("feed.html", rows=rows, page=page, pages=pages,
                           total=total, following_count=len(followees))


# ---------- RSS / 站点地图 ----------
@app.route("/rss.xml")
def rss_feed():
    db = get_db()
    rows = db.execute(
        "SELECT t.id, t.title, t.content, t.author, t.created_at, "
        "  (SELECT COUNT(*) FROM replies r WHERE r.thread_id=t.id) AS reply_count "
        "FROM threads t ORDER BY t.created_at DESC LIMIT 20").fetchall()
    import datetime
    items = []
    for r in rows:
        link = url_for("thread", tid=r["id"], _external=True)
        pub = datetime.datetime.utcfromtimestamp(r["created_at"]).strftime(
            "%a, %d %b %Y %H:%M:%S GMT")
        desc = escape(re.sub(r"\s+", " ", r["content"])[:200])
        items.append(
            f"<item><title>{escape(r['title'])}</title><link>{escape(link)}</link>"
            f"<guid>{escape(link)}</guid><pubDate>{pub}</pubDate>"
            f"<author>{escape(r['author'])}</author>"
            f"<description>{desc}…（{r['reply_count']} 条回复）</description></item>")
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<rss version="2.0"><channel>'
        f"<title>小站论坛</title><link>{url_for('index', _external=True)}</link>"
        "<description>最新主题订阅</description>" + "".join(items) + "</channel></rss>")
    return Response(xml, mimetype="application/rss+xml")


@app.route("/sitemap.xml")
def sitemap():
    db = get_db()
    urls = [url_for("index", _external=True), url_for("stats_page", _external=True)]
    for r in db.execute("SELECT id, created_at FROM threads ORDER BY created_at DESC"):
        urls.append(url_for("thread", tid=r["id"], _external=True))
    xml = ('<?xml version="1.0" encoding="UTF-8"?>'
           '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
           + "".join(f"<url><loc>{escape(u)}</loc></url>" for u in urls)
           + "</urlset>")
    return Response(xml, mimetype="application/xml")


# ---------- 错误页 ----------
@app.errorhandler(403)
def forbidden(_e):
    return render_template("error.html", code=403,
                           msg="这个操作只有作者本人能做哦"), 403


@app.errorhandler(404)
def not_found(_e):
    return render_template("error.html", code=404,
                           msg="这个页面或帖子可能被风吹走了"), 404


init_db()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 3000))
    app.run(host="0.0.0.0", port=port, debug=False)
