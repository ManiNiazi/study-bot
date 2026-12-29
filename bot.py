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
albums = {}  # media_group_id -> {"user_id":..., "chat_id":..., "timer":...}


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
    conn.execute("""CREATE TABLE IF NOT EXISTS users (
        user_id INTEGER PRIMARY KEY, name TEXT, username TEXT, first_seen TEXT, last_seen TEXT)""")
    return conn


def courses(user_id):
    with db() as c:
        return c.execute("SELECT course, COUNT(*) FROM materials WHERE user_id=? GROUP BY course ORDER BY course",
                         (user_id,)).fetchall()


def menu(user_id):
    # admin gets an extra panel button
    rows = [[{"text": f"📚 {c} ({n})", "callback_data": f"course:{i}"}] for i, (c, n) in enumerate(courses(user_id))]
    rows.append([{"text": "➕ افزودن مطلب جدید", "callback_data": "add"},
                 {"text": "🍇 ارسال خوشه‌ای", "callback_data": "batch"}])
    rows.append([{"text": "🗑 حذف مطلب", "callback_data": "delete"},
                 {"text": "📊 آمار", "callback_data": "stats"},
                 {"text": "❓ راهنما", "callback_data": "help"}])
    if user_id == ADMIN_ID:
        rows.append([{"text": "🛠 پنل مدیریت", "callback_data": "adm:stats"}])
    return {"inline_keyboard": rows}


WELCOME = ("سلام! 👋 من جزوه‌یارم.\n\n"
           "📥 هر مطلبی (فایل، عکس، متن، ویس، ویدیو) بفرستی، می‌پرسم مال کدوم درسه و ذخیره‌ش می‌کنم.\n"
           "📤 هر وقت اسم درس رو بگی یا دکمه‌ش رو بزنی، همه مطالب اون درس رو برات می‌فرستم.\n"
           "🍇 ارسال خوشه‌ای: چندین فایل رو پشت سر هم بفرست و همه رو یکجا توی یه درس ذخیره کن.")


def send(chat_id, text, markup=None):
    params = {"chat_id": chat_id, "text": text}
    if markup:
        params["reply_markup"] = markup
    api("sendMessage", **params)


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
            send(chat_id, text)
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
        [{"text": "📦 بکاپ همه مطالب", "callback_data": "adm:backup"}],
    ]}


def send_admin(chat_id):
    send(chat_id, "🛠 پنل مدیریت جزوه‌یار\nچی رو مدیریت کنیم؟", admin_keyboard())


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
    if text.startswith("/admin"):
        if user_id == ADMIN_ID:
            send_admin(chat_id)
        else:
            send(chat_id, "این بخش فقط برای مدیر رباته 🔒")
        return
    if text.startswith("/start") or text.startswith("/help"):
        send(chat_id, WELCOME, menu(user_id))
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
                send(chat_id, f"[{course}] {text_v}")
            else:
                params = {"chat_id": chat_id, kind: file_id, "caption": f"[{course}] {caption or ''}"}
                api(methods[kind], **params)
        send(chat_id, "تموم شد ✅", admin_keyboard())
    elif data.startswith("admdel:"):
        if user_id != ADMIN_ID:
            return
        target = int(data.split(":", 1)[1])
        with db() as c:
            c.execute("DELETE FROM materials WHERE user_id=?", (target,))
        send(chat_id, f"همه مطالب کاربر {target} حذف شد 🗑", admin_keyboard())
    elif data == "add":
        send(chat_id, "مطلب رو بفرست (فایل، عکس، متن، ویس یا ویدیو) 📥")
    elif data == "help":
        send(chat_id, WELCOME, menu(user_id))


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
