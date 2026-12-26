#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
REFERRAL KEY BOT — Python 3.10+
Install:
    pip install "python-telegram-bot[job-queue]==21.10" requests

Set environment variables before running:
    BOT_TOKEN=YOUR_NEW_TELEGRAM_BOT_TOKEN
    KEY_API_BASE=https://ptavqamod.x10.mx/admin.php
    KEY_API_USER=Qanhno1DzTools
    KEY_API_PASSWORD=YOUR_NEW_ADMIN_PASSWORD
    KEY_DEVICE=1
    KEY_EXP=3h
    DB_PATH=referral_bot.sqlite3
    LINK4M_API_KEY=65c47d157fbdff4d79625e57

Run:
    python bot.py

The bot must be administrator in @QanhModChannel and @ZencheatChat.
Do not reuse the Telegram token/admin password previously pasted in chat.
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
REQUIRED_POINTS = 5
HTTP_TIMEOUT = 20
LINK4M_API_URL = os.getenv("LINK4M_API_URL", "https://link4m.co/api-shorten/v2").strip()
LINK4M_API_KEY = os.getenv("LINK4M_API_KEY", "65c47d157fbdff4d79625e57").strip()
DAILY_REWARD_POINTS = 1
LOCAL_TZ = ZoneInfo("Asia/Ho_Chi_Minh")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)
log = logging.getLogger("referral-key-bot")


def now_text():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect_db():
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    return con


def init_db():
    with connect_db() as con:
        con.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                first_name TEXT,
                points INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS referrals (
                invitee_id INTEGER PRIMARY KEY,
                referrer_id INTEGER NOT NULL,
                state TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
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
            CREATE TABLE IF NOT EXISTS redeem_locks (
                user_id INTEGER PRIMARY KEY,
                started_at TEXT NOT NULL
            )
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS daily_link_rewards (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                day TEXT NOT NULL,
                token TEXT NOT NULL UNIQUE,
                short_url TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                completed_at TEXT,
                UNIQUE(user_id, day)
            )
        """)


def upsert_user(user):
    with connect_db() as con:
        con.execute("""
            INSERT INTO users(user_id, username, first_name, points, created_at)
            VALUES (?, ?, ?, 0, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                username=excluded.username,
                first_name=excluded.first_name
        """, (
            user.id,
            user.username or "",
            user.first_name or "",
            now_text(),
        ))


def get_user(user_id):
    with connect_db() as con:
        return con.execute(
            "SELECT * FROM users WHERE user_id=?", (user_id,)
        ).fetchone()


def get_points(user_id):
    row = get_user(user_id)
    return int(row["points"]) if row else 0


def audit(event, user_id=None, detail=""):
    # Never write a complete generated KEY to the web audit log.
    with connect_db() as con:
        con.execute(
            "INSERT INTO bot_logs(event, user_id, detail, created_at) VALUES (?, ?, ?, ?)",
            (event, user_id, str(detail)[:500], now_text()),
        )


def set_referral(invitee_id, referrer_id):
    if invitee_id == referrer_id:
        return False

    with connect_db() as con:
        # A Telegram account can only be attributed once.
        existing = con.execute(
            "SELECT invitee_id FROM referrals WHERE invitee_id=?",
            (invitee_id,),
        ).fetchone()
        if existing:
            return False

        referrer = con.execute(
            "SELECT user_id FROM users WHERE user_id=?", (referrer_id,)
        ).fetchone()
        if not referrer:
            return False

        con.execute("""
            INSERT INTO referrals(
                invitee_id, referrer_id, state, created_at, updated_at
            ) VALUES (?, ?, 'pending', ?, ?)
        """, (invitee_id, referrer_id, now_text(), now_text()))
        con.execute(
            "INSERT INTO bot_logs(event, user_id, detail, created_at) VALUES (?, ?, ?, ?)",
            ("REFERRAL_REGISTERED", referrer_id, f"invitee_id={invitee_id}", now_text()),
        )
        return True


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


def apply_referral_membership(invitee_id, active):
    """
    Award +1 once when the referred user is in both chats.
    If they leave either required chat, subtract 1.
    Rejoining both restores the point (state transition only).
    """
    with connect_db() as con:
        row = con.execute(
            "SELECT referrer_id, state FROM referrals WHERE invitee_id=?",
            (invitee_id,),
        ).fetchone()
        if not row:
            return None

        old_state = row["state"]
        new_state = "active" if active else "inactive"

        if old_state == new_state:
            return None

        # Pending -> inactive never subtracts a point that was not awarded.
        delta = 0 if old_state == "pending" and not active else (1 if active else -1)
        if delta:
            con.execute(
                "UPDATE users SET points=MAX(0, points + ?) WHERE user_id=?",
                (delta, row["referrer_id"]),
            )
        con.execute(
            "UPDATE referrals SET state=?, updated_at=? WHERE invitee_id=?",
            (new_state, now_text(), invitee_id),
        )
        event = "REFERRAL_JOINED" if delta > 0 else "REFERRAL_LEFT" if delta < 0 else "REFERRAL_PENDING_INACTIVE"
        con.execute(
            "INSERT INTO bot_logs(event, user_id, detail, created_at) VALUES (?, ?, ?, ?)",
            (event, row["referrer_id"], f"invitee_id={invitee_id}; delta={delta}", now_text()),
        )
        return row["referrer_id"], delta


def make_join_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📢 Tham gia kênh", url="https://t.me/QanhModChannel")],
        [InlineKeyboardButton("👥 Tham gia nhóm", url="https://t.me/ZencheatsChat")],
        [InlineKeyboardButton("✅ XÁC MINH NGAY", callback_data="verify_join")],
    ])


def main_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔑 Vượt link nhận 1 KEY", callback_data="daily_link")],
        [InlineKeyboardButton("🎁 Đổi 5 điểm lấy KEY", callback_data="redeem")],
        [InlineKeyboardButton("⭐ Điểm của tôi", callback_data="balance"),
         InlineKeyboardButton("🔗 Link giới thiệu", callback_data="myref")],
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


async def refresh_referred_user(context, invitee_id):
    active = await joined_both(context, invitee_id)
    changed = apply_referral_membership(invitee_id, active)
    if changed:
        referrer_id, delta = changed
        sign = "+" if delta > 0 else ""
        try:
            await context.bot.send_message(
                referrer_id,
                f"📊 Cập nhật điểm giới thiệu: {sign}{delta} điểm.\n"
                f"Điểm hiện tại: {get_points(referrer_id)}",
            )
        except Exception:
            pass


def referral_link(bot_username, user_id):
    return f"https://t.me/{bot_username}?start=ref_{user_id}"


def local_day():
    return datetime.now(LOCAL_TZ).date().isoformat()


def link4m_shorten(destination_url):
    if not LINK4M_API_KEY:
        raise RuntimeError("Chưa cấu hình LINK4M_API_KEY trên Render")
    response = requests.get(
        LINK4M_API_URL,
        params={"api": LINK4M_API_KEY, "url": destination_url},
        timeout=HTTP_TIMEOUT,
        headers={"User-Agent": "ReferralKeyBot/1.0"},
    )
    response.raise_for_status()
    data = response.json()
    if data.get("status") != "success":
        raise RuntimeError(str(data.get("message") or data.get("error") or "Link4M từ chối tạo link")[:180])
    short_url = str(data.get("shortenedUrl", "")).replace("\\/", "/").strip()
    parsed = urlparse(short_url)
    if parsed.scheme != "https" or parsed.netloc.lower() not in ("link4m.com", "link4m.co"):
        raise RuntimeError("Link4M trả về shortenedUrl không hợp lệ")
    return short_url


def get_or_create_daily_link(user_id, bot_username):
    """Create a two-hop Link4M chain, but expose only one URL to the user."""
    day = local_day()
    with connect_db() as con:
        row = con.execute(
            "SELECT * FROM daily_link_rewards WHERE user_id=? AND day=?",
            (user_id, day),
        ).fetchone()
        if row:
            return row["short_url"], row["status"]

        token = secrets.token_urlsafe(18)
        con.execute(
            "INSERT INTO daily_link_rewards(user_id,day,token,status,created_at) VALUES (?,?,?,'creating',?)",
            (user_id, day, token, now_text()),
        )

    # Telegram start payload accepts letters, digits, '_' and '-'; '=' is not valid.
    deep_link = f"https://t.me/{bot_username}?start=reddem_{token}"
    # The first short URL redirects to the second; the second opens the bot.
    try:
        second_hop = link4m_shorten(deep_link)
        first_hop = link4m_shorten(second_hop)
        with connect_db() as con:
            con.execute(
                "UPDATE daily_link_rewards SET short_url=?,status='pending' WHERE user_id=? AND day=? AND token=?",
                (first_hop, user_id, day, token),
            )
        return first_hop, "pending"
    except Exception:
        # Allow retry if the shortener fails; never leave a broken daily token behind.
        with connect_db() as con:
            con.execute(
                "DELETE FROM daily_link_rewards WHERE user_id=? AND day=? AND token=? AND status='creating'",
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
        short_url, status = await asyncio.to_thread(get_or_create_daily_link, user.id, me.username)
        if status == "done":
            await update.effective_message.reply_text(
                "✅ Hôm nay bạn đã nhận KEY từ link rồi. Mỗi ngày chỉ nhận 1 KEY.",
                reply_markup=main_keyboard(),
            )
            return
        if not short_url:
            raise RuntimeError("Link hôm nay chưa tạo xong, hãy thử lại sau")
        await update.effective_message.reply_text(
            "🔑 LINK VƯỢT NHẬN 1 KEY\n\n"
            "Mở link bên dưới và hoàn tất đủ 2 lượt vượt. Sau đó hệ thống tự quay về bot để tạo và gửi 1 KEY cho bạn.\n\n"
            f"{short_url}\n\n"
            "⚠️ Mỗi tài khoản Telegram chỉ nhận 1 lần/ngày.",
            disable_web_page_preview=True,
            reply_markup=main_keyboard(),
        )
    except Exception as exc:
        log.exception("Could not create daily Link4M link")
        await update.effective_message.reply_text(f"❌ Không tạo được link: {str(exc)[:180]}")


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    upsert_user(user)

    # Daily reward deep-link: /start reddem_<single-use-token>.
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
                    "SELECT id,user_id,day,status FROM daily_link_rewards WHERE token=?",
                    (token,),
                ).fetchone()
                today = local_day()
                if not row or int(row["user_id"]) != user.id or row["day"] != today:
                    reward_result, reward_id = "invalid", None
                elif row["status"] == "done":
                    reward_result, reward_id = "used", row["id"]
                elif row["status"] == "creating":
                    reward_result, reward_id = "not_ready", row["id"]
                elif row["status"] == "processing":
                    reward_result, reward_id = "processing", row["id"]
                else:
                    # Claim atomically: repeated /start requests cannot mint two keys.
                    cur = con.execute(
                        "UPDATE daily_link_rewards SET status='processing' "
                        "WHERE id=? AND status='pending'", (row["id"],),
                    )
                    reward_result = "claimed" if cur.rowcount == 1 else "processing"
                    reward_id = row["id"]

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
                            ("DAILY_LINK_KEY", user.id, f"masked_key={key[:4]}xxxxx; day={today}", now_text()),
                        )
                    await context.bot.send_message(
                        chat_id=user.id,
                        text=(
                            "🎉 VƯỢT LINK THÀNH CÔNG — TẶNG 1 KEY!\n\n"
                            f"🔑 KEY của bạn:\n<code>{key}</code>\n\n"
                            "⚠️ Không chia sẻ KEY cho người khác."
                        ),
                        parse_mode="HTML",
                    )
                    try:
                        await context.bot.send_message(
                            chat_id=CHANNEL,
                            text=("🎉 VƯỢT LINK NHẬN KEY THÀNH CÔNG\n"
                                  f"User: {mask_user(user)}"),
                        )
                    except Exception as exc:
                        log.warning("Could not post daily-link key notice: %s", exc)
                    await update.effective_message.reply_text(
                        "✅ Đã gửi KEY vào tin nhắn riêng. Mỗi ngày bạn nhận tối đa 1 KEY.",
                        reply_markup=main_keyboard(),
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
                        reply_markup=main_keyboard(),
                    )
                return
            if reward_result == "used":
                await update.effective_message.reply_text(
                    "⚠️ Hôm nay bạn đã nhận KEY rồi. Mỗi ngày chỉ nhận 1 KEY.",
                    reply_markup=main_keyboard(),
                )
                return
            if reward_result == "processing":
                await update.effective_message.reply_text(
                    "⏳ Yêu cầu nhận KEY đang được xử lý, vui lòng đợi.",
                    reply_markup=main_keyboard(),
                )
                return
            if reward_result == "not_ready":
                await update.effective_message.reply_text(
                    "⏳ Link chưa tạo xong. Hãy quay lại bot và bấm nhận link sau ít phút.",
                    reply_markup=main_keyboard(),
                )
                return
            await update.effective_message.reply_text(
                "❌ Link không hợp lệ, đã hết hạn hoặc không thuộc tài khoản này.",
                reply_markup=main_keyboard(),
            )
            return

        match = re.fullmatch(r"ref_(\d+)", context.args[0])
        if match:
            referrer_id = int(match.group(1))
            if set_referral(user.id, referrer_id):
                audit("REFERRAL_REGISTERED", referrer_id,
                      f"invitee_id={user.id}")

    # /start luôn hiển thị bước xác minh, kể cả khi người dùng đã tham gia.
    await update.effective_message.reply_text(
        "🔐 <b>XÁC MINH THÀNH VIÊN</b>\n\n"
        "Để sử dụng bot nhận KEY, bạn cần tham gia đầy đủ hai cộng đồng bên dưới.\n\n"
        f"📢 Kênh: {CHANNEL}\n"
        f"👥 Nhóm: {GROUP}\n\n"
        "Sau khi tham gia cả hai nơi, nhấn nút <b>✅ XÁC MINH NGAY</b>.",
        parse_mode="HTML",
        reply_markup=make_join_keyboard(),
    )


async def balance(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await require_membership(update, context):
        return
    points = get_points(update.effective_user.id)
    await update.effective_message.reply_text(
        f"⭐ Điểm hiện tại: {points}\n"
        f"🎯 Cần thêm: {max(0, REQUIRED_POINTS - points)} điểm để đổi KEY.",
        reply_markup=main_keyboard(),
    )


async def myref(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await require_membership(update, context):
        return
    me = await context.bot.get_me()
    link = referral_link(me.username, update.effective_user.id)
    await update.effective_message.reply_text(
        "🔗 <b>LINK GIỚI THIỆU CỦA BẠN</b>\n\n"
        f"<code>{link}</code>\n\n"
        "Mỗi người mới chỉ được tính một lần và phải tham gia đủ 2 nhóm.",
        parse_mode="HTML",
        reply_markup=main_keyboard(),
    )


def call_key_api():
    """
    API is expected to return the key as plain text, e.g.
        A13Tools-D34M-3h
    """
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

    # Accept plain key text, including a single-line response.
    # Do not accidentally treat HTML error pages or JSON error messages as keys.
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
    # Reveal only the first four characters; never publish the full username.
    return (raw[:4] if len(raw) > 4 else raw) + "xxxxx"


async def redeem_for_user(user, context, reply_target):
    user_id = user.id
    if not await joined_both(context, user_id):
        await reply_target.reply_text(
            "Bạn phải tham gia đủ 2 nhóm trước khi đổi KEY.",
            reply_markup=make_join_keyboard(),
        )
        return

    with connect_db() as con:
        row = con.execute(
            "SELECT points FROM users WHERE user_id=?", (user_id,)
        ).fetchone()
        points = int(row["points"]) if row else 0
        if points < REQUIRED_POINTS:
            await reply_target.reply_text(
                f"❌ Bạn có {points}/5 điểm. Chưa đủ điểm để đổi KEY."
            )
            return
        locked = con.execute(
            "SELECT user_id FROM redeem_locks WHERE user_id=?", (user_id,)
        ).fetchone()
        if locked:
            await reply_target.reply_text("⏳ Yêu cầu đổi KEY đang được xử lý.")
            return
        con.execute(
            "INSERT INTO redeem_locks(user_id, started_at) VALUES (?, ?)",
            (user_id, now_text()),
        )

    try:
        # Generate first; deduct points only after the API returns a valid key.
        key = await asyncio.to_thread(call_key_api)

        with connect_db() as con:
            row = con.execute(
                "SELECT points FROM users WHERE user_id=?", (user_id,)
            ).fetchone()
            if not row or int(row["points"]) < REQUIRED_POINTS:
                raise RuntimeError("Điểm đã thay đổi trong lúc tạo KEY")
            con.execute(
                "UPDATE users SET points=points-? WHERE user_id=?",
                (REQUIRED_POINTS, user_id),
            )
            con.execute(
                "INSERT INTO key_logs(user_id, masked_key, created_at) VALUES (?, ?, ?)",
                (user_id, key[:4] + "xxxxx", now_text()),
            )
            con.execute(
                "INSERT INTO bot_logs(event, user_id, detail, created_at) VALUES (?, ?, ?, ?)",
                ("KEY_REDEEMED", user_id, f"masked_key={key[:4]}xxxxx; points_spent=5", now_text()),
            )
            con.execute("DELETE FROM redeem_locks WHERE user_id=?", (user_id,))

        await context.bot.send_message(
            chat_id=user_id,
            text=(
                "🎉 ĐỔI KEY THÀNH CÔNG!\n\n"
                f"🔑 KEY của bạn:\n<code>{key}</code>\n\n"
                "⚠️ Không chia sẻ KEY cho người khác."
            ),
            parse_mode="HTML",
        )

        # Publish only a masked username; never publish the actual key.
        try:
            await context.bot.send_message(
                chat_id=CHANNEL,
                text=(
                    "🎉 ĐỔI KEY THÀNH CÔNG\n"
                    f"User: {mask_user(user)}"
                ),
            )
        except Exception as exc:
            log.warning("Could not post success notice to channel: %s", exc)

        await reply_target.reply_text(
            f"✅ Đã tạo KEY và gửi vào tin nhắn riêng.\n"
            f"⭐ Điểm còn lại: {get_points(user_id)}"
        )

    except Exception as exc:
        with connect_db() as con:
            con.execute("DELETE FROM redeem_locks WHERE user_id=?", (user_id,))
        log.exception("Redeem failed")
        await reply_target.reply_text(
            "❌ Không đổi được KEY. Điểm của bạn chưa bị trừ.\n"
            f"Lỗi: {str(exc)[:250]}"
        )


async def redeem(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await require_membership(update, context):
        return
    await redeem_for_user(
        update.effective_user, context, update.effective_message
    )


async def admin_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        await update.effective_message.reply_text("⛔ Bạn không có quyền sử dụng lệnh này.")
        return
    with connect_db() as con:
        user_count = con.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        referral_count = con.execute("SELECT COUNT(*) FROM referrals").fetchone()[0]
        active_count = con.execute("SELECT COUNT(*) FROM referrals WHERE state='active'").fetchone()[0]
        redeemed_count = con.execute("SELECT COUNT(*) FROM key_logs").fetchone()[0]
    await update.effective_message.reply_text(
        "🛠 ADMIN BOT\n\n"
        f"👤 Người dùng: {user_count}\n"
        f"🔗 Lượt giới thiệu: {referral_count}\n"
        f"✅ Giới thiệu hợp lệ: {active_count}\n"
        f"🎁 KEY đã đổi: {redeemed_count}\n\n"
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
        await refresh_referred_user(context, user.id)
        await query.message.reply_text(
            "✅ Xác nhận bạn đã tham gia đủ 2 nhóm.",
            reply_markup=main_keyboard(),
        )
    elif query.data == "balance":
        if await require_membership(update, context):
            await query.message.reply_text(
                f"⭐ Điểm hiện tại: {get_points(user.id)}",
                reply_markup=main_keyboard(),
            )
    elif query.data == "myref":
        if await require_membership(update, context):
            me = await context.bot.get_me()
            link = referral_link(me.username, user.id)
            await query.message.reply_text(
                f"🔗 Link giới thiệu:\n<code>{link}</code>",
                parse_mode="HTML",
                reply_markup=main_keyboard(),
            )
    elif query.data == "redeem":
        if await require_membership(update, context):
            await redeem_for_user(user, context, query.message)
    elif query.data == "daily_link":
        if await require_membership(update, context):
            await daily_link(update, context)


async def chat_member_update(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Telegram sends these updates only when the bot is admin and
    allowed to receive chat_member updates.
    """
    cmu = update.chat_member
    if not cmu:
        return

    chat_username = (cmu.chat.username or "").lower()
    if chat_username not in ("qanhmodchannel", "zencheatschat"):
        return

    target_id = cmu.new_chat_member.user.id
    upsert_user(cmu.new_chat_member.user)
    # A referral's eligibility depends on membership in BOTH chats.
    await refresh_referred_user(context, target_id)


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
<p>Lịch sử giới thiệu, cộng/trừ điểm và đổi KEY. KEY đầy đủ không được lưu trong log.</p>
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
    """Run Telegram polling on its own asyncio loop/thread."""
    application = (
        Application.builder()
        .token(BOT_TOKEN)
        .post_init(post_init)
        .build()
    )

    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("balance", balance))
    application.add_handler(CommandHandler("myref", myref))
    application.add_handler(CommandHandler("redeem", redeem))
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

    # Render requires the web server to bind to 0.0.0.0 and its assigned PORT.
    # Keep Flask in the main process so the Render proxy can reliably reach it.
    host = "0.0.0.0"
    port = int(os.environ.get("PORT", str(WEB_PORT)))
    log.info("Flask web listening on %s:%s", host, port)
    web_app.run(host=host, port=port, debug=False, use_reloader=False, threaded=True)


if __name__ == "__main__":
    main()
