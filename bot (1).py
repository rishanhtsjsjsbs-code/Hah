import asyncio
import io
import os

import psycopg
from PIL import Image, ImageOps
from telegram import ReplyKeyboardMarkup, Update
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

TOKEN = os.environ["BOT_TOKEN"]
ADMIN_ID = int(os.environ.get("ADMIN_ID", "7663073502"))
DB_URL = os.environ["DATABASE_URL"]

JOBS, QUIZ, RESIZE, PDF, DEALS, LOCAL = (
    "📚 Job Alerts", "📝 Quiz", "🖼️ Photo Resize", "📄 Photo to PDF",
    "🛒 Deals", "📍 Local Services",
)
MENU = ReplyKeyboardMarkup([[JOBS, QUIZ], [RESIZE, PDF], [DEALS, LOCAL]], resize_keyboard=True)
KINDS = {JOBS: "job", DEALS: "deal", LOCAL: "local"}


def db(sql, params=()):
    with psycopg.connect(DB_URL) as conn:
        cur = conn.execute(sql, params)
        return cur.fetchall() if cur.description else []


def setup():
    db("CREATE TABLE IF NOT EXISTS users (id BIGINT PRIMARY KEY)")
    db("CREATE TABLE IF NOT EXISTS items (id SERIAL PRIMARY KEY, kind TEXT, body TEXT)")


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    db("INSERT INTO users VALUES (%s) ON CONFLICT DO NOTHING", (update.effective_user.id,))
    await update.message.reply_text("Namaste! Neeche se button chuniye 👇", reply_markup=MENU)


async def menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    choice = update.message.text
    context.user_data["mode"] = None
    if choice in KINDS:
        rows = db("SELECT id, body FROM items WHERE kind=%s ORDER BY id DESC LIMIT 5", (KINDS[choice],))
        text = "\n\n".join(f"#{i}\n{b}" for i, b in rows) or "Abhi kuch nahi hai."
        await update.message.reply_text(text[:4000])
    elif choice == QUIZ:
        rows = db("SELECT body FROM items WHERE kind='quiz' ORDER BY random() LIMIT 1")
        if not rows:
            await update.message.reply_text("Abhi koi sawaal nahi hai.")
            return
        question, *options, answer = [p.strip() for p in rows[0][0].split("|")]
        await update.message.reply_poll(question, options, type="quiz", correct_option_id=int(answer) - 1)
    elif choice in (RESIZE, PDF):
        context.user_data["mode"] = choice
        await update.message.reply_text("Ab apni photo bhejiye.")
    else:
        await update.message.reply_text("Button se chuniye 👇", reply_markup=MENU)


async def photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    mode = context.user_data.get("mode")
    if not mode:
        await update.message.reply_text("Pehle Photo Resize ya Photo to PDF button dabaiye.")
        return
    msg = update.message
    source = msg.photo[-1] if msg.photo else msg.document
    if source.file_size and source.file_size > 5_000_000:
        await msg.reply_text("Photo 5 MB se chhoti bhejiye.")
        return
    file = await source.get_file()
    raw = await file.download_as_bytearray()
    img = ImageOps.exif_transpose(Image.open(io.BytesIO(raw))).convert("RGB")
    img.thumbnail((2000, 2000))
    out = io.BytesIO()
    if mode == PDF:
        img.save(out, "PDF")
        name = "photo.pdf"
    else:
        quality = 90
        while True:
            out = io.BytesIO()
            img.save(out, "JPEG", quality=quality)
            if out.tell() <= 50_000:
                break
            if quality > 40:
                quality -= 10
            else:
                img = img.resize((int(img.width * 0.8), int(img.height * 0.8)))
        name = "photo_50kb.jpg"
    out.seek(0)
    await msg.reply_document(out, filename=name)


def is_admin(update):
    return update.effective_user.id == ADMIN_ID


def rest(update):
    parts = update.message.text.split(maxsplit=1)
    return parts[1].strip() if len(parts) > 1 else ""


async def add(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        return
    kind = update.message.text.split()[0].split("@")[0][4:]  # /addjob -> job
    body = rest(update)
    if kind == "quiz":
        parts = [p.strip() for p in body.split("|")]
        ok = (4 <= len(parts) <= 12 and all(parts) and len(parts[0]) <= 300
              and all(len(p) <= 100 for p in parts[1:-1])
              and parts[-1] in [str(n) for n in range(1, len(parts) - 1)])
        if not ok:
            await update.message.reply_text("Format: /addquiz Sawaal | A | B | C | D | 2")
            return
    if not body:
        await update.message.reply_text("Command ke baad text likhiye.")
        return
    new_id = db("INSERT INTO items (kind, body) VALUES (%s, %s) RETURNING id", (kind, body))[0][0]
    await update.message.reply_text(f"Add ho gaya. ID: {new_id}")


async def delete(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if is_admin(update) and rest(update).isdigit():
        db("DELETE FROM items WHERE id=%s", (int(rest(update)),))
        await update.message.reply_text("Delete ho gaya.")


async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if is_admin(update):
        total = db("SELECT count(*) FROM users")[0][0]
        await update.message.reply_text(f"Total members: {total}")


async def broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = rest(update)
    if not is_admin(update) or not text:
        return
    sent = 0
    for (uid,) in db("SELECT id FROM users"):
        try:
            await context.bot.send_message(uid, text)
            sent += 1
        except Exception:
            pass  # user ne bot block kiya ho sakta hai
        await asyncio.sleep(0.05)
    await update.message.reply_text(f"{sent} members ko bhej diya.")


async def myid(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(str(update.effective_user.id))


def main():
    setup()
    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("myid", myid))
    app.add_handler(CommandHandler(["addjob", "adddeal", "addlocal", "addquiz"], add))
    app.add_handler(CommandHandler("del", delete))
    app.add_handler(CommandHandler("stats", stats))
    app.add_handler(CommandHandler("broadcast", broadcast))
    app.add_handler(MessageHandler(filters.PHOTO | filters.Document.IMAGE, photo))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, menu))
    app.run_webhook(
        listen="0.0.0.0",
        port=int(os.environ.get("PORT", 10000)),
        url_path="hook",
        webhook_url=os.environ["RENDER_EXTERNAL_URL"] + "/hook",
        secret_token=os.environ["WEBHOOK_SECRET"],
    )


if __name__ == "__main__":
    main()
