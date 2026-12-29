"""Study Bot - save course materials and get them back by course name.

Features:
- Send any file/photo/text/voice/video, pick the course, it is saved.
- Ask for a course by name (or tap its button) and get all its materials.
- Inline keyboards, course list with counts, search, delete.
- SQLite storage, per-user data.

Setup:
  pip install -r requirements.txt
  set BOT_TOKEN env var (from @BotFather)
  python bot.py
"""
import os
import sqlite3
from datetime import datetime

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import (
    Application, CallbackQueryHandler, CommandHandler, ContextTypes,
    ConversationHandler, MessageHandler, filters,
)

DB_PATH = os.path.join(os.path.dirname(__file__), "study_bot.db")
ASK_COURSE = 1


def db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        """CREATE TABLE IF NOT EXISTS materials (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            course TEXT NOT NULL,
            kind TEXT NOT NULL,
            file_id TEXT,
            text TEXT,
            caption TEXT,
            created_at TEXT NOT NULL
        )"""
    )
    return conn


def save_material(user_id, course, kind, file_id=None, text=None, caption=None):
    with db() as conn:
        conn.execute(
            "INSERT INTO materials (user_id, course, kind, file_id, text, caption, created_at) VALUES (?,?,?,?,?,?,?)",
            (user_id, course.strip(), kind, file_id, text, caption, datetime.now().isoformat(timespec="seconds")),
        )


def courses_for(user_id):
    with db() as conn:
        return conn.execute(
            "SELECT course, COUNT(*) FROM materials WHERE user_id=? GROUP BY course ORDER BY course",
            (user_id,),
        ).fetchall()


def materials_for(user_id, course):
    with db() as conn:
        return conn.execute(
            "SELECT id, kind, file_id, text, caption FROM materials WHERE user_id=? AND course=? ORDER BY id",
            (user_id, course),
        ).fetchall()


def main_keyboard(user_id):
    rows = [[InlineKeyboardButton(f"📚 {c} ({n})", callback_data=f"course:{c}")] for c, n in courses_for(user_id)]
    rows.append([InlineKeyboardButton("➕ افزودن مطلب جدید", callback_data="add")])
    rows.append([InlineKeyboardButton("❓ راهنما", callback_data="help")])
    return InlineKeyboardMarkup(rows)


WELCOME = (
    "سلام! 👋 من ربات جزوه‌هاتم.\n\n"
    "📥 هر مطلبی (فایل، عکس، متن، ویس، ویدیو) بفرستی، ازت می‌پرسم مال کدوم درسه و ذخیره‌ش می‌کنم.\n"
    "📤 هر وقت اسم درس رو بگی یا دکمه‌ش رو بزنی، همه مطالب اون درس رو برات می‌فرستم."
)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(WELCOME, reply_markup=main_keyboard(update.effective_user.id))


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "دستورها:\n/start — منوی اصلی\n/courses — لیست درس‌ها\n"
        "برای ذخیره: مطلب رو بفرست، بعد اسم درس رو بگو.\n"
        "برای گرفتن: اسم درس رو بفرست یا دکمه‌ش رو بزن.",
        reply_markup=main_keyboard(update.effective_user.id),
    )


async def courses_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    rows = courses_for(update.effective_user.id)
    if not rows:
        await update.message.reply_text("هنوز مطلبی ذخیره نکردی. یه فایل یا متن بفرست تا شروع کنیم 📥")
        return
    text = "\n".join(f"📚 {c} — {n} مطلب" for c, n in rows)
    await update.message.reply_text(text, reply_markup=main_keyboard(update.effective_user.id))


def extract(update: Update):
    msg = update.message
    if msg.document:
        return "document", msg.document.file_id, None, msg.caption
    if msg.photo:
        return "photo", msg.photo[-1].file_id, None, msg.caption
    if msg.voice:
        return "voice", msg.voice.file_id, None, msg.caption
    if msg.video:
        return "video", msg.video.file_id, None, msg.caption
    if msg.audio:
        return "audio", msg.audio.file_id, None, msg.caption
    if msg.text:
        return "text", None, msg.text, None
    return None


async def receive_material(update: Update, context: ContextTypes.DEFAULT_TYPE):
    data = extract(update)
    if not data:
        await update.message.reply_text("این نوع پیام رو نمی‌تونم ذخیره کنم 🙏 فایل، عکس، متن، ویس یا ویدیو بفرست.")
        return ConversationHandler.END
    # If the text matches an existing course, treat it as a request, not a material.
    if data[0] == "text":
        names = [c for c, _ in courses_for(update.effective_user.id)]
        if data[2].strip() in names:
            await send_course(update, context, data[2].strip())
            return ConversationHandler.END
    context.user_data["pending"] = data
    rows = courses_for(update.effective_user.id)
    keyboard = [[InlineKeyboardButton(f"📚 {c}", callback_data=f"save:{c}")] for c, _ in rows]
    await update.message.reply_text(
        "گرفتم ✅ مال کدوم درسه؟ اسم درس رو بنویس یا از دکمه‌ها انتخاب کن:",
        reply_markup=InlineKeyboardMarkup(keyboard) if keyboard else None,
    )
    return ASK_COURSE


async def save_with_course(update: Update, context: ContextTypes.DEFAULT_TYPE):
    course = update.message.text.strip()
    data = context.user_data.pop("pending", None)
    if not data:
        await update.message.reply_text("مطلبی در انتظار نیست. اول مطلب رو بفرست 📥")
        return ConversationHandler.END
    kind, file_id, text, caption = data
    save_material(update.effective_user.id, course, kind, file_id, text, caption)
    await update.message.reply_text(
        f"ذخیره شد ✅ توی درس «{course}».\nهر وقت اسمش رو بگی برات می‌فرستم.",
        reply_markup=main_keyboard(update.effective_user.id),
    )
    return ConversationHandler.END


async def send_course(update: Update, context: ContextTypes.DEFAULT_TYPE, course: str):
    items = materials_for(update.effective_user.id, course)
    chat_id = update.effective_chat.id
    if not items:
        await context.bot.send_message(chat_id, f"برای درس «{course}» مطلبی ندارم 🤷")
        return
    await context.bot.send_message(chat_id, f"📚 مطالب درس «{course}» ({len(items)} تا):")
    for _id, kind, file_id, text, caption in items:
        if kind == "text":
            await context.bot.send_message(chat_id, text)
        elif kind == "document":
            await context.bot.send_document(chat_id, file_id, caption=caption)
        elif kind == "photo":
            await context.bot.send_photo(chat_id, file_id, caption=caption)
        elif kind == "voice":
            await context.bot.send_voice(chat_id, file_id, caption=caption)
        elif kind == "video":
            await context.bot.send_video(chat_id, file_id, caption=caption)
        elif kind == "audio":
            await context.bot.send_audio(chat_id, file_id, caption=caption)


async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data
    if data.startswith("course:"):
        await send_course(update, context, data.split(":", 1)[1])
    elif data.startswith("save:"):
        course = data.split(":", 1)[1]
        pending = context.user_data.pop("pending", None)
        if pending:
            kind, file_id, text, caption = pending
            save_material(update.effective_user.id, course, kind, file_id, text, caption)
            await query.message.reply_text(f"ذخیره شد ✅ توی درس «{course}».",
                                           reply_markup=main_keyboard(update.effective_user.id))
    elif data == "add":
        await query.message.reply_text("مطلب رو بفرست (فایل، عکس، متن، ویس یا ویدیو) 📥")
    elif data == "help":
        await query.message.reply_text(WELCOME, reply_markup=main_keyboard(update.effective_user.id))


def main():
    token = os.environ.get("BOT_TOKEN")
    if not token:
        raise SystemExit("Set BOT_TOKEN env var first (get it from @BotFather).")
    app = Application.builder().token(token).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("courses", courses_cmd))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(ConversationHandler(
        entry_points=[MessageHandler(filters.ALL & ~filters.COMMAND, receive_material)],
        states={ASK_COURSE: [MessageHandler(filters.TEXT & ~filters.COMMAND, save_with_course)]},
        fallbacks=[CommandHandler("start", start)],
    ))
    print("Study Bot is running...")
    app.run_polling()


if __name__ == "__main__":
    main()
