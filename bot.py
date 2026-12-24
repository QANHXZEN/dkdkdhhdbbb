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
STOP_EVENT = threading.Event()
LOG_CALLBACK = print   # True = in toàn bộ gói tin server trả về sau khi đặt cược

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
MAX_BETS_PER_RUN = 150    # tối đa 150 lệnh mỗi lần chạy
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
    LOG_CALLBACK(f"[{time.strftime('%H:%M:%S')}] {msg}")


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
    def __init__(self, client, initial, take_profit, stop_loss):
        self.c = client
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
        while not STOP_EVENT.is_set():
            if STOP_EVENT.wait(POLL_SEC):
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
            if STOP_EVENT.wait(min(POLL_SEC, left)):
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

STATE = {
    "running": False, "mode": "paper", "nickname": "", "balance": None,
    "initial": None, "take_profit": 0, "stop_loss": 0, "started_at": None,
    "error": "", "bets": 0, "wins": 0, "losses": 0, "logs": []
}
LOCK = threading.RLock()
BOT_THREAD = None
LOG_QUEUE = queue.Queue(maxsize=500)

def add_log(message):
    with LOCK:
        STATE["logs"].append(str(message))
        STATE["logs"] = STATE["logs"][-250:]
    try:
        LOG_QUEUE.put_nowait(str(message))
    except queue.Full:
        pass

def require_login(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if not session.get("authenticated"):
            return redirect(url_for("index"))
        return fn(*args, **kwargs)
    return wrapped

def run_bot(config):
    client = None
    try:
        engine.STOP_EVENT.clear()
        engine.LOG_CALLBACK = add_log
        if config["mode"] == "paper":
            client = engine.PaperClient(config["paper_start"])
        else:
            client = engine.LiveClient(config["username"], config["password"])
            add_log("Đang đăng nhập tài khoản...")
            client.login()
        initial = client.balance()
        if initial is None:
            raise RuntimeError("Không đọc được số dư ban đầu.")
        tp = int(initial * engine.DEFAULT_TP_PCT) if config["tp"] is None else config["tp"]
        sl = int(initial * engine.DEFAULT_SL_PCT) if config["sl"] is None else config["sl"]
        bot = engine.Bot(client, initial, tp, sl)
        with LOCK:
            STATE.update(running=True, mode=config["mode"], nickname=getattr(client, "nickname", "CHẠY THỬ"),
                         balance=initial, initial=initial, take_profit=tp, stop_loss=sl,
                         started_at=time.strftime("%Y-%m-%d %H:%M:%S"), error="")
        add_log(f"Số dư ban đầu: {initial:,} VNĐ")
        add_log(f"Chế độ: {'CHẠY THỬ - vốn ảo' if client.paper else 'ĐÁNH THẬT'}")
        add_log(f"Cược phẳng {engine.STAKE_PCT:.0%} vốn, giới hạn {engine.MAX_BETS_PER_RUN} lệnh.")
        bot.run()
        bot.summary()
        with LOCK:
            STATE.update(balance=bot.balance, bets=bot.n_bets, wins=bot.n_wins, losses=bot.n_losses)
    except Exception as exc:
        with LOCK:
            STATE["error"] = f"{type(exc).__name__}: {exc}"
        add_log(f"LỖI: {type(exc).__name__}: {exc}")
    finally:
        with LOCK:
            STATE["running"] = False
        engine.STOP_EVENT.set()
        add_log("Bot đã dừng.")

@app.get("/")
def index():
    if session.get("authenticated"):
        return redirect(url_for("dashboard"))
    return render_template_string(LOGIN_HTML)

@app.post("/login")
def login():
    password = os.environ.get("WEB_PANEL_PASSWORD", "")
    supplied = request.form.get("password", "")
    if not password:
        flash("Chưa cấu hình WEB_PANEL_PASSWORD trong môi trường máy chủ.")
        return redirect(url_for("index"))
    if secrets.compare_digest(supplied, password):
        session["authenticated"] = True
        return redirect(url_for("dashboard"))
    flash("Mật khẩu quản trị không đúng.")
    return redirect(url_for("index"))

@app.get("/logout")
def logout():
    session.clear()
    return redirect(url_for("index"))

@app.get("/dashboard")
@require_login
def dashboard():
    return render_template_string(DASHBOARD_HTML,
        min_bet=engine.MIN_BET, max_bet=engine.MAX_BET,
        stake_pct=int(engine.STAKE_PCT*100), poll=engine.POLL_SEC,
        delay=engine.BET_DELAY_SEC, paper_start=engine.PAPER_START)

@app.post("/start")
@require_login
def start():
    global BOT_THREAD
    with LOCK:
        if STATE["running"] or (BOT_THREAD and BOT_THREAD.is_alive()):
            flash("Bot đang chạy.")
            return redirect(url_for("dashboard"))
    mode = request.form.get("mode", "paper")
    if mode not in ("paper", "live"):
        mode = "paper"
    try:
        def money(name):
            raw = request.form.get(name, "").strip().replace(".", "").replace(",", "")
            return None if raw == "" else max(0, int(raw))
        cfg = {
            "mode": mode,
            "username": request.form.get("username", "").strip(),
            "password": request.form.get("game_password", ""),
            "tp": money("take_profit"),
            "sl": money("stop_loss"),
            "paper_start": max(1, int(request.form.get("paper_start", engine.PAPER_START)))
        }
        if mode == "live" and (not cfg["username"] or not cfg["password"]):
            raise ValueError("Cần nhập tên đăng nhập và mật khẩu game.")
        with LOCK:
            STATE.update(logs=[], error="", bets=0, wins=0, losses=0, balance=None, initial=None)
        BOT_THREAD = threading.Thread(target=run_bot, args=(cfg,), daemon=True)
        BOT_THREAD.start()
        flash("Đã gửi yêu cầu khởi chạy.")
    except Exception as exc:
        flash(str(exc))
    return redirect(url_for("dashboard"))

@app.post("/stop")
@require_login
def stop():
    engine.STOP_EVENT.set()
    add_log("Đã yêu cầu dừng bot; bot sẽ ngừng ở điểm an toàn tiếp theo.")
    return redirect(url_for("dashboard"))

@app.get("/api/status")
@require_login
def status():
    with LOCK:
        return jsonify({**STATE, "logs": STATE["logs"][-80:]})

LOGIN_HTML = r"""
<!doctype html><html lang="vi"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>LC79 Web</title><style>
*{box-sizing:border-box}body{margin:0;background:#090d18;color:#eef2ff;font:16px Arial;display:grid;place-items:center;min-height:100vh}
.card{width:min(420px,92vw);padding:30px;border:1px solid #26334f;border-radius:20px;background:#111a2b;box-shadow:0 20px 70px #0008}
h1{margin:0 0 8px;color:#8bb7ff}p{color:#9eacc7}input,button{width:100%;padding:14px;border-radius:11px;border:1px solid #344563;background:#0b1322;color:white;margin-top:12px}
button{background:#356df3;border:0;font-weight:bold;cursor:pointer}.msg{color:#ffb1b1}
</style></head><body><form class="card" method="post" action="/login"><h1>LC79 WEB PANEL</h1><p>Đăng nhập trang quản trị bot</p>
{% with messages=get_flashed_messages() %}{% for m in messages %}<div class="msg">{{m}}</div>{% endfor %}{% endwith %}
<input type="password" name="password" placeholder="Mật khẩu quản trị" required><button>ĐĂNG NHẬP</button></form></body></html>
"""

DASHBOARD_HTML = r"""
<!doctype html><html lang="vi"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>LC79 Web Control</title><style>
*{box-sizing:border-box}body{margin:0;background:#080d18;color:#eaf0ff;font:14px Arial;padding:18px}
.wrap{max-width:1100px;margin:auto}.top{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap}
h1{font-size:24px;color:#8bb7ff;margin:8px 0}.muted{color:#91a0bc}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:13px;margin:16px 0}
.card{background:#111a2b;border:1px solid #253451;border-radius:16px;padding:17px}.stat{font-size:23px;font-weight:bold;margin-top:8px}
label{display:block;color:#aebbd2;margin:12px 0 6px}input,select{width:100%;padding:12px;border:1px solid #344563;border-radius:10px;background:#0a1323;color:#fff}
button,.btn{display:inline-block;border:0;border-radius:10px;padding:12px 16px;background:#356df3;color:white;font-weight:bold;text-decoration:none;cursor:pointer}
.stop{background:#d94c65}.start{width:100%;margin-top:16px}.row{display:grid;grid-template-columns:1fr 1fr;gap:10px}
#logs{height:310px;overflow:auto;white-space:pre-wrap;background:#070b13;border-radius:10px;padding:12px;color:#a9c4ff;font:12px monospace}
.note{line-height:1.5;color:#aebbd2}.danger{color:#ff9ba8}.badge{padding:6px 10px;border-radius:30px;background:#243656}
@media(max-width:520px){.row{grid-template-columns:1fr}body{padding:10px}}
</style></head><body><div class="wrap">
<div class="top"><div><h1>LC79 WEB CONTROL</h1><div class="muted">Bảng điều khiển bot Tài Xỉu v2</div></div><a class="btn" href="/logout">Đăng xuất</a></div>
{% with messages=get_flashed_messages() %}{% for m in messages %}<p>{{m}}</p>{% endfor %}{% endwith %}
<div class="grid">
<div class="card"><div class="muted">Trạng thái</div><div class="stat" id="running">Đang tải...</div></div>
<div class="card"><div class="muted">Số dư</div><div class="stat" id="balance">-</div></div>
<div class="card"><div class="muted">Lệnh / Thắng / Thua</div><div class="stat" id="record">0 / 0 / 0</div></div>
<div class="card"><div class="muted">Chế độ</div><div class="stat" id="mode">-</div></div>
</div>
<div class="grid" style="grid-template-columns:repeat(auto-fit,minmax(300px,1fr))">
<section class="card"><h3>Cấu hình khởi chạy</h3>
<form method="post" action="/start">
<label>Chế độ</label><select name="mode" id="modeSelect" onchange="toggleLive()"><option value="paper">Chạy thử - vốn ảo (khuyên dùng)</option><option value="live">Đánh thật - tài khoản game</option></select>
<div id="liveFields" style="display:none"><label>Tên đăng nhập game</label><input name="username" autocomplete="off"><label>Mật khẩu game</label><input type="password" name="game_password" autocomplete="new-password"></div>
<div id="paperFields"><label>Vốn ảo ban đầu (VNĐ)</label><input name="paper_start" type="number" min="1" value="{{paper_start}}"></div>
<div class="row"><div><label>Chốt lãi (VNĐ, 0=tắt)</label><input name="take_profit" inputmode="numeric" placeholder="Mặc định +20% vốn"></div>
<div><label>Dừng lỗ (VNĐ, 0=tắt)</label><input name="stop_loss" inputmode="numeric" placeholder="Mặc định -20% vốn"></div></div>
<button class="start">▶ KHỞI CHẠY BOT</button></form>
<form method="post" action="/stop"><button class="stop start">■ DỪNG BOT</button></form>
<p class="note">Cược: {{stake_pct}}% vốn hiện tại, giới hạn {{min_bet}}–{{max_bet}} VNĐ; không gấp thếp. Quét mỗi {{poll}} giây, đợi {{delay}} giây sau khi phát hiện phiên mới. Tối đa 150 lệnh/lần chạy.</p>
<p class="note danger">Kết quả Tài Xỉu là ngẫu nhiên. Mẫu hình lịch sử không bảo đảm lợi thế hay lợi nhuận. Hãy chạy thử trước; chế độ đánh thật có rủi ro mất tiền.</p>
</section>
<section class="card"><h3>Nhật ký hoạt động</h3><div id="logs">Đang kết nối...</div></section>
</div></div>
<script>
function toggleLive(){let live=document.getElementById('modeSelect').value==='live';document.getElementById('liveFields').style.display=live?'block':'none';document.getElementById('paperFields').style.display=live?'none':'block'}
function fmt(v){return v==null?'-':Number(v).toLocaleString('vi-VN')+' đ'}
async function refresh(){try{let r=await fetch('/api/status');let s=await r.json();
document.getElementById('running').textContent=s.running?'● ĐANG CHẠY':'○ ĐÃ DỪNG';
document.getElementById('balance').textContent=fmt(s.balance);
document.getElementById('record').textContent=`${s.bets} / ${s.wins} / ${s.losses}`;
document.getElementById('mode').textContent=s.mode==='live'?'ĐÁNH THẬT':'CHẠY THỬ';
document.getElementById('logs').textContent=(s.logs||[]).join('\\n')+(s.error?'\\nLỖI: '+s.error:'');
document.getElementById('logs').scrollTop=document.getElementById('logs').scrollHeight;
}catch(e){}}toggleLive();refresh();setInterval(refresh,2000);
</script></body></html>
"""

if __name__ == "__main__":
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "5000"))
    app.run(host=host, port=port, threaded=True)
