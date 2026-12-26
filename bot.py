#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
KEY BOT — Python 3.10+
Install:
    pip install "python-telegram-bot[job-queue]==21.10" requests flask
"""

import os
import asyncio
import re
import logging
import sqlite3
import threading
import hmac
import secrets
from urllib.parse import urlparse
from zoneinfo import ZoneInfo
from flask import Flask, request, Response, render_template_string
from datetime import datetime, timezone

import requests
from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)
from telegram.constants import ChatMemberStatus
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    ChatMemberHandler,
    ContextTypes,
)

BOT_TOKEN = os.getenv("BOT_TOKEN", "8619108310:AAFGiq48HDjmRCq_V6lDa2yQD14gCXgmJFg").strip()
KEY_API_BASE = os.getenv(
    "KEY_API_BASE", "https://ptavqamod.x10.mx/admin.php"
).strip()
KEY_API_USER = os.getenv("KEY_API_USER", "Qanhno1DzTools").strip()
KEY_API_PASSWORD = os.getenv("KEY_API_PASSWORD", "A13Tools").strip()
KEY_DEVICE = os.getenv("KEY_DEVICE", "1").strip()
KEY_EXP = os.getenv("KEY_EXP", "3h").strip()
DB_PATH = os.getenv("DB_PATH", "referral_bot.sqlite3")
WEB_HOST = os.getenv("WEB_HOST", "0.0.0.0")
WEB_PORT = int(os.environ.get("PORT") or os.getenv("WEB_PORT", "5000"))
LOG_WEB_USER = os.getenv("LOG_WEB_USER", "admin").strip()
LOG_WEB_PASSWORD = os.getenv("LOG_WEB_PASSWORD", "datmkmanh").strip()
ADMIN_ID = 8588555065

CHANNEL = "@QanhModChannel"
GROUP = "@ZencheatsChat"
HTTP_TIMEOUT = 20
LINK4M_API_URL = os.getenv("LINK4M_API_URL", "https://link4m.co/api-shorten/v2").strip()
LINK4M_API_KEY = os.getenv("LINK4M_API_KEY", "65c47d157fbdff4d79625e57").strip()
LINK4M_ALLOWED_DOMAINS = ("link4m.net", "link4m.com", "link4m.co", "link4m.org")
LINK4M_HOPS = max(1, min(2, int(os.getenv("LINK4M_HOPS", "1"))))
DAILY_LINK_LIMIT = 3
LOCAL_TZ = ZoneInfo("Asia/Ho_Chi_Minh")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)
log = logging.getLogger("key-bot")


def now_text():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect_db():
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    return con


def _migrate_daily_link_rewards(con):
    table = con.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='daily_link_rewards'"
    ).fetchone()
    if not table or not table["sql"]:
        return
    cols = {
        r["name"]
        for r in con.execute("PRAGMA table_info(daily_link_rewards)").fetchall()
    }
    if "slot" in cols and "UNIQUE(user_id, day)" not in table["sql"]:
        return

    con.execute("ALTER TABLE daily_link_rewards RENAME TO daily_link_rewards_old")
    con.execute("""
        CREATE TABLE daily_link_rewards (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            day TEXT NOT NULL,
            slot INTEGER NOT NULL DEFAULT 1,
            token TEXT NOT NULL UNIQUE,
            short_url TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL,
            completed_at TEXT,
            UNIQUE(user_id, day, slot)
        )
    """)
    con.execute("""
        INSERT OR IGNORE INTO daily_link_rewards(
            id, user_id, day, slot, token, short_url, status, created_at, completed_at
        )
        SELECT id, user_id, day, 1, token, short_url, status, created_at, completed_at
        FROM daily_link_rewards_old
    """)
    con.execute("DROP TABLE daily_link_rewards_old")


def init_db():
    with connect_db() as con:
        con.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                first_name TEXT,
                created_at TEXT NOT NULL
            )
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS key_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                masked_key TEXT,
                created_at TEXT NOT NULL
            )
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS bot_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event TEXT NOT NULL,
                user_id INTEGER,
                detail TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            )
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS daily_link_rewards (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                day TEXT NOT NULL,
                slot INTEGER NOT NULL DEFAULT 1,
                token TEXT NOT NULL UNIQUE,
                short_url TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                completed_at TEXT,
                UNIQUE(user_id, day, slot)
            )
        """)
        _migrate_daily_link_rewards(con)


def upsert_user(user):
    with connect_db() as con:
        con.execute("""
            INSERT INTO users(user_id, username, first_name, created_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                username=excluded.username,
                first_name=excluded.first_name
        """, (
            user.id,
            user.username or "",
            user.first_name or "",
            now_text(),
        ))


def audit(event, user_id=None, detail=""):
    with connect_db() as con:
        con.execute(
            "INSERT INTO bot_logs(event, user_id, detail, created_at) VALUES (?, ?, ?, ?)",
            (event, user_id, str(detail)[:500], now_text()),
        )


async def is_member(context, user_id, chat_id):
    try:
        member = await context.bot.get_chat_member(chat_id, user_id)
        return member.status in (
            ChatMemberStatus.MEMBER,
            ChatMemberStatus.ADMINISTRATOR,
            ChatMemberStatus.OWNER,
        )
    except Exception as exc:
        log.warning("Membership check failed for %s in %s: %s",
                    user_id, chat_id, exc)
        return False


async def joined_both(context, user_id):
    channel_ok = await is_member(context, user_id, CHANNEL)
    group_ok = await is_member(context, user_id, GROUP)
    return channel_ok and group_ok


def make_join_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📢 Tham gia kênh", url="https://t.me/QanhModChannel")],
        [InlineKeyboardButton("👥 Tham gia nhóm", url="https://t.me/ZencheatsChat")],
        [InlineKeyboardButton("✅ XÁC MINH NGAY", callback_data="verify_join")],
    ])


def main_keyboard(remaining=None):
    label = (
        f"🔑 Vượt link nhận KEY (còn {remaining}/{DAILY_LINK_LIMIT} lượt)"
        if remaining is not None
        else "🔑 Vượt link nhận KEY"
    )
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(label, callback_data="daily_link")],
        [InlineKeyboardButton("🔄 Kiểm tra tham gia nhóm", callback_data="verify_join")],
    ])


async def require_membership(update, context):
    user_id = update.effective_user.id
    if await joined_both(context, user_id):
        return True

    message = (
        "🔒 <b>Bạn cần tham gia đủ 2 nhóm để sử dụng bot:</b>\n\n"
        f"📢 {CHANNEL}\n"
        f"👥 {GROUP}\n\n"
        "Sau khi tham gia, nhấn <b>✅ Tôi đã tham gia</b>."
    )
    if update.callback_query:
        await update.callback_query.answer()
        await update.callback_query.message.reply_text(
            message, parse_mode="HTML", reply_markup=make_join_keyboard()
        )
    else:
        await update.effective_message.reply_text(
            message, parse_mode="HTML", reply_markup=make_join_keyboard()
        )
    return False


def local_day():
    return datetime.now(LOCAL_TZ).date().isoformat()


def get_daily_usage(user_id, day=None):
    day = day or local_day()
    with connect_db() as con:
        done_count = con.execute(
            "SELECT COUNT(*) FROM daily_link_rewards WHERE user_id=? AND day=? AND status='done'",
            (user_id, day),
        ).fetchone()[0]
        active_row = con.execute(
            """
            SELECT slot, short_url, status FROM daily_link_rewards
            WHERE user_id=? AND day=? AND status IN ('pending', 'processing', 'creating')
            ORDER BY slot ASC LIMIT 1
            """,
            (user_id, day),
        ).fetchone()
    return int(done_count), active_row


def link4m_shorten(destination_url):
    if not LINK4M_API_KEY:
        raise RuntimeError("Chưa cấu hình LINK4M_API_KEY trên Render")
    response = requests.get(
        LINK4M_API_URL,
        params={"api": LINK4M_API_KEY, "url": destination_url},
        timeout=HTTP_TIMEOUT,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json, text/plain, */*",
        },
    )
    response.raise_for_status()
    data = response.json()
    if data.get("status") != "success":
        raise RuntimeError(str(data.get("message") or data.get("error") or "Link4M từ chối tạo link")[:180])
    short_url = str(data.get("shortenedUrl") or data.get("short_url") or "").replace("\\/", "/").strip()
    parsed = urlparse(short_url)
    host = (parsed.netloc or "").lower()
    if parsed.scheme not in ("http", "https") or not host or not any(
        host == domain or host.endswith(f".{domain}")
        for domain in LINK4M_ALLOWED_DOMAINS
    ):
        raise RuntimeError(f"Link4M trả về shortenedUrl không hợp lệ: {short_url[:100]}")
    return short_url


def get_or_create_daily_link(user_id, bot_username):
    """Create a Link4M link chain (default 1 hop to avoid Link4M 403 on nested links)."""
    day = local_day()
    with connect_db() as con:
        done_count = con.execute(
            "SELECT COUNT(*) FROM daily_link_rewards WHERE user_id=? AND day=? AND status='done'",
            (user_id, day),
        ).fetchone()[0]
        if int(done_count) >= DAILY_LINK_LIMIT:
            return None, "limit_reached", 0

        existing = con.execute(
            """
            SELECT slot, token, short_url, status FROM daily_link_rewards
            WHERE user_id=? AND day=? AND status IN ('pending', 'processing', 'creating')
            ORDER BY slot ASC LIMIT 1
            """,
            (user_id, day),
        ).fetchone()
        if existing and existing["status"] != "creating" and existing["short_url"]:
            remaining = max(0, DAILY_LINK_LIMIT - int(done_count))
            return existing["short_url"], existing["status"], remaining

        used_slots = {
            int(r["slot"])
            for r in con.execute(
                "SELECT slot FROM daily_link_rewards WHERE user_id=? AND day=?",
                (user_id, day),
            ).fetchall()
        }
        next_slot = next((s for s in range(1, DAILY_LINK_LIMIT + 1) if s not in used_slots), None)
        if next_slot is None:
            return None, "limit_reached", 0

        token = secrets.token_urlsafe(18)
        con.execute(
            """
            INSERT INTO daily_link_rewards(user_id,day,slot,token,status,created_at)
            VALUES (?,?,?,?,'creating',?)
            """,
            (user_id, day, next_slot, token, now_text()),
        )

    deep_link = f"https://t.me/{bot_username}?start=reddem_{token}"
    try:
        current_url = deep_link
        for _ in range(LINK4M_HOPS):
            current_url = link4m_shorten(current_url)
        with connect_db() as con:
            con.execute(
                """
                UPDATE daily_link_rewards SET short_url=?,status='pending'
                WHERE user_id=? AND day=? AND token=?
                """,
                (current_url, user_id, day, token),
            )
        remaining = max(0, DAILY_LINK_LIMIT - int(done_count))
        return current_url, "pending", remaining
    except Exception:
        with connect_db() as con:
            con.execute(
                """
                DELETE FROM daily_link_rewards
                WHERE user_id=? AND day=? AND token=? AND status='creating'
                """,
                (user_id, day, token),
            )
        raise


async def daily_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not await joined_both(context, user.id):
        await update.effective_message.reply_text(
            "Bạn cần tham gia đủ hai nhóm trước khi vượt link nhận KEY.",
            reply_markup=make_join_keyboard(),
        )
        return
    me = await context.bot.get_me()
    try:
        short_url, status, remaining = await asyncio.to_thread(
            get_or_create_daily_link, user.id, me.username
        )
        if status == "limit_reached":
            await update.effective_message.reply_text(
                f"✅ Hôm nay bạn đã đủ {DAILY_LINK_LIMIT}/{DAILY_LINK_LIMIT} lượt vượt link nhận KEY. Hãy quay lại vào ngày mai.",
                reply_markup=main_keyboard(0),
            )
            return
        if not short_url:
            raise RuntimeError("Link hôm nay chưa tạo xong, hãy thử lại sau")
        done_count = DAILY_LINK_LIMIT - remaining
        await update.effective_message.reply_text(
            f"🔑 LINK VƯỢT NHẬN KEY (Lượt {done_count + 1}/{DAILY_LINK_LIMIT})\n\n"
            "Mở link bên dưới và hoàn tất vượt link. Sau đó hệ thống tự quay về bot để tạo và gửi 1 KEY cho bạn.\n\n"
            f"{short_url}\n\n"
            f"⚠️ Mỗi tài khoản Telegram được tối đa {DAILY_LINK_LIMIT} lần/ngày.",
            disable_web_page_preview=True,
            reply_markup=main_keyboard(remaining),
        )
    except Exception as exc:
        log.exception("Could not create daily Link4M link")
        await update.effective_message.reply_text(f"❌ Không tạo được link: {str(exc)[:180]}")


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    upsert_user(user)

    if context.args:
        reward_match = re.fullmatch(r"reddem_([A-Za-z0-9_-]{12,80})", context.args[0])
        if reward_match:
            token = reward_match.group(1)
            if not await joined_both(context, user.id):
                await update.effective_message.reply_text(
                    "Bạn cần tham gia đủ hai nhóm để nhận KEY.",
                    reply_markup=make_join_keyboard(),
                )
                return
            with connect_db() as con:
                row = con.execute(
                    "SELECT id,user_id,day,slot,status FROM daily_link_rewards WHERE token=?",
                    (token,),
                ).fetchone()
                today = local_day()
                if not row or int(row["user_id"]) != user.id or row["day"] != today:
                    reward_result, reward_id, slot = "invalid", None, 0
                elif row["status"] == "done":
                    reward_result, reward_id, slot = "used", row["id"], int(row["slot"])
                elif row["status"] == "creating":
                    reward_result, reward_id, slot = "not_ready", row["id"], int(row["slot"])
                elif row["status"] == "processing":
                    reward_result, reward_id, slot = "processing", row["id"], int(row["slot"])
                else:
                    cur = con.execute(
                        "UPDATE daily_link_rewards SET status='processing' "
                        "WHERE id=? AND status='pending'", (row["id"],),
                    )
                    reward_result = "claimed" if cur.rowcount == 1 else "processing"
                    reward_id, slot = row["id"], int(row["slot"])

            done_now, _ = get_daily_usage(user.id, local_day())
            remaining_after = max(0, DAILY_LINK_LIMIT - done_now)

            if reward_result == "claimed":
                try:
                    key = await asyncio.to_thread(call_key_api)
                    with connect_db() as con:
                        con.execute(
                            "UPDATE daily_link_rewards SET status='done',completed_at=? "
                            "WHERE id=? AND status='processing'",
                            (now_text(), reward_id),
                        )
                        con.execute(
                            "INSERT INTO key_logs(user_id,masked_key,created_at) VALUES (?,?,?)",
                            (user.id, key[:4] + "xxxxx", now_text()),
                        )
                        con.execute(
                            "INSERT INTO bot_logs(event,user_id,detail,created_at) VALUES (?,?,?,?)",
                            (
                                "DAILY_LINK_KEY",
                                user.id,
                                f"masked_key={key[:4]}xxxxx; day={today}; slot={slot}",
                                now_text(),
                            ),
                        )
                    done_now, _ = get_daily_usage(user.id, today)
                    remaining_after = max(0, DAILY_LINK_LIMIT - done_now)
                    await context.bot.send_message(
                        chat_id=user.id,
                        text=(
                            f"🎉 VƯỢT LINK THÀNH CÔNG (Lượt {done_now}/{DAILY_LINK_LIMIT}) — TẶNG 1 KEY!\n\n"
                            f"🔑 KEY của bạn:\n<code>{key}</code>\n\n"
                            "⚠️ Không chia sẻ KEY cho người khác."
                        ),
                        parse_mode="HTML",
                    )
                    try:
                        await context.bot.send_message(
                            chat_id=CHANNEL,
                            text=(
                                "🎉 VƯỢT LINK NHẬN KEY THÀNH CÔNG\n"
                                f"User: {mask_user(user)} ({done_now}/{DAILY_LINK_LIMIT})"
                            ),
                        )
                    except Exception as exc:
                        log.warning("Could not post daily-link key notice: %s", exc)
                    await update.effective_message.reply_text(
                        f"✅ Đã gửi KEY vào tin nhắn riêng. Hôm nay còn {remaining_after}/{DAILY_LINK_LIMIT} lượt.",
                        reply_markup=main_keyboard(remaining_after),
                    )
                except Exception as exc:
                    with connect_db() as con:
                        con.execute(
                            "UPDATE daily_link_rewards SET status='pending' "
                            "WHERE id=? AND status='processing'", (reward_id,),
                        )
                    log.exception("Daily-link key generation failed")
                    await update.effective_message.reply_text(
                        f"❌ Chưa tạo được KEY. Bạn có thể thử lại bằng link cũ. Lỗi: {str(exc)[:180]}",
                        reply_markup=main_keyboard(remaining_after),
                    )
                return
            if reward_result == "used":
                await update.effective_message.reply_text(
                    f"⚠️ Link lượt {slot} đã được nhận KEY rồi. Hôm nay còn {remaining_after}/{DAILY_LINK_LIMIT} lượt.",
                    reply_markup=main_keyboard(remaining_after),
                )
                return
            if reward_result == "processing":
                await update.effective_message.reply_text(
                    "⏳ Yêu cầu nhận KEY đang được xử lý, vui lòng đợi.",
                    reply_markup=main_keyboard(remaining_after),
                )
                return
            if reward_result == "not_ready":
                await update.effective_message.reply_text(
                    "⏳ Link chưa tạo xong. Hãy quay lại bot và bấm nhận link sau ít phút.",
                    reply_markup=main_keyboard(remaining_after),
                )
                return
            await update.effective_message.reply_text(
                "❌ Link không hợp lệ, đã hết hạn hoặc không thuộc tài khoản này.",
                reply_markup=main_keyboard(remaining_after),
            )
            return

    done_now, _ = get_daily_usage(user.id, local_day())
    await update.effective_message.reply_text(
        "🔐 <b>XÁC MINH THÀNH VIÊN</b>\n\n"
        "Để sử dụng bot nhận KEY, bạn cần tham gia đầy đủ hai cộng đồng bên dưới.\n\n"
        f"📢 Kênh: {CHANNEL}\n"
        f"👥 Nhóm: {GROUP}\n"
        f"🔑 Hạn mức hôm nay: <b>{done_now}/{DAILY_LINK_LIMIT}</b> lượt\n\n"
        "Sau khi tham gia cả hai nơi, nhấn nút <b>✅ XÁC MINH NGAY</b>.",
        parse_mode="HTML",
        reply_markup=make_join_keyboard(),
    )


def call_key_api():
    if not KEY_API_PASSWORD:
        raise RuntimeError("Thiếu KEY_API_PASSWORD trong biến môi trường")

    params = {
        "action": "createkey",
        "thietbi": KEY_DEVICE,
        "exp": KEY_EXP,
        "user": KEY_API_USER,
        "password": KEY_API_PASSWORD,
    }

    response = requests.get(
        KEY_API_BASE,
        params=params,
        timeout=HTTP_TIMEOUT,
        headers={"User-Agent": "ReferralKeyBot/1.0"},
    )
    response.raise_for_status()
    body = response.text.strip()

    if len(body) > 500 or "<html" in body.lower() or "<!doctype" in body.lower():
        raise RuntimeError("API trả về nội dung không hợp lệ")

    candidate = body.strip().strip('"').strip("'")
    if candidate.startswith("{") or candidate.startswith("["):
        raise RuntimeError("API trả về JSON, không phải KEY dạng văn bản")

    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{4,120}", candidate):
        raise RuntimeError("Không nhận diện được KEY trong phản hồi API")

    return candidate


def mask_user(user):
    raw = user.username or user.first_name or str(user.id)
    raw = re.sub(r"\s+", "", raw)
    return (raw[:4] if len(raw) > 4 else raw) + "xxxxx"


async def admin_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        await update.effective_message.reply_text("⛔ Bạn không có quyền sử dụng lệnh này.")
        return
    today = local_day()
    with connect_db() as con:
        user_count = con.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        today_done = con.execute(
            "SELECT COUNT(*) FROM daily_link_rewards WHERE day=? AND status='done'",
            (today,),
        ).fetchone()[0]
        issued_count = con.execute("SELECT COUNT(*) FROM key_logs").fetchone()[0]
    await update.effective_message.reply_text(
        "🛠 ADMIN BOT\n\n"
        f"👤 Người dùng: {user_count}\n"
        f"🔑 Vượt link thành công hôm nay: {today_done}\n"
        f"🎁 Tổng KEY đã phát: {issued_count}\n\n"
        f"🌐 Trang log: /logbotgetkey (đăng nhập web)"
    )


async def callbacks(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    user = query.from_user
    upsert_user(user)

    if query.data == "verify_join":
        if not await joined_both(context, user.id):
            await query.message.reply_text(
                "❌ Bạn chưa tham gia đủ 2 nhóm.",
                reply_markup=make_join_keyboard(),
            )
            return
        done_now, _ = get_daily_usage(user.id, local_day())
        remaining = max(0, DAILY_LINK_LIMIT - done_now)
        await query.message.reply_text(
            f"✅ Xác nhận bạn đã tham gia đủ 2 nhóm (còn {remaining}/{DAILY_LINK_LIMIT} lượt hôm nay).",
            reply_markup=main_keyboard(remaining),
        )
    elif query.data == "daily_link":
        if await require_membership(update, context):
            await daily_link(update, context)


async def chat_member_update(update: Update, context: ContextTypes.DEFAULT_TYPE):
    cmu = update.chat_member
    if not cmu:
        return
    chat_username = (cmu.chat.username or "").lower()
    if chat_username not in ("qanhmodchannel", "zencheatschat"):
        return
    upsert_user(cmu.new_chat_member.user)


async def post_init(application: Application):
    me = await application.bot.get_me()
    log.info("Bot started: @%s", me.username)


# ======================== FLASK WEB / LOG VIEWER ========================
web_app = Flask(__name__)

MAINTENANCE_HTML = """<!doctype html><html lang="vi"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Bảo trì</title>
<style>body{margin:0;min-height:100vh;display:grid;place-items:center;background:#080d18;color:#eaf0ff;font-family:Arial}
main{width:min(90%,420px);padding:36px 25px;text-align:center;background:#111a2b;border:1px solid #26344d;border-radius:20px}
.icon{font-size:48px}p{color:#9eacc5;line-height:1.6}</style></head>
<body><main><div class="icon">🛠️</div><h2>HỆ THỐNG ĐANG BẢO TRÌ</h2>
<p>Chúng tôi đang nâng cấp hệ thống. Vui lòng quay lại sau.</p></main></body></html>"""

LOG_HTML = """<!doctype html><html lang="vi"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Bot logs</title>
<style>body{margin:0;padding:22px;background:#080d18;color:#eaf0ff;font-family:Arial}.wrap{max-width:1100px;margin:auto}
.panel{padding:16px;background:#111a2b;border:1px solid #26344d;border-radius:15px;overflow:auto}
table{width:100%;border-collapse:collapse;min-width:650px}th,td{text-align:left;padding:12px;border-bottom:1px solid #26344d;font-size:13px}
th{color:#8fb6ff}td{color:#dce6fa}.tag{padding:5px 8px;border-radius:8px;background:#1d3555}a{color:#8fb6ff}</style></head>
<body><main class="wrap"><h2>📋 LOG BOT NHẬN KEY</h2>
<p>Lịch sử vượt link và phát KEY. KEY đầy đủ không được lưu trong log.</p>
<div class="panel"><table><thead><tr><th>Thời gian UTC</th><th>Sự kiện</th><th>User ID</th><th>Chi tiết</th></tr></thead><tbody>
{% for r in rows %}<tr><td>{{r.created_at}}</td><td><span class="tag">{{r.event}}</span></td><td>{{r.user_id or '-'}}</td><td>{{r.detail}}</td></tr>
{% else %}<tr><td colspan="4">Chưa có log.</td></tr>{% endfor %}</tbody></table></div>
<p><small>Tối đa {{limit}} dòng mới nhất · <a href="/logbotgetkey?limit={{limit}}">Làm mới</a></small></p></main></body></html>"""


def log_auth_required():
    auth = request.authorization
    return bool(auth and auth.username == LOG_WEB_USER and
                hmac.compare_digest(auth.password or "", LOG_WEB_PASSWORD))


@web_app.get("/")
def maintenance_page():
    return Response(MAINTENANCE_HTML, mimetype="text/html")


@web_app.get("/logbotgetkey")
def log_bot_get_key():
    if not LOG_WEB_PASSWORD:
        return Response("Log viewer chưa được cấu hình mật khẩu.", status=503)
    if not log_auth_required():
        return Response("Yêu cầu đăng nhập", 401,
                        {"WWW-Authenticate": 'Basic realm="Bot logs"'})
    try:
        limit = max(1, min(500, int(request.args.get("limit", "100"))))
    except ValueError:
        limit = 100
    with connect_db() as con:
        rows = con.execute(
            "SELECT event,user_id,detail,created_at FROM bot_logs ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return render_template_string(LOG_HTML, rows=rows, limit=limit)


async def telegram_worker():
    application = (
        Application.builder()
        .token(BOT_TOKEN)
        .post_init(post_init)
        .build()
    )

    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("admin", admin_command))
    application.add_handler(CallbackQueryHandler(callbacks))
    application.add_handler(
        ChatMemberHandler(chat_member_update, ChatMemberHandler.CHAT_MEMBER)
    )

    await application.initialize()
    await application.start()
    if application.updater is None:
        raise RuntimeError("Telegram updater is unavailable")

    await application.updater.start_polling(
        allowed_updates=["message", "callback_query", "chat_member"],
        drop_pending_updates=False,
    )
    log.info("Telegram polling started successfully")

    try:
        await asyncio.Event().wait()
    finally:
        if application.updater.running:
            await application.updater.stop()
        if application.running:
            await application.stop()
        await application.shutdown()


def start_telegram_thread():
    def runner():
        try:
            asyncio.run(telegram_worker())
        except Exception:
            log.exception("Telegram worker stopped unexpectedly; Flask remains online")

    threading.Thread(
        target=runner, daemon=True, name="telegram-bot"
    ).start()


@web_app.get("/healthz")
def health_check():
    return Response("ok", status=200, mimetype="text/plain")


def main():
    init_db()

    if not LOG_WEB_PASSWORD:
        log.warning("LOG_WEB_PASSWORD is empty; /logbotgetkey will return 503")

    if BOT_TOKEN:
        start_telegram_thread()
    else:
        log.error("BOT_TOKEN is empty; web will run but Telegram bot is disabled")

    host = "0.0.0.0"
    port = int(os.environ.get("PORT", str(WEB_PORT)))
    log.info("Flask web listening on %s:%s", host, port)
    web_app.run(host=host, port=port, debug=False, use_reloader=False, threaded=True)


if __name__ == "__main__":
    main()
