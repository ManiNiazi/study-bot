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
    conn.execute("""CREATE TABLE IF NOT EXISTS shared_courses (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, created_by INTEGER, created_at TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS shared_materials (
        id INTEGER PRIMARY KEY AUTOINCREMENT, course_id INTEGER, user_id INTEGER,
        sender_name TEXT, kind TEXT, file_id TEXT, text TEXT, caption TEXT, created_at TEXT)""")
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
           "shared": "🌐 دروس مشترک",
           "welcome": None, "send_material": "مطلب رو بفرست (فایل، عکس، متن، ویس یا ویدیو) 📥",
           "contact_prompt": "💬 پیامت رو بنویس و بفرست؛ مستقیم به سازنده ربات می‌رسه.",
           "contact_done": "پیامت به سازنده رسید ✅ ممنون!",
           "saved": "ذخیره شد ✅ {n} مطلب توی درس «{course}».",
           "saved_hint": "ذخیره شد ✅ {n} مطلب توی درس «{course}».\nهر وقت اسمش رو بگی برات می‌فرستم.",
           "which_course": "گرفتم ✅ مال کدوم درسه؟ اسم درس رو بنویس یا از دکمه‌ها انتخاب کن:",
           "album_got": "🖼 آلبومت رو گرفتم ({n} تا). همه مال کدوم درسن؟ اسم درس رو بنویس یا از دکمه‌ها انتخاب کن:",
           "stats_title": "📊 آمار جزوه‌هات", "stats_total": "مجموع: {total} مطلب در {n} درس",
           "stats_none": "هنوز مطلبی ذخیره نکردی 📥", "stats_item": "📚 {course} — {n} مطلب",
           "delete_none": "مطلبی نداری که حذف کنی 🤷", "delete_which_course": "از کدوم درس حذف کنم؟",
           "delete_which_item": "مطالب درس «{course}» — کدوم رو حذف کنم؟",
           "delete_all_btn": "⚠️ حذف کل درس «{course}»", "deleted": "حذف شد 🗑",
           "course_deleted": "کل درس «{course}» حذف شد 🗑",
           "share_none": "درسی نداری که اشتراک بذاری 🤷", "share_which": "کدوم درس رو اشتراک بذارم؟",
           "share_code": "📤 کد اشتراک درس «{course}»:\n\n{code}\n\nدوستت توی ربات این رو بفرسته:\n/get {code}",
           "share_invalid": "این کد اشتراک معتبر نیست 🤷",
           "share_added": "✅ {n} مطلب از درس «{course}» به جزوه‌هات اضافه شد.",
           "pdf_none": "درسی نداری 🤷", "pdf_which": "خروجی PDF کدوم درس رو بسازم؟",
           "pdf_making": "دارم PDF رو می‌سازم... ⏳",
           "pdf_no_material": "برای خروجی PDF مطلب تصویری/متنی توی این درس نیست 🤷",
           "pdf_caption": "📄 خروجی PDF درس {course} ({n} صفحه)", "pdf_done": "PDF آماده شد ✅",
           "batch_on": "🍇 حالت ارسال خوشه‌ای روشن شد!\nهر چند تا فایل، عکس، متن، ویس یا ویدیو می‌خوای پشت سر هم بفرست.\nوقتی تموم شد دکمه «تموم شد» رو بزن تا بپرسم مال کدوم درسه.",
           "batch_got": "🍇 گرفتم ({n} تا شد). بازم بفرست یا «تموم شد» رو بزن.",
           "batch_which": "🍇 {n} مطلب گرفتم. همه مال کدوم درسن؟ اسم درس رو بنویس یا از دکمه‌ها انتخاب کن:",
           "batch_empty": "چیزی نفرستادی که 🤷", "cancelled": "لغو شد ❌",
           "done_btn": "✅ تموم شد، ذخیره کن", "cancel_btn": "❌ لغو",
           "course_materials": "📚 مطالب درس «{course}» ({n} تا):", "done": "تموم شد ✅",
           "no_material_course": "برای درس «{course}» مطلبی ندارم 🤷",
           "unsupported": "این نوع پیام رو نمی‌تونم ذخیره کنم 🙏 فایل، عکس، متن، ویس یا ویدیو بفرست.",
           "banned": "دسترسی شما به ربات مسدود شده است 🚫",
           "creator_reply": "💬 پاسخ سازنده:\n\n{text}",
           "admin_deleted_all": "🗑 همه مطالب شما توسط مدیر حذف شد.",
           "admin_deleted_item": "🗑 یکی از مطالب شما توسط مدیر حذف شد.\nدرس: «{course}» | نوع: {kind}",
           "shared_title": "🌐 دروس مشترک — یه درس رو انتخاب کن:",
           "shared_none": "هنوز درس مشترکی ساخته نشده 🤷",
           "shared_add_btn": "➕ افزودن مطلب به این درس",
           "shared_add_prompt": "مطلب رو برای درس مشترک «{course}» بفرست (فایل، عکس، متن، ویس یا ویدیو) 📥\nهمه می‌تونن ببیننش و اسمت کنارش میاد.",
           "shared_saved": "✅ مطلبت توی درس مشترک «{course}» ذخیره شد.",
           "shared_materials": "🌐 مطالب درس مشترک «{course}» ({n} تا):",
           "shared_empty": "توی درس مشترک «{course}» هنوز مطلبی نیست. اولین نفر باش و یه مطلب اضافه کن 👇",
           "shared_from": "👤 {name}", "admin_only": "این بخش فقط برای مدیر رباته 🔒", "shared_pick": "🌐 درس مشترک «{course}» — {n} مطلب. هر کدوم رو لازم داری بزن تا همونو بفرستم:", "prev_btn": "⬅️ قبلی", "next_btn": "بعدی ➡️", "page_info": "صفحه {page} از {pages}"},
    "en": {"add": "➕ Add material", "batch": "🍇 Batch upload", "share": "📤 Share course",
           "pdf": "📄 PDF export", "delete": "🗑 Delete", "stats": "📊 Stats", "help": "❓ Help",
           "contact": "💬 Message the creator", "admin": "🛠 Admin panel", "lang": "🌐 Change language",
           "shared": "🌐 Shared courses",
           "welcome": ("📚✨ Hi! I'm JozvehYar ✨📚\n━━━━━━━━━━━━━━\n"
                       "📥 Send me any material (file, photo, text, voice, video) and I'll ask which course it belongs to and save it.\n\n"
                       "📤 Whenever you type a course name or tap its button, I'll send you all its materials.\n\n"
                       "🍇 Batch upload: send many files in a row and save them all into one course.\n"
                       "🌐 Shared courses: public courses everyone can view and add materials to.\n"
                       "━━━━━━━━━━━━━━\n👇 Start from the menu below"),
           "send_material": "Send the material (file, photo, text, voice or video) 📥",
           "contact_prompt": "💬 Write your message and send it; it goes straight to the bot's creator.",
           "contact_done": "Your message reached the creator ✅ Thanks!",
           "saved": "Saved ✅ {n} material(s) in course \"{course}\".",
           "saved_hint": "Saved ✅ {n} material(s) in course \"{course}\".\nType its name anytime and I'll send them back.",
           "which_course": "Got it ✅ Which course is it for? Type the course name or pick a button:",
           "album_got": "🖼 Got your album ({n} items). Which course are they all for? Type the course name or pick a button:",
           "stats_title": "📊 Your materials", "stats_total": "Total: {total} materials in {n} courses",
           "stats_none": "You haven't saved any materials yet 📥", "stats_item": "📚 {course} — {n} materials",
           "delete_none": "You have nothing to delete 🤷", "delete_which_course": "Delete from which course?",
           "delete_which_item": "Materials of \"{course}\" — which one should I delete?",
           "delete_all_btn": "⚠️ Delete whole course \"{course}\"", "deleted": "Deleted 🗑",
           "course_deleted": "Whole course \"{course}\" deleted 🗑",
           "share_none": "You have no course to share 🤷", "share_which": "Which course should I share?",
           "share_code": "📤 Share code for \"{course}\":\n\n{code}\n\nYour friend sends this in the bot:\n/get {code}",
           "share_invalid": "This share code is not valid 🤷",
           "share_added": "✅ {n} materials from \"{course}\" were added to your materials.",
           "pdf_none": "You have no courses 🤷", "pdf_which": "PDF export of which course?",
           "pdf_making": "Building your PDF... ⏳",
           "pdf_no_material": "This course has no photo/text material for a PDF 🤷",
           "pdf_caption": "📄 PDF export of {course} ({n} pages)", "pdf_done": "Your PDF is ready ✅",
           "batch_on": "🍇 Batch upload is on!\nSend as many files, photos, texts, voices or videos as you like, one after another.\nTap \"Done\" when finished and I'll ask which course they belong to.",
           "batch_got": "🍇 Got it ({n} so far). Send more or tap \"Done\".",
           "batch_which": "🍇 Got {n} materials. Which course are they all for? Type the course name or pick a button:",
           "batch_empty": "You didn't send anything 🤷", "cancelled": "Cancelled ❌",
           "done_btn": "✅ Done, save", "cancel_btn": "❌ Cancel",
           "course_materials": "📚 Materials of \"{course}\" ({n}):", "done": "Done ✅",
           "no_material_course": "I have no materials for \"{course}\" 🤷",
           "unsupported": "I can't save this kind of message 🙏 Send a file, photo, text, voice or video.",
           "banned": "Your access to this bot has been blocked 🚫",
           "creator_reply": "💬 Creator's reply:\n\n{text}",
           "admin_deleted_all": "🗑 All your materials were deleted by the admin.",
           "admin_deleted_item": "🗑 One of your materials was deleted by the admin.\nCourse: \"{course}\" | Type: {kind}",
           "shared_title": "🌐 Shared courses — pick one:",
           "shared_none": "No shared courses yet 🤷",
           "shared_add_btn": "➕ Add material to this course",
           "shared_add_prompt": "Send your material for the shared course \"{course}\" (file, photo, text, voice or video) 📥\nEveryone can see it and your name will be shown with it.",
           "shared_saved": "✅ Your material was saved in the shared course \"{course}\".",
           "shared_materials": "🌐 Shared course \"{course}\" materials ({n}):",
           "shared_empty": "The shared course \"{course}\" has no materials yet. Be the first to add one 👇",
           "shared_from": "👤 {name}", "admin_only": "This section is for the bot admin only 🔒", "shared_pick": "🌐 Shared course \"{course}\" — {n} materials. Tap the one you need and I'll send just that:", "prev_btn": "⬅️ Previous", "next_btn": "Next ➡️", "page_info": "Page {page} of {pages}"},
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
    rows.append([{"text": t(user_id, "shared"), "callback_data": "pub"},
                 {"text": t(user_id, "contact"), "callback_data": "contact"}])
    rows.append([{"text": t(user_id, "lang"), "callback_data": "lang"}])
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
           "🌐 دروس مشترک: درس‌های عمومی که همه می‌تونن مطالبش رو ببینن و بهش مطلب اضافه کنن.\n"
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
        send(chat_id, t(user_id, "no_material_course").format(course=course), menu(user_id))
        return
    send(chat_id, t(user_id, "course_materials").format(course=course, n=len(items)))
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
    send(chat_id, t(user_id, "done"), menu(user_id))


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
    send(chat_id, t(user_id, "album_got").format(n=len(items)),
         {"inline_keyboard": rows} if rows else None)


def send_stats(chat_id, user_id):
    rows = courses(user_id)
    total = sum(n for _, n in rows)
    if not rows:
        send(chat_id, t(user_id, "stats_none"), menu(user_id))
        return
    lines = [t(user_id, "stats_title"), t(user_id, "stats_total").format(total=total, n=len(rows)), ""]
    lines += [t(user_id, "stats_item").format(course=c, n=n) for c, n in rows]
    send(chat_id, "\n".join(lines), menu(user_id))


def send_delete_menu(chat_id, user_id):
    rows = courses(user_id)
    if not rows:
        send(chat_id, t(user_id, "delete_none"), menu(user_id))
        return
    keyboard = [[{"text": f"🗑 {c} ({n})", "callback_data": f"delcourse:{i}"}] for i, (c, n) in enumerate(rows)]
    send(chat_id, t(user_id, "delete_which_course"), {"inline_keyboard": keyboard})


def shared_courses_list():
    with db() as c:
        return c.execute("SELECT sc.id, sc.name, COUNT(sm.id) FROM shared_courses sc "
                         "LEFT JOIN shared_materials sm ON sm.course_id=sc.id "
                         "GROUP BY sc.id ORDER BY sc.id").fetchall()


def shared_course_name(course_id):
    with db() as c:
        row = c.execute("SELECT name FROM shared_courses WHERE id=?", (course_id,)).fetchone()
    return row[0] if row else None


def send_shared_list(chat_id, user_id):
    rows = shared_courses_list()
    if not rows:
        send(chat_id, t(user_id, "shared_none"), menu(user_id))
        return
    keyboard = [[{"text": f"🌐 {name} ({n})", "callback_data": f"pubc:{cid}"}] for cid, name, n in rows]
    send(chat_id, t(user_id, "shared_title"), {"inline_keyboard": keyboard})


KIND_ICON = {"document": "📄", "photo": "🖼", "voice": "🎙", "video": "🎬", "audio": "🎵", "text": "📝"}


def send_shared_course(chat_id, user_id, course_id, page=0):
    # Menu of materials (10 per page); tapping one sends only that material.
    name = shared_course_name(course_id)
    if name is None:
        send_shared_list(chat_id, user_id)
        return
    with db() as c:
        items = c.execute("SELECT id, sender_name, kind, text, caption, created_at FROM shared_materials "
                          "WHERE course_id=? ORDER BY id DESC", (course_id,)).fetchall()
    add_row = [{"text": t(user_id, "shared_add_btn"), "callback_data": f"pubadd:{course_id}"}]
    if not items:
        send(chat_id, t(user_id, "shared_empty").format(course=name), {"inline_keyboard": [add_row]})
        return
    per_page = 10
    pages = (len(items) + per_page - 1) // per_page
    page = max(0, min(page, pages - 1))
    keyboard = []
    for mid, sender, kind, text_v, caption, created in items[page * per_page:(page + 1) * per_page]:
        snippet = " ".join((caption or text_v or "").split())[:24]
        date = (created or "")[5:10]
        label = f"{KIND_ICON.get(kind, '📦')} {sender or '-'}"
        if date:
            label += f" | {date}"
        if snippet:
            label += f" | {snippet}"
        keyboard.append([{"text": label[:60], "callback_data": f"pubitem:{mid}"}])
    if pages > 1:
        nav = []
        if page > 0:
            nav.append({"text": t(user_id, "prev_btn"), "callback_data": f"pubpage:{course_id}:{page - 1}"})
        nav.append({"text": t(user_id, "page_info").format(page=page + 1, pages=pages),
                    "callback_data": f"pubpage:{course_id}:{page}"})
        if page < pages - 1:
            nav.append({"text": t(user_id, "next_btn"), "callback_data": f"pubpage:{course_id}:{page + 1}"})
        keyboard.append(nav)
    keyboard.append(add_row)
    send(chat_id, t(user_id, "shared_pick").format(course=name, n=len(items)),
         {"inline_keyboard": keyboard})


def send_shared_item(chat_id, user_id, item_id):
    with db() as c:
        row = c.execute("SELECT course_id, sender_name, kind, file_id, text, caption FROM shared_materials "
                        "WHERE id=?", (item_id,)).fetchone()
    if not row:
        send(chat_id, t(user_id, "shared_none"), menu(user_id))
        return
    course_id, sender, kind, file_id, text_v, caption = row
    header = t(user_id, "shared_from").format(name=sender or "-")
    if kind == "text":
        send(chat_id, header)
        send_text_material(chat_id, text_v)
    else:
        methods = {"document": "sendDocument", "photo": "sendPhoto", "voice": "sendVoice",
                   "video": "sendVideo", "audio": "sendAudio"}
        params = {"chat_id": chat_id, kind: file_id,
                  "caption": header + chr(10) + caption if caption else header}
        api(methods[kind], **params)
    # Back to the course menu so the user can pick another material.
    send_shared_course(chat_id, user_id, course_id)


def save_shared(user_id, sender_name, course_id, data):
    kind, file_id, text_v, caption = data
    with db() as c:
        c.execute("INSERT INTO shared_materials (course_id, user_id, sender_name, kind, file_id, text, caption, created_at) "
                  "VALUES (?,?,?,?,?,?,?,?)",
                  (course_id, user_id, sender_name, kind, file_id, text_v, caption,
                   datetime.now().isoformat(timespec="seconds")))


def finish_pub_album(chat_id, user_id, gid):
    albums.pop(gid, None)
    course_id = pending.pop(f"pubadd:{user_id}", None)
    items = pending.pop(f"pubitems:{user_id}", [])
    if course_id is None or not items:
        return
    name = shared_course_name(course_id)
    if name is None:
        send_shared_list(chat_id, user_id)
        return
    with db() as c:
        row = c.execute("SELECT name FROM users WHERE user_id=?", (user_id,)).fetchone()
    sender = row[0] if row and row[0] else str(user_id)
    for data in items:
        save_shared(user_id, sender, course_id, data)
    send(chat_id, t(user_id, "shared_saved").format(course=name), menu(user_id))


def admin_keyboard():
    return {"inline_keyboard": [
        [{"text": "📊 آمار کلی", "callback_data": "adm:stats"},
         {"text": "👥 لیست کاربران", "callback_data": "adm:users"}],
        [{"text": "📢 پیام همگانی", "callback_data": "adm:broadcast"},
         {"text": "📦 بکاپ همه مطالب", "callback_data": "adm:backup"}],
        [{"text": "🌐 ساخت درس مشترک", "callback_data": "adm:pubnew"},
         {"text": "🌐 مدیریت دروس مشترک", "callback_data": "adm:publist"}],
    ]}


def send_admin(chat_id):
    send(chat_id, "🛠 پنل مدیریت جزوه‌یار\nچی رو مدیریت کنیم؟", admin_keyboard())


def redeem_share(chat_id, user_id, code):
    with db() as c:
        row = c.execute("SELECT owner_id, course FROM shares WHERE code=?", (code,)).fetchone()
        if not row:
            send(chat_id, t(user_id, "share_invalid"), menu(user_id))
            return
        owner, course = row
        items = c.execute("SELECT kind, file_id, text, caption FROM materials WHERE user_id=? AND course=? ORDER BY id",
                          (owner, course)).fetchall()
        for kind, file_id, text_v, caption in items:
            c.execute("INSERT INTO materials (user_id, course, kind, file_id, text, caption, created_at) VALUES (?,?,?,?,?,?,?)",
                      (user_id, course, kind, file_id, text_v, caption, datetime.now().isoformat(timespec="seconds")))
    send(chat_id, t(user_id, "share_added").format(n=len(items), course=course), menu(user_id))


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
        send(chat_id, t(user_id, "pdf_no_material"), menu(user_id))
        return
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
        pages[0].save(tmp.name, save_all=True, append_images=pages[1:])
        pdf_path = tmp.name
    with open(pdf_path, "rb") as f:
        _client.post(f"{API}/sendDocument",
                     data={"chat_id": str(chat_id),
                           "caption": t(user_id, "pdf_caption").format(course=course, n=len(pages))},
                     files={"document": (f"{course}.pdf", f, "application/pdf")},
                     timeout=120)
    os.unlink(pdf_path)
    send(chat_id, t(user_id, "pdf_done"), menu(user_id))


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
        send(chat_id, t(user_id, "banned"))
        return
    if user_id == ADMIN_ID and admin_state.get(user_id) == "pubnew" and text and not text.startswith("/"):
        admin_state.pop(user_id, None)
        with db() as c:
            c.execute("INSERT INTO shared_courses (name, created_by, created_at) VALUES (?,?,?)",
                      (text.strip(), user_id, datetime.now().isoformat(timespec="seconds")))
        send(chat_id, f"🌐 درس مشترک «{text.strip()}» ساخته شد ✅", admin_keyboard())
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
        send(target, t(target, "creator_reply").format(text=text))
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
            send(chat_id, t(user_id, "admin_only"))
        return
    if text.startswith("/start"):
        pending.pop(f"pubadd:{user_id}", None)
        pending.pop(f"pubitems:{user_id}", None)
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
    # Adding a material to a shared course?
    if pending.get(f"pubadd:{user_id}") is not None and not text.startswith("/"):
        course_id = pending[f"pubadd:{user_id}"]
        data = extract(msg)
        if not data:
            send(chat_id, t(user_id, "unsupported"))
            return
        if msg.get("media_group_id"):
            pending.setdefault(f"pubitems:{user_id}", []).append(data)
            gid = msg["media_group_id"]
            entry = albums.get(gid)
            if entry and entry.get("timer"):
                entry["timer"].cancel()
            timer = threading.Timer(2.0, finish_pub_album, args=(chat_id, user_id, gid))
            albums[gid] = {"timer": timer}
            timer.start()
            return
        pending.pop(f"pubadd:{user_id}", None)
        name = shared_course_name(course_id)
        if name is None:
            send_shared_list(chat_id, user_id)
            return
        save_shared(user_id, frm.get("first_name", "") or str(user_id), course_id, data)
        send(chat_id, t(user_id, "shared_saved").format(course=name), menu(user_id))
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
        send(chat_id, t(user_id, "batch_on"),
             {"inline_keyboard": [[{"text": t(user_id, "done_btn"), "callback_data": "batch_done"},
                                    {"text": t(user_id, "cancel_btn"), "callback_data": "batch_cancel"}]]})
        return
    if user_id in batch_mode:
        data = extract(msg)
        if data and not (data[0] == "text" and data[2].startswith("/")):
            pending.setdefault(user_id, []).append(data)
            send(chat_id, t(user_id, "batch_got").format(n=len(pending[user_id])),
                 {"inline_keyboard": [[{"text": t(user_id, "done_btn"), "callback_data": "batch_done"},
                                        {"text": t(user_id, "cancel_btn"), "callback_data": "batch_cancel"}]]})
            return
    if text.startswith("/courses"):
        rows = courses(user_id)
        send(chat_id, "\n".join(t(user_id, "stats_item").format(course=c, n=n) for c, n in rows) or t(user_id, "stats_none"),
             menu(user_id))
        return
    # Waiting for a course name?
    if user_id in pending and pending[user_id] and text and not text.startswith("/"):
        items = pending.pop(user_id)
        for data in items:
            save(user_id, text, data)
        send(chat_id, t(user_id, "saved_hint").format(n=len(items), course=text.strip()),
             menu(user_id))
        return
    # Course name request?
    if text and text.strip() in [c for c, _ in courses(user_id)]:
        send_course(chat_id, user_id, text.strip())
        return
    data = extract(msg)
    if not data:
        send(chat_id, t(user_id, "unsupported"))
        return
    pending[user_id] = [data]
    rows = [[{"text": f"📚 {c}", "callback_data": f"save:{i}"}] for i, (c, _) in enumerate(courses(user_id))]
    send(chat_id, t(user_id, "which_course"),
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
            send(chat_id, t(user_id, "saved").format(n=len(items), course=course), menu(user_id))
    elif data == "batch":
        batch_mode.add(user_id)
        pending[user_id] = []
        send(chat_id, t(user_id, "batch_on"),
             {"inline_keyboard": [[{"text": t(user_id, "done_btn"), "callback_data": "batch_done"},
                                    {"text": t(user_id, "cancel_btn"), "callback_data": "batch_cancel"}]]})
    elif data == "batch_done":
        batch_mode.discard(user_id)
        items = pending.get(user_id, [])
        if not items:
            pending.pop(user_id, None)
            send(chat_id, t(user_id, "batch_empty"), menu(user_id))
        else:
            rows = [[{"text": f"📚 {c}", "callback_data": f"save:{i}"}] for i, (c, _) in enumerate(courses(user_id))]
            send(chat_id, t(user_id, "batch_which").format(n=len(items)),
                 {"inline_keyboard": rows} if rows else None)
    elif data == "batch_cancel":
        batch_mode.discard(user_id)
        pending.pop(user_id, None)
        send(chat_id, t(user_id, "cancelled"), menu(user_id))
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
            keyboard.append([{"text": t(user_id, "delete_all_btn").format(course=course), "callback_data": f"delall:{idx}"}])
            send(chat_id, t(user_id, "delete_which_item").format(course=course), {"inline_keyboard": keyboard})
    elif data.startswith("delitem:"):
        mid = int(data.split(":", 1)[1])
        with db() as c:
            c.execute("DELETE FROM materials WHERE id=? AND user_id=?", (mid, user_id))
        send(chat_id, t(user_id, "deleted"), menu(user_id))
    elif data.startswith("delall:"):
        idx = int(data.split(":", 1)[1])
        names = [c for c, _ in courses(user_id)]
        if 0 <= idx < len(names):
            with db() as c:
                c.execute("DELETE FROM materials WHERE user_id=? AND course=?", (user_id, names[idx]))
            send(chat_id, t(user_id, "course_deleted").format(course=names[idx]), menu(user_id))
    elif data.startswith("adm:"):
        if user_id != ADMIN_ID:
            send(chat_id, t(user_id, "admin_only"))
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
        elif action == "broadcast":
            admin_state[user_id] = "broadcast"
            send(chat_id, "📢 متن پیام همگانی رو بفرست:")
        elif action == "pubnew":
            admin_state[user_id] = "pubnew"
            send(chat_id, "🌐 اسم درس مشترک جدید رو بنویس و بفرست:")
        elif action == "publist":
            rows = shared_courses_list()
            if not rows:
                send(chat_id, "هنوز درس مشترکی ساخته نشده 🤷", admin_keyboard())
            else:
                keyboard = [[{"text": f"🌐 {name} ({n} مطلب)", "callback_data": f"admpub:{cid}"}]
                            for cid, name, n in rows]
                send(chat_id, "🌐 دروس مشترک — کدوم رو مدیریت کنم؟", {"inline_keyboard": keyboard})
    elif data.startswith("admpubdelcourse:"):
        if user_id != ADMIN_ID:
            return
        cid = int(data.split(":", 1)[1])
        name = shared_course_name(cid)
        with db() as c:
            c.execute("DELETE FROM shared_materials WHERE course_id=?", (cid,))
            c.execute("DELETE FROM shared_courses WHERE id=?", (cid,))
        send(chat_id, f"🌐 درس مشترک «{name}» و همه مطالبش حذف شد 🗑", admin_keyboard())
    elif data.startswith("admpubdel:"):
        if user_id != ADMIN_ID:
            return
        mid = int(data.split(":", 1)[1])
        with db() as c:
            c.execute("DELETE FROM shared_materials WHERE id=?", (mid,))
        send(chat_id, f"مطلب مشترک #{mid} حذف شد 🗑", admin_keyboard())
    elif data.startswith("admpub:"):
        if user_id != ADMIN_ID:
            return
        cid = int(data.split(":", 1)[1])
        name = shared_course_name(cid)
        with db() as c:
            items = c.execute("SELECT id, sender_name, kind FROM shared_materials WHERE course_id=? ORDER BY id",
                              (cid,)).fetchall()
        keyboard = [[{"text": f"🗑 {sender or '-'} | {kind} #{mid}", "callback_data": f"admpubdel:{mid}"}]
                    for mid, sender, kind in items]
        keyboard.append([{"text": f"⚠️ حذف کل درس مشترک «{name}»", "callback_data": f"admpubdelcourse:{cid}"}])
        keyboard.append([{"text": "🔙 برگشت", "callback_data": "adm:publist"}])
        send(chat_id, f"🌐 درس مشترک «{name}» ({len(items)} مطلب) — کدوم مطلب رو پاک کنم؟",
             {"inline_keyboard": keyboard})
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
            send(target, t(target, "admin_deleted_all"))
        except Exception:
            pass
        send(chat_id, f"همه مطالب کاربر {target} حذف شد و بهش اطلاع داده شد 🗑", admin_keyboard())
    elif data == "share":
        rows = courses(user_id)
        if not rows:
            send(chat_id, t(user_id, "share_none"), menu(user_id))
        else:
            keyboard = [[{"text": f"📤 {c} ({n})", "callback_data": f"sharecourse:{i}"}] for i, (c, n) in enumerate(rows)]
            send(chat_id, t(user_id, "share_which"), {"inline_keyboard": keyboard})
    elif data.startswith("sharecourse:"):
        import secrets, string
        idx = int(data.split(":", 1)[1])
        names = [c for c, _ in courses(user_id)]
        if 0 <= idx < len(names):
            code = "".join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(6))
            with db() as c:
                c.execute("INSERT INTO shares (code, owner_id, course, created_at) VALUES (?,?,?,?)",
                          (code, user_id, names[idx], datetime.now().isoformat(timespec="seconds")))
            send(chat_id, t(user_id, "share_code").format(course=names[idx], code=code), menu(user_id))
    elif data == "pdf":
        rows = courses(user_id)
        if not rows:
            send(chat_id, t(user_id, "pdf_none"), menu(user_id))
        else:
            keyboard = [[{"text": f"📄 {c} ({n})", "callback_data": f"pdfcourse:{i}"}] for i, (c, n) in enumerate(rows)]
            send(chat_id, t(user_id, "pdf_which"), {"inline_keyboard": keyboard})
    elif data.startswith("pdfcourse:"):
        idx = int(data.split(":", 1)[1])
        names = [c for c, _ in courses(user_id)]
        if 0 <= idx < len(names):
            send(chat_id, t(user_id, "pdf_making"))
            _pool.submit(export_pdf, chat_id, user_id, names[idx])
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
                send(owner, t(owner, "admin_deleted_item").format(course=course, kind=kind))
            except Exception:
                pass
            send(chat_id, f"مطلب #{mid} از درس «{course}» کاربر {owner} حذف شد و بهش اطلاع داده شد ✅", admin_keyboard())
        else:
            send(chat_id, "این مطلب پیدا نشد 🤷", admin_keyboard())
    elif data == "pub":
        send_shared_list(chat_id, user_id)
    elif data.startswith("pubc:"):
        send_shared_course(chat_id, user_id, int(data.split(":", 1)[1]))
    elif data.startswith("pubitem:"):
        send_shared_item(chat_id, user_id, int(data.split(":", 1)[1]))
    elif data.startswith("pubpage:"):
        _, cid, page = data.split(":")
        send_shared_course(chat_id, user_id, int(cid), int(page))
    elif data.startswith("pubadd:"):
        cid = int(data.split(":", 1)[1])
        name = shared_course_name(cid)
        if name is None:
            send_shared_list(chat_id, user_id)
        else:
            pending[f"pubadd:{user_id}"] = cid
            send(chat_id, t(user_id, "shared_add_prompt").format(course=name))
    elif data == "lang":
        send(chat_id, "🌐 زبان رو انتخاب کن / Choose your language:", lang_keyboard())
    elif data.startswith("setlang:"):
        set_lang(user_id, data.split(":", 1)[1])
        send(chat_id, welcome_text(user_id), menu(user_id))
    elif data == "add":
        send(chat_id, t(user_id, "send_material"))
    elif data.startswith("replyto:"):
        if user_id != ADMIN_ID:
            send(chat_id, t(user_id, "admin_only"))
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
