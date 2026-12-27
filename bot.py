#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
KEY BOT + ANTI-BYPASS + POINTS + CHECKIN + TAI XIU (ADMIN CONTROLLED) — Python 3.10+
Install:
    pip install "python-telegram-bot[job-queue]==21.10" requests flask
"""

import os
import asyncio
import hashlib
import hmac
import logging
import random
import re
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timezone
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import requests
from flask import Flask, Response, render_template_string, request
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatMemberStatus
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    ChatMemberHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# ======================== CẤU HÌNH ========================
BOT_TOKEN = os.getenv("BOT_TOKEN", "8619108310:AAFGiq48HDjmRCq_V6lDa2yQD14gCXgmJFg").strip()
KEY_API_BASE = os.getenv("KEY_API_BASE", "https://ptavqamod.x10.mx/admin.php").strip()
KEY_API_USER = os.getenv("KEY_API_USER", "Qanhno1DzTools").strip()
KEY_API_PASSWORD = os.getenv("KEY_API_PASSWORD", "A13Tools").strip()
KEY_DEVICE = os.getenv("KEY_DEVICE", "1").strip()
KEY_EXP = os.getenv("KEY_EXP", "3h").strip()
DB_PATH = os.getenv("DB_PATH", "referral_bot.sqlite3")
WEB_HOST = os.getenv("WEB_HOST", "0.0.0.0")
WEB_PORT = int(os.environ.get("PORT") or os.getenv("WEB_PORT", "5000"))
LOG_WEB_USER = os.getenv("LOG_WEB_USER", "admin").strip()
LOG_WEB_PASSWORD = os.getenv("LOG_WEB_PASSWORD", "datmkmanh").strip()
HMAC_SECRET = os.getenv("HMAC_SECRET", hashlib.sha256(BOT_TOKEN.encode()).hexdigest()).strip()
ADMIN_ID = int(os.getenv("ADMIN_ID", "8588555065"))

CHANNEL = os.getenv("CHANNEL", "@QanhModChannel").strip()
GROUP = os.getenv("GROUP", "@ZencheatsChat").strip()
TX_CHANNEL = os.getenv("TX_CHANNEL", CHANNEL).strip()
TX_DISCUSSION_CHAT_ID = int(os.getenv("TX_DISCUSSION_CHAT_ID", "0"))

HTTP_TIMEOUT = 20
LINK4M_API_URL = os.getenv("LINK4M_API_URL", "https://link4m.co/api-shorten/v2").strip()
LINK4M_API_KEY = os.getenv("LINK4M_API_KEY", "65c47d157fbdff4d79625e57").strip()
LINK4M_ALLOWED_DOMAINS = ("link4m.net", "link4m.com", "link4m.co", "link4m.org")
LINK4M_HOPS = max(1, min(2, int(os.getenv("LINK4M_HOPS", "1"))))

# Điểm, chống bypass & Tài Xỉu
DAILY_LINK_LIMIT = 4
LINK_REWARD_POINTS = 1.0      # 4 link = 4 điểm
KEY_COST_POINTS = 5.0         # 5 điểm = 1 key
CHECKIN_POINTS = 0.5          # Điểm danh = 0.5 điểm/ngày
MIN_BET_POINTS = 2.0          # Cược tối thiểu 2 điểm
TX_DURATION_SECONDS = 35      # 35s mỗi phiên
MIN_BYPASS_SECONDS = int(os.getenv("MIN_BYPASS_SECONDS", "25"))
LINK_TTL_SECONDS = int(os.getenv("LINK_TTL_SECONDS", "900"))

LOCAL_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
DICE_FACES = {1: "1️⃣", 2: "2️⃣", 3: "3️⃣", 4: "4️⃣", 5: "5️⃣", 6: "6️⃣"}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)
log = logging.getLogger("key-bot")

TX_ENABLED = True
ACTIVE_TX_LOCK = threading.Lock()
ACTIVE_TX_ROUND: dict | None = None


def is_admin(user_id: int) -> bool:
    return int(user_id) == int(ADMIN_ID)


def now_text() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def local_day() -> str:
    return datetime.now(LOCAL_TZ).date().isoformat()


def fmt_pts(val: float) -> str:
    return f"{val:.1f}".rstrip("0").rstrip(".") if val % 1 else str(int(val))


def connect_db() -> sqlite3.Connection:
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
                points REAL NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )
        """)
        cols = {r["name"] for r in con.execute("PRAGMA table_info(users)").fetchall()}
        if "points" not in cols:
            con.execute("ALTER TABLE users ADD COLUMN points REAL NOT NULL DEFAULT 0")

        con.execute("""
            CREATE TABLE IF NOT EXISTS checkins (
                user_id INTEGER NOT NULL,
                day TEXT NOT NULL,
                points REAL NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (user_id, day)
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
                sig TEXT NOT NULL DEFAULT '',
                short_url TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                created_ts INTEGER NOT NULL DEFAULT 0,
                min_claim_ts INTEGER NOT NULL DEFAULT 0,
                expires_ts INTEGER NOT NULL DEFAULT 0,
                completed_at TEXT,
                UNIQUE(user_id, day, slot)
            )
        """)
        link_cols = {r["name"] for r in con.execute("PRAGMA table_info(daily_link_rewards)").fetchall()}
        for col_name, col_def in (
            ("sig", "TEXT NOT NULL DEFAULT ''"),
            ("created_ts", "INTEGER NOT NULL DEFAULT 0"),
            ("min_claim_ts", "INTEGER NOT NULL DEFAULT 0"),
            ("expires_ts", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if col_name not in link_cols:
                con.execute(f"ALTER TABLE daily_link_rewards ADD COLUMN {col_name} {col_def}")

        con.execute("""
            CREATE TABLE IF NOT EXISTS tx_rounds (
                round_id INTEGER PRIMARY KEY AUTOINCREMENT,
                dice1 INTEGER,
                dice2 INTEGER,
                dice3 INTEGER,
                total INTEGER,
                result TEXT,
                channel_msg_id INTEGER,
                status TEXT NOT NULL DEFAULT 'open',
                created_at TEXT NOT NULL,
                settled_at TEXT
            )
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS tx_bets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                round_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                choice TEXT NOT NULL,
                amount REAL NOT NULL,
                payout REAL NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                UNIQUE(round_id, user_id)
            )
        """)
        con.execute(
            "UPDATE tx_rounds SET status='cancelled', settled_at=? WHERE status IN ('open', 'rolling')",
            (now_text(),),
        )


def sign_token(user_id: int, day: str, slot: int, token: str, expires_ts: int) -> str:
    msg = f"{user_id}:{day}:{slot}:{token}:{expires_ts}".encode()
    return hmac.new(HMAC_SECRET.encode(), msg, hashlib.sha256).hexdigest()[:24]


def upsert_user(user):
    if not user:
        return
    with connect_db() as con:
        con.execute("""
            INSERT INTO users(user_id, username, first_name, points, created_at)
            VALUES (?, ?, ?, 0, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                username=excluded.username,
                first_name=excluded.first_name
        """, (user.id, user.username or "", user.first_name or "", now_text()))


def get_points(user_id: int) -> float:
    with connect_db() as con:
        row = con.execute("SELECT points FROM users WHERE user_id=?", (user_id,)).fetchone()
    return float(row["points"]) if row else 0.0


def add_points(user_id: int, delta: float, reason: str = ""):
    with connect_db() as con:
        con.execute(
            "UPDATE users SET points = ROUND(points + ?, 4) WHERE user_id=?",
            (delta, user_id),
        )
        con.execute(
            "INSERT INTO bot_logs(event, user_id, detail, created_at) VALUES (?, ?, ?, ?)",
            ("POINTS", user_id, f"delta={delta:+.2f}; {reason}", now_text()),
        )


def audit(event: str, user_id=None, detail: str = ""):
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
        log.warning("Membership check failed for %s in %s: %s", user_id, chat_id, exc)
        return False


async def joined_both(context, user_id):
    return await is_member(context, user_id, CHANNEL) and await is_member(context, user_id, GROUP)


def make_join_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📢 Tham gia kênh", url=f"https://t.me/{CHANNEL.lstrip('@')}")],
        [InlineKeyboardButton("👥 Tham gia nhóm", url=f"https://t.me/{GROUP.lstrip('@')}")],
        [InlineKeyboardButton("✅ XÁC MINH NGAY", callback_data="verify_join")],
    ])


def main_keyboard(remaining=None, user_id=None):
    label = (
        f"🔑 Vượt link (+1đ, còn {remaining}/{DAILY_LINK_LIMIT})"
        if remaining is not None
        else "🔑 Vượt link nhận điểm"
    )
    rows = [
        [InlineKeyboardButton(label, callback_data="daily_link")],
        [
            InlineKeyboardButton("📅 Điểm danh (+0.5đ)", callback_data="checkin"),
            InlineKeyboardButton("🎁 Đổi KEY (5đ)", callback_data="redeem_key"),
        ],
        [InlineKeyboardButton("💰 Số dư", callback_data="balance")],
    ]
    if user_id and is_admin(user_id):
        rows.append([
            InlineKeyboardButton("🎲 Mở phiên TX", callback_data="start_tx"),
            InlineKeyboardButton("➕ Cộng điểm", callback_data="admin_addpoint"),
        ])
    return InlineKeyboardMarkup(rows)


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


def link4m_shorten(destination_url: str) -> str:
    if not LINK4M_API_KEY:
        raise RuntimeError("Chưa cấu hình LINK4M_API_KEY")
    resp = requests.get(
        LINK4M_API_URL,
        params={"api": LINK4M_API_KEY, "url": destination_url},
        timeout=HTTP_TIMEOUT,
        headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json, text/plain, */*"},
    )
    resp.raise_for_status()
    data = resp.json()
    if data.get("status") != "success":
        raise RuntimeError(str(data.get("message") or data.get("error") or "Link4M từ chối tạo link")[:180])
    short_url = str(data.get("shortenedUrl") or data.get("short_url") or "").replace("\\/", "/").strip()
    parsed = urlparse(short_url)
    host = (parsed.netloc or "").lower()
    if parsed.scheme not in ("http", "https") or not any(
        host == d or host.endswith(f".{d}") for d in LINK4M_ALLOWED_DOMAINS
    ):
        raise RuntimeError("Link4M trả về URL không hợp lệ")
    return short_url


def get_or_create_daily_link(user_id: int, bot_username: str):
    day = local_day()
    now_ts = int(time.time())
    with connect_db() as con:
        done_count = int(con.execute(
            "SELECT COUNT(*) FROM daily_link_rewards WHERE user_id=? AND day=? AND status='done'",
            (user_id, day),
        ).fetchone()[0])
        if done_count >= DAILY_LINK_LIMIT:
            return None, "limit_reached", 0

        existing = con.execute(
            """
            SELECT slot, short_url, status, expires_ts FROM daily_link_rewards
            WHERE user_id=? AND day=? AND status IN ('pending', 'processing', 'creating')
            ORDER BY slot ASC LIMIT 1
            """,
            (user_id, day),
        ).fetchone()
        if existing and existing["status"] == "pending" and existing["short_url"]:
            if int(existing["expires_ts"] or 0) > now_ts:
                return existing["short_url"], "pending", max(0, DAILY_LINK_LIMIT - done_count)
            con.execute(
                "DELETE FROM daily_link_rewards WHERE user_id=? AND day=? AND slot=? AND status='pending'",
                (user_id, day, existing["slot"]),
            )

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

        token = secrets.token_urlsafe(16)
        expires_ts = now_ts + LINK_TTL_SECONDS
        min_claim_ts = now_ts + MIN_BYPASS_SECONDS
        sig = sign_token(user_id, day, next_slot, token, expires_ts)

        con.execute(
            """
            INSERT INTO daily_link_rewards(
                user_id, day, slot, token, sig, status, created_at, created_ts, min_claim_ts, expires_ts
            ) VALUES (?, ?, ?, ?, ?, 'creating', ?, ?, ?, ?)
            """,
            (user_id, day, next_slot, token, sig, now_text(), now_ts, min_claim_ts, expires_ts),
        )

    deep_link = f"https://t.me/{bot_username}?start=reddem_{token}_{sig}"
    try:
        current_url = deep_link
        for _ in range(LINK4M_HOPS):
            current_url = link4m_shorten(current_url)
        with connect_db() as con:
            con.execute(
                "UPDATE daily_link_rewards SET short_url=?, status='pending' WHERE user_id=? AND day=? AND token=?",
                (current_url, user_id, day, token),
            )
        return current_url, "pending", max(0, DAILY_LINK_LIMIT - done_count)
    except Exception:
        with connect_db() as con:
            con.execute(
                "DELETE FROM daily_link_rewards WHERE user_id=? AND day=? AND token=? AND status='creating'",
                (user_id, day, token),
            )
        raise


def call_key_api() -> str:
    if not KEY_API_PASSWORD:
        raise RuntimeError("Thiếu KEY_API_PASSWORD")

    resp = requests.get(
        KEY_API_BASE,
        params={
            "action": "createkey",
            "thietbi": KEY_DEVICE,
            "exp": KEY_EXP,
            "user": KEY_API_USER,
            "password": KEY_API_PASSWORD,
        },
        timeout=HTTP_TIMEOUT,
        headers={"User-Agent": "ReferralKeyBot/2.0"},
    )
    resp.raise_for_status()
    body = resp.text.strip()
    lower = body.lower()

    if any(k in lower for k in ("het ma", "hết mã", "out of stock", "no key", "limit", "error", "<html", "<!doctype")):
        raise RuntimeError(f"API từ chối / hết mã: {body[:100]}")

    candidate = body.strip().strip('"').strip("'")
    if candidate.startswith("{") or candidate.startswith("["):
        raise RuntimeError("API trả về JSON không hợp lệ")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{4,120}", candidate):
        raise RuntimeError("Không nhận diện được KEY hợp lệ")
    return candidate


async def redeem_key_for_user(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    upsert_user(user)
    if not await joined_both(context, user.id):
        await update.effective_message.reply_text(
            "Bạn cần tham gia đủ 2 nhóm trước khi đổi KEY.",
            reply_markup=make_join_keyboard(),
        )
        return

    with connect_db() as con:
        row = con.execute("SELECT points FROM users WHERE user_id=?", (user.id,)).fetchone()
        pts = float(row["points"]) if row else 0.0
        if pts < KEY_COST_POINTS:
            await update.effective_message.reply_text(
                f"❌ Bạn cần <b>{fmt_pts(KEY_COST_POINTS)} điểm</b> để đổi KEY (hiện có <b>{fmt_pts(pts)} điểm</b>).",
                parse_mode="HTML",
            )
            return
        cur = con.execute(
            "UPDATE users SET points = ROUND(points - ?, 4) WHERE user_id=? AND points >= ?",
            (KEY_COST_POINTS, user.id, KEY_COST_POINTS),
        )
        if cur.rowcount != 1:
            await update.effective_message.reply_text("❌ Không đủ điểm để đổi KEY.")
            return

    try:
        key = await asyncio.to_thread(call_key_api)
    except Exception as exc:
        add_points(user.id, KEY_COST_POINTS, f"refund_no_key:{str(exc)[:80]}")
        audit("KEY_OUT_OF_STOCK", user.id, str(exc))
        await update.effective_message.reply_text(
            f"🚫 <b>Hiện hết mã hoặc API KEY đang lỗi</b>, hệ thống đã hoàn lại <b>{fmt_pts(KEY_COST_POINTS)} điểm</b>.\n"
            f"Lý do: <code>{str(exc)[:140]}</code>",
            parse_mode="HTML",
        )
        return

    with connect_db() as con:
        con.execute(
            "INSERT INTO key_logs(user_id, masked_key, created_at) VALUES (?, ?, ?)",
            (user.id, key[:4] + "xxxxx", now_text()),
        )
        con.execute(
            "INSERT INTO bot_logs(event, user_id, detail, created_at) VALUES (?, ?, ?, ?)",
            ("REDEEM_KEY", user.id, f"cost={KEY_COST_POINTS}; masked={key[:4]}xxxxx", now_text()),
        )

    await update.effective_message.reply_text(
        f"🎉 Đổi KEY thành công (-{fmt_pts(KEY_COST_POINTS)} điểm)\n"
        f"🔑 KEY: <code>{key}</code>",
        parse_mode="HTML",
    )


async def checkin_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    upsert_user(user)
    if not await joined_both(context, user.id):
        await update.effective_message.reply_text(
            "Bạn cần tham gia đủ 2 nhóm trước khi điểm danh.",
            reply_markup=make_join_keyboard(),
        )
        return

    day = local_day()
    with connect_db() as con:
        exists = con.execute(
            "SELECT 1 FROM checkins WHERE user_id=? AND day=?", (user.id, day)
        ).fetchone()
        if exists:
            await update.effective_message.reply_text("⚠️ Hôm nay bạn đã điểm danh rồi.")
            return
        con.execute(
            "INSERT INTO checkins(user_id, day, points, created_at) VALUES (?, ?, ?, ?)",
            (user.id, day, CHECKIN_POINTS, now_text()),
        )
    add_points(user.id, CHECKIN_POINTS, f"checkin_{day}")
    pts = get_points(user.id)
    await update.effective_message.reply_text(
        f"✅ Điểm danh thành công! Bạn nhận <b>+{fmt_pts(CHECKIN_POINTS)} điểm</b>.\n"
        f"💰 Số dư hiện tại: <b>{fmt_pts(pts)} điểm</b>.",
        parse_mode="HTML",
    )


async def daily_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    upsert_user(user)
    if not await joined_both(context, user.id):
        await update.effective_message.reply_text(
            "Bạn cần tham gia đủ 2 nhóm trước khi vượt link.",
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
                f"✅ Hôm nay bạn đã đủ {DAILY_LINK_LIMIT}/{DAILY_LINK_LIMIT} lượt vượt link (4 điểm).",
                reply_markup=main_keyboard(0, user.id),
            )
            return
        done_count = DAILY_LINK_LIMIT - remaining
        await update.effective_message.reply_text(
            f"🔑 <b>LINK VƯỢT NHẬN ĐIỂM</b> (Lượt {done_count + 1}/{DAILY_LINK_LIMIT} • +{fmt_pts(LINK_REWARD_POINTS)}đ)\n\n"
            f"{short_url}\n\n"
            f"⏱️ Anti-bypass: cần vượt tối thiểu {MIN_BYPASS_SECONDS}s và quay lại trước khi hết hạn.",
            parse_mode="HTML",
            disable_web_page_preview=True,
            reply_markup=main_keyboard(remaining, user.id),
        )
    except Exception as exc:
        await update.effective_message.reply_text(f"❌ Không tạo được link: {str(exc)[:180]}")


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    upsert_user(user)

    if context.args:
        m = re.fullmatch(r"reddem_([A-Za-z0-9_-]{12,80})_([0-9a-f]{24})", context.args[0])
        if not m:
            await update.effective_message.reply_text("🚫 Link không hợp lệ hoặc bị sửa đổi (anti-bypass).")
            return
        token, sig = m.group(1), m.group(2)
        now_ts = int(time.time())
        today = local_day()

        with connect_db() as con:
            row = con.execute(
                """
                SELECT id, user_id, day, slot, sig, status, min_claim_ts, expires_ts
                FROM daily_link_rewards WHERE token=?
                """,
                (token,),
            ).fetchone()
            if (
                not row
                or int(row["user_id"]) != user.id
                or row["day"] != today
                or not hmac.compare_digest(row["sig"] or "", sig)
            ):
                audit("BYPASS_BLOCKED", user.id, f"token={token[:10]}")
                await update.effective_message.reply_text("🚫 Phát hiện bypass / sai chữ ký hoặc không đúng tài khoản.")
                return

            if row["status"] == "done":
                await update.effective_message.reply_text("⚠️ Link này đã được nhận điểm rồi.")
                return
            if now_ts > int(row["expires_ts"] or 0):
                await update.effective_message.reply_text("⏰ Link đã hết hạn, hãy tạo link mới.")
                return
            if now_ts < int(row["min_claim_ts"] or 0):
                wait_s = int(row["min_claim_ts"]) - now_ts
                audit("FAST_BYPASS_BLOCKED", user.id, f"wait={wait_s}s")
                await update.effective_message.reply_text(
                    f"🚫 <b>Anti-bypass:</b> Bạn quay lại quá nhanh ({wait_s}s). Hãy vượt link thật và thử lại.",
                    parse_mode="HTML",
                )
                return

            cur = con.execute(
                "UPDATE daily_link_rewards SET status='done', completed_at=? WHERE id=? AND status='pending'",
                (now_text(), row["id"]),
            )
            if cur.rowcount != 1:
                await update.effective_message.reply_text("⏳ Link đang được xử lý.")
                return

        add_points(user.id, LINK_REWARD_POINTS, f"link_day={today}_slot={row['slot']}")
        done_now, _ = get_daily_usage(user.id, today)
        rem = max(0, DAILY_LINK_LIMIT - done_now)
        pts = get_points(user.id)
        await update.effective_message.reply_text(
            f"✅ Vượt link hợp lệ! Bạn nhận <b>+{fmt_pts(LINK_REWARD_POINTS)} điểm</b> ({done_now}/{DAILY_LINK_LIMIT} hôm nay).\n"
            f"💰 Số dư: <b>{fmt_pts(pts)} điểm</b> (cần {fmt_pts(KEY_COST_POINTS)} điểm để đổi KEY).",
            parse_mode="HTML",
            reply_markup=main_keyboard(rem, user.id),
        )
        return

    done_now, _ = get_daily_usage(user.id, local_day())
    pts = get_points(user.id)
    await update.effective_message.reply_text(
        "🔐 <b>BOT ĐIỂM & KEY</b>\n\n"
        f"• 4 link/ngày = <b>4 điểm</b> (hôm nay: {done_now}/{DAILY_LINK_LIMIT})\n"
        f"• Điểm danh/ngày = <b>0.5 điểm</b>\n"
        f"• Đổi KEY = <b>5 điểm</b> (hết mã sẽ hoàn điểm, không phát KEY)\n"
        f"• Tài Xỉu: cược tối thiểu <b>2 điểm</b>, 35s/phiên\n"
        f"• Số dư của bạn: <b>{fmt_pts(pts)} điểm</b>",
        parse_mode="HTML",
        reply_markup=main_keyboard(max(0, DAILY_LINK_LIMIT - done_now), user.id),
    )


# ======================== ADMIN COMMANDS ========================
async def tx_on_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global TX_ENABLED
    if not is_admin(update.effective_user.id):
        await update.effective_message.reply_text("⛔ Chỉ admin mới được bật Tài Xỉu.")
        return
    TX_ENABLED = True
    await update.effective_message.reply_text("✅ Đã <b>BẬT</b> minigame Tài Xỉu.", parse_mode="HTML")


async def tx_off_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global TX_ENABLED, ACTIVE_TX_ROUND
    if not is_admin(update.effective_user.id):
        await update.effective_message.reply_text("⛔ Chỉ admin mới được tắt Tài Xỉu.")
        return
    TX_ENABLED = False
    with ACTIVE_TX_LOCK:
        ACTIVE_TX_ROUND = None
    with connect_db() as con:
        con.execute(
            "UPDATE tx_rounds SET status='cancelled', settled_at=? WHERE status IN ('open', 'rolling')",
            (now_text(),),
        )
    await update.effective_message.reply_text("🛑 Đã <b>TẮT</b> minigame Tài Xỉu.", parse_mode="HTML")


async def reset_tx_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global ACTIVE_TX_ROUND
    if not is_admin(update.effective_user.id):
        await update.effective_message.reply_text("⛔ Chỉ admin mới được reset phiên.")
        return
    with ACTIVE_TX_LOCK:
        ACTIVE_TX_ROUND = None
    with connect_db() as con:
        con.execute(
            "UPDATE tx_rounds SET status='cancelled', settled_at=? WHERE status IN ('open', 'rolling')",
            (now_text(),),
        )
    await update.effective_message.reply_text("♻️ Đã reset trạng thái phiên Tài Xỉu.")


async def add_point_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.effective_message.reply_text("⛔ Chỉ admin mới được cộng điểm.")
        return

    msg = update.effective_message
    try:
        if msg.reply_to_message and len(context.args) == 1:
            target_user = msg.reply_to_message.from_user
            upsert_user(target_user)
            target_id = target_user.id
            amount = float(context.args[0])
        elif len(context.args) == 2:
            target_id = int(context.args[0])
            amount = float(context.args[1])
        else:
            await msg.reply_text(
                "Cú pháp:\n• <code>/addpoint &lt;user_id&gt; &lt;số điểm&gt;</code>\n• Reply tin nhắn: <code>/addpoint &lt;số điểm&gt;</code>",
                parse_mode="HTML",
            )
            return
    except ValueError:
        await msg.reply_text("❌ User ID hoặc số điểm không hợp lệ.")
        return

    with connect_db() as con:
        if not con.execute("SELECT 1 FROM users WHERE user_id=?", (target_id,)).fetchone():
            con.execute(
                "INSERT INTO users(user_id, username, first_name, points, created_at) VALUES (?, '', '', 0, ?)",
                (target_id, now_text()),
            )
    add_points(target_id, amount, f"admin_by_{update.effective_user.id}")
    new_pts = get_points(target_id)
    await msg.reply_text(
        f"✅ Đã cập nhật <b>{amount:+.2f} điểm</b> cho <code>{target_id}</code>.\n"
        f"💰 Số dư mới: <b>{fmt_pts(new_pts)} điểm</b>.",
        parse_mode="HTML",
    )


# ======================== MINIGAME TÀI XỈU ========================
def get_cau_history(limit: int = 12) -> str:
    with connect_db() as con:
        rows = con.execute(
            "SELECT result FROM tx_rounds WHERE status='settled' AND result IS NOT NULL ORDER BY round_id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    chars = ["T" if r["result"] == "TAI" else "X" for r in reversed(rows)]
    return "".join(chars) if chars else "Chưa có"


async def _roll_one_dice(bot, chat_id: str | int, idx: int) -> int:
    for attempt in range(1, 4):
        try:
            msg = await bot.send_dice(chat_id=chat_id, emoji="🎲")
            if msg and msg.dice and msg.dice.value:
                return int(msg.dice.value)
        except Exception as exc:
            log.warning("Dice #%s attempt %s failed on %s: %s", idx, attempt, chat_id, exc)
            await asyncio.sleep(1.5)
    val = random.randint(1, 6)
    log.warning("Dice #%s fallback random=%s on %s", idx, val, chat_id)
    return val


async def start_tx_round(bot, chat_id: str | int):
    global ACTIVE_TX_ROUND
    if not TX_ENABLED:
        return None, "disabled"

    with ACTIVE_TX_LOCK:
        if ACTIVE_TX_ROUND is not None:
            return None, "active"
        with connect_db() as con:
            cur = con.execute(
                "INSERT INTO tx_rounds(status, created_at) VALUES ('open', ?)",
                (now_text(),),
            )
            round_id = cur.lastrowid
        ACTIVE_TX_ROUND = {"round_id": round_id, "chat_id": chat_id}

    cau = get_cau_history(12)
    try:
        msg = await bot.send_message(
            chat_id=chat_id,
            text=(
                f"Phiên {round_id:04d}\n"
                f"Cầu: {cau}\n"
                f"⏱️ Thời gian cược: {TX_DURATION_SECONDS}s (Tối thiểu {fmt_pts(MIN_BET_POINTS)} điểm)\n"
                f"Gõ dưới bình luận: <code>Tai &lt;số điểm&gt;</code> hoặc <code>Xiu &lt;số điểm&gt;</code>"
            ),
            parse_mode="HTML",
        )
    except Exception as exc:
        with ACTIVE_TX_LOCK:
            if ACTIVE_TX_ROUND and ACTIVE_TX_ROUND["round_id"] == round_id:
                ACTIVE_TX_ROUND = None
        with connect_db() as con:
            con.execute(
                "UPDATE tx_rounds SET status='failed', settled_at=? WHERE round_id=?",
                (now_text(), round_id),
            )
        log.exception("Failed to post TX round %s to %s", round_id, chat_id)
        raise RuntimeError(f"Gửi tin lên kênh {chat_id} lỗi: {exc}") from exc

    with connect_db() as con:
        con.execute("UPDATE tx_rounds SET channel_msg_id=? WHERE round_id=?", (msg.message_id, round_id))

    asyncio.create_task(settle_tx_round_after_delay(bot, round_id, chat_id, delay=TX_DURATION_SECONDS))
    return round_id, "ok"


async def settle_tx_round_after_delay(bot, round_id: int, chat_id: str | int, delay: int = TX_DURATION_SECONDS):
    global ACTIVE_TX_ROUND
    try:
        if delay > 0:
            await asyncio.sleep(delay)
    finally:
        with ACTIVE_TX_LOCK:
            if ACTIVE_TX_ROUND and ACTIVE_TX_ROUND.get("round_id") == round_id:
                ACTIVE_TX_ROUND = None

    with connect_db() as con:
        row = con.execute("SELECT status FROM tx_rounds WHERE round_id=?", (round_id,)).fetchone()
        if not row or row["status"] == "cancelled":
            return
        con.execute("UPDATE tx_rounds SET status='rolling' WHERE round_id=?", (round_id,))

    d1 = await _roll_one_dice(bot, chat_id, 1)
    await asyncio.sleep(3.2)
    d2 = await _roll_one_dice(bot, chat_id, 2)
    await asyncio.sleep(3.2)
    d3 = await _roll_one_dice(bot, chat_id, 3)
    await asyncio.sleep(2.0)

    total = d1 + d2 + d3
    result = "TAI" if total >= 11 else "XIU"
    result_vi = "TÀI" if result == "TAI" else "XỈU"

    winners = []
    with connect_db() as con:
        con.execute(
            """
            UPDATE tx_rounds
            SET dice1=?, dice2=?, dice3=?, total=?, result=?, status='settled', settled_at=?
            WHERE round_id=?
            """,
            (d1, d2, d3, total, result, now_text(), round_id),
        )
        bets = con.execute(
            "SELECT id, user_id, choice, amount FROM tx_bets WHERE round_id=? AND status='pending'",
            (round_id,),
        ).fetchall()
        for b in bets:
            if b["choice"] == result:
                payout = round(float(b["amount"]) * 1.95, 2)
                con.execute("UPDATE tx_bets SET status='won', payout=? WHERE id=?", (payout, b["id"]))
                con.execute("UPDATE users SET points = ROUND(points + ?, 4) WHERE user_id=?", (payout, b["user_id"]))
                winners.append((b["user_id"], payout))
            else:
                con.execute("UPDATE tx_bets SET status='lost' WHERE id=?", (b["id"],))

    faces = f"{DICE_FACES[d1]} {DICE_FACES[d2]} {DICE_FACES[d3]}"
    win_text = (
        "🏆 Trúng giải: " + ", ".join(f"<code>{uid}</code> (+{fmt_pts(p)}đ)" for uid, p in winners)
        if winners
        else "😢 Không có người thắng phiên này."
    )
    text = (
        f"🎲 <b>KẾT QUẢ PHIÊN {round_id:04d}</b>\n"
        f"{faces} = <b>{total}</b> → <b>{result_vi}</b>\n"
        f"Cầu: {get_cau_history(12)}\n"
        f"{win_text}"
    )
    try:
        await bot.send_message(chat_id=chat_id, text=text, parse_mode="HTML")
    except Exception as exc:
        log.exception("Failed to send TX result for round %s: %s", round_id, exc)
        try:
            await bot.send_message(chat_id=ADMIN_ID, text=f"⚠️ Lỗi gửi kết quả phiên {round_id:04d}: {exc}")
        except Exception:
            pass


async def roll_now_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global ACTIVE_TX_ROUND
    if not is_admin(update.effective_user.id):
        await update.effective_message.reply_text("⛔ Chỉ admin mới được tung ngay.")
        return
    with ACTIVE_TX_LOCK:
        active = dict(ACTIVE_TX_ROUND) if ACTIVE_TX_ROUND else None
        ACTIVE_TX_ROUND = None
    if not active:
        await update.effective_message.reply_text("⚠️ Không có phiên nào đang mở.")
        return
    asyncio.create_task(settle_tx_round_after_delay(context.bot, active["round_id"], active["chat_id"], delay=0))
    await update.effective_message.reply_text(f"🎲 Đang tung 3 xúc xắc phiên {active['round_id']:04d}...")


async def handle_tx_comment(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not TX_ENABLED:
        return
    msg = update.effective_message
    user = update.effective_user
    if not msg or not msg.text or not user or user.is_bot:
        return
    if TX_DISCUSSION_CHAT_ID and msg.chat_id != TX_DISCUSSION_CHAT_ID:
        return

    m = re.fullmatch(r"\s*(tai|xiu)\s+([0-9]+(?:\.[0-9]+)?)\s*", msg.text, re.IGNORECASE)
    if not m:
        return

    choice = "TAI" if m.group(1).lower() == "tai" else "XIU"
    amount = float(m.group(2))
    if amount < MIN_BET_POINTS:
        await msg.reply_text(f"❌ Cược tối thiểu {fmt_pts(MIN_BET_POINTS)} điểm.")
        return

    with ACTIVE_TX_LOCK:
        active = dict(ACTIVE_TX_ROUND) if ACTIVE_TX_ROUND else None
    if not active:
        await msg.reply_text("⚠️ Hiện không có phiên Tài Xỉu nào đang mở.")
        return

    round_id = active["round_id"]
    upsert_user(user)

    with connect_db() as con:
        if con.execute("SELECT 1 FROM tx_bets WHERE round_id=? AND user_id=?", (round_id, user.id)).fetchone():
            await msg.reply_text("⚠️ Bạn đã cược phiên này rồi.")
            return
        cur = con.execute(
            "UPDATE users SET points = ROUND(points - ?, 4) WHERE user_id=? AND points >= ?",
            (amount, user.id, amount),
        )
        if cur.rowcount != 1:
            await msg.reply_text("❌ Không đủ điểm để cược.")
            return
        con.execute(
            "INSERT INTO tx_bets(round_id, user_id, choice, amount, created_at) VALUES (?, ?, ?, ?, ?)",
            (round_id, user.id, choice, amount, now_text()),
        )

    await msg.reply_text(
        f"✅ Đã nhận cược phiên {round_id:04d}: <b>{choice}</b> <b>{fmt_pts(amount)} điểm</b>.",
        parse_mode="HTML",
    )


async def tx_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.effective_message.reply_text("⛔ Chỉ admin mới được mở phiên Tài Xỉu.")
        return
    try:
        rid, state = await start_tx_round(context.bot, TX_CHANNEL)
        if state == "disabled":
            await update.effective_message.reply_text("🛑 Tài Xỉu đang tắt. Dùng /txon để bật.")
        elif state == "active":
            await update.effective_message.reply_text("⚠️ Đang có phiên chạy.")
        else:
            await update.effective_message.reply_text(f"✅ Đã mở phiên {rid:04d} trên {TX_CHANNEL}.")
    except Exception as exc:
        await update.effective_message.reply_text(f"❌ Lỗi đăng kênh {TX_CHANNEL}: {exc}")


async def callbacks(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    user = query.from_user
    upsert_user(user)

    if query.data == "verify_join":
        if not await joined_both(context, user.id):
            await query.message.reply_text("❌ Bạn chưa tham gia đủ 2 nhóm.", reply_markup=make_join_keyboard())
            return
        done_now, _ = get_daily_usage(user.id, local_day())
        await query.message.reply_text(
            "✅ Đã xác minh tham gia đủ 2 nhóm.",
            reply_markup=main_keyboard(max(0, DAILY_LINK_LIMIT - done_now), user.id),
        )
    elif query.data == "daily_link":
        await daily_link(update, context)
    elif query.data == "checkin":
        await checkin_cmd(update, context)
    elif query.data == "redeem_key":
        await redeem_key_for_user(update, context)
    elif query.data == "balance":
        pts = get_points(user.id)
        await query.message.reply_text(f"💰 Số dư của bạn: <b>{fmt_pts(pts)} điểm</b>.", parse_mode="HTML")
    elif query.data == "admin_addpoint":
        if not is_admin(user.id):
            await query.message.reply_text("⛔ Chỉ admin mới được cộng điểm.")
            return
        await query.message.reply_text(
            "➕ <b>CỘNG / TRỪ ĐIỂM (ADMIN)</b>\n\n"
            "• Theo ID: <code>/addpoint &lt;user_id&gt; &lt;số điểm&gt;</code>\n"
            "• Reply tin nhắn: <code>/addpoint &lt;số điểm&gt;</code>",
            parse_mode="HTML",
        )
    elif query.data == "start_tx":
        if not is_admin(user.id):
            await query.message.reply_text("⛔ Chỉ admin mới được mở phiên Tài Xỉu.")
            return
        try:
            rid, state = await start_tx_round(context.bot, TX_CHANNEL)
            if state == "disabled":
                await query.message.reply_text("🛑 Tài Xỉu đang tắt. Dùng /txon để bật.")
            elif state == "active":
                await query.message.reply_text("⚠️ Đang có phiên chạy.")
            else:
                await query.message.reply_text(f"✅ Đã mở phiên {rid:04d}.")
        except Exception as exc:
            await query.message.reply_text(f"❌ Lỗi đăng kênh {TX_CHANNEL}: {exc}")


async def chat_member_update(update: Update, context: ContextTypes.DEFAULT_TYPE):
    cmu = update.chat_member
    if cmu:
        upsert_user(cmu.new_chat_member.user)


# ======================== FLASK WEB / LOG VIEWER ========================
web_app = Flask(__name__)

LOG_HTML = """<!doctype html><html lang="vi"><head><meta charset="utf-8"><title>Bot logs</title>
<style>body{margin:0;padding:22px;background:#080d18;color:#eaf0ff;font-family:Arial}
table{width:100%;border-collapse:collapse}th,td{padding:10px;border-bottom:1px solid #26344d;font-size:13px}</style></head>
<body><h2>📋 LOG BOT</h2><table><thead><tr><th>UTC</th><th>Event</th><th>User</th><th>Detail</th></tr></thead><tbody>
{% for r in rows %}<tr><td>{{r.created_at}}</td><td>{{r.event}}</td><td>{{r.user_id or '-'}}</td><td>{{r.detail}}</td></tr>{% endfor %}
</tbody></table></body></html>"""


def log_auth_required():
    auth = request.authorization
    return bool(auth and auth.username == LOG_WEB_USER and hmac.compare_digest(auth.password or "", LOG_WEB_PASSWORD))


@web_app.get("/")
def index():
    return Response("OK", status=200)


@web_app.get("/healthz")
def healthz():
    return Response("ok", status=200)


@web_app.get("/logbotgetkey")
def log_bot_get_key():
    if not LOG_WEB_PASSWORD:
        return Response("Chưa cấu hình mật khẩu", status=503)
    if not log_auth_required():
        return Response("Auth required", 401, {"WWW-Authenticate": 'Basic realm="Bot logs"'})
    with connect_db() as con:
        rows = con.execute("SELECT event,user_id,detail,created_at FROM bot_logs ORDER BY id DESC LIMIT 150").fetchall()
    return render_template_string(LOG_HTML, rows=rows)


async def telegram_worker():
    application = Application.builder().token(BOT_TOKEN).build()

    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("checkin", checkin_cmd))
    application.add_handler(CommandHandler("key", redeem_key_for_user))
    application.add_handler(CommandHandler("tx", tx_command))
    application.add_handler(CommandHandler("txon", tx_on_command))
    application.add_handler(CommandHandler("txoff", tx_off_command))
    application.add_handler(CommandHandler("resettx", reset_tx_command))
    application.add_handler(CommandHandler("rollnow", roll_now_command))
    application.add_handler(CommandHandler("addpoint", add_point_command))
    application.add_handler(CallbackQueryHandler(callbacks))
    application.add_handler(ChatMemberHandler(chat_member_update, ChatMemberHandler.CHAT_MEMBER))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_tx_comment))

    await application.initialize()
    await application.start()
    await application.updater.start_polling(
        allowed_updates=["message", "callback_query", "chat_member"],
        drop_pending_updates=False,
    )
    log.info("Telegram polling started")
    try:
        await asyncio.Event().wait()
    finally:
        if application.updater.running:
            await application.updater.stop()
        if application.running:
            await application.stop()
        await application.shutdown()


def start_telegram_thread():
    threading.Thread(target=lambda: asyncio.run(telegram_worker()), daemon=True).start()


def main():
    init_db()
    if BOT_TOKEN:
        start_telegram_thread()
    web_app.run(host=WEB_HOST, port=WEB_PORT, debug=False, use_reloader=False, threaded=True)


if __name__ == "__main__":
    main()
