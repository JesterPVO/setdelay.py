"""Telegram bot that repeats a message in a group at a set interval.

Install:  pip install "python-telegram-bot[job-queue]"
Run:      python repeat_bot.py
"""
import json
import os
import re
from pathlib import Path

from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes

TOKEN = os.getenv("BOT_TOKEN") or "8982446764:AAF8UF7dX8GPlq4-Fcd85MRXnj486lSrZK0"
SAVE_FILE = Path(__file__).with_name("jobs.json")

HELP = (
    "/set 1m Your message - send every 1 minute\n"
    "/set 2h Your message - send every 2 hours\n"
    "/set 1h30m Your message - mixed times work too\n"
    "/list - show active messages\n"
    "/stop 1 - stop message number 1\n"
    "/stopall - stop everything in this group"
)

jobs = json.loads(SAVE_FILE.read_text("utf-8")) if SAVE_FILE.exists() else {}


def save():
    SAVE_FILE.write_text(json.dumps(jobs, ensure_ascii=False, indent=2), "utf-8")


def parse_delay(value):
    match = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?", value.lower())
    if not match:
        return 0
    hours, minutes = (int(x or 0) for x in match.groups())
    return hours * 3600 + minutes * 60


async def is_admin(update, context):
    chat, message = update.effective_chat, update.effective_message
    if chat.type == "private":
        return True
    # Anonymous admins post as the group itself
    if message.sender_chat and message.sender_chat.id == chat.id:
        return True
    member = await context.bot.get_chat_member(chat.id, update.effective_user.id)
    if member.status in ("administrator", "creator"):
        return True
    await message.reply_text("Only group admins can do this.")
    return False


async def send(context: ContextTypes.DEFAULT_TYPE):
    job = jobs.get(context.job.name)
    if job:
        await context.bot.send_message(
            job["chat_id"], job["text"], message_thread_id=job["thread_id"]
        )


def schedule(job_queue, job_id):
    job_queue.run_repeating(send, interval=jobs[job_id]["interval"], name=job_id)


def remove(context, job_id):
    jobs.pop(job_id, None)
    for job in context.job_queue.get_jobs_by_name(job_id):
        job.schedule_removal()


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(HELP)


async def set_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        return
    message = update.effective_message
    parts = message.text.split(maxsplit=2)  # keeps line breaks in your text
    interval = parse_delay(parts[1]) if len(parts) == 3 else 0
    if interval < 60:
        await message.reply_text("Example: /set 6m Hello everyone (minimum 1m)")
        return
    job_id = str(max(map(int, jobs), default=0) + 1)
    jobs[job_id] = {
        "chat_id": update.effective_chat.id,
        "thread_id": message.message_thread_id if message.is_topic_message else None,
        "interval": interval,
        "text": parts[2],
    }
    save()
    schedule(context.job_queue, job_id)
    await message.reply_text(f"Done. Message #{job_id} will send every {parts[1]}.")


async def list_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        return
    lines = [
        f"#{i}: every {j['interval'] // 60} min - {j['text'][:50]}"
        for i, j in jobs.items()
        if j["chat_id"] == update.effective_chat.id
    ]
    await update.effective_message.reply_text("\n".join(lines)[:4000] or "Nothing active.")


async def stop_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        return
    job_id = context.args[0].lstrip("#") if context.args else ""
    if jobs.get(job_id, {}).get("chat_id") != update.effective_chat.id:
        await update.effective_message.reply_text("Use /list, then /stop NUMBER")
        return
    remove(context, job_id)
    save()
    await update.effective_message.reply_text(f"Stopped #{job_id}.")


async def stopall_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        return
    for job_id, job in list(jobs.items()):
        if job["chat_id"] == update.effective_chat.id:
            remove(context, job_id)
    save()
    await update.effective_message.reply_text("All messages stopped.")


async def restore(app: Application):
    for job_id in jobs:
        schedule(app.job_queue, job_id)


def main():
    app = Application.builder().token(TOKEN).post_init(restore).build()
    app.add_handler(CommandHandler(["start", "help"], help_command))
    app.add_handler(CommandHandler("set", set_command))
    app.add_handler(CommandHandler("list", list_command))
    app.add_handler(CommandHandler("stop", stop_command))
    app.add_handler(CommandHandler("stopall", stopall_command))
    app.run_polling()


if __name__ == "__main__":
    main()
