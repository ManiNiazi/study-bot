"""Study Bot (JozvehYar) - save course materials, get them back by course name.
Stdlib only, no dependencies. Set BOT_TOKEN env var and run: python bot.py
"""
import json
import os
import sqlite3
import time
import threading
import urllib.request
from concurrent.futures import ThreadPoolExecutor

_pool = ThreadPoolExecutor(max_workers=8)
from datetime import datetime

os.environ["NO_PROXY"] = "localhost,127.0.0.1"
os.environ["no_proxy"] = "localhost,127.0.0.1"
TOKEN = os.environ.get("BOT_TOKEN", "")
API = f"https://api.telegram.org/bot{TOKEN}"
DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "study_bot.db")
ADMIN_ID = 8165561855
pending = {}  # user_id -> list of (kind, file_id, text, caption)
batch_mode = set()  # user_ids currently collecting a batch (خوشه‌ای)
albums = {}
admin_state = {}  # admin user_id -> waiting action  # media_group_id -> {"user_id":..., "chat_id":..., "timer":...}


def _api_curl(method, params):
    import subprocess
    result = subprocess.run(
        ["curl", "-s", "-m", "60", f"{API}/{method}",
         "-H", "Content-Type: application/json", "-d", json.dumps(params)],
        capture_output=True, text=True, timeout=70)
    if result.returncode != 0 or not result.stdout:
        raise RuntimeError(f"curl failed for {method}: {result.stderr[:200]}")
    return json.loads(result.stdout)


try:
    import httpx
    _client = httpx.Client(timeout=httpx.Timeout(40.0, connect=10.0),
                           limits=httpx.Limits(max_connections=20, max_keepalive_connections=20))
except Exception:
    _client = None


def api(method, **params):
    # Persistent keep-alive client: ~0.1s per call after the first.
    if _client is not None:
        try:
            resp = _client.post(f"{API}/{method}", json=params)
            data = resp.json()
        except Exception:
            data = _api_curl(method, params)
    else:
        data = _api_curl(method, params)
    if not data.get("ok"):
        print(f"api {method} failed: {str(data)[:300]}", flush=True)
    return data


def db():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.execute("""CREATE TABLE IF NOT EXISTS materials (
        id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, course TEXT,
        kind TEXT, file_id TEXT, text TEXT, caption TEXT, created_at TEXT)""")
    conn.execute("CREATE TABLE IF NOT EXISTS banned (user_id INTEGER PRIMARY KEY)")
    conn.execute("""CREATE TABLE IF NOT EXISTS shares (
        code TEXT PRIMARY KEY, owner_id INTEGER, course TEXT, created_at TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS users (
        user_id INTEGER PRIMARY KEY, name TEXT, username TEXT, first_seen TEXT, last_seen TEXT)""")
    try:
        conn.execute("ALTER TABLE users ADD COLUMN lang TEXT")
    except Exception:
        pass
    return conn


def get_lang(user_id):
    with db() as c:
        row = c.execute("SELECT lang FROM users WHERE user_id=?", (user_id,)).fetchone()
    return row[0] if row and row[0] else None


def set_lang(user_id, lang):
    with db() as c:
        c.execute("UPDATE users SET lang=? WHERE user_id=?", (lang, user_id))


T = {
    "fa": {"add": "➕ افزودن مطلب جدید", "batch": "🍇 ارسال خوشه‌ای", "share": "📤 اشتراک درس",
           "pdf": "📄 خروجی PDF", "delete": "🗑 حذف مطلب", "stats": "📊 آمار", "help": "❓ راهنما",
           "contact": "💬 پیام به سازنده", "admin": "🛠 پنل مدیریت", "lang": "🌐 تغییر زبان",
           "welcome": None, "send_material": "مطلب رو بفرست (فایل، عکس، متن، ویس یا ویدیو) 📥",
           "contact_prompt": "💬 پیامت رو بنویس و بفرست؛ مستقیم به سازنده ربات می‌رسه.",
           "contact_done": "پیامت به سازنده رسید ✅ ممنون!"},
    "en": {"add": "➕ Add material", "batch": "🍇 Batch upload", "share": "📤 Share course",
           "pdf": "📄 PDF export", "delete": "🗑 Delete", "stats": "📊 Stats", "help": "❓ Help",
           "contact": "💬 Message the creator", "admin": "🛠 Admin panel", "lang": "🌐 Change language",
           "welcome": ("📚✨ Hi! I'm JozvehYar ✨📚\n━━━━━━━━━━━━━━\n"
                       "📥 Send me any material (file, photo, text, voice, video) and I'll ask which course it belongs to and save it.\n\n"
                       "📤 Whenever you type a course name or tap its button, I'll send you all its materials.\n\n"
                       "🍇 Batch upload: send many files in a row and save them all into one course.\n"
                       "━━━━━━━━━━━━━━\n👇 Start from the menu below"),
           "send_material": "Send the material (file, photo, text, voice or video) 📥",
           "contact_prompt": "💬 Write your message and send it; it goes straight to the bot's creator.",
           "contact_done": "Your message reached the creator ✅ Thanks!"},
}


def t(user_id, key):
    lang = get_lang(user_id) or "fa"
    return T[lang][key]


def welcome_text(user_id):
    lang = get_lang(user_id) or "fa"
    return WELCOME if lang == "fa" else T["en"]["welcome"]


def courses(user_id):
    with db() as c:
        return c.execute("SELECT course, COUNT(*) FROM materials WHERE user_id=? GROUP BY course ORDER BY course",
                         (user_id,)).fetchall()


def menu(user_id):
    rows = [[{"text": f"📚 {c} ({n})", "callback_data": f"course:{i}"}] for i, (c, n) in enumerate(courses(user_id))]
    rows.append([{"text": t(user_id, "add"), "callback_data": "add"},
                 {"text": t(user_id, "batch"), "callback_data": "batch"}])
    rows.append([{"text": t(user_id, "share"), "callback_data": "share"},
                 {"text": t(user_id, "pdf"), "callback_data": "pdf"}])
    rows.append([{"text": t(user_id, "delete"), "callback_data": "delete"},
                 {"text": t(user_id, "stats"), "callback_data": "stats"},
                 {"text": t(user_id, "help"), "callback_data": "help"}])
    rows.append([{"text": t(user_id, "contact"), "callback_data": "contact"},
                 {"text": t(user_id, "lang"), "callback_data": "lang"}])
    if user_id == ADMIN_ID:
        rows.append([{"text": t(user_id, "admin"), "callback_data": "adm:stats"}])
    return {"inline_keyboard": rows}


def lang_keyboard():
    return {"inline_keyboard": [[{"text": "🇮🇷 فارسی", "callback_data": "setlang:fa"},
                                  {"text": "🇬🇧 English", "callback_data": "setlang:en"}]]}


WELCOME = ("📚✨ سلام! من جزوه‌یارم ✨📚\n"
           "━━━━━━━━━━━━━━\n"
           "📥 هر مطلبی (فایل، عکس، متن، ویس، ویدیو) بفرستی، می‌پرسم مال کدوم درسه و ذخیره‌ش می‌کنم.\n\n"
           "📤 هر وقت اسم درس رو بگی یا دکمه‌ش رو بزنی، همه مطالب اون درس رو برات می‌فرستم.\n\n"
           "🍇 ارسال خوشه‌ای: چندین فایل رو پشت سر هم بفرست و همه رو یکجا توی یه درس ذخیره کن.\n"
           "━━━━━━━━━━━━━━\n"
           "👇 از منوی زیر شروع کن")


def send(chat_id, text, markup=None):
    chunks = [text[i:i+3500] for i in range(0, len(text), 3500)] or [""]
    for i, chunk in enumerate(chunks):
        params = {"chat_id": chat_id, "text": chunk}
        if markup and i == len(chunks) - 1:
            params["reply_markup"] = markup
        api("sendMessage", **params)


def send_text_material(chat_id, text):
    # Long texts go out as an expandable quote so the preview stays short.
    if len(text) > 500 or text.count("\n") > 10:
        import html
        for i in range(0, len(text), 3000):
            chunk = html.escape(text[i:i+3000])
            api("sendMessage", chat_id=chat_id,
                text=f"<blockquote expandable>{chunk}</blockquote>", parse_mode="HTML")
    else:
        send(chat_id, text)


def send_course(chat_id, user_id, course):
    with db() as c:
        items = c.execute("SELECT kind, file_id, text, caption FROM materials WHERE user_id=? AND course=? ORDER BY id",
                          (user_id, course)).fetchall()
    if not items:
        send(chat_id, f"برای درس «{course}» مطلبی ندارم 🤷", menu(user_id))
        return
    send(chat_id, f"📚 مطالب درس «{course}» ({len(items)} تا):")
    methods = {"document": "sendDocument", "photo": "sendPhoto", "voice": "sendVoice",
               "video": "sendVideo", "audio": "sendAudio"}
    fields = {"document": "document", "photo": "photo", "voice": "voice",
              "video": "video", "audio": "audio"}
    for kind, file_id, text, caption in items:
        if kind == "text":
            send_text_material(chat_id, text)
        else:
            params = {"chat_id": chat_id, fields[kind]: file_id}
            if caption:
                params["caption"] = caption
            api(methods[kind], **params)
    send(chat_id, "تموم شد ✅", menu(user_id))


def extract(msg):
    if "document" in msg:
        return "document", msg["document"]["file_id"], None, msg.get("caption")
    if "photo" in msg:
        return "photo", msg["photo"][-1]["file_id"], None, msg.get("caption")
    if "voice" in msg:
        return "voice", msg["voice"]["file_id"], None, msg.get("caption")
    if "video" in msg:
        return "video", msg["video"]["file_id"], None, msg.get("caption")
    if "audio" in msg:
        return "audio", msg["audio"]["file_id"], None, msg.get("caption")
    if "text" in msg:
        return "text", None, msg["text"], None
    return None


def save(user_id, course, data):
    kind, file_id, text, caption = data
    with db() as c:
        c.execute("INSERT INTO materials (user_id, course, kind, file_id, text, caption, created_at) VALUES (?,?,?,?,?,?,?)",
                  (user_id, course.strip(), kind, file_id, text, caption,
                   datetime.now().isoformat(timespec="seconds")))


def finish_album(chat_id, user_id, gid):
    albums.pop(gid, None)
    items = pending.get(user_id, [])
    if not items:
        return
    rows = [[{"text": f"📚 {c}", "callback_data": f"save:{i}"}] for i, (c, _) in enumerate(courses(user_id))]
    send(chat_id, f"🖼 آلبومت رو گرفتم ({len(items)} تا). همه مال کدوم درسن؟ اسم درس رو بنویس یا از دکمه‌ها انتخاب کن:",
         {"inline_keyboard": rows} if rows else None)


def send_stats(chat_id, user_id):
    rows = courses(user_id)
    total = sum(n for _, n in rows)
    if not rows:
        send(chat_id, "هنوز مطلبی ذخیره نکردی 📥", menu(user_id))
        return
    lines = [f"📊 آمار جزوه‌هات", f"مجموع: {total} مطلب در {len(rows)} درس", ""]
    lines += [f"📚 {c} — {n} مطلب" for c, n in rows]
    send(chat_id, "\n".join(lines), menu(user_id))


def send_delete_menu(chat_id, user_id):
    rows = courses(user_id)
    if not rows:
        send(chat_id, "مطلبی نداری که حذف کنی 🤷", menu(user_id))
        return
    keyboard = [[{"text": f"🗑 {c} ({n})", "callback_data": f"delcourse:{i}"}] for i, (c, n) in enumerate(rows)]
    send(chat_id, "از کدوم درس حذف کنم؟", {"inline_keyboard": keyboard})


def admin_keyboard():
    return {"inline_keyboard": [
        [{"text": "📊 آمار کلی", "callback_data": "adm:stats"},
         {"text": "👥 لیست کاربران", "callback_data": "adm:users"}],
        [{"text": "📢 پیام همگانی", "callback_data": "adm:broadcast"},
         {"text": "📦 بکاپ همه مطالب", "callback_data": "adm:backup"}],
    ]}


def send_admin(chat_id):
    send(chat_id, "🛠 پنل مدیریت جزوه‌یار\nچی رو مدیریت کنیم؟", admin_keyboard())


def redeem_share(chat_id, user_id, code):
    with db() as c:
        row = c.execute("SELECT owner_id, course FROM shares WHERE code=?", (code,)).fetchone()
        if not row:
            send(chat_id, "این کد اشتراک معتبر نیست 🤷", menu(user_id))
            return
        owner, course = row
        items = c.execute("SELECT kind, file_id, text, caption FROM materials WHERE user_id=? AND course=? ORDER BY id",
                          (owner, course)).fetchall()
        for kind, file_id, text_v, caption in items:
            c.execute("INSERT INTO materials (user_id, course, kind, file_id, text, caption, created_at) VALUES (?,?,?,?,?,?,?)",
                      (user_id, course, kind, file_id, text_v, caption, datetime.now().isoformat(timespec="seconds")))
    send(chat_id, f"✅ {len(items)} مطلب از درس «{course}» به جزوه‌هات اضافه شد.", menu(user_id))


def export_pdf(chat_id, user_id, course):
    import io, subprocess, tempfile
    from PIL import Image
    with db() as c:
        items = c.execute("SELECT kind, file_id, text, caption FROM materials WHERE user_id=? AND course=? ORDER BY id",
                          (user_id, course)).fetchall()
    pages = []
    for kind, file_id, text_v, caption in items:
        if kind == "photo" and file_id:
            info = api("getFile", file_id=file_id)
            path = info.get("result", {}).get("file_path")
            if path:
                raw = _client.get(f"https://api.telegram.org/file/bot{TOKEN}/{path}",
                                  timeout=60).content
                try:
                    pages.append(Image.open(io.BytesIO(raw)).convert("RGB"))
                except Exception:
                    pass
        elif kind == "text" and text_v:
            img = Image.new("RGB", (1240, 1754), "white")
            from PIL import ImageDraw
            d = ImageDraw.Draw(img)
            y = 80
            for line in text_v.split("\n"):
                d.text((80, y), line[:90], fill="black")
                y += 40
            pages.append(img)
    if not pages:
        send(chat_id, "برای خروجی PDF مطلب تصویری/متنی توی این درس نیست 🤷", menu(user_id))
        return
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
        pages[0].save(tmp.name, save_all=True, append_images=pages[1:])
        pdf_path = tmp.name
    with open(pdf_path, "rb") as f:
        _client.post(f"{API}/sendDocument",
                     data={"chat_id": str(chat_id),
                           "caption": f"📄 خروجی PDF درس {course} ({len(pages)} صفحه)"},
                     files={"document": (f"{course}.pdf", f, "application/pdf")},
                     timeout=120)
    os.unlink(pdf_path)
    send(chat_id, "PDF آماده شد ✅", menu(user_id))


def handle_message(msg):
    chat_id = msg["chat"]["id"]
    user_id = msg["from"]["id"]
    text = msg.get("text", "")
    frm = msg.get("from", {})
    with db() as c:
        c.execute("INSERT INTO users (user_id, name, username, first_seen, last_seen) VALUES (?,?,?,?,?) "
                  "ON CONFLICT(user_id) DO UPDATE SET name=excluded.name, username=excluded.username, last_seen=excluded.last_seen",
                  (user_id, frm.get("first_name", ""), frm.get("username", ""),
                   datetime.now().isoformat(timespec="seconds"), datetime.now().isoformat(timespec="seconds")))
    with db() as c:
        banned = c.execute("SELECT 1 FROM banned WHERE user_id=?", (user_id,)).fetchone()
    if banned and user_id != ADMIN_ID:
        send(chat_id, "دسترسی شما به ربات مسدود شده است 🚫")
        return
    if user_id == ADMIN_ID and admin_state.get(user_id) == "broadcast" and text and not text.startswith("/"):
        admin_state.pop(user_id, None)
        with db() as c:
            targets = [r[0] for r in c.execute("SELECT user_id FROM users").fetchall()]
        sent = 0
        for target in targets:
            try:
                send(target, f"📢 پیام مدیر:\n\n{text}")
                sent += 1
            except Exception:
                pass
        send(chat_id, f"پیام همگانی برای {sent} کاربر ارسال شد ✅", admin_keyboard())
        return
    if pending.get(f"contact:{user_id}") and text and not text.startswith("/"):
        pending.pop(f"contact:{user_id}", None)
        frm_name = frm.get("first_name", "کاربر")
        uname = f" (@{frm['username']})" if frm.get("username") else ""
        send(ADMIN_ID, f"💬 پیام جدید از {frm_name}{uname} (آیدی: {user_id}):\n\n{text}",
             {"inline_keyboard": [[{"text": "↩️ پاسخ به این پیام", "callback_data": f"replyto:{user_id}"}]]})
        send(chat_id, t(user_id, "contact_done"), menu(user_id))
        return
    if user_id == ADMIN_ID and pending.get("replyto") and text and not text.startswith("/"):
        target = pending.pop("replyto")
        send(target, f"💬 پاسخ سازنده:\n\n{text}")
        send(chat_id, "پاسخت ارسال شد ✅", menu(user_id))
        return
    if text.startswith("/get "):
        redeem_share(chat_id, user_id, text.split(maxsplit=1)[1].strip())
        return
    if text.strip().lower() in ("/creator", "/credit"):
        send(chat_id, "🤖 این ربات و کدهای آن توسط Mani. N نوشته شده است.")
        return
    if text.startswith("/admin"):
        if user_id == ADMIN_ID:
            send_admin(chat_id)
        else:
            send(chat_id, "این بخش فقط برای مدیر رباته 🔒")
        return
    if text.startswith("/start"):
        if not get_lang(user_id):
            send(chat_id, "🌐 زبان رو انتخاب کن / Choose your language:", lang_keyboard())
        else:
            send(chat_id, welcome_text(user_id), menu(user_id))
        return
    if text.startswith("/help"):
        send(chat_id, welcome_text(user_id), menu(user_id))
        return
    if text.startswith("/stats"):
        send_stats(chat_id, user_id)
        return
    if text.startswith("/delete"):
        send_delete_menu(chat_id, user_id)
        return
    # Album (media group) -> auto batch
    if msg.get("media_group_id"):
        data = extract(msg)
        if data:
            pending.setdefault(user_id, []).append(data)
            gid = msg["media_group_id"]
            entry = albums.get(gid)
            if entry and entry.get("timer"):
                entry["timer"].cancel()
            timer = threading.Timer(2.0, finish_album, args=(chat_id, user_id, gid))
            albums[gid] = {"timer": timer}
            timer.start()
        return
    if text.startswith("/batch"):
        batch_mode.add(user_id)
        pending[user_id] = []
        send(chat_id, "🍇 حالت ارسال خوشه‌ای روشن شد!\nهر چند تا فایل، عکس، متن، ویس یا ویدیو می‌خوای پشت سر هم بفرست.\nوقتی تموم شد دکمه «تموم شد» رو بزن تا بپرسم مال کدوم درسه.",
             {"inline_keyboard": [[{"text": "✅ تموم شد، ذخیره کن", "callback_data": "batch_done"},
                                    {"text": "❌ لغو", "callback_data": "batch_cancel"}]]})
        return
    if user_id in batch_mode:
        data = extract(msg)
        if data and not (data[0] == "text" and data[2].startswith("/")):
            pending.setdefault(user_id, []).append(data)
            send(chat_id, f"🍇 گرفتم ({len(pending[user_id])} تا شد). بازم بفرست یا «تموم شد» رو بزن.",
                 {"inline_keyboard": [[{"text": "✅ تموم شد، ذخیره کن", "callback_data": "batch_done"},
                                        {"text": "❌ لغو", "callback_data": "batch_cancel"}]]})
            return
    if text.startswith("/courses"):
        rows = courses(user_id)
        send(chat_id, "\n".join(f"📚 {c} — {n} مطلب" for c, n in rows) or "هنوز مطلبی ذخیره نکردی 📥",
             menu(user_id))
        return
    # Waiting for a course name?
    if user_id in pending and pending[user_id] and text and not text.startswith("/"):
        items = pending.pop(user_id)
        for data in items:
            save(user_id, text, data)
        send(chat_id, f"ذخیره شد ✅ {len(items)} مطلب توی درس «{text.strip()}».\nهر وقت اسمش رو بگی برات می‌فرستم.",
             menu(user_id))
        return
    # Course name request?
    if text and text.strip() in [c for c, _ in courses(user_id)]:
        send_course(chat_id, user_id, text.strip())
        return
    data = extract(msg)
    if not data:
        send(chat_id, "این نوع پیام رو نمی‌تونم ذخیره کنم 🙏 فایل، عکس، متن، ویس یا ویدیو بفرست.")
        return
    pending[user_id] = [data]
    rows = [[{"text": f"📚 {c}", "callback_data": f"save:{i}"}] for i, (c, _) in enumerate(courses(user_id))]
    send(chat_id, "گرفتم ✅ مال کدوم درسه؟ اسم درس رو بنویس یا از دکمه‌ها انتخاب کن:",
         {"inline_keyboard": rows} if rows else None)


def handle_callback(cb):
    api("answerCallbackQuery", callback_query_id=cb["id"])
    chat_id = cb["message"]["chat"]["id"]
    user_id = cb["from"]["id"]
    data = cb.get("data", "")
    if data.startswith("course:"):
        idx = int(data.split(":", 1)[1])
        names = [c for c, _ in courses(user_id)]
        if 0 <= idx < len(names):
            send_course(chat_id, user_id, names[idx])
    elif data.startswith("save:"):
        idx = int(data.split(":", 1)[1])
        names = [c for c, _ in courses(user_id)]
        course = names[idx] if 0 <= idx < len(names) else "عمومی"
        items = pending.pop(user_id, [])
        if items:
            for item in items:
                save(user_id, course, item)
            send(chat_id, f"ذخیره شد ✅ {len(items)} مطلب توی درس «{course}».", menu(user_id))
    elif data == "batch":
        batch_mode.add(user_id)
        pending[user_id] = []
        send(chat_id, "🍇 حالت ارسال خوشه‌ای روشن شد!\nهر چند تا فایل، عکس، متن، ویس یا ویدیو می‌خوای پشت سر هم بفرست.\nوقتی تموم شد دکمه «تموم شد» رو بزن.",
             {"inline_keyboard": [[{"text": "✅ تموم شد، ذخیره کن", "callback_data": "batch_done"},
                                    {"text": "❌ لغو", "callback_data": "batch_cancel"}]]})
    elif data == "batch_done":
        batch_mode.discard(user_id)
        items = pending.get(user_id, [])
        if not items:
            pending.pop(user_id, None)
            send(chat_id, "چیزی نفرستادی که 🤷", menu(user_id))
        else:
            rows = [[{"text": f"📚 {c}", "callback_data": f"save:{i}"}] for i, (c, _) in enumerate(courses(user_id))]
            send(chat_id, f"🍇 {len(items)} مطلب گرفتم. همه مال کدوم درسن؟ اسم درس رو بنویس یا از دکمه‌ها انتخاب کن:",
                 {"inline_keyboard": rows} if rows else None)
    elif data == "batch_cancel":
        batch_mode.discard(user_id)
        pending.pop(user_id, None)
        send(chat_id, "لغو شد ❌", menu(user_id))
    elif data == "delete":
        send_delete_menu(chat_id, user_id)
    elif data == "stats":
        send_stats(chat_id, user_id)
    elif data.startswith("delcourse:"):
        idx = int(data.split(":", 1)[1])
        names = [c for c, _ in courses(user_id)]
        if 0 <= idx < len(names):
            course = names[idx]
            with db() as c:
                items = c.execute("SELECT id, kind, text, caption FROM materials WHERE user_id=? AND course=? ORDER BY id",
                                  (user_id, course)).fetchall()
            keyboard = [[{"text": f"🗑 {kind} #{mid}", "callback_data": f"delitem:{mid}"}] for mid, kind, _t, _c in items]
            keyboard.append([{"text": f"⚠️ حذف کل درس «{course}»", "callback_data": f"delall:{idx}"}])
            send(chat_id, f"مطالب درس «{course}» — کدوم رو حذف کنم؟", {"inline_keyboard": keyboard})
    elif data.startswith("delitem:"):
        mid = int(data.split(":", 1)[1])
        with db() as c:
            c.execute("DELETE FROM materials WHERE id=? AND user_id=?", (mid, user_id))
        send(chat_id, "حذف شد 🗑", menu(user_id))
    elif data.startswith("delall:"):
        idx = int(data.split(":", 1)[1])
        names = [c for c, _ in courses(user_id)]
        if 0 <= idx < len(names):
            with db() as c:
                c.execute("DELETE FROM materials WHERE user_id=? AND course=?", (user_id, names[idx]))
            send(chat_id, f"کل درس «{names[idx]}» حذف شد 🗑", menu(user_id))
    elif data.startswith("adm:"):
        if user_id != ADMIN_ID:
            send(chat_id, "این بخش فقط برای مدیر رباته 🔒")
            return
        action = data.split(":", 1)[1]
        if action == "stats":
            with db() as c:
                total = c.execute("SELECT COUNT(*) FROM materials").fetchone()[0]
                users_n = c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
                by_course = c.execute("SELECT course, COUNT(*) FROM materials GROUP BY course ORDER BY COUNT(*) DESC").fetchall()
            lines = [f"📊 آمار کلی ربات", f"کاربران: {users_n}", f"مطالب: {total}", ""]
            lines += [f"📚 {cname} — {n}" for cname, n in by_course]
            send(chat_id, "\n".join(lines), admin_keyboard())
        elif action == "users":
            with db() as c:
                rows = c.execute("SELECT u.user_id, u.name, u.username, COUNT(m.id) FROM users u LEFT JOIN materials m ON m.user_id=u.user_id GROUP BY u.user_id ORDER BY COUNT(m.id) DESC").fetchall()
                extra = c.execute("SELECT DISTINCT user_id FROM materials WHERE user_id NOT IN (SELECT user_id FROM users)").fetchall()
            keyboard = [[{"text": f"👤 {name or uid} (@{uname or '-'}) — {n} مطلب", "callback_data": f"admuser:{uid}"}]
                        for uid, name, uname, n in rows]
            keyboard += [[{"text": f"👤 {uid[0]}", "callback_data": f"admuser:{uid[0]}"}] for uid in extra]
            send(chat_id, "👥 کاربران ربات:", {"inline_keyboard": keyboard} if keyboard else admin_keyboard())
        elif action == "backup":
            with db() as c:
                rows = c.execute("SELECT user_id, course, kind, text, caption, created_at FROM materials ORDER BY user_id, course, id").fetchall()
            lines = [f"بکاپ همه مطالب — {len(rows)} مطلب", ""]
            for uid, course, kind, text_v, caption, created in rows:
                lines.append(f"[{uid}] {course} | {kind} | {text_v or caption or ''} | {created}")
            send(chat_id, "\n".join(lines)[:4000], admin_keyboard())
    elif data.startswith("admuser:"):
        if user_id != ADMIN_ID:
            return
        target = int(data.split(":", 1)[1])
        with db() as c:
            rows = c.execute("SELECT course, COUNT(*) FROM materials WHERE user_id=? GROUP BY course", (target,)).fetchall()
        lines = [f"👤 کاربر {target}", f"مجموع: {sum(n for _, n in rows)} مطلب", ""]
        lines += [f"📚 {cname} — {n}" for cname, n in rows]
        keyboard = [[{"text": "📥 دریافت همه مطالبش", "callback_data": f"admget:{target}"}],
                    [{"text": "🗑 حذف همه مطالبش", "callback_data": f"admdel:{target}"}],
                    [{"text": "🗑 حذف مطلب خاص", "callback_data": f"admitems:{target}"}],
                    [{"text": "🚫 مسدود / رفع مسدودی", "callback_data": f"admbantoggle:{target}"}],
                    [{"text": "🔙 برگشت", "callback_data": "adm:users"}]]
        send(chat_id, "\n".join(lines), {"inline_keyboard": keyboard})
    elif data.startswith("admget:"):
        if user_id != ADMIN_ID:
            return
        target = int(data.split(":", 1)[1])
        with db() as c:
            items = c.execute("SELECT course, kind, file_id, text, caption FROM materials WHERE user_id=? ORDER BY course, id", (target,)).fetchall()
        send(chat_id, f"📥 مطالب کاربر {target} ({len(items)} تا):")
        methods = {"document": "sendDocument", "photo": "sendPhoto", "voice": "sendVoice", "video": "sendVideo", "audio": "sendAudio"}
        for course, kind, file_id, text_v, caption in items:
            if kind == "text":
                send_text_material(chat_id, f"[{course}] {text_v}")
            else:
                params = {"chat_id": chat_id, kind: file_id, "caption": f"[{course}] {caption or ''}"}
                api(methods[kind], **params)
        send(chat_id, "تموم شد ✅", admin_keyboard())
    elif data.startswith("admdel:") and not data.startswith("admdelitem:"):
        if user_id != ADMIN_ID:
            return
        target = int(data.split(":", 1)[1])
        with db() as c:
            c.execute("DELETE FROM materials WHERE user_id=?", (target,))
        try:
            send(target, "🗑 همه مطالب شما توسط مدیر حذف شد.")
        except Exception:
            pass
        send(chat_id, f"همه مطالب کاربر {target} حذف شد و بهش اطلاع داده شد 🗑", admin_keyboard())
    elif data == "share":
        rows = courses(user_id)
        if not rows:
            send(chat_id, "درسی نداری که اشتراک بذاری 🤷", menu(user_id))
        else:
            keyboard = [[{"text": f"📤 {c} ({n})", "callback_data": f"sharecourse:{i}"}] for i, (c, n) in enumerate(rows)]
            send(chat_id, "کدوم درس رو اشتراک بذارم؟", {"inline_keyboard": keyboard})
    elif data.startswith("sharecourse:"):
        import secrets, string
        idx = int(data.split(":", 1)[1])
        names = [c for c, _ in courses(user_id)]
        if 0 <= idx < len(names):
            code = "".join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(6))
            with db() as c:
                c.execute("INSERT INTO shares (code, owner_id, course, created_at) VALUES (?,?,?,?)",
                          (code, user_id, names[idx], datetime.now().isoformat(timespec="seconds")))
            send(chat_id, f"📤 کد اشتراک درس «{names[idx]}»:\n\n{code}\n\nدوستت توی ربات این رو بفرسته:\n/get {code}", menu(user_id))
    elif data == "pdf":
        rows = courses(user_id)
        if not rows:
            send(chat_id, "درسی نداری 🤷", menu(user_id))
        else:
            keyboard = [[{"text": f"📄 {c} ({n})", "callback_data": f"pdfcourse:{i}"}] for i, (c, n) in enumerate(rows)]
            send(chat_id, "خروجی PDF کدوم درس رو بسازم؟", {"inline_keyboard": keyboard})
    elif data.startswith("pdfcourse:"):
        idx = int(data.split(":", 1)[1])
        names = [c for c, _ in courses(user_id)]
        if 0 <= idx < len(names):
            send(chat_id, "دارم PDF رو می‌سازم... ⏳")
            _pool.submit(export_pdf, chat_id, user_id, names[idx])
    elif data == "adm:broadcast":
        if user_id != ADMIN_ID:
            return
        admin_state[user_id] = "broadcast"
        send(chat_id, "📢 متن پیام همگانی رو بفرست:")
    elif data.startswith("admbantoggle:"):
        if user_id != ADMIN_ID:
            return
        target = int(data.split(":", 1)[1])
        with db() as c:
            banned = c.execute("SELECT 1 FROM banned WHERE user_id=?", (target,)).fetchone()
            if banned:
                c.execute("DELETE FROM banned WHERE user_id=?", (target,))
                send(chat_id, f"کاربر {target} از مسدودی خارج شد ✅", admin_keyboard())
            else:
                c.execute("INSERT OR IGNORE INTO banned (user_id) VALUES (?)", (target,))
                send(chat_id, f"کاربر {target} مسدود شد 🚫", admin_keyboard())
    elif data.startswith("admitems:"):
        if user_id != ADMIN_ID:
            return
        target = int(data.split(":", 1)[1])
        with db() as c:
            items = c.execute("SELECT id, course, kind FROM materials WHERE user_id=? ORDER BY course, id", (target,)).fetchall()
        if not items:
            send(chat_id, "این کاربر مطلبی نداره 🤷", admin_keyboard())
        else:
            keyboard = [[{"text": f"🗑 {course} | {kind} #{mid}", "callback_data": f"admdelitem:{mid}"}]
                        for mid, course, kind in items]
            send(chat_id, f"مطالب کاربر {target} — کدوم رو پاک کنم؟", {"inline_keyboard": keyboard})
    elif data.startswith("admdelitem:"):
        if user_id != ADMIN_ID:
            return
        mid = int(data.split(":", 1)[1])
        with db() as c:
            row = c.execute("SELECT user_id, course, kind FROM materials WHERE id=?", (mid,)).fetchone()
            if row:
                c.execute("DELETE FROM materials WHERE id=?", (mid,))
        if row:
            owner, course, kind = row
            try:
                send(owner, f"🗑 یکی از مطالب شما توسط مدیر حذف شد.\nدرس: «{course}» | نوع: {kind}")
            except Exception:
                pass
            send(chat_id, f"مطلب #{mid} از درس «{course}» کاربر {owner} حذف شد و بهش اطلاع داده شد ✅", admin_keyboard())
        else:
            send(chat_id, "این مطلب پیدا نشد 🤷", admin_keyboard())
    elif data == "lang":
        send(chat_id, "🌐 زبان رو انتخاب کن / Choose your language:", lang_keyboard())
    elif data.startswith("setlang:"):
        set_lang(user_id, data.split(":", 1)[1])
        send(chat_id, welcome_text(user_id), menu(user_id))
    elif data == "add":
        send(chat_id, t(user_id, "send_material"))
    elif data.startswith("replyto:"):
        if user_id != ADMIN_ID:
            send(chat_id, "این بخش فقط برای مدیر رباته 🔒")
            return
        pending["replyto"] = int(data.split(":", 1)[1])
        send(chat_id, "↩️ پاسخت رو بنویس و بفرست؛ بدون اسم تو به کاربر می‌رسه.")
    elif data == "contact":
        pending[f"contact:{user_id}"] = True
        send(chat_id, t(user_id, "contact_prompt"))
    elif data == "help":
        send(chat_id, welcome_text(user_id), menu(user_id))


def main():
    if not TOKEN:
        raise SystemExit("Set BOT_TOKEN env var first (from @BotFather).")
    print("Study Bot is running...", flush=True)
    offset = None
    while True:
        try:
            params = {"timeout": 25, "allowed_updates": ["message", "callback_query"]}
            if offset is not None:
                params["offset"] = offset
            result = api("getUpdates", **params).get("result", [])
            for update in result:
                offset = update["update_id"] + 1
                if "message" in update:
                    _pool.submit(handle_message, update["message"])
                elif "callback_query" in update:
                    _pool.submit(handle_callback, update["callback_query"])
        except Exception as exc:
            print("error:", exc, flush=True)
            time.sleep(0.5)


if __name__ == "__main__":
    main()
