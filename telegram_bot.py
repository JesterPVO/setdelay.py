"""
Telegram scheduled-message bot with inline buttons.

Install:  pip install "python-telegram-bot[job-queue]>=21,<23"
Run:      set the BOT_TOKEN environment variable, then: python telegram_bot.py
"""
import os
import re
from urllib.parse import urlsplit

from telegram import InlineKeyboardButton as Button, InlineKeyboardMarkup, Update
from telegram.error import TelegramError
from telegram.ext import (
    Application, CallbackQueryHandler, ChatMemberHandler, CommandHandler,
    ContextTypes, MessageHandler, PicklePersistence, filters,
)

BOT_TOKEN = "8982446764:AAF_FT06BCYGbn2LkZyGq4RZNXIIHizR81I"  # apna token yahan daalo

MIN_SECONDS, MAX_SECONDS = 60, 7 * 86400
PRIVATE = filters.ChatType.PRIVATE


def keyboard(*rows):
    return InlineKeyboardMarkup([list(row) for row in rows])


BACK = [Button("⬅️ Main menu", callback_data="home")]


def home_menu(bot_username):
    return keyboard(
        [Button("➕ Add me to a group", url=f"https://t.me/{bot_username}?startgroup=true")],
        [Button("📝 New message", callback_data="new")],
        [Button("📋 My scheduled messages", callback_data="list")],
    )


async def is_admin(context, chat_id, user_id):
    try:
        member = await context.bot.get_chat_member(chat_id, user_id)
    except TelegramError:
        return False
    return member.status in ("administrator", "creator")


async def track_group(update: Update, context: ContextTypes.DEFAULT_TYPE):
    change = update.my_chat_member
    chat = change.chat
    if chat.type not in ("group", "supergroup"):
        return
    groups = context.bot_data.setdefault("groups", {})
    if change.new_chat_member.status in ("member", "administrator"):
        groups[chat.id] = chat.title
    else:
        groups.pop(chat.id, None)


async def group_settings(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/settings inside a group: register it and offer a private setup button."""
    chat = update.effective_chat
    context.bot_data.setdefault("groups", {})[chat.id] = chat.title
    url = f"https://t.me/{context.bot.username}?start=g{chat.id}"
    await update.message.reply_text(
        "Set up messages for this group:",
        reply_markup=keyboard([Button("⚙️ Open in private", url=url)]),
    )


def delay_menu():
    return keyboard(
        [Button("1 min", callback_data="d:60"), Button("10 min", callback_data="d:600"),
         Button("30 min", callback_data="d:1800")],
        [Button("1 hour", callback_data="d:3600"), Button("6 hours", callback_data="d:21600"),
         Button("24 hours", callback_data="d:86400")],
        [Button("✏️ Custom", callback_data="custom")],
        BACK,
    )


def mode_menu():
    return keyboard(
        [Button("1️⃣ Send once", callback_data="m:once"),
         Button("🔁 Repeat", callback_data="m:repeat")],
        BACK,
    )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    arg = context.args[0] if context.args else ""
    if re.fullmatch(r"g-\d+", arg):
        chat_id = int(arg[1:])
        if await is_admin(context, chat_id, update.effective_user.id):
            context.user_data["target"] = chat_id
            await update.message.reply_text("⏱ Choose the delay:", reply_markup=delay_menu())
            return
        await update.message.reply_text("You must be an admin of that group.")
    await update.message.reply_text(
        "👋 What would you like to do?", reply_markup=home_menu(context.bot.username))


async def send_job(context: ContextTypes.DEFAULT_TYPE):
    target, source, message_id = context.job.data
    try:
        await context.bot.copy_message(target, source, message_id)
    except TelegramError as error:
        context.job.schedule_removal()
        await context.bot.send_message(source, f"Sending failed, job stopped: {error}")


async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    action, _, value = query.data.partition(":")
    data = context.user_data
    user_id = query.from_user.id
    groups = context.bot_data.get("groups", {})
    jobs = context.job_queue.get_jobs_by_name(str(user_id))

    async def show(text, markup):
        await query.edit_message_text(text, reply_markup=markup)

    if action == "home":
        data.clear()
        await show("👋 What would you like to do?", home_menu(context.bot.username))
    elif action == "new":
        data.clear()
        rows = [[Button(title, callback_data=f"g:{cid}")]
                for cid, title in groups.items()
                if await is_admin(context, cid, user_id)]
        text = "Choose a group:" if rows else (
            "No groups found. Add me to one, or send /settings inside it.")
        await show(text, keyboard(*rows, BACK))
    elif action == "g":
        if await is_admin(context, int(value), user_id):
            data.clear()
            data["target"] = int(value)
            await show("⏱ Choose the delay:", delay_menu())
        else:
            await show("You must be an admin of that group.", keyboard(BACK))
    elif action == "list":
        rows = [[Button(f"❌ {groups.get(j.data[0], 'Group')} ({j.next_t:%d %b %H:%M} UTC)",
                        callback_data=f"x:{j.job.id}")] for j in jobs]
        await show("Tap one to cancel it:" if rows else "Nothing scheduled.",
                   keyboard(*rows, BACK))
    elif action == "x":
        for job in jobs:
            if job.job.id == value:
                job.schedule_removal()
        await show("Cancelled.", keyboard([Button("📋 My list", callback_data="list")], BACK))
    elif "target" not in data:
        await show("That menu has expired.", keyboard(BACK))
    elif action == "d":
        data["delay"] = int(value)
        await show("Once or repeat?", mode_menu())
    elif action == "custom":
        data["step"] = "delay"
        await show("Type a delay, like 90s, 15m or 2h:", keyboard(BACK))
    elif action == "m" and "delay" in data:
        data["mode"] = value
        data["step"] = "message"
        await show("✉️ Now send the message (text, photo, video or file).", keyboard(BACK))
    elif action == "ok" and "message_id" in data:
        if not await is_admin(context, data["target"], user_id):
            await show("You are no longer an admin there.", keyboard(BACK))
            return
        job_data = (data["target"], query.message.chat.id, data["message_id"])
        if data["mode"] == "once":
            context.job_queue.run_once(send_job, data["delay"], data=job_data, name=str(user_id))
        else:
            context.job_queue.run_repeating(send_job, data["delay"], data=job_data,
                                            name=str(user_id))
        data.clear()
        await show("✅ Scheduled. Don't delete your original message.",
                   home_menu(context.bot.username))


async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    data = context.user_data
    step = data.get("step")
    if step == "delay":
        match = re.fullmatch(r"(\d+)\s*([smh])", (update.message.text or "").strip().lower())
        seconds = int(match[1]) * {"s": 1, "m": 60, "h": 3600}[match[2]] if match else 0
        if not MIN_SECONDS <= seconds <= MAX_SECONDS:
            await update.message.reply_text("Use a delay from 60s to 168h, like 15m.")
            return
        data["delay"] = seconds
        data.pop("step")
        await update.message.reply_text("Once or repeat?", reply_markup=mode_menu())
    elif step == "message":
        data["message_id"] = update.message.message_id
        data.pop("step")
        await update.message.reply_text(
            f"Send it {data['mode']}, delay {data['delay']} seconds?",
            reply_markup=keyboard(
                [Button("✅ Confirm", callback_data="ok"),
                 Button("✖️ Cancel", callback_data="home")]),
        )
    else:
        await update.message.reply_text("Send /start to open the menu.")


POLL_SECONDS = 120
POLL_OPTIONS = ["EL GRUPO ES REAL ✅", "El grupo es una basura 🗑", "GRUPO BAN 🚫"]


def normalize(url):
    """Treat https://www.T.me/Name/ and t.me/name as the same link."""
    parts = urlsplit(url if "://" in url else "https://" + url)
    host = parts.netloc.lower().removeprefix("www.")
    path = parts.path.rstrip("/")
    if host in ("t.me", "telegram.me"):
        host = "t.me"
        if not path.startswith(("/+", "/joinchat/")):
            path = path.lower()  # usernames ignore case, invite codes do not
    return host + path + ("?" + parts.query if parts.query else "")


def links_in(message):
    types = ["url", "text_link"]
    found = {**message.parse_entities(types), **message.parse_caption_entities(types)}
    return {normalize(entity.url or text) for entity, text in found.items()}


async def from_admin(context, message):
    if message.sender_chat and message.sender_chat.id == message.chat.id:
        return True  # anonymous admin
    return await is_admin(context, message.chat.id, message.from_user.id)


async def on_group_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.effective_message
    links = links_in(message)
    if not links:
        return
    if (message.text or "").startswith("/unblock") and await from_admin(context, message):
        return
    chat_id = message.chat.id
    known = context.bot_data.setdefault("links", {})

    if any(known.get((chat_id, link)) == "bad" for link in links):
        try:
            await message.delete()
        except TelegramError as error:
            print(f"Cannot delete in {chat_id}: {error}")
        return

    new_links = [link for link in links if (chat_id, link) not in known]
    for link in new_links[:3]:
        known[(chat_id, link)] = "pending"
        try:
            poll = await message.reply_poll(f"Link check: {link}"[:300], POLL_OPTIONS)
        except TelegramError as error:
            known.pop((chat_id, link), None)
            print(f"Cannot send poll in {chat_id}: {error}")
            continue
        context.job_queue.run_once(
            close_poll, POLL_SECONDS, data=(chat_id, poll.message_id, link))


async def close_poll(context: ContextTypes.DEFAULT_TYPE):
    chat_id, poll_message_id, link = context.job.data
    known = context.bot_data.setdefault("links", {})
    try:
        poll = await context.bot.stop_poll(chat_id, poll_message_id)
    except TelegramError:
        known.pop((chat_id, link), None)
        return
    real, trash, ban = [option.voter_count for option in poll.options]
    bad = max(trash, ban) > real
    known[(chat_id, link)] = "bad" if bad else "ok"
    result = "🚫 Link blacklisted." if bad else "✅ Link allowed."
    await context.bot.send_message(
        chat_id, result, reply_to_message_id=poll_message_id)


async def unblock(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admins: /unblock <link> removes a link from the blacklist."""
    message = update.effective_message
    if not await from_admin(context, message):
        return
    known = context.bot_data.setdefault("links", {})
    for link in links_in(message):
        known.pop((message.chat.id, link), None)
    await message.reply_text("Done. That link can be posted again.")


async def clear_pending(app):
    """Polls still open when the bot stopped get a fresh poll next time."""
    known = app.bot_data.get("links", {})
    for key in [k for k, status in known.items() if status == "pending"]:
        del known[key]


def main():
    token = os.environ.get("BOT_TOKEN") or BOT_TOKEN
    app = Application.builder().token(token).persistence(
        PicklePersistence("bot_data.pickle")).post_init(clear_pending).build()

    app.add_handler(ChatMemberHandler(track_group, ChatMemberHandler.MY_CHAT_MEMBER))
    app.add_handler(CommandHandler("settings", group_settings, filters.ChatType.GROUPS))
    app.add_handler(CommandHandler("start", start, PRIVATE))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(MessageHandler(PRIVATE & ~filters.COMMAND, on_message))
    app.add_handler(CommandHandler("unblock", unblock, filters.ChatType.GROUPS))
    app.add_handler(MessageHandler(filters.ChatType.GROUPS, on_group_link), group=1)
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
