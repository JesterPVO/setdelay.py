"""
Telegram scheduled-message and group moderation bot.

Install:  pip install "python-telegram-bot[job-queue]>=21,<23"
Run:      set the BOT_TOKEN environment variable, then: python telegram_bot.py
"""
import hashlib
import logging
import os
import re
import time
import uuid
from datetime import datetime, timezone
from urllib.parse import urlsplit

from telegram import InlineKeyboardButton as Button, InlineKeyboardMarkup, Update
from telegram.error import TelegramError
from telegram.ext import (
    Application, ApplicationHandlerStop, CallbackQueryHandler, ChatMemberHandler,
    CommandHandler, ContextTypes, MessageHandler, PicklePersistence, filters,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)  # keeps the token out of logs

BOT_TOKEN = "8978753547:AAGpMRgB3u7xQUjYs7H_ogeKq5LlvO_kX-4"  # apna token yahan daalo

MIN_SECONDS, MAX_SECONDS = 60, 7 * 86400
PRIVATE = filters.ChatType.PRIVATE

SPAM_WINDOW = 60  # seconds
SPAM_LIMIT = 2    # identical messages allowed per user inside the window
RESULT_SECONDS = 3   # how long the poll result stays visible
# Arabic script (also used by Urdu, Persian and others)
ARABIC = re.compile(r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFC]")
recent_messages = {}  # (chat_id, user_id) -> [(time, fingerprint)]


def keyboard(*rows):
    return InlineKeyboardMarkup([list(row) for row in rows])


BACK = [Button("⬅️ Main menu", callback_data="home")]


def home_menu(bot_username):
    return keyboard(
        [Button("➕ Add me to a group", url=f"https://t.me/{bot_username}?startgroup=true")],
        [Button("⚙️ My groups", callback_data="new")],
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
    await update.effective_message.reply_text(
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


def mod_settings(context, chat_id):
    return context.bot_data.setdefault("moderation", {}).setdefault(
        chat_id, {"arabic": False, "spam": False})


def group_menu(context, chat_id):
    mod = mod_settings(context, chat_id)
    state = {True: "🟢 ON", False: "🔴 OFF"}
    return keyboard(
        [Button("⏱ Schedule message", callback_data="sch")],
        [Button("👋 Welcome", callback_data="w")],
        [Button(f"🔤 Delete Arabic: {state[mod['arabic']]}", callback_data="t:arabic")],
        [Button(f"🛡 Spam protection: {state[mod['spam']]}", callback_data="t:spam")],
        [Button("⛔ Blocked links", callback_data="b")],
        BACK,
    )


def link_id(link):
    """Short id, because a whole link may not fit in a button's callback data."""
    return hashlib.sha1(link.encode()).hexdigest()[:16]


def blocked_links(context, chat_id):
    known = context.bot_data.setdefault("links", {})
    return [link for (cid, link), status in known.items()
            if cid == chat_id and status == "bad"]


def blocked_menu(context, chat_id):
    rows = [[Button(f"❌ {link[:50]}", callback_data=f"bx:{link_id(link)}")]
            for link in blocked_links(context, chat_id)[-20:]]
    return keyboard(
        [Button("➕ Block a link", callback_data="ba")],
        *rows,
        [Button("⬅️ Group settings", callback_data=f"g:{chat_id}")],
    )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    message = update.effective_message
    arg = context.args[0] if context.args else ""
    if re.fullmatch(r"g-\d+", arg):
        chat_id = int(arg[1:])
        if await is_admin(context, chat_id, update.effective_user.id):
            context.user_data["target"] = chat_id
            await message.reply_text("Group settings:",
                                     reply_markup=group_menu(context, chat_id))
            return
        await message.reply_text("You must be an admin of that group.")
    await message.reply_text(
        "👋 What would you like to do?", reply_markup=home_menu(context.bot.username))


def welcome_settings(context, chat_id):
    return context.bot_data.setdefault("welcome", {}).setdefault(
        chat_id, {"on": False, "text": "👋 Welcome {name} to {group}!", "button": None})


def welcome_markup(settings):
    if not settings["button"]:
        return None
    label, url = settings["button"]
    return keyboard([Button(label, url=url)])


def welcome_menu(settings):
    return keyboard(
        [Button("🟢 ON (tap to turn off)" if settings["on"] else "🔴 OFF (tap to turn on)",
                callback_data="wo")],
        [Button("✏️ Welcome message", callback_data="wt")],
        [Button("🔘 Set button", callback_data="wb"),
         Button("🗑 Remove button", callback_data="wr")],
        [Button("👀 Preview", callback_data="wp")],
        BACK,
    )


def fill(text, name, group):
    return text.replace("{name}", name).replace("{group}", group)[:4096]


async def on_join(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.effective_message
    settings = welcome_settings(context, message.chat.id)
    if not settings["on"]:
        return
    for user in message.new_chat_members:
        if user.is_bot:
            continue
        try:
            await message.chat.send_message(
                fill(settings["text"], user.full_name, message.chat.title),
                reply_markup=welcome_markup(settings))
        except TelegramError as error:
            logging.warning("Welcome failed in %s: %s", message.chat.id, error)


# ---------- moderation ----------

def is_spam(message, user_id):
    attachment = message.effective_attachment
    if isinstance(attachment, (list, tuple)):
        attachment = attachment[-1] if attachment else None
    file_id = getattr(attachment, "file_unique_id", "")
    text = " ".join((message.text or message.caption or "").lower().split())
    if not text and not file_id:
        return False
    fingerprint = (text, file_id)
    now = time.time()
    key = (message.chat.id, user_id)
    history = [(t, f) for t, f in recent_messages.get(key, []) if now - t < SPAM_WINDOW]
    history.append((now, fingerprint))
    recent_messages[key] = history[-30:]
    return sum(f == fingerprint for _, f in history) > SPAM_LIMIT


async def moderate(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.effective_message
    if message.is_automatic_forward or not message.from_user:
        return
    mod = mod_settings(context, message.chat.id)
    sender = message.sender_chat.id if message.sender_chat else message.from_user.id

    bad = mod["arabic"] and any(
        c.isalpha() and ARABIC.match(c) for c in message.text or message.caption or "")
    # An edit is not a new message, so it does not count as spam
    if mod["spam"] and update.message and is_spam(message, sender):
        bad = True

    if not bad or await from_admin(context, message):
        return
    try:
        await message.delete()
    except TelegramError as error:
        logging.warning("Cannot delete in %s: %s", message.chat.id, error)
        return
    raise ApplicationHandlerStop  # no polls or other handling for deleted messages


# ---------- scheduling ----------

def add_job(context_or_app, sid, item):
    """Create the in-memory job for a saved schedule (also used after a restart)."""
    queue = context_or_app.job_queue
    wait = item["due"] - time.time()
    name = str(item["user"])
    if item["mode"] == "once":
        queue.run_once(send_job, max(wait, 1), data=sid, name=name)
    else:
        if wait <= 0:
            wait = item["delay"] - (-wait % item["delay"])
        queue.run_repeating(send_job, item["delay"], first=max(wait, 1), data=sid, name=name)


async def send_job(context: ContextTypes.DEFAULT_TYPE):
    sid = context.job.data
    schedules = context.bot_data.setdefault("schedules", {})
    item = schedules.get(sid)
    if not item:
        context.job.schedule_removal()
        return
    error = None
    if not await is_admin(context, item["target"], item["user"]):
        error = "could not confirm you are still an admin there"
    else:
        try:
            await context.bot.copy_message(item["target"], item["source"], item["message_id"])
        except TelegramError as exc:
            error = str(exc)
    if error or item["mode"] == "once":
        schedules.pop(sid, None)
        context.job.schedule_removal()
    if error:
        try:
            await context.bot.send_message(item["source"], f"Sending failed, job stopped: {error}")
        except TelegramError as exc:
            logging.warning("Cannot notify %s: %s", item["source"], exc)


async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    action, _, value = query.data.partition(":")
    data = context.user_data
    user_id = query.from_user.id
    groups = context.bot_data.get("groups", {})
    schedules = context.bot_data.setdefault("schedules", {})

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
            await show("Group settings:", group_menu(context, int(value)))
        else:
            await show("You must be an admin of that group.", keyboard(BACK))
    elif action == "list":
        rows = []
        for job in context.job_queue.get_jobs_by_name(str(user_id)):
            item = schedules.get(job.data)
            if item and not job.removed:
                rows.append([Button(
                    f"❌ {groups.get(item['target'], 'Group')} ({job.next_t:%d %b %H:%M} UTC)",
                    callback_data=f"x:{job.data}")])
        await show("Tap one to cancel it:" if rows else "Nothing scheduled.",
                   keyboard(*rows, BACK))
    elif action == "x":
        if schedules.get(value, {}).get("user") == user_id:
            del schedules[value]
            for job in context.job_queue.get_jobs_by_name(str(user_id)):
                if job.data == value:
                    job.schedule_removal()
        await show("Cancelled.", keyboard([Button("📋 My list", callback_data="list")], BACK))
    elif "target" not in data:
        await show("That menu has expired.", keyboard(BACK))
    elif action == "sch":
        await show("⏱ Choose the delay:", delay_menu())
    elif action == "t" and value in ("arabic", "spam"):
        if not await is_admin(context, data["target"], user_id):
            await show("You are no longer an admin there.", keyboard(BACK))
            return
        mod = mod_settings(context, data["target"])
        mod[value] = not mod[value]
        await show("Group settings:", group_menu(context, data["target"]))
    elif action in ("b", "ba", "bx"):
        chat_id = data["target"]
        if not await is_admin(context, chat_id, user_id):
            await show("You are no longer an admin there.", keyboard(BACK))
            return
        data.pop("step", None)
        if action == "ba":
            data["step"] = "block"
            await show("Send the link or links to block.",
                       keyboard([Button("⬅️ Blocked links", callback_data="b")]))
            return
        if action == "bx":
            for link in blocked_links(context, chat_id):
                if link_id(link) == value:
                    del context.bot_data["links"][(chat_id, link)]
        text = ("⛔ Blocked links (tap one to unblock):"
                if blocked_links(context, chat_id) else "No blocked links yet.")
        # Telegram rejects an edit that changes nothing
        try:
            await show(text, blocked_menu(context, chat_id))
        except TelegramError:
            pass
    elif action.startswith("w"):
        if not await is_admin(context, data["target"], user_id):
            await show("You are no longer an admin there.", keyboard(BACK))
            return
        settings = welcome_settings(context, data["target"])
        data.pop("step", None)
        if action == "wt":
            data["step"] = "wtext"
            await show("Send the welcome text. Use {name} and {group}.", keyboard(BACK))
        elif action == "wb":
            data["step"] = "wbutton"
            await show("Send the button like this:\nRules - https://t.me/yourchannel",
                       keyboard(BACK))
        elif action == "wp":
            await query.message.reply_text(
                fill(settings["text"], query.from_user.full_name,
                     groups.get(data["target"], "Group")),
                reply_markup=welcome_markup(settings))
        else:
            if action == "wo":
                settings["on"] = not settings["on"]
            elif action == "wr":
                settings["button"] = None
            # Telegram rejects an edit that changes nothing
            try:
                await show("👋 Welcome settings:", welcome_menu(settings))
            except TelegramError:
                pass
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
        sid = uuid.uuid4().hex[:12]
        schedules[sid] = {
            "user": user_id, "target": data["target"], "source": query.message.chat.id,
            "message_id": data["message_id"], "mode": data["mode"],
            "delay": data["delay"], "due": time.time() + data["delay"]}
        add_job(context, sid, schedules[sid])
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
    elif step in ("wtext", "wbutton"):
        if not await is_admin(context, data["target"], update.effective_user.id):
            await update.message.reply_text("You are no longer an admin there.")
            return
        settings = welcome_settings(context, data["target"])
        text = (update.message.text or "").strip()
        if step == "wtext":
            if not text:
                await update.message.reply_text("Please send text.")
                return
            settings["text"] = text
        else:
            match = re.fullmatch(r"(.{1,40}?)\s+-\s+(https?://[^\s/]+\.[^\s]+)", text)
            if not match:
                await update.message.reply_text("Format: Rules - https://t.me/yourchannel")
                return
            settings["button"] = (match[1], match[2])
        data.pop("step")
        await update.message.reply_text("✅ Saved.", reply_markup=welcome_menu(settings))
    elif step == "block":
        chat_id = data["target"]
        if not await is_admin(context, chat_id, update.effective_user.id):
            await update.message.reply_text("You are no longer an admin there.")
            return
        links = links_in(update.message)
        if not links:
            await update.message.reply_text("I found no link. Send one like t.me/name")
            return
        known = context.bot_data.setdefault("links", {})
        for link in links:
            known.pop((chat_id, link), None)  # move it to the end of the list
            known[(chat_id, link)] = "bad"
        data.pop("step")
        await update.message.reply_text(
            f"✅ Blocked {len(links)} link(s).", reply_markup=blocked_menu(context, chat_id))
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


# ---------- link polls ----------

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

    history = context.bot_data.setdefault("history", {}).setdefault(chat_id, {})
    for link in links:
        history[link] = time.time()

    if any(known.get((chat_id, link)) == "bad" for link in links):
        try:
            await message.delete()
        except TelegramError as error:
            logging.warning("Cannot delete in %s: %s", chat_id, error)
        return

    waiting = context.bot_data.setdefault("pending_messages", {})
    for link in links:
        if known.get((chat_id, link)) == "pending":
            waiting.setdefault((chat_id, link), []).append(message.message_id)

    new_links = [link for link in links if (chat_id, link) not in known]
    for link in new_links[:3]:
        known[(chat_id, link)] = "pending"
        try:
            poll = await message.reply_poll(f"¿Qué opinan de este enlace? {link}"[:300], POLL_OPTIONS,
                open_period=POLL_SECONDS)  # shows Telegram's countdown
        except TelegramError as error:
            known.pop((chat_id, link), None)
            logging.warning("Cannot send poll in %s: %s", chat_id, error)
            continue
        waiting[(chat_id, link)] = [message.message_id]
        context.job_queue.run_once(
            close_poll, POLL_SECONDS - 3, data=(chat_id, poll.message_id, link))


def results_text(options, bad):
    real, trash, ban = [option.voter_count for option in options]
    verdict = "🚫 ENLACE ELIMINADO" if bad else "✅ ENLACE PERMITIDO"
    return f"📊 Votos: ✅ {real} | 🗑 {trash} | 🚫 {ban}\n{verdict}"


async def close_poll(context: ContextTypes.DEFAULT_TYPE):
    chat_id, poll_message_id, link = context.job.data
    known = context.bot_data.setdefault("links", {})
    message_ids = context.bot_data.get("pending_messages", {}).pop((chat_id, link), [])
    try:
        poll = await context.bot.stop_poll(chat_id, poll_message_id)
    except TelegramError:
        known.pop((chat_id, link), None)
        return
    real, trash, ban = [option.voter_count for option in poll.options]
    # A link blocked by an admin during the poll stays blocked
    bad = trash + ban > real or known.get((chat_id, link)) == "bad"
    known[(chat_id, link)] = "bad" if bad else "ok"
    for message_id in [poll_message_id] + (message_ids if bad else []):
        try:
            await context.bot.delete_message(chat_id, message_id)
        except TelegramError as error:
            logging.warning("Cannot delete in %s: %s", chat_id, error)
    sent = await context.bot.send_message(chat_id, results_text(poll.options, bad))
    context.job_queue.run_once(delete_later, RESULT_SECONDS, data=(chat_id, sent.message_id))


async def delete_later(context: ContextTypes.DEFAULT_TYPE):
    chat_id, message_id = context.job.data
    try:
        await context.bot.delete_message(chat_id, message_id)
    except TelegramError as error:
        logging.warning("Cannot delete in %s: %s", chat_id, error)


async def synclinks(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admins: /synclinks lists the links posted in the last 24 hours."""
    message = update.effective_message
    if not await from_admin(context, message):
        return
    chat_id = message.chat.id
    history = context.bot_data.setdefault("history", {}).setdefault(chat_id, {})
    for link, posted in list(history.items()):
        if time.time() - posted > 86400:
            del history[link]
    known = context.bot_data.get("links", {})
    links = [link for link in history if known.get((chat_id, link)) != "bad"]
    if not links:
        await message.reply_text("No hay enlaces en las últimas 24 horas.")
        return
    text = "🔗 Enlaces de las últimas 24 horas:"
    for link in links:
        if len(text) + len(link) > 3900:
            await message.chat.send_message(text, disable_web_page_preview=True)
            text = ""
        text += "\n" + link[:3900]
    await message.chat.send_message(text, disable_web_page_preview=True)


async def unblock(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admins: /unblock <link> removes a link from the blacklist."""
    message = update.effective_message
    if not await from_admin(context, message):
        return
    known = context.bot_data.setdefault("links", {})
    for link in links_in(message):
        known.pop((message.chat.id, link), None)
    await message.reply_text("Listo. Ese enlace se puede publicar de nuevo.")


async def restore_state(app):
    """Runs at startup: reset unfinished polls and recreate saved schedules."""
    known = app.bot_data.get("links", {})
    for key in [k for k, status in known.items() if status == "pending"]:
        del known[key]
    app.bot_data.pop("pending_messages", None)
    for sid, item in app.bot_data.get("schedules", {}).items():
        add_job(app, sid, item)


def main():
    token = os.environ.get("BOT_TOKEN") or BOT_TOKEN
    app = Application.builder().token(token).persistence(
        PicklePersistence("bot_data.pickle")).post_init(restore_state).build()

    # group -1 runs first, so deleted messages never reach the other handlers
    app.add_handler(MessageHandler(
        filters.ChatType.GROUPS & ~filters.StatusUpdate.ALL, moderate), group=-1)
    app.add_handler(ChatMemberHandler(track_group, ChatMemberHandler.MY_CHAT_MEMBER))
    app.add_handler(CommandHandler("settings", group_settings, filters.ChatType.GROUPS))
    app.add_handler(CommandHandler("start", start, PRIVATE))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS, on_join))
    app.add_handler(MessageHandler(
        PRIVATE & filters.UpdateType.MESSAGE & ~filters.COMMAND, on_message))
    app.add_handler(CommandHandler("unblock", unblock, filters.ChatType.GROUPS))
    app.add_handler(CommandHandler("synclinks", synclinks, filters.ChatType.GROUPS))
    app.add_handler(MessageHandler(filters.ChatType.GROUPS, on_group_link), group=1)
    logging.info("Bot is starting")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
