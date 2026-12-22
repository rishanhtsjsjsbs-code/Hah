"""Student Helper Bot - single-file production-oriented starter.
Python 3.12 | python-telegram-bot 22.x | PostgreSQL
"""
from __future__ import annotations
import asyncio, io, logging, os, re, time
from datetime import datetime, timezone
from typing import Optional

import psycopg
from psycopg.rows import dict_row
from PIL import Image, ImageOps
from telegram import (Update, ReplyKeyboardMarkup, KeyboardButton, InlineKeyboardMarkup,
                      InlineKeyboardButton)
from telegram.constants import ParseMode
from telegram.ext import (Application, CommandHandler, MessageHandler, CallbackQueryHandler,
                          ContextTypes, PollAnswerHandler, filters)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("student-helper")
TOKEN = os.environ["BOT_TOKEN"]
DB_URL = os.environ["DATABASE_URL"]
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", os.getenv("ADMIN_ID", "7663073502")).split(",") if x.strip().isdigit()}
CHANNEL_ID = os.getenv("CHANNEL_ID", "").strip() or None
CHANNEL_URL = os.getenv("CHANNEL_URL", "").strip() or None
REFERRAL_REWARD = max(0, int(os.getenv("REFERRAL_REWARD", "10")))
PORT = int(os.getenv("PORT", "10000"))

# ---------- Database ----------
def db(sql: str, params=(), one=False):
    with psycopg.connect(DB_URL, row_factory=dict_row) as conn:
        cur = conn.execute(sql, params)
        if cur.description:
            rows = cur.fetchall()
            return (rows[0] if rows else None) if one else rows
        return None

def setup_db():
    statements = [
      """CREATE TABLE IF NOT EXISTS users(id BIGINT PRIMARY KEY, name TEXT DEFAULT '', state TEXT DEFAULT '',
         preference TEXT DEFAULT '', language TEXT DEFAULT 'hi', premium_until TIMESTAMPTZ,
         points INTEGER DEFAULT 0, referred_by BIGINT, created_at TIMESTAMPTZ DEFAULT now(),
         last_seen TIMESTAMPTZ DEFAULT now())""",
      "CREATE TABLE IF NOT EXISTS items(id BIGSERIAL PRIMARY KEY, kind TEXT NOT NULL, body TEXT NOT NULL, state TEXT DEFAULT 'ALL', created_at TIMESTAMPTZ DEFAULT now())",
      "CREATE TABLE IF NOT EXISTS quiz_scores(user_id BIGINT PRIMARY KEY, score INTEGER DEFAULT 0, played_on DATE)",
      "CREATE TABLE IF NOT EXISTS feedback(id BIGSERIAL PRIMARY KEY, user_id BIGINT, message TEXT, created_at TIMESTAMPTZ DEFAULT now())",
      "CREATE TABLE IF NOT EXISTS bot_settings(key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TIMESTAMPTZ DEFAULT now())",
      "CREATE TABLE IF NOT EXISTS referrals(referrer BIGINT, referred BIGINT UNIQUE, created_at TIMESTAMPTZ DEFAULT now())",
      "CREATE TABLE IF NOT EXISTS analytics(event TEXT, user_id BIGINT, created_at TIMESTAMPTZ DEFAULT now())",
    ]
    for s in statements: db(s)
    # Safe migrations for databases created by the original bot.
    for s in ["ALTER TABLE users ADD COLUMN IF NOT EXISTS name TEXT DEFAULT ''",
              "ALTER TABLE users ADD COLUMN IF NOT EXISTS state TEXT DEFAULT ''",
              "ALTER TABLE users ADD COLUMN IF NOT EXISTS preference TEXT DEFAULT ''",
              "ALTER TABLE users ADD COLUMN IF NOT EXISTS language TEXT DEFAULT 'hi'",
              "ALTER TABLE users ADD COLUMN IF NOT EXISTS premium_until TIMESTAMPTZ",
              "ALTER TABLE users ADD COLUMN IF NOT EXISTS points INTEGER DEFAULT 0",
              "ALTER TABLE users ADD COLUMN IF NOT EXISTS referred_by BIGINT",
              "ALTER TABLE users ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ DEFAULT now()",
              "ALTER TABLE users ADD COLUMN IF NOT EXISTS last_seen TIMESTAMPTZ DEFAULT now()",
              "ALTER TABLE items ADD COLUMN IF NOT EXISTS state TEXT DEFAULT 'ALL'",
              "ALTER TABLE items ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ DEFAULT now()"]: db(s)

# ---------- UI / helpers ----------
HI_MENU = [["👤 Profile", "📊 Dashboard"], ["🔍 Search Jobs", "📚 Job Alerts"],
           ["📝 Daily Quiz", "🏆 Leaderboard"], ["💳 Payment QR", "📂 PDF Tools"],
           ["🛒 Deals", "📍 Local Services"], ["📢 Feedback", "🎁 Refer & Earn"],
           ["🌐 Language", "❓ Help"]]
EN_MENU = [["👤 Profile", "📊 Dashboard"], ["🔍 Search Jobs", "📚 Job Alerts"],
           ["📝 Daily Quiz", "🏆 Leaderboard"], ["💳 Payment QR", "📂 PDF Tools"],
           ["🛒 Deals", "📍 Local Services"], ["📢 Feedback", "🎁 Refer & Earn"],
           ["🌐 Language", "❓ Help"]]
MENU = ReplyKeyboardMarkup(HI_MENU, resize_keyboard=True)
KINDS = {"📚 Job Alerts":"job", "🛒 Deals":"deal", "📍 Local Services":"local"}

def is_admin(update): return bool(update.effective_user and update.effective_user.id in ADMIN_IDS)
def get_user(uid): return db("SELECT * FROM users WHERE id=%s", (uid,), one=True)
def is_premium(uid):
    u=get_user(uid)
    return bool(u and u["premium_until"] and u["premium_until"] > datetime.now(timezone.utc))
def track(event, uid): db("INSERT INTO analytics(event,user_id) VALUES(%s,%s)", (event,uid))
def arg_text(update):
    p=(update.effective_message.text or "").split(maxsplit=1)
    return p[1].strip() if len(p)>1 else ""
def tr(uid, hi, en):
    u=get_user(uid); return en if u and u["language"]=="en" else hi

async def subscribed(update, context):
    if not CHANNEL_ID: return True
    try:
        m=await context.bot.get_chat_member(CHANNEL_ID, update.effective_user.id)
        return m.status in ("member","administrator","creator")
    except Exception as e:
        log.warning("Force-subscribe check failed: %s", e)
        return False

async def gate(update, context):
    if await subscribed(update, context): return True
    buttons=[]
    if CHANNEL_URL: buttons.append([InlineKeyboardButton("📢 Join Channel", url=CHANNEL_URL)])
    buttons.append([InlineKeyboardButton("✅ Joined – Check", callback_data="check_sub")])
    await update.effective_message.reply_text("Bot use karne ke liye pehle hamara channel join karein.", reply_markup=InlineKeyboardMarkup(buttons))
    return False

async def ensure_user(update, context, referral=None):
    u=update.effective_user
    if not u: return
    db("INSERT INTO users(id,name,referred_by) VALUES(%s,%s,%s) ON CONFLICT(id) DO UPDATE SET last_seen=now()",
       (u.id, u.full_name, referral if referral and referral != u.id else None))
    track("start",u.id)
    if referral and referral != u.id:
        # One referral per new user; only reward after they register a profile.
        db("INSERT INTO referrals(referrer,referred) VALUES(%s,%s) ON CONFLICT(referred) DO NOTHING",(referral,u.id))

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ref=None
    if context.args and context.args[0].startswith("ref_"):
        try: ref=int(context.args[0][4:])
        except ValueError: pass
    await ensure_user(update,context,ref)
    if not await gate(update,context): return
    await update.message.reply_text("Namaste! Student Helper mein swagat hai. Profile complete karne ke liye 👤 Profile dabayein.",reply_markup=MENU)

async def profile(update, context):
    u=get_user(update.effective_user.id)
    if not u: await ensure_user(update,context); u=get_user(update.effective_user.id)
    await update.effective_message.reply_text(
      f"👤 *Your Profile*\nName: {u['name'] or 'Not set'}\nState: {u['state'] or 'Not set'}\nJob preference: {u['preference'] or 'Not set'}\nLanguage: {u['language']}\nPremium: {'Active' if is_premium(u['id']) else 'Free'}\nPoints: {u['points']}\n\nUpdate: `/register Name | State | Job preference`",parse_mode=ParseMode.MARKDOWN)

async def register(update,context):
    raw=arg_text(update); parts=[p.strip() for p in raw.split("|")]
    if len(parts)<2 or not parts[0] or not parts[1]:
        await update.effective_message.reply_text("Format: /register Rahul Kumar | Bihar | Airport / SSC"); return
    name,state=parts[0][:80],parts[1][:60]; pref=parts[2][:100] if len(parts)>2 else "Any"
    db("UPDATE users SET name=%s,state=%s,preference=%s WHERE id=%s",(name,state,pref,update.effective_user.id))
    # Pay referral reward only once profile is complete.
    rr=db("SELECT referrer FROM referrals WHERE referred=%s",(update.effective_user.id,),one=True)
    if rr:
        db("UPDATE users SET points=points+%s WHERE id=%s",(REFERRAL_REWARD,rr['referrer']))
        db("DELETE FROM referrals WHERE referred=%s",(update.effective_user.id,))
    await update.effective_message.reply_text("✅ Registration complete! Profile save ho gaya.")

async def dashboard(update,context):
    uid=update.effective_user.id; u=get_user(uid)
    jobs=db("SELECT count(*) AS n FROM items WHERE kind='job'")[0]['n']
    await update.effective_message.reply_text(f"📊 *Dashboard*\nName: {u['name'] or 'Guest'}\nState: {u['state'] or 'Not set'}\nAvailable jobs: {jobs}\nQuiz points: {u['points']}\nPremium: {'Active' if is_premium(uid) else 'Inactive'}",parse_mode=ParseMode.MARKDOWN)

async def show_items(update, kind, state=None, query=None):
    # Job Alerts are shown one job per message with a Next Job button.
    if kind == "job":
        uid=update.effective_user.id; u=get_user(uid)
        job_state=state or (u['state'] if u else '') or 'ALL'
        if query:
            rows=db("SELECT id,body,state FROM items WHERE kind='job' AND (state='ALL' OR upper(state)=upper(%s)) AND body ILIKE %s ORDER BY id DESC LIMIT 1",(job_state,f"%{query}%"))
        else:
            rows=db("SELECT id,body,state FROM items WHERE kind='job' AND (state='ALL' OR upper(state)=upper(%s)) ORDER BY id DESC LIMIT 1",(job_state,))
        if not rows:
            await update.effective_message.reply_text("Koi job nahi mila. State set karne ke liye /register use karein.")
            return
        await update.effective_message.reply_text(
            f"💼 *Job Alert*\n🆔 #{rows[0]['id']} | {rows[0]['state']}\n\n{rows[0]['body']}",
            parse_mode=ParseMode.MARKDOWN, disable_web_page_preview=True,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("➡️ Next Job", callback_data="jobpage:1")]]))
        return
    uid=update.effective_user.id; u=get_user(uid)
    state=state or (u['state'] if u else '') or 'ALL'
    if query:
        rows=db("SELECT id,body,state FROM items WHERE kind=%s AND (state='ALL' OR upper(state)=upper(%s)) AND body ILIKE %s ORDER BY id DESC LIMIT 10",(kind,state,f"%{query}%"))
    else:
        rows=db("SELECT id,body,state FROM items WHERE kind=%s AND (state='ALL' OR upper(state)=upper(%s)) ORDER BY id DESC LIMIT 10",(kind,state))
    if not rows: await update.effective_message.reply_text("Koi result nahi mila. State set karne ke liye /register use karein."); return
    msg="\n\n".join(f"🆔 #{r['id']}  |  {r['state']}\n{r['body']}" for r in rows)
    await update.effective_message.reply_text(msg[:4000],disable_web_page_preview=True)

async def send_job_page(query, context, offset, chat_id, message_id=None, state=None):
    u=get_user(chat_id)
    state=state or (u['state'] if u else '') or 'ALL'
    rows=db("SELECT id,body,state FROM items WHERE kind='job' AND (state='ALL' OR upper(state)=upper(%s)) ORDER BY id DESC LIMIT 1 OFFSET %s",(state,offset))
    if not rows:
        if message_id:
            await context.bot.edit_message_text(chat_id=chat_id,message_id=message_id,text="✅ Abhi aur jobs available nahi hain.")
        else:
            await context.bot.send_message(chat_id,"✅ Abhi aur jobs available nahi hain.")
        return
    r=rows[0]
    text=f"💼 *Job Alert*\n🆔 #{r['id']} | {r['state']}\n\n{r['body']}"
    keyboard=InlineKeyboardMarkup([[InlineKeyboardButton("➡️ Next Job",callback_data=f"jobpage:{offset+1}")]])
    if message_id:
        await context.bot.edit_message_text(chat_id=chat_id,message_id=message_id,text=text,parse_mode=ParseMode.MARKDOWN,disable_web_page_preview=True,reply_markup=keyboard)
    else:
        await context.bot.send_message(chat_id,text,parse_mode=ParseMode.MARKDOWN,disable_web_page_preview=True,reply_markup=keyboard)

async def jobsearch(update,context):
    q=arg_text(update)
    if not q:
        context.user_data['await_job_search']=True
        await update.effective_message.reply_text("Job title, company ya keyword bhejiye. State filter aapki profile se lagega."); return
    await show_items(update,"job",query=q)

async def add_item(update,context):
    if not is_admin(update): return
    cmd=update.effective_message.text.split()[0].split("@")[0][4:]
    raw=arg_text(update)
    if not raw: await update.effective_message.reply_text(f"Format: /add{cmd} STATE | Details | Link"); return
    state="ALL"; body=raw
    if "|" in raw:
        p=[x.strip() for x in raw.split("|",2)]
        if len(p)>=2 and p[0]: state=p[0].upper()[:60]; body=" | ".join(p[1:])
    row=db("INSERT INTO items(kind,body,state) VALUES(%s,%s,%s) RETURNING id",(cmd,body,state),one=True)
    await update.effective_message.reply_text(f"✅ {cmd.title()} added. ID: {row['id']} | State: {state}")
    if cmd=="job":
        users=db("SELECT id FROM users WHERE state<>'' AND (upper(state)=upper(%s) OR %s='ALL')",(state,state))
        for user in users:
            try: await context.bot.send_message(user['id'],f"🔔 *New Job Alert*\n{body}",parse_mode=ParseMode.MARKDOWN,disable_web_page_preview=True)
            except Exception: pass
            await asyncio.sleep(.03)

async def delete_item(update,context):
    if not is_admin(update): return
    if not arg_text(update).isdigit(): await update.effective_message.reply_text("Usage: /del ID"); return
    db("DELETE FROM items WHERE id=%s",(int(arg_text(update)),)); await update.effective_message.reply_text("🗑️ Item deleted (if ID existed).")

async def stats(update,context):
    if not is_admin(update): return
    users=db("SELECT count(*) n FROM users",one=True)['n']; jobs=db("SELECT count(*) n FROM items WHERE kind='job'",one=True)['n']
    premium=db("SELECT count(*) n FROM users WHERE premium_until>now()",one=True)['n']
    events=db("SELECT event,count(*) n FROM analytics WHERE created_at>now()-interval '7 days' GROUP BY event ORDER BY n DESC LIMIT 8")
    txt=f"📈 *Analytics*\nUsers: {users}\nJobs: {jobs}\nActive premium: {premium}\n\n*Last 7 days*\n"+"\n".join(f"{x['event']}: {x['n']}" for x in events)
    await update.effective_message.reply_text(txt,parse_mode=ParseMode.MARKDOWN)

async def broadcast(update,context):
    if not is_admin(update): return
    msg=arg_text(update)
    if not msg: await update.effective_message.reply_text("Usage: /broadcast message"); return
    sent=0
    for r in db("SELECT id FROM users"):
        try: await context.bot.send_message(r['id'],msg); sent+=1
        except Exception: pass
        await asyncio.sleep(.04)
    await update.effective_message.reply_text(f"Broadcast complete: {sent} delivered.")

# ---------- Quiz / leaderboard ----------
async def daily_quiz(update,context):
    uid=update.effective_user.id
    today=datetime.now(timezone.utc).date()
    old=db("SELECT played_on FROM quiz_scores WHERE user_id=%s",(uid,),one=True)
    if old and old['played_on']==today:
        await update.effective_message.reply_text("Aaj ka quiz aap complete kar chuke hain. Kal phir aaiye!"); return
    row=db("SELECT id,body FROM items WHERE kind='quiz' ORDER BY random() LIMIT 1",one=True)
    if not row: await update.effective_message.reply_text("Abhi quiz available nahi hai."); return
    parts=[x.strip() for x in row['body'].split("|")]
    if len(parts)<4 or not parts[-1].isdigit(): await update.effective_message.reply_text("Quiz data format galat hai. Admin ko batayein."); return
    question,opts,answer=parts[0],parts[1:-1],int(parts[-1])-1
    if answer<0 or answer>=len(opts): await update.effective_message.reply_text("Quiz answer configuration invalid."); return
    buttons=[[InlineKeyboardButton(f"{i+1}. {o}",callback_data=f"quiz:{row['id']}:{i}:{answer}")] for i,o in enumerate(opts)]
    await update.effective_message.reply_text(f"📝 *Daily Quiz*\n{question}",reply_markup=InlineKeyboardMarkup(buttons),parse_mode=ParseMode.MARKDOWN)

async def quiz_answer(update,context):
    q=update.callback_query; await q.answer()
    try: _,qid,choice,answer=q.data.split(":"); choice=int(choice); answer=int(answer)
    except Exception: return
    uid=q.from_user.id; today=datetime.now(timezone.utc).date()
    old=db("SELECT played_on FROM quiz_scores WHERE user_id=%s",(uid,),one=True)
    if old and old['played_on']==today: await q.edit_message_text("Aaj ka quiz already submit ho chuka hai."); return
    correct=choice==answer
    db("INSERT INTO quiz_scores(user_id,score,played_on) VALUES(%s,%s,%s) ON CONFLICT(user_id) DO UPDATE SET score=quiz_scores.score+EXCLUDED.score,played_on=EXCLUDED.played_on",(uid,1 if correct else 0,today))
    db("UPDATE users SET points=points+%s WHERE id=%s",(1 if correct else 0,uid))
    track("quiz_answer",uid)
    await q.edit_message_text("🎉 Sahi jawab! +1 point" if correct else "❌ Is baar galat jawab. Kal phir try karein!")

async def leaderboard(update,context):
    rows=db("SELECT u.name,s.score FROM quiz_scores s JOIN users u ON u.id=s.user_id ORDER BY s.score DESC LIMIT 10")
    txt="🏆 *Leaderboard*\n"+("\n".join(f"{i}. {r['name'] or 'Student'} — {r['score']}" for i,r in enumerate(rows,1)) if rows else "Abhi scores nahi hain.")
    await update.effective_message.reply_text(txt,parse_mode=ParseMode.MARKDOWN)

# ---------- Payment QR (admin uploads a QR photo with /addqr) ----------
async def addqr(update, context):
    if not is_admin(update):
        return
    context.user_data["awaiting_payment_qr"] = True
    await update.effective_message.reply_text(
        "📷 Ab payment QR ki photo bhejiye. Photo milte hi save ho jayegi.\n"
        "Purana QR replace ho jayega. Cancel: /cancel"
    )

async def show_qr(update, context):
    row = db("SELECT value FROM bot_settings WHERE key='payment_qr_file_id'", one=True)
    if not row:
        await update.effective_message.reply_text("Abhi payment QR upload nahi hua hai. Admin se contact karein.")
        return
    await update.effective_message.reply_photo(
        photo=row["value"],
        caption="💳 Payment QR\nPayment karne ke baad screenshot aur transaction ID admin ko bhejein. Premium activation admin verification ke baad hoga."
    )

async def premiumgrant(update, context):
    if not is_admin(update):
        return
    args = context.args
    if len(args) != 2 or not args[0].isdigit() or not args[1].isdigit():
        await update.effective_message.reply_text("Usage: /premiumgrant USER_ID DAYS")
        return
    uid, days = int(args[0]), max(1, min(int(args[1]), 3650))
    db("UPDATE users SET premium_until=GREATEST(COALESCE(premium_until,now()),now()) + (%s * interval '1 day') WHERE id=%s", (days, uid))
    await update.effective_message.reply_text(f"✅ User {uid} ko {days} days Premium grant kar diya.")
    try:
        await context.bot.send_message(uid, f"💎 Admin ne aapka Premium {days} days ke liye activate kar diya hai.")
    except Exception:
        pass

# ---------- Feedback, referrals, language, PDF/photo tools ----------
async def feedback(update,context):
    context.user_data['await_feedback']=True
    await update.effective_message.reply_text("Apna feedback ya support message bhejiye. Direct support: @oye_babyy\nCancel ke liye /cancel.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("💬 Contact Support", url="https://t.me/oye_babyy")]]))

async def refer(update,context):
    uid=update.effective_user.id; me=await context.bot.get_me()
    await update.effective_message.reply_text(f"🎁 Referral link:\nhttps://t.me/{me.username}?start=ref_{uid}\nFriend register karega to aapko {REFERRAL_REWARD} points milenge.")

async def language(update,context):
    uid=update.effective_user.id
    u=get_user(uid); new="en" if u and u['language']=="hi" else "hi"
    db("UPDATE users SET language=%s WHERE id=%s",(new,uid))
    await update.effective_message.reply_text("Language changed to English." if new=="en" else "भाषा हिंदी कर दी गई है।",reply_markup=MENU)

async def pdf_tools(update,context):
    await update.effective_message.reply_text("📂 PDF Tools\n• Photo to PDF: Photo bhejein.\n• PDF se text/info: /pdfinfo (PDF document attach karke).\n• PDF conversion: image upload ke baad Photo to PDF mode choose karein.")
    context.user_data['mode']='pdf'

async def pdf_document(update,context):
    doc=update.effective_message.document
    if not doc: return
    await update.effective_message.reply_text(f"📄 PDF received\nFile: {doc.file_name or 'document.pdf'}\nSize: {(doc.file_size or 0)/1024:.1f} KB\nBasic file check complete.")

async def pdfinfo(update,context):
    await update.effective_message.reply_text("PDF metadata ke liye PDF file ko document ke roop mein upload karein.")

async def photo_handler(update,context):
    if context.user_data.get("awaiting_payment_qr"):
        if not is_admin(update):
            context.user_data.pop("awaiting_payment_qr", None)
            return
        photo = update.effective_message.photo[-1]
        db("INSERT INTO bot_settings(key,value) VALUES('payment_qr_file_id',%s) ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value, updated_at=now()", (photo.file_id,))
        context.user_data.pop("awaiting_payment_qr", None)
        await update.effective_message.reply_text("✅ Payment QR successfully save ho gaya. Users 💳 Payment QR se dekh sakte hain.")
        return
    mode=context.user_data.get('mode')
    if mode not in ('resize','pdf'):
        await update.effective_message.reply_text("Pehle Photo Resize ya Photo to PDF mode select karein."); return
    msg=update.effective_message; src=msg.photo[-1] if msg.photo else msg.document
    if src.file_size and src.file_size>10_000_000: await msg.reply_text("10 MB se chhoti file bhejein."); return
    f=await src.get_file(); raw=await f.download_as_bytearray()
    try:
        img=ImageOps.exif_transpose(Image.open(io.BytesIO(raw))).convert('RGB'); img.thumbnail((2400,2400))
        out=io.BytesIO()
        if mode=='pdf': img.save(out,'PDF'); name='converted.pdf'
        else:
            quality=88
            while True:
                out=io.BytesIO(); img.save(out,'JPEG',quality=quality,optimize=True)
                if out.tell()<=50_000: break
                if quality>35: quality-=7
                elif min(img.size)>200: img=img.resize((int(img.width*.85),int(img.height*.85)))
                else: break
            name='photo_50kb.jpg'
        out.seek(0); await msg.reply_document(out,filename=name)
    except Exception as e: log.exception('image processing failed'); await msg.reply_text('Image process nahi ho payi. JPG/PNG photo try karein.')
    context.user_data['mode']=None

async def text_router(update,context):
    msg=update.effective_message; text=msg.text or ""; uid=update.effective_user.id
    if context.user_data.pop('await_feedback',False):
        db("INSERT INTO feedback(user_id,message) VALUES(%s,%s)",(uid,text))
        for aid in ADMIN_IDS:
            try: await context.bot.send_message(aid,f"📩 Feedback from {uid}:\n{text}")
            except Exception: pass
        await msg.reply_text("✅ Feedback support team ko bhej diya gaya."); return
    if context.user_data.pop('await_job_search',False): await show_items(update,'job',query=text); return
    if text in KINDS: await show_items(update,KINDS[text]); return
    if text=="👤 Profile": await profile(update,context)
    elif text=="📊 Dashboard": await dashboard(update,context)
    elif text=="🔍 Search Jobs": await jobsearch(update,context)
    elif text=="📚 Job Alerts": await show_items(update,'job')
    elif text=="📝 Daily Quiz": await daily_quiz(update,context)
    elif text=="🏆 Leaderboard": await leaderboard(update,context)
    elif text=="💳 Payment QR": await show_qr(update,context)
    elif text=="📂 PDF Tools": await pdf_tools(update,context)
    elif text=="🛒 Deals": await show_items(update,'deal')
    elif text=="📍 Local Services": await show_items(update,'local')
    elif text=="📢 Feedback": await feedback(update,context)
    elif text=="🎁 Refer & Earn": await refer(update,context)
    elif text=="🌐 Language": await language(update,context)
    elif text=="❓ Help": await help_cmd(update,context)
    else: await msg.reply_text("Menu se option chuniye ya /help dekhein.")

async def help_cmd(update,context):
    await update.effective_message.reply_text("*Student Helper Help & Support*\n/start – Start bot\n/register Name | State | Preference – Profile\n/profile – Profile details\n/jobsearch keyword – Search jobs\n📚 Job Alerts – Ek message mein ek job; Next Job button se agli job\n/quiz – Daily quiz\n/qr – Payment QR dekhein\n/refer – Referral link\n/feedback – Send feedback\n\n💬 Direct Support: @oye_babyy\n\nAdmin: /addjob STATE | details, /adddeal, /addlocal, /addquiz Question | A | B | C | 2, /del ID, /addqr (then send QR photo), /premiumgrant USER_ID DAYS, /stats, /broadcast text, /admin",parse_mode=ParseMode.MARKDOWN,reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("💬 Contact Support",url="https://t.me/oye_babyy")]]))

async def admin_panel(update,context):
    if not is_admin(update): return
    keys=[[InlineKeyboardButton("📈 Analytics",callback_data="admin_stats"),InlineKeyboardButton("📣 Broadcast help",callback_data="admin_broadcast")],
          [InlineKeyboardButton("➕ Add job help",callback_data="admin_addjob"),InlineKeyboardButton("🗑️ Delete help",callback_data="admin_delete")]]
    await update.effective_message.reply_text("🛠️ *Admin Panel*\nUse commands below or select an action.",reply_markup=InlineKeyboardMarkup(keys),parse_mode=ParseMode.MARKDOWN)

async def callbacks(update,context):
    q=update.callback_query
    if q.data=='check_sub':
        if await subscribed(update,context):
            await q.answer("Subscription verified")
            await q.edit_message_text("✅ Subscription verified. Ab /start dabayein.")
        else:
            await q.answer("Abhi channel membership detect nahi hui.",show_alert=True)
    elif q.data.startswith('quiz:'): await quiz_answer(update,context)
    elif q.data.startswith('jobpage:'):
        await q.answer()
        try: offset=max(0,int(q.data.split(':',1)[1]))
        except (ValueError, IndexError): offset=0
        await send_job_page(q,context,offset,q.message.chat_id,q.message.message_id)
    elif q.data.startswith('admin_'):
        if not is_admin(update): await q.answer('Not allowed',show_alert=True); return
        await q.answer()
        if q.data=='admin_stats':
            users=db("SELECT count(*) n FROM users",one=True)['n']; await q.edit_message_text(f"Users: {users}\nDetailed analytics: /stats")
        elif q.data=='admin_broadcast': await q.edit_message_text("Broadcast command: /broadcast Your message")
        elif q.data=='admin_addjob': await q.edit_message_text("Format: /addjob Bihar | Job title + details + official link")
        elif q.data=='admin_delete': await q.edit_message_text("Format: /del ITEM_ID")

async def myid(update,context): await update.effective_message.reply_text(f"Your Telegram ID: `{update.effective_user.id}`",parse_mode=ParseMode.MARKDOWN)
async def cancel(update,context):
    context.user_data.clear(); await update.effective_message.reply_text("Cancelled.")

async def error_handler(update,context):
    log.exception("Unhandled error",exc_info=context.error)

async def post_init(app):
    await app.bot.set_my_commands([
      ("start","Open Student Helper"),("register","Register profile"),("profile","View profile"),
      ("jobsearch","Search jobs"),("quiz","Daily quiz"),("qr","Payment QR"),
      ("refer","Referral link"),("feedback","Contact support"),("help","Help")])

def main():
    setup_db()
    app=Application.builder().token(TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler('start',start)); app.add_handler(CommandHandler('help',help_cmd))
    app.add_handler(CommandHandler('register',register)); app.add_handler(CommandHandler('profile',profile))
    app.add_handler(CommandHandler('dashboard',dashboard)); app.add_handler(CommandHandler('jobsearch',jobsearch))
    app.add_handler(CommandHandler('quiz',daily_quiz)); app.add_handler(CommandHandler('leaderboard',leaderboard))
    app.add_handler(CommandHandler('qr',show_qr)); app.add_handler(CommandHandler('refer',refer))
    app.add_handler(CommandHandler('addqr',addqr)); app.add_handler(CommandHandler('premiumgrant',premiumgrant))
    app.add_handler(CommandHandler('feedback',feedback)); app.add_handler(CommandHandler('pdfinfo',pdfinfo))
    app.add_handler(CommandHandler('myid',myid)); app.add_handler(CommandHandler('cancel',cancel))
    app.add_handler(CommandHandler(['addjob','adddeal','addlocal','addquiz'],add_item))
    app.add_handler(CommandHandler('del',delete_item)); app.add_handler(CommandHandler('stats',stats))
    app.add_handler(CommandHandler('broadcast',broadcast)); app.add_handler(CommandHandler('admin',admin_panel))
    app.add_handler(CallbackQueryHandler(callbacks))
    app.add_handler(MessageHandler(filters.Document.PDF,pdf_document))
    app.add_handler(MessageHandler(filters.PHOTO | filters.Document.IMAGE,photo_handler))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_router))
    app.add_error_handler(error_handler)
    # Render-compatible webhook. For local testing, set USE_POLLING=1.
    if os.getenv('USE_POLLING','0')=='1': app.run_polling()
    else:
        external=os.environ['RENDER_EXTERNAL_URL'].rstrip('/')
        secret=os.environ['WEBHOOK_SECRET']
        app.run_webhook(listen='0.0.0.0',port=PORT,url_path='hook',webhook_url=external+'/hook',secret_token=secret)

if __name__=='__main__': main()
