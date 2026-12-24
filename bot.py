#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""LC79 Web Control Panel - Flask wrapper around the original bot engine."""
import os, threading, queue, time, secrets
from functools import wraps
from flask import Flask, request, redirect, url_for, session, jsonify, render_template_string, flash
# Engine được nhúng trực tiếp bên dưới; không cần file lc79_core.py riêng.
import types
engine = types.ModuleType('lc79_core')
exec(compile(r'''\
#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
BOT TÀI XỈU v2
==============
  python bot_taixiu_v2.py            đánh thật bằng tài khoản
  python bot_taixiu_v2.py --paper    chạy thử: đọc phiên thật, dùng vốn ảo, KHÔNG đặt cược

Nói thẳng: kết quả mỗi phiên là ngẫu nhiên, độc lập với các phiên trước, nên không có
"cầu" nào nâng được tỉ lệ thắng (có luật bão / phí thì kỳ vọng còn dưới 50%).
Bot chỉ lo những việc làm được thật:
  1) chỉ đánh khi có phiên mới, mỗi phiên tối đa 1 lệnh
  2) giữ vốn: cược phẳng theo % vốn, không gấp thếp, có chốt lãi / dừng lỗ / giới hạn số lệnh
  3) lấy số dư thật làm chuẩn, không tin vào số tự cộng trừ
"""
import base64
import hashlib
import json
import math
import ssl
import sys
import time
import threading
from urllib.parse import urlencode

try:
    import requests
    import websocket
except ImportError:  # vẫn import được file này để test mà không cần cài thư viện
    requests = websocket = None

# ==========================================
# CẤU HÌNH
# ==========================================
LOGIN_URL    = "https://apifo88daigia.tele68.com/api"
LOBBY_URL    = "https://wlb.tele68.com/v1/lobby/auth/login"
ACCOUNT_URL  = "https://athirdparty.tele68.com/v1/via/account"
SESSIONS_URL = "https://wtx.tele68.com/v1/tx/sessions"
WS_URL       = "wss://wtx.tele68.com/tx/?EIO=4&transport=websocket"

HEADERS_HTTP = {
    "Content-Type": "application/json",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "application/json, text/plain, */*",
}
HEADERS_WS = {
    "Host": "wtx.tele68.com",
    "Origin": "https://lc79c.vin",
    "Pragma": "no-cache",
    "Cache-Control": "no-cache",
    "Sec-WebSocket-Version": "13",
    "Sec-WebSocket-Extensions": "permessage-deflate",
    "Accept": "*/*",
    "Accept-Language": "vi-VN,vi;q=0.9",
    "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.5 Mobile/15E148 Safari/604.1",
    "Accept-Encoding": "gzip, deflate, br, zstd",
}
VERIFY_SSL_WS = False   # giữ như bản cũ; đặt True nếu máy bạn kết nối WS bình thường
DEBUG_WS      = False
STOP_EVENT = threading.Event()  # fallback cho CLI
LOG_CALLBACK = print
LOG_LOCAL = threading.local()   # True = in toàn bộ gói tin server trả về sau khi đặt cược

# --- Nhịp đánh ---
POLL_SEC        = 2     # quét lịch sử phiên mỗi 2 giây
BET_DELAY_SEC   = 15    # phiên mới xuất hiện -> đợi 15s rồi mới đặt (đổi số này nếu muốn)
SETTLE_WAIT_SEC = 3     # có kết quả -> đợi tiền về rồi mới đọc số dư thật

# --- Quản lý vốn ---
MIN_BET          = 2_000
MAX_BET          = 10_000
STAKE_PCT        = 0.02   # cược = 2% vốn hiện tại, làm tròn 1.000, kẹp trong [MIN_BET, MAX_BET]
LOSS_STREAK_REST = 3      # thua liên tiếp 3 tay -> nghỉ
REST_SESSIONS    = 3      # nghỉ 3 phiên
MAX_BETS_PER_RUN = 300000    # tối đa 150 lệnh mỗi lần chạy
DEFAULT_TP_PCT   = 0.20   # Enter bỏ trống: chốt lãi ở +20% vốn đầu
DEFAULT_SL_PCT   = 0.20   # Enter bỏ trống: dừng lỗ ở -20% vốn đầu
PAPER_START      = 200_000


# ==========================================
# HELPERS
# ==========================================
def md5_hash(text):
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def decode_token_payload(token):
    token = token.replace("Bearer ", "").strip()
    parts = token.split(".")
    b64_str = parts[1] if len(parts) == 3 else token
    pad = b64_str + "=" * (-len(b64_str) % 4)
    try:
        return json.loads(base64.urlsafe_b64decode(pad))
    except Exception as e:
        raise ValueError(f"Không decode được token: {e}")


def log(msg):
    callback = getattr(LOG_LOCAL, "callback", LOG_CALLBACK)
    callback(f"[{time.strftime('%H:%M:%S')}] {msg}")


def parse_money(text):
    """'' -> None (dùng mặc định); '10.000' / '10,000' / '10000' -> 10000; '0' -> 0 (tắt)."""
    t = text.strip().replace(".", "").replace(",", "")
    return int(t) if t.isdigit() else None


def newest_id(sessions):
    return max(s["id"] for s in sessions)


def history_results(sessions):
    """Kết quả 'TAI'/'XIU' xếp từ CŨ -> MỚI."""
    ordered = sorted(sessions, key=lambda s: s["id"])
    return [s["resultTruyenThong"] for s in ordered if s.get("resultTruyenThong") in ("TAI", "XIU")]


# ==========================================
# DỰ ĐOÁN
# ==========================================
def predict_next(results):
    """
    results: list 'TAI'/'XIU' xếp từ CŨ -> MỚI.
    Trả về (bên_đánh, tên_cầu); (None, "") nếu chưa có cầu -> bot bỏ qua phiên đó.

    LƯU Ý: đây là mẫu hình trên chuỗi ngẫu nhiên, không có lợi thế thống kê.
    "Bỏ qua khi không có cầu" chỉ làm bot đánh ít lệnh hơn (lỗ kỳ vọng ít hơn),
    không làm tỉ lệ thắng cao hơn. Độ mạnh cầu KHÔNG còn dùng để tăng/giảm tiền cược.
    """
    if len(results) < 10:
        return None, ""
    last = results[-1]
    opp = "XIU" if last == "TAI" else "TAI"

    # Cầu bệt: 3 phiên liền giống nhau -> theo; bệt dài 5+ -> bẻ
    if len(set(results[-3:])) == 1:
        if len(set(results[-5:])) == 1:
            return opp, "bệt dài (bẻ)"
        return last, "bệt (theo)"

    # Cầu 1-1: 6 phiên gần nhất đảo liên tục -> đánh tiếp nhịp đảo
    if all(results[-i] != results[-i - 1] for i in range(1, 6)):
        return opp, "1-1"

    # Cầu nghiêng: 10 phiên gần nhất lệch >= 7 về một bên -> đánh bên còn lại
    tai = results[-10:].count("TAI")
    if tai >= 7:
        return "XIU", "nghiêng Tài"
    if tai <= 3:
        return "TAI", "nghiêng Xỉu"
    return None, ""


def wilson(hit, total, z=1.96):
    """Khoảng tin cậy 95% cho tỉ lệ đoán đúng."""
    if total == 0:
        return 0.0, 1.0
    p = hit / total
    d = 1 + z * z / total
    c = (p + z * z / (2 * total)) / d
    h = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / d
    return c - h, c + h


def backtest(results, warmup=10):
    """Chạy lại predict_next trên chính lịch sử: trả (số lần đoán đúng, số lần có cầu)."""
    hit = total = 0
    for i in range(warmup, len(results)):
        side, _ = predict_next(results[:i])
        if side:
            total += 1
            hit += side == results[i]
    return hit, total


# ==========================================
# QUẢN LÝ VỐN
# ==========================================
def calc_stake(balance):
    """Cược phẳng theo % vốn hiện tại (vốn giảm thì cược tự giảm theo). Trả 0 nếu không đủ vốn."""
    stake = int(balance * STAKE_PCT) // 1000 * 1000
    stake = max(MIN_BET, min(MAX_BET, stake))
    return stake if stake <= balance else 0


# ==========================================
# KẾT NỐI GAME
# ==========================================
class LiveClient:
    """Đánh thật: đăng nhập, đọc số dư, gửi lệnh qua WebSocket."""
    paper = False

    def __init__(self, username, password):
        self.username, self.password = username, password
        self.jwt = self.access = self.nickname = ""

    def login(self):
        params = {"c": "3", "un": self.username, "pw": md5_hash(self.password),
                  "cp": "R", "cl": "R", "pf": "web", "at": ""}
        r = requests.get(f"{LOGIN_URL}?{urlencode(params)}", headers=HEADERS_HTTP, timeout=30).json()
        if not r.get("success"):
            raise RuntimeError(f"Login lỗi: {r}")
        self.nickname = decode_token_payload(r["sessionKey"])["nickname"]
        self.access = r["accessToken"]
        lobby = requests.post(
            f"{LOBBY_URL}?cp=R&cl=R&pf=web&at=", headers=HEADERS_HTTP,
            json={"nickName": self.nickname, "accessToken": self.access}, timeout=30,
        ).json()
        self.jwt = lobby["token"]

    def balance(self):
        """Số dư thật; None nếu đọc lỗi (không còn trả số cũ để che lỗi)."""
        url = f"{ACCOUNT_URL}?cp=R&cl=R&pf=web&at={self.access}"
        headers = {**HEADERS_HTTP, "Authorization": f"Bearer {self.jwt}"}
        try:
            return int(requests.get(url, headers=headers, json={}, timeout=5).json()["balance"])
        except Exception:
            return None

    def sessions(self, limit=100):
        try:
            return requests.get(SESSIONS_URL, headers=HEADERS_HTTP, timeout=5).json().get("list", [])[:limit]
        except Exception:
            return []

    def place_bet(self, side, amount):
        """Mở WS -> đợi xác thực thành công -> gửi lệnh -> đọc phản hồi -> đóng."""
        ws = None
        try:
            sslopt = {} if VERIFY_SSL_WS else {"cert_reqs": ssl.CERT_NONE}
            ws = websocket.create_connection(WS_URL, header=HEADERS_WS, sslopt=sslopt, timeout=6)
            
            # 1. Nhận gói handshake ban đầu (thường là '0{"sid":"..."}')
            ws.recv()  
            
            # 2. Gửi token xác thực
            ws.send("40/tx," + json.dumps({"token": self.jwt}, separators=(",", ":")))
            
            # 3. ĐỢI server phản hồi xác thực thành công (40/tx) mới được gửi lệnh
            auth_ok = False
            deadline = time.time() + 3
            ws.settimeout(1.0)
            while time.time() < deadline:
                try:
                    msg = ws.recv()
                    if DEBUG_WS: log(f"   WS << {msg}")
                    if isinstance(msg, str) and msg.startswith("40/tx"):
                        auth_ok = True
                        break
                    if isinstance(msg, str) and msg[:2] in ("44", "41"):
                        return False, f"auth từ chối: {msg[:120]}"
                except websocket.WebSocketTimeoutException:
                    continue
                    
            if not auth_ok:
                return False, "Không nhận được xác nhận auth (40/tx)"

            # 4. Đã xác thực xong -> Tiến hành gửi lệnh cược
            bet_str = "42/tx," + json.dumps(["bet", {"type": side, "amount": amount}], separators=(",", ":"))
            ws.send(bet_str)
            
            # 5. Đợi 1.5s để nhận kết quả trả về từ server
            frames = []
            deadline = time.time() + 1.5
            ws.settimeout(0.5)
            while time.time() < deadline:
                try:
                    msg = ws.recv()
                    if DEBUG_WS: log(f"   WS << {msg}")
                    frames.append(msg)
                except websocket.WebSocketTimeoutException:
                    continue
                except websocket.WebSocketConnectionClosedException:
                    break

            for f in frames:
                if isinstance(f, str) and f[:2] in ("44", "41"):
                    return False, f"server từ chối: {f[:120]}"
            
            return True, ""
        except Exception as e:
            return False, f"{type(e).__name__}: {e}"
        finally:
            try:
                ws.close()
            except Exception:
                pass

    def after_result(self, bet, won):
        pass  # đánh thật: tiền tự về tài khoản


class PaperClient(LiveClient):
    """Chạy thử: đọc phiên thật nhưng dùng vốn ảo, không đặt cược."""
    paper = True

    def __init__(self, start=PAPER_START):
        super().__init__("", "")
        self.virtual = start

    def login(self):
        pass

    def balance(self):
        return self.virtual

    def place_bet(self, side, amount):
        return True, ""

    def after_result(self, bet, won):
        if won is not None:
            self.virtual += bet["amount"] if won else -bet["amount"]


# ==========================================
# BOT
# ==========================================
class Bot:
    def __init__(self, client, initial, take_profit, stop_loss, stop_event=None):
        self.c = client
        self.stop_event = stop_event or STOP_EVENT
        self.initial = self.balance = initial
        self.take_profit, self.stop_loss = take_profit, stop_loss
        self.last_id = None     # phiên mới nhất đã thấy
        self.pending = None     # lệnh đang chờ kết quả
        self.rest = 0           # số phiên còn phải nghỉ
        self.loss_streak = 0
        self.n_bets = self.n_wins = self.n_losses = 0
        self.errors = 0

    # ---------- tiện ích ----------
    def finished(self):
        """Các phiên đã có kết quả (bỏ phiên đang chạy nếu API có trả về)."""
        return [s for s in self.c.sessions() if s.get("resultTruyenThong")]

    def read_balance(self):
        b = self.c.balance()
        if b is None:
            self.errors += 1
            if self.errors >= 3:
                log("⚠ Không đọc được số dư 3 lần liên tiếp -> thử đăng nhập lại")
                self.c.login()  # nếu vẫn lỗi sẽ nổi lên và dừng bot
                self.errors = 0
            return None
        self.errors = 0
        self.balance = b
        return b

    def should_stop(self):
        profit = self.balance - self.initial
        if self.take_profit and profit >= self.take_profit:
            log(f"🎯 Đạt lãi mục tiêu ({profit:+,}) -> dừng bot.")
            return True
        if self.stop_loss and profit <= -self.stop_loss:
            log(f"🛑 Chạm dừng lỗ ({profit:+,}) -> dừng bot.")
            return True
        if self.n_bets >= MAX_BETS_PER_RUN:
            log(f"⏹ Đủ {MAX_BETS_PER_RUN} lệnh cho lần chạy này -> dừng bot.")
            return True
        if self.balance < MIN_BET:
            log("⏹ Vốn dưới mức cược tối thiểu -> dừng bot.")
            return True
        return False

    def report_backtest(self, sessions):
        res = history_results(sessions)
        hit, total = backtest(res)
        if total < 10:
            return
        lo, hi = wilson(hit, total)
        log(f"📊 Kiểm tra cầu trên {len(res)} phiên gần nhất: đoán đúng {hit}/{total} = {hit / total:.0%} "
            f"(khoảng tin cậy 95%: {lo:.0%}–{hi:.0%})")
        if lo <= 0.5 <= hi:
            log("   -> Khoảng này chứa 50%: chưa có bằng chứng cầu hơn tung đồng xu.")

    # ---------- vòng lặp chính ----------
    def run(self):
        log("Đang chờ dữ liệu phiên...")
        while not self.stop_event.is_set():
            if self.stop_event.wait(POLL_SEC):
                break
            sessions = self.finished()
            if not sessions:
                continue
            top = newest_id(sessions)

            if self.last_id is None:        # lần quét đầu: chỉ ghi nhận, KHÔNG đánh
                self.last_id = top
                self.report_backtest(sessions)
                log("✅ Sẵn sàng. Sẽ bắt đầu đánh từ phiên mới kế tiếp.")
                continue
            if top <= self.last_id:         # chưa có phiên mới
                continue

            # ===== CÓ PHIÊN MỚI =====
            t_new = time.time()
            self.last_id = top
            if self.pending:
                self.settle(sessions)
            if self.should_stop():
                return
            self.try_bet(sessions, t_new)

    def try_bet(self, sessions, t_new):
        if self.rest > 0:
            self.rest -= 1
            log(f"😴 Nghỉ phiên này (còn {self.rest} phiên nghỉ)")
            return

        side, pattern = predict_next(history_results(sessions))
        if side is None:
            log("⏭ Chưa có cầu rõ -> bỏ qua phiên này")
            return

        bal = self.read_balance()
        if bal is None:
            log("⚠ Không đọc được số dư -> bỏ qua phiên này")
            return
        stake = calc_stake(bal)
        if stake == 0:
            log("⚠ Vốn không đủ mức cược tối thiểu -> bỏ qua")
            return

        # Đợi đủ BET_DELAY_SEC kể từ lúc phiên mới xuất hiện; vừa đợi vừa canh phiên có đổi không
        while True:
            left = BET_DELAY_SEC - (time.time() - t_new)
            if left <= 0:
                break
            if self.stop_event.wait(min(POLL_SEC, left)):
                return
            s = self.finished()
            if s and newest_id(s) > self.last_id:
                log("⚠ Phiên mới đã xuất hiện trong lúc chờ -> bỏ lượt này")
                return  # last_id giữ nguyên để vòng lặp chính coi đó là phiên mới

        ok, info = self.c.place_bet(side, stake)
        if not ok:
            log(f"⚠ Gửi lệnh lỗi: {info}")
            return
        self.n_bets += 1
        self.pending = {"side": side, "amount": stake, "after_id": self.last_id, "bal_before": bal}
        tag = "[THỬ] " if self.c.paper else ""
        log(f"🎯 {tag}Đặt {side} {stake:,} (cầu: {pattern}) | vốn {bal:,}")

    def settle(self, sessions):
        bet, self.pending = self.pending, None
        newer = [s for s in sessions if s["id"] > bet["after_id"]]
        target = min(newer, key=lambda s: s["id"]) if newer else None   # phiên ngay sau phiên lúc đặt
        result = target.get("resultTruyenThong") if target else None
        won = (result == bet["side"]) if result in ("TAI", "XIU") else None

        self.c.after_result(bet, won)       # chế độ chạy thử: cập nhật vốn ảo
        bal = None
        for _ in range(3):                  # chờ tiền về rồi đọc số dư thật
            time.sleep(SETTLE_WAIT_SEC)
            b = self.read_balance()
            if b is None:
                continue
            bal = b
            if won and b <= bet["bal_before"]:  # API báo thắng nhưng tiền chưa về -> chờ thêm
                continue
            break

        tag = ""
        if bal is None:                     # đọc số dư thất bại -> ước tính theo kết quả
            sign = 1 if won else -1 if won is False else 0
            bal = bet["bal_before"] + sign * bet["amount"]
            self.balance = bal
            tag = " (ước tính)"

        delta = bal - bet["bal_before"]
        if won is None and delta != 0:
            won = delta > 0
        if won is None or (won and delta <= 0) or (not won and delta >= 0):
            log(f"⚠ Kết quả không khớp số dư (Δ {delta:+,}) - lệnh có thể chưa được nhận. "
                f"Không tính vào chuỗi thắng/thua.")
            return

        if won:
            self.n_wins += 1
            self.loss_streak = 0
            log(f"✅ {bet['side']} thắng {delta:+,}{tag} | vốn {bal:,}")
        else:
            self.n_losses += 1
            self.loss_streak += 1
            log(f"❌ {bet['side']} thua {delta:+,}{tag} | vốn {bal:,}")
            if self.loss_streak >= LOSS_STREAK_REST:
                self.rest, self.loss_streak = REST_SESSIONS, 0
                log(f"😴 Thua {LOSS_STREAK_REST} tay liên tiếp -> nghỉ {REST_SESSIONS} phiên")

    def summary(self):
        done = self.n_wins + self.n_losses
        rate = f"{self.n_wins / done:.0%}" if done else "-"
        log(f"📋 Tổng kết: {self.n_bets} lệnh | thắng {self.n_wins} / thua {self.n_losses} ({rate}) | "
            f"lãi/lỗ {self.balance - self.initial:+,} | vốn {self.balance:,}")
        if self.pending:
            log("⚠ Còn 1 lệnh đang chờ kết quả - kiểm tra số dư trong game.")


# ==========================================
# MAIN
# ==========================================
def main():
    paper = "--paper" in sys.argv
    if requests is None or (not paper and websocket is None):
        print("Thiếu thư viện. Cài bằng: pip install requests websocket-client")
        return

    print("=" * 50)
    print("   BOT TÀI XỈU v2" + ("  -  CHẠY THỬ (vốn ảo)" if paper else ""))
    print("=" * 50)

    if paper:
        client, tp_in, sl_in = PaperClient(), "", ""
    else:
        username = input("Tên đăng nhập : ").strip()
        password = input("Mật khẩu      : ").strip()
        if not username or not password:
            return
        tp_in = input(f"Lãi mục tiêu (VNĐ | Enter = +{DEFAULT_TP_PCT:.0%} vốn | 0 = tắt): ")
        sl_in = input(f"Dừng lỗ      (VNĐ | Enter = -{DEFAULT_SL_PCT:.0%} vốn | 0 = tắt): ")
        client = LiveClient(username, password)
        try:
            client.login()
        except Exception as e:
            print(f"\n[LỖI ĐĂNG NHẬP] {e}")
            return
        print(f"\n[HTTP] Nickname: {client.nickname}")

    initial = client.balance()
    if initial is None:
        print("[LỖI] Không đọc được số dư.")
        return
    tp, sl = parse_money(tp_in), parse_money(sl_in)
    take_profit = int(initial * DEFAULT_TP_PCT) if tp is None else tp
    stop_loss = int(initial * DEFAULT_SL_PCT) if sl is None else sl

    print(f"[HTTP] Số dư ban đầu: {initial:,} VNĐ")
    print("\n" + "=" * 50)
    print(f" Cược     : {STAKE_PCT:.0%} vốn ({MIN_BET:,}-{MAX_BET:,}), phẳng, không gấp thếp")
    print(f" Chốt lãi : {'+' + format(take_profit, ',') if take_profit else 'tắt'}")
    print(f" Dừng lỗ  : {'-' + format(stop_loss, ',') if stop_loss else 'tắt'}")
    print(f" Giới hạn : {MAX_BETS_PER_RUN} lệnh/lần chạy | nghỉ {REST_SESSIONS} phiên sau {LOSS_STREAK_REST} tay thua")
    print(f" Nhịp     : chờ phiên mới -> đợi {BET_DELAY_SEC}s -> đặt (tối đa 1 lệnh/phiên)")
    print("=" * 50)

    bot = Bot(client, initial, take_profit, stop_loss)
    try:
        bot.run()
    except KeyboardInterrupt:
        print("\n[*] Đang thoát...")
    except Exception as e:
        print(f"\n[LỖI] {type(e).__name__}: {e}")
    bot.summary()



''', '<lc79_core_embedded>', 'exec'), engine.__dict__)

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET_KEY") or secrets.token_hex(32)
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")

# Mỗi người dùng có một Job riêng: bot, stop_event, số dư và nhật ký riêng.
JOBS = {}
JOBS_LOCK = threading.RLock()

class UserJob:
    def __init__(self, username):
        self.id = secrets.token_urlsafe(24)
        self.username = username
        self.state = {"running": False, "nickname": "", "balance": None, "initial": None,
                      "bets": 0, "wins": 0, "losses": 0, "error": "", "logs": []}
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.thread = None
        self.bot = None

    def log(self, message):
        with self.lock:
            self.state["logs"].append(str(message))
            self.state["logs"] = self.state["logs"][-250:]

def current_job():
    jid = session.get("job_id")
    if not jid:
        return None
    with JOBS_LOCK:
        return JOBS.get(jid)

def run_user_bot(job, client, initial, take_profit, stop_loss):
    try:
        engine.LOG_LOCAL.callback = job.log
        bot = engine.Bot(client, initial, take_profit, stop_loss, stop_event=job.stop_event)
        job.bot = bot
        with job.lock:
            job.state.update(running=True, nickname=client.nickname, balance=initial,
                             initial=initial, error="", bets=0, wins=0, losses=0)
        job.log(f"Đăng nhập thành công: {client.nickname}")
        job.log(f"Số dư ban đầu: {initial:,} VNĐ")
        job.log(f"Chốt lãi: {'+' + format(take_profit, ',') if take_profit else 'TẮT'} | "
                f"Dừng lỗ: {'-' + format(stop_loss, ',') if stop_loss else 'TẮT'}")
        job.log(f"Cược phẳng {engine.STAKE_PCT:.0%} vốn ({engine.MIN_BET:,}-{engine.MAX_BET:,}), không gấp thếp.")
        job.log("AUTO BET đã khởi chạy. Đang chờ phiên mới...")
        bot.run()
        bot.summary()
        with job.lock:
            job.state.update(balance=bot.balance, bets=bot.n_bets, wins=bot.n_wins, losses=bot.n_losses)
    except Exception as exc:
        with job.lock:
            job.state["error"] = f"{type(exc).__name__}: {exc}"
        job.log(f"LỖI: {type(exc).__name__}: {exc}")
    finally:
        with job.lock:
            job.state["running"] = False
            if job.bot:
                job.state.update(balance=job.bot.balance, bets=job.bot.n_bets,
                                 wins=job.bot.n_wins, losses=job.bot.n_losses)
        job.log("Bot đã dừng.")
        try:
            del engine.LOG_LOCAL.callback
        except Exception:
            pass

@app.get("/")
def index():
    if current_job():
        return redirect(url_for("status_page"))
    return render_template_string(LOGIN_HTML)

@app.post("/login")
def login():
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    if not username or not password:
        return render_template_string(LOGIN_HTML, error="Vui lòng nhập tên đăng nhập và mật khẩu game."), 400
    try:
        client = engine.LiveClient(username, password)
        client.login()
        initial = client.balance()
        if initial is None:
            raise RuntimeError("Đăng nhập được nhưng không đọc được số dư tài khoản.")
        tp = engine.parse_money(request.form.get("take_profit", ""))
        sl = engine.parse_money(request.form.get("stop_loss", ""))
        tp = int(initial * engine.DEFAULT_TP_PCT) if tp is None else tp
        sl = int(initial * engine.DEFAULT_SL_PCT) if sl is None else sl
        job = UserJob(username)
        job.state.update(logs=[], error="", bets=0, wins=0, losses=0,
                         balance=initial, initial=initial, nickname=client.nickname)
        with JOBS_LOCK:
            JOBS[job.id] = job
        session.clear()
        session["job_id"] = job.id
        job.thread = threading.Thread(target=run_user_bot, args=(job, client, initial, tp, sl), daemon=True)
        job.thread.start()
        return redirect(url_for("status_page"))
    except Exception as exc:
        return render_template_string(LOGIN_HTML,
            error=f"Đăng nhập thất bại: {type(exc).__name__}: {exc}"), 401

@app.get("/status")
def status_page():
    if not current_job():
        return redirect(url_for("index"))
    return render_template_string(STATUS_HTML)

@app.post("/stop")
def stop():
    job = current_job()
    if not job:
        return redirect(url_for("index"))
    job.stop_event.set()
    job.log("Đã nhận yêu cầu dừng AUTO BET của tài khoản này.")
    return redirect(url_for("status_page"))

@app.get("/api/status")
def api_status():
    job = current_job()
    if not job:
        return jsonify({"error": "unauthorized"}), 401
    with job.lock:
        return jsonify({**job.state, "logs": job.state["logs"][-100:]})

@app.get("/logout")
def logout():
    # Đăng xuất khỏi giao diện không làm dừng bot; người dùng có thể quay lại bằng cookie.
    session.clear()
    return redirect(url_for("index"))

LOGIN_HTML = r"""
<!doctype html><html lang="vi"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>BOT TÀI XỈU v2 - Đăng nhập</title><style>
*{box-sizing:border-box}body{margin:0;min-height:100vh;display:grid;place-items:center;background:#090d18;color:#eef2ff;font:16px Arial;padding:18px}
.card{width:min(420px,100%);padding:28px;border:1px solid #293956;border-radius:18px;background:#111a2b;box-shadow:0 18px 60px #0008}
h1{font-size:23px;margin:0 0 8px;color:#8bb7ff}p{color:#9eacc7;line-height:1.5}label{display:block;margin:15px 0 7px;color:#cbd5e8}
input{width:100%;padding:14px;border:1px solid #344563;border-radius:10px;background:#0b1322;color:#fff;font-size:16px}
button{width:100%;padding:14px;margin-top:20px;border:0;border-radius:10px;background:#356df3;color:white;font-weight:bold;font-size:15px}
.err{padding:10px;margin:12px 0;background:#4b202b;color:#ffc1ca;border-radius:9px;overflow-wrap:anywhere}.hint{font-size:12px;color:#8292ad}
</style></head><body><form class="card" method="post" action="/login"><h1>BOT TÀI XỈU v2</h1><p>Đăng nhập bằng tài khoản game như bản Python. Đăng nhập thành công sẽ tự động khởi chạy AUTO BET.</p>
{% if error %}<div class="err">{{error}}</div>{% endif %}
<label>Tên đăng nhập</label><input name="username" autocomplete="username" required>
<label>Mật khẩu</label><input type="password" name="password" autocomplete="current-password" required>
<label>Chốt lãi (VNĐ) <span class="hint">để trống = +20% vốn, nhập 0 = tắt</span></label><input name="take_profit" inputmode="numeric" placeholder="Mặc định +20% vốn">
<label>Dừng lỗ (VNĐ) <span class="hint">để trống = -20% vốn, nhập 0 = tắt</span></label><input name="stop_loss" inputmode="numeric" placeholder="Mặc định -20% vốn">
<button type="submit">ĐĂNG NHẬP &amp; CHẠY AUTO BET</button><p class="hint">Không có mật khẩu quản trị riêng, không cần WEB_PANEL_PASSWORD.</p></form></body></html>
"""

STATUS_HTML = r"""
<!doctype html><html lang="vi"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>BOT TÀI XỈU v2 - AUTO BET</title><style>
*{box-sizing:border-box}body{margin:0;background:#090d18;color:#eef2ff;font:14px Arial;padding:16px}.wrap{max-width:850px;margin:auto}
.card{background:#111a2b;border:1px solid #293956;border-radius:15px;padding:17px;margin:12px 0}h2{color:#8bb7ff;margin:4px 0 12px}
.stat{display:grid;grid-template-columns:repeat(2,1fr);gap:10px}.box{background:#0b1322;border-radius:10px;padding:13px}.v{font-size:20px;font-weight:bold;margin-top:7px;overflow-wrap:anywhere}
#logs{height:55vh;min-height:260px;overflow:auto;white-space:pre-wrap;background:#070b13;border-radius:10px;padding:12px;color:#b7d0ff;font:12px/1.6 monospace}
button,a{display:inline-block;padding:12px 16px;border:0;border-radius:9px;background:#d94c65;color:#fff;text-decoration:none;font-weight:bold;cursor:pointer}.muted{color:#91a0bc}
</style></head><body><div class="wrap"><section class="card"><h2>BOT TÀI XỈU v2 — AUTO BET</h2><div class="muted" id="nick">Đang kết nối...</div>
<div class="stat" style="margin-top:14px"><div class="box">Trạng thái<div class="v" id="run">Đang khởi động...</div></div><div class="box">Số dư<div class="v" id="bal">-</div></div><div class="box">Số lệnh<div class="v" id="bets">0</div></div><div class="box">Thắng / Thua<div class="v" id="wl">0 / 0</div></div></div>
<form method="post" action="/stop" onsubmit="return confirm('Dừng AUTO BET?')" style="margin-top:14px"><button>DỪNG AUTO BET</button> <a href="/logout" style="background:#344563">Đăng xuất</a></form></section>
<section class="card"><h2>Nhật ký AUTO BET</h2><div id="logs">Đang tải nhật ký...</div></section></div>
<script>function money(v){return v==null?'-':Number(v).toLocaleString('vi-VN')+' đ'}async function refresh(){try{let r=await fetch('/api/status');if(!r.ok)return;let s=await r.json();document.getElementById('nick').textContent=s.nickname||'';document.getElementById('run').textContent=s.running?'● ĐANG CHẠY':'○ ĐÃ DỪNG';document.getElementById('bal').textContent=money(s.balance);document.getElementById('bets').textContent=s.bets||0;document.getElementById('wl').textContent=(s.wins||0)+' / '+(s.losses||0);let l=(s.logs||[]).join('\n');if(s.error)l+='\nLỖI: '+s.error;let e=document.getElementById('logs');e.textContent=l;e.scrollTop=e.scrollHeight}catch(e){}}refresh();setInterval(refresh,2000);</script>
</body></html>
"""

if __name__ == "__main__":
    host = "0.0.0.0"
    port = int(os.environ.get("PORT", "5000"))
    app.run(host=host, port=port, threaded=True)
