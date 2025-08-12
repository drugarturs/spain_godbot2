
import os
import csv
import asyncio
from datetime import datetime, time
from typing import Dict, Any

from telegram import Update, ReplyKeyboardMarkup, ReplyKeyboardRemove, InputFile
from telegram.ext import (
    ApplicationBuilder, CommandHandler, MessageHandler, ConversationHandler,
    ContextTypes, filters
)

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
import pytz
import sqlite3

# ====== Config ======
BOT_TOKEN = os.getenv("BOT_TOKEN")
TIMEZONE = os.getenv("TIMEZONE", "Europe/Riga")  # Change if needed
REMINDER_HOUR = int(os.getenv("REMINDER_HOUR", "18"))  # 24h format
REMINDER_MINUTE = int(os.getenv("REMINDER_MINUTE", "0"))

DB_PATH = os.getenv("DB_PATH", "data.db")

# ====== DB Helpers ======
def init_db():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""
        CREATE TABLE IF NOT EXISTS notes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            kind TEXT,         -- idea, price, contact, note, photo
            content TEXT,
            extra TEXT,
            file_id TEXT,
            created_at TEXT
        );
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            tz TEXT DEFAULT 'Europe/Riga'
        );
    """)
    conn.commit()
    conn.close()

def insert_note(user_id: int, kind: str, content: str, extra: str = "", file_id: str = ""):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute(
        "INSERT INTO notes (user_id, kind, content, extra, file_id, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (user_id, kind, content, extra, file_id, datetime.utcnow().isoformat())
    )
    conn.commit()
    conn.close()

def get_all_notes_csv(user_id: int, out_path: str) -> int:
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT id, kind, content, extra, file_id, created_at FROM notes WHERE user_id = ? ORDER BY id ASC", (user_id,))
    rows = c.fetchall()
    conn.close()
    with open(out_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["id", "kind", "content", "extra", "file_id", "created_at"])
        writer.writerows(rows)
    return len(rows)

def upsert_user(user_id: int, tz: str = "Europe/Riga"):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("INSERT INTO users(user_id, tz) VALUES(?, ?) ON CONFLICT(user_id) DO UPDATE SET tz=excluded.tz", (user_id, tz))
    conn.commit()
    conn.close()

def get_user_tz(user_id: int) -> str:
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT tz FROM users WHERE user_id = ?", (user_id,))
    row = c.fetchone()
    conn.close()
    return row[0] if row else TIMEZONE

# ====== Bot Handlers ======
ASKING_PHOTO_CATEGORY = 1

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    upsert_user(user.id, TIMEZONE)
    text = (
        "¡Hola, Артурс! Я твой Испанский ассистент.\n\n"
        "Команды:\n"
        "/idea <текст> — сохранить идею\n"
        "/price <текст> — зафиксировать цену/стоимость\n"
        "/contact <имя + детали> — сохранить контакт\n"
        "/note <текст> — обычная заметка\n"
        "Отправь фото — бот спросит категорию и сохранит\n"
        "/export — выгрузить CSV со всеми заметками\n"
        "/reminder — включить ежедневное напоминание в 18:00\n"
        "/settz <Europe/Madrid> — сменить часовой пояс (по умолчанию Europe/Riga)\n"
        "/help — подсказка\n"
    )
    await update.message.reply_text(text)

async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await start(update, context)

async def generic_saver(update: Update, context: ContextTypes.DEFAULT_TYPE, kind: str):
    user = update.effective_user
    args = context.args
    if not args:
        await update.message.reply_text("Добавь текст после команды.")
        return
    content = " ".join(args)
    insert_note(user.id, kind, content)
    await update.message.reply_text(f"Сохранено как {kind} ✅")

async def idea_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await generic_saver(update, context, "idea")

async def price_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await generic_saver(update, context, "price")

async def contact_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await generic_saver(update, context, "contact")

async def note_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await generic_saver(update, context, "note")

# Photo flow
PHOTO_CATEGORIES = [["Стройка","Рынок","Идея"], ["Контакт","Вдохновение","Отмена"]]

async def photo_received(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not update.message.photo:
        return
    photo = update.message.photo[-1]  # best quality
    file_id = photo.file_id
    context.user_data["pending_photo_id"] = file_id
    await update.message.reply_text(
        "Фото получено. Выбери категорию:",
        reply_markup=ReplyKeyboardMarkup(PHOTO_CATEGORIES, one_time_keyboard=True, resize_keyboard=True)
    )
    return ASKING_PHOTO_CATEGORY

async def photo_category(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    category = update.message.text.strip()
    file_id = context.user_data.get("pending_photo_id")
    if category == "Отмена":
        await update.message.reply_text("Отмена.", reply_markup=ReplyKeyboardRemove())
        context.user_data.pop("pending_photo_id", None)
        return ConversationHandler.END
    if category not in sum(PHOTO_CATEGORIES, []):
        await update.message.reply_text("Выбери категорию с клавиатуры.")
        return ASKING_PHOTO_CATEGORY

    insert_note(user.id, "photo", f"Фото ({category})", extra=category, file_id=file_id)
    await update.message.reply_text(f"Фото сохранено как {category} ✅", reply_markup=ReplyKeyboardRemove())
    context.user_data.pop("pending_photo_id", None)
    return ConversationHandler.END

async def export_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    out_path = f"export_{user.id}.csv"
    count = get_all_notes_csv(user.id, out_path)
    if count == 0:
        await update.message.reply_text("Пока нет заметок для экспорта.")
        return
    with open(out_path, "rb") as f:
        await update.message.reply_document(f, filename=out_path)
    os.remove(out_path)

# Reminders
scheduler = AsyncIOScheduler()

async def reminder_job(context: ContextTypes.DEFAULT_TYPE, chat_id: int):
    try:
        await context.bot.send_message(chat_id=chat_id, text="Напоминание: добавь сегодняшние наблюдения 🇪🇸 ✍️")
    except Exception:
        pass

def schedule_daily_reminder(chat_id: int, user_tz: str, application):
    tz = pytz.timezone(user_tz)
    # Remove existing jobs for this chat
    for job in scheduler.get_jobs():
        if job.id == f"reminder_{chat_id}":
            job.remove()
    trigger = CronTrigger(hour=REMINDER_HOUR, minute=REMINDER_MINUTE, timezone=tz)
    scheduler.add_job(reminder_job, trigger, args=[application.bot, chat_id], id=f"reminder_{chat_id}")

async def reminder_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    tz = get_user_tz(user.id)
    schedule_daily_reminder(update.effective_chat.id, tz, context.application)
    await update.message.reply_text(f"Ежедневное напоминание включено на {REMINDER_HOUR:02d}:{REMINDER_MINUTE:02d} ({tz}). ✅")

async def settz_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    args = context.args
    if not args:
        await update.message.reply_text("Укажи таймзону, например: /settz Europe/Madrid")
        return
    tz_name = args[0]
    try:
        pytz.timezone(tz_name)
    except Exception:
        await update.message.reply_text("Неверная таймзона. Пример: Europe/Madrid")
        return
    upsert_user(user.id, tz_name)
    schedule_daily_reminder(update.effective_chat.id, tz_name, context.application)
    await update.message.reply_text(f"Таймзона обновлена: {tz_name}.")

def main():
    init_db()
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN env var is missing")
    app = ApplicationBuilder().token(BOT_TOKEN).build()

    # Commands
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("idea", idea_cmd))
    app.add_handler(CommandHandler("price", price_cmd))
    app.add_handler(CommandHandler("contact", contact_cmd))
    app.add_handler(CommandHandler("note", note_cmd))
    app.add_handler(CommandHandler("export", export_cmd))
    app.add_handler(CommandHandler("reminder", reminder_cmd))
    app.add_handler(CommandHandler("settz", settz_cmd))

    # Photos
    conv = ConversationHandler(
        entry_points=[MessageHandler(filters.PHOTO, photo_received)],
        states={
            ASKING_PHOTO_CATEGORY: [MessageHandler(filters.TEXT & ~filters.COMMAND, photo_category)]
        },
        fallbacks=[]
    )
    app.add_handler(conv)

    # Start scheduler
    scheduler.start()

    # Run bot
    app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()
