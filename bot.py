#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
DENIUS BOT v10.0-MD5 — PORT PYTHON
Bot Telegram auto bet + công thức DENIUS (A/B/K/R) + WS bet + key gate.

Chạy:  python3 denius_bot.py            (long-poll Telegram + worker auto)
       python3 denius_bot.py test       (chỉ test công thức với sessions API)
"""

import base64, hashlib, json, os, random, socket, ssl, struct, sys, threading, time
from datetime import datetime

try:
    import requests
except ImportError:
    print("Thiếu requests: pip install requests"); sys.exit(1)

import urllib3
urllib3.disable_warnings()

# ═══════ CONFIG ═══════
TG_CFG = {
    "token":    "8619108310:AAFGiq48HDjmRCq_V6lDa2yQD14gCXgmJFg",
    "admin_id": "AUTO",   # "AUTO" = người đầu tiên /start thành admin, hoặc thay ID số
}
CHECKKEY_URL = "https://ptavqamod.x10.mx/checkkey.php?key={key}&device_id=1"

GAME = {
    "login_url":    "https://apifo88daigia.tele68.com/api?c=3&un={USER}&pw={PASS_MD5}&cp=R&cl=R&pf=web&at=",
    "lobby_url":    "https://wlb.tele68.com/v1/lobby/auth/login?cp=R&cl=R&pf=web&at=",
    "ws_host":      "wtxmd52.tele68.com",
    "ws_path":      "/txmd5/",
    "sessions_api": "https://wtxmd52.tele68.com/v1/txmd5/sessions",
    "b_offset":     22,
}
DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".data")
os.makedirs(DATA_DIR, exist_ok=True)
MAX_HISTORY = 500

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
SESSION.verify = False

# ═══════ STORAGE ═══════
def kpath(key):
    return os.path.join(DATA_DIR, hashlib.sha256(key.lower().strip().encode()).hexdigest() + ".json")

def key_load(key):
    try:
        with open(kpath(key), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}

def key_save(key, d):
    tmp = kpath(key) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, kpath(key))

LOCKM = threading.Lock()

def key_update(key, fn):
    with LOCKM:
        d = key_load(key)
        n = fn(d)
        if isinstance(n, dict):
            d = n
        key_save(key, d)
        return d

def key_log(key, lvl, msg):
    def f(d):
        d.setdefault("logs", []).insert(0, {"ts": datetime.now().strftime("%H:%M:%S %d/%m"), "level": lvl, "msg": msg})
        d["logs"] = d["logs"][:300]
        return d
    key_update(key, f)

# ═══════ KEY GATE ═══════
def check_key(key):
    try:
        r = SESSION.get(CHECKKEY_URL.format(key=key), timeout=10)
        j = r.json()
        return j.get("valid") is True or j.get("valid") == "true"
    except Exception:
        return False

# ═══════ GAME LOGIN ═══════
def game_login(user, pw):
    try:
        url = GAME["login_url"].replace("{USER}", requests.utils.quote(user)).replace("{PASS_MD5}", hashlib.md5(pw.encode()).hexdigest())
        d = SESSION.get(url, timeout=15).json()
        if not d.get("success"):
            return {"_error": "Đăng nhập thất bại: " + str(d.get("message", "Sai TK/MK"))}
        sk = d.get("sessionKey", "")
        sk += "=" * ((4 - len(sk) % 4) % 4)
        try:
            sess = json.loads(base64.b64decode(sk))
        except Exception:
            sess = {}
        nick = sess.get("nickname") or sess.get("nickName") or ""
        lb = SESSION.post(GAME["lobby_url"],
                          data=json.dumps({"nickName": nick, "accessToken": d.get("accessToken", "")}),
                          headers={"Content-Type": "application/json"}, timeout=15).json()
        if not lb.get("token"):
            return {"_error": "Lobby không trả JWT"}
        money = (lb.get("loginResp") or {}).get("money") or (lb.get("remoteLoginResp") or {}).get("money") or 0
        return {"token": lb["token"], "nickname": nick, "money": money}
    except Exception as e:
        return {"_error": f"Lỗi kết nối server: {e}"}

def fetch_sessions():
    try:
        j = SESSION.get(GAME["sessions_api"], timeout=6).json()
        return j if isinstance(j, dict) and j.get("list") else None
    except Exception:
        return None

# ═══════ ENGINE DENIUS v10 ═══════
MAPR = {"Tài": "TAI", "T": "TAI", "Xỉu": "XIU", "X": "XIU", "tai": "TAI", "xiu": "XIU",
        "TAI": "TAI", "XIU": "XIU", "TÀI": "TAI", "XỈU": "XIU"}

def map_result(raw):
    return MAPR.get(str(raw or "").strip())

def detect_jackpot(found, dices):
    for f in ("isJackpot", "jackpot", "isJackPot", "isBaoLoc", "baoloc", "noHu", "nohu",
              "jackpotResult", "isJackpotResult", "is_baoloc", "is_jackpot"):
        if f in found and found[f] in (True, 1, "1", "true"):
            return True
    if len(dices) == 3 and len(set(dices)) == 1 and 1 <= dices[0] <= 6:
        return True
    return False

def count_streak(sessions):
    if not sessions:
        return None, 0
    first = map_result(sessions[0].get("resultTruyenThong"))
    if first is None:
        return None, 0
    n = 1
    for row in sessions[1:]:
        if map_result(row.get("resultTruyenThong")) == first:
            n += 1
        else:
            break
    return first, n

def find_session(sessions, sid):
    for row in sessions:
        if int(row.get("id", 0)) == sid:
            return row
    return None

def denius_compute(sessions, latest_id):
    """Công thức DENIUS: A = dice1(prev) + lastDigit(prev.id); B = dice1 phiên (prev-22).
    B>A: K=B-A, R=K-2 | A>B: K=A-B, R=K | R=4 skip | R=5 theo prev | R<10 bẻ |
    R>=10 chẵn XỈU / lẻ TÀI | R âm: |R| parity. Bẻ bệt: dùng K parity."""
    out = {"ok": False, "skip": True, "prediction": None, "current": latest_id + 1, "prev": latest_id,
           "s22": latest_id - GAME["b_offset"], "A": 0, "B": 0, "K": 0, "R": 0, "formula": "",
           "streak": 0, "streak_side": None, "bExact": False, "bActual": 0,
           "bet_triggered": False, "bet_result": None, "reason": "Không đủ dữ liệu"}
    prev = find_session(sessions, latest_id)
    if not prev:
        out["reason"] = f"Không tìm phiên trước #{latest_id}"
        return out
    prev_side = map_result(prev.get("resultTruyenThong"))
    if prev_side is None:
        out["reason"] = f"Phiên #{latest_id} chưa có kết quả"
        return out

    dices = prev.get("dices") or [0, 0, 0]
    A = int(dices[0] or 0) + (latest_id % 10)
    out["A"] = A

    brow = find_session(sessions, latest_id - GAME["b_offset"])
    if brow:
        out["bExact"] = True
        out["bActual"] = latest_id - GAME["b_offset"]
    else:
        cand = [r for r in sessions if int(r.get("id", 0)) < latest_id]
        if not cand:
            out["reason"] = f"Không tìm phiên thứ 22 (#{out['s22']})"
            return out
        brow = min(cand, key=lambda r: int(r["id"]))
        out["bActual"] = int(brow["id"])
    bd = brow.get("dices") or [0, 0, 0]
    B = int(bd[0] or 0)   # ⚠️ CHỈ dice thứ 1 của phiên 22
    out["B"] = B

    if B > A:
        K, R = B - A, B - A - 2
    elif A > B:
        K, R = A - B, A - B
    else:
        K, R = 0, 0
    out["K"], out["R"] = K, R
    out["formula"] = f"B({B}) vs A({A}) → K={K} → R={R}"

    pred, skip, reason = None, False, ""
    if R == 4:
        skip, reason = True, "R=4 → BỎ TAY"
    elif R == 5:
        pred, reason = prev_side, f"R=5 → theo phiên trước ({prev_side})"
    elif 0 <= R < 10:
        pred = "XIU" if prev_side == "TAI" else "TAI"
        reason = f"R={R} (<10, khác 4,5) → bẻ phiên trước ({prev_side} → {pred})"
    elif R >= 10:
        pred = "XIU" if R % 2 == 0 else "TAI"
        reason = f"R={R} ≥10 → {'chẵn' if R % 2 == 0 else 'lẻ'} → {pred}"
    else:
        pred = "XIU" if abs(R) % 2 == 0 else "TAI"
        reason = f"R={R} (âm) → |R|={abs(R)} {'chẵn' if abs(R) % 2 == 0 else 'lẻ'} → {pred}"
    out["pred_before_bet"] = pred

    side, ln = count_streak(sessions)
    out["streak"], out["streak_side"] = ln, side
    if not skip and pred and ln >= 2 and side:
        if pred != side:
            out["bet_triggered"] = True
            np_ = "TAI" if K % 2 == 0 else "XIU"
            out["bet_result"] = np_
            reason += f" | BẺ BỆT (bệt {side} ×{ln}): K={K} {'chẵn' if K % 2 == 0 else 'lẻ'} → {np_}"
            pred = np_
        else:
            reason += f" | Đang bệt {side} ×{ln} → giữ theo bệt"
    out["ok"] = (pred is not None or skip)
    out["skip"] = skip
    out["prediction"] = pred
    out["reason"] = reason
    return out

# ═══════ TINY WEBSOCKET ═══════
class TinyWS:
    def __init__(self, host, port, path, headers=None):
        self.host, self.port, self.path = host, port, path
        self.headers = headers or []
        self.sock = None
        self.error = ""
        self._buf = b""

    def connect(self):
        try:
            raw = socket.create_connection((self.host, self.port), timeout=10)
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            self.sock = ctx.wrap_socket(raw, server_hostname=self.host)
        except Exception as e:
            self.error = f"TCP/SSL: {e}"
            return False
        key = base64.b64encode(random.randbytes(16)).decode()
        req = (f"GET {self.path} HTTP/1.1\r\nHost: {self.host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\nOrigin: https://{self.host}\r\n"
               f"User-Agent: Mozilla/5.0\r\n" + "".join(h + "\r\n" for h in self.headers) + "\r\n")
        self.sock.sendall(req.encode())
        resp = b""
        self.sock.settimeout(8)
        try:
            while b"\r\n\r\n" not in resp:
                c = self.sock.recv(2048)
                if not c:
                    self.error = "Handshake no data"
                    return False
                resp += c
        except Exception as e:
            self.error = f"Handshake: {e}"
            return False
        if b" 101" not in resp.split(b"\r\n", 1)[0]:
            self.error = "Handshake: " + resp[:100].decode("utf-8", "ignore")
            return False
        self._buf = resp.split(b"\r\n\r\n", 1)[1]
        return True

    def _frame(self, payload, op=0x81):
        mask = random.randbytes(4)
        ln = len(payload)
        if ln < 126:
            hdr = struct.pack("!BB", op, 0x80 | ln)
        elif ln < 65536:
            hdr = struct.pack("!BBH", op, 0x80 | 126, ln)
        else:
            hdr = struct.pack("!BBQ", op, 0x80 | 127, ln)
        masked = bytes(payload[i] ^ mask[i % 4] for i in range(ln))
        self.sock.sendall(hdr + mask + masked)

    def send_raw(self, p):
        if self.sock:
            self._frame(p.encode() if isinstance(p, str) else p)

    def _read_exact(self, n, deadline):
        while len(self._buf) < n:
            if time.time() > deadline:
                raise TimeoutError
            self.sock.settimeout(max(0.2, deadline - time.time()))
            c = self.sock.recv(4096)
            if not c:
                raise ConnectionError("closed")
            self._buf += c
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def read_one_frame(self, to=1.0):
        """None = đóng, [] = không có frame, [str] = có frame text."""
        if not self.sock:
            return None
        deadline = time.time() + to
        try:
            b1, b2 = self._read_exact(2, deadline)
        except TimeoutError:
            return []
        except Exception:
            return None
        op = b1 & 0x0F
        masked = b2 & 0x80
        ln = b2 & 0x7F
        try:
            if ln == 126:
                ln = struct.unpack("!H", self._read_exact(2, deadline))[0]
            elif ln == 127:
                ln = struct.unpack("!Q", self._read_exact(8, deadline))[0]
            mask = self._read_exact(4, deadline) if masked else None
            data = self._read_exact(ln, deadline)
        except TimeoutError:
            return []
        except Exception:
            return None
        if mask:
            data = bytes(data[i] ^ mask[i % 4] for i in range(ln))
        if op == 0x8:
            return None
        if op == 0x9:
            self._frame(data, 0x8A)
            return []
        if op in (0x0, 0x1):
            return [data.decode("utf-8", "ignore")]
        return []

    def close(self):
        try:
            if self.sock:
                self.sock.close()
        except Exception:
            pass
        self.sock = None

# ═══════ WS BET ═══════
def do_ws_bet(key, s, actions):
    if not s.get("token"):
        return False, "Missing token"
    pred = s.get("pending_pred")
    if not pred:
        return False, "No pending_pred"
    side = "TAI" if pred in ("Tài", "T", "TAI") else "XIU"
    ps = int(s.get("pending_session") or 0)
    amount = max(1000, int(s.get("pending_bet_amount") or 10000))

    ws = TinyWS(GAME["ws_host"], 443, GAME["ws_path"].rstrip("/") + "/?EIO=4&transport=websocket",
                ["Authorization: Bearer " + s["token"]])
    if not ws.connect():
        key_log(key, "error", f"[V10-WS] ❌ Connect fail: {ws.error}")
        return False, "Connect: " + ws.error
    key_log(key, "info", "[V10-WS] ✅ Connected MD5")

    auth = json.dumps({"token": s["token"]}, ensure_ascii=False)
    stage, joined, done, saw_betting = "wait_open", False, False, False
    deadline = time.time() + 8

    try:
        while time.time() < deadline:
            frames = ws.read_one_frame(1)
            if frames is None:
                return False, f"WS closed at {stage}"
            for pkt in frames:
                if pkt.startswith("0{"):
                    stage = "auth_sent"
                    ws.send_raw("40/txmd5," + auth)
                    continue
                if pkt == "2":
                    ws.send_raw("3")
                    continue
                if pkt in ("3", "6"):
                    continue
                if pkt == "1":
                    return False, "Engine.IO close"
                if not pkt.startswith("4"):
                    continue
                sio = pkt[1:]
                if sio.startswith("0/txmd5,"):
                    stage = "joined"
                    joined = True
                    continue
                if sio.startswith("1"):
                    return False, "SIO disconnect"
                if sio.startswith("4"):
                    return False, "CONNECT_ERROR: " + sio[:80]
                if not sio.startswith("2"):
                    continue
                body = sio[1:]
                if body.startswith("/txmd5,"):
                    body = body[len("/txmd5,"):]
                try:
                    msg = json.loads(body)
                except Exception:
                    continue
                if not isinstance(msg, list) or not msg:
                    continue
                ev = msg[0]
                d = msg[1] if len(msg) > 1 else {}
                if ev == "tick-update":
                    state = d.get("state", "")
                    tick_sid = d.get("id") or d.get("sessionId")
                    if state == "BETTING" and joined and not done:
                        if tick_sid and int(tick_sid) < ps:
                            continue
                        saw_betting = True
                        stage = "bet_sent"
                        ws.send_raw("42/txmd5," + json.dumps(["bet", {"type": side, "amount": amount}], ensure_ascii=False))
                        done = True
                        key_log(key, "success", f"[V10-WS] 💰 Bet SENT MD5: #{ps} {side} {amount:,}")
                        actions.append({"type": "bet", "msg": f"Bet MD5 #{ps} {side} {amount:,}"})
                        key_update(key, lambda dd: {**dd, "bet_session": ps, "bet_amount": amount})
                        # đợi ACK 2s
                        w2 = time.time() + 2
                        while time.time() < w2:
                            more = ws.read_one_frame(1)
                            if not more:
                                continue
                            for p2 in more:
                                if p2 == "2":
                                    ws.send_raw("3")
                                    continue
                                if not p2.startswith("4"):
                                    continue
                                s2 = p2[1:]
                                if not s2.startswith("2"):
                                    continue
                                b2 = s2[1:]
                                if b2.startswith("/txmd5,"):
                                    b2 = b2[len("/txmd5,"):]
                                try:
                                    m2 = json.loads(b2)
                                except Exception:
                                    continue
                                if isinstance(m2, list) and m2 and m2[0] == "bet-result":
                                    key_log(key, "success", "[V10-WS] ✅ Bet ACK")
                                    if isinstance(m2[1], dict) and "postBalance" in m2[1]:
                                        pb = m2[1]["postBalance"]
                                        key_update(key, lambda dd: {**dd, "last_post_balance": pb})
                        return True, "Bet sent + ack MD5"
                if ev == "session-result":
                    return False, "Session settled before bet"
        reason = f"Timeout 8s — stage={stage}"
        if joined and not saw_betting:
            reason += " (không bắt được BETTING)"
        key_log(key, "error", "[V10-WS] ❌ " + reason)
        return False, reason
    finally:
        ws.close()

# ═══════ WORKER ═══════
CLEAR_KEYS = ("pending_pred", "pending_session", "pending_bet_amount", "bet_session")

def _clear_pending(d):
    for k in CLEAR_KEYS:
        d[k] = None
    d["bet_amount"] = 0
    return d

def worker_step(key):
    actions = []
    s = key_load(key)
    if not s:
        return actions
    cfg = s.get("config", {})
    if not cfg.get("auto") or cfg.get("paused"):
        return actions

    p_target = int(cfg.get("profit_stop") or 0)
    if p_target > 0 and int(s.get("profit_total") or 0) >= p_target and not s.get("pending_pred"):
        key_update(key, lambda d: {**d, "config": {**d["config"], "auto": False, "paused": True}})
        key_log(key, "success", "🎉 ĐẠT MỤC TIÊU")
        return actions

    data = fetch_sessions()
    if not data or not data.get("list"):
        if time.time() - float(s.get("last_api_fail_log") or 0) > 60:
            key_log(key, "warn", "[V10] ⚠️ sessions API fail MD5")
            key_update(key, lambda d: {**d, "last_api_fail_log": time.time()})
        return actions
    sessions = data["list"]

    latest_id = 0
    for row in sessions:
        if map_result(row.get("resultTruyenThong")) is not None:
            latest_id = int(row["id"])
            break
    if latest_id == 0:
        key_log(key, "warn", "[V10] Không có phiên có KQ MD5")
        return actions

    last_id = int(s.get("last_session_id") or 0)
    if last_id == 0:
        key_update(key, lambda d: {**d, "last_session_id": latest_id})
        key_log(key, "info", f"[V10] 📡 Baseline MD5 #{latest_id}")
        return actions

    # xử lý các phiên đã chốt
    if latest_id > last_id:
        for sid in range(last_id + 1, latest_id + 1):
            found = find_session(sessions, sid)
            if not found:
                continue
            result = map_result(found.get("resultTruyenThong"))
            if result is None:
                continue
            dices = found.get("dices") or [0, 0, 0]
            tong = sum(int(v) for v in dices)
            jackpot = detect_jackpot(found, dices)

            if int(s.get("pending_session") or 0) == sid and s.get("pending_pred"):
                pred = s["pending_pred"]
                bet_placed = int(s.get("bet_session") or 0) == sid
                if not bet_placed:
                    key_log(key, "error", f"[V10] ⚠️ Phiên MD5 #{sid} KHÔNG đặt được cược — clear pending")
                    key_update(key, _clear_pending)
                    s = key_load(key)
                    continue

                win = (pred in ("Tài", "T") and result == "TAI") or (pred in ("Xỉu", "X") and result == "XIU")

                def settle(d):
                    c = dict(d.get("config", {}))
                    st = int(c.get("lose_streak") or 0)
                    bst = int(c.get("bet_streak") or 0)
                    if win:
                        st, bst = 0, 0
                        c["stuck_pred"] = None
                        d["win_count_total"] = int(d.get("win_count_total") or 0) + 1
                    else:
                        d["loss_count_total"] = int(d.get("loss_count_total") or 0) + 1
                        st += 1
                        bst += 1
                        if bst >= 3 and not c.get("stuck_pred"):
                            c["stuck_pred"] = pred
                    c["lose_streak"], c["bet_streak"] = st, bst
                    bet_amt = int(d.get("bet_amount") or 0)
                    bal = int(d.get("balance") or 0)
                    delta = int(bet_amt * 0.98) if win else -bet_amt
                    bal = max(0, bal + delta)
                    d["balance"] = bal
                    d["profit_total"] = int(d.get("profit_total") or 0) + delta
                    d.setdefault("history", []).insert(0, {
                        "ts": datetime.now().strftime("%H:%M:%S %d/%m"), "session": sid, "pred": pred,
                        "result": result, "dices": dices, "tong": tong, "win": win, "amount": bet_amt,
                        "balance_after": bal, "streak": st, "bet_streak": bst,
                        "stuck": c.get("stuck_pred"), "jackpot": jackpot})
                    d["history"] = d["history"][:MAX_HISTORY]
                    for k2 in CLEAR_KEYS:
                        d[k2] = None
                    d["bet_amount"] = 0
                    sym = "T" if result == "TAI" else "X"
                    d["pattern_10"] = ((d.get("pattern_10") or "") + sym)[-10:]
                    if int(c.get("profit_stop") or 0) > 0 and int(d["profit_total"]) >= int(c["profit_stop"]):
                        c["auto"] = False
                        c["paused"] = True
                    d["config"] = c
                    return d

                key_update(key, settle)
                icon = "✅" if win else "❌"
                log = f"{icon} MD5 #{sid}: {pred} → {result} ({'-'.join(map(str, dices))})" + (" 🎰" if jackpot else "")
                key_log(key, "success" if win else "error", log)
                actions.append({"type": "result", "msg": log})
                s = key_load(key)
        key_update(key, lambda d: {**d, "last_session_id": latest_id})
        s = key_load(key)

    # clear pending cũ
    if s.get("pending_session") and int(s["pending_session"]) <= latest_id:
        key_update(key, _clear_pending)
        s = key_load(key)

    # tính dự đoán + gấp thếp
    cfg = s.get("config", {})
    if cfg.get("auto") and not cfg.get("paused") and not s.get("pending_pred"):
        stuck = cfg.get("stuck_pred")
        should_log = int(s.get("last_compute_id") or 0) != latest_id
        stuck_mode = False
        if stuck in ("Tài", "T", "Xỉu", "X"):
            pred_str = "Tài" if stuck in ("Tài", "T") else "Xỉu"
            reason = f"STUCK → theo dự đoán tay thua thứ 3: {stuck}"
            stuck_mode = True
        else:
            res = denius_compute(sessions, latest_id)
            if res["skip"]:
                if should_log:
                    key_log(key, "info", f"[V10] ⏭ BỎ TAY MD5 #{latest_id+1} — {res['reason']}")
                    key_update(key, lambda d: {**d, "last_compute_id": latest_id})
                return actions
            if res["prediction"] is None:
                if should_log:
                    key_log(key, "warn", f"[V10] ⚠️ Không predict MD5 #{latest_id+1} — {res['reason']}")
                    key_update(key, lambda d: {**d, "last_compute_id": latest_id})
                return actions
            pred_str = "Tài" if res["prediction"] == "TAI" else "Xỉu"
            reason = res["reason"]

        bst = int(cfg.get("bet_streak") or 0)
        base = max(1000, int(cfg.get("base_bet") or 10000))
        bal = int(s.get("balance") or 0)
        mult = 2 ** min(bst, 62)
        amount = base * mult
        if bal > 0 and amount > bal:
            amount = bal
        amount = max(1000, amount)
        if bal < 1000:
            key_update(key, lambda d: {**d, "config": {**d["config"], "auto": False, "paused": True}})
            key_log(key, "error", "[V10] 🛑 Balance < 1000đ — dừng auto")
            return actions

        key_update(key, lambda d: {**d, "pending_pred": pred_str, "pending_session": latest_id + 1,
                                   "pending_bet_amount": amount, "last_compute_id": latest_id})
        if should_log:
            if stuck_mode:
                log = f"[V10] 🔄 STUCK MD5 #{latest_id+1}: {pred_str} {amount:,}đ (streak={bst}) | {reason}"
            else:
                res = denius_compute(sessions, latest_id)
                log = (f"[V10] 🎯 MD5 #{latest_id+1} | A={res['A']} B={res['B']} K={res['K']} R={res['R']}"
                       f" | CT: {res['formula']}"
                       + (f" | ĐANG bệt {res['streak_side']} ×{res['streak']}" if res["streak"] >= 2 else " | Bệt: KHÔNG")
                       + (f" | BẺ BỆT: K={res['K']} → {res['bet_result']}" if res["bet_triggered"] else "")
                       + f" | Dự đoán: {pred_str} | Bet: {amount:,}đ ×{mult}")
                if not res["bExact"]:
                    log += f" | ⚠️ B fallback #{res['bActual']} (cần #{res['s22']})"
            key_log(key, "info", log)
            actions.append({"type": "predict", "msg": log})
        s = key_load(key)

    # WS bet
    cfg = s.get("config", {})
    if s.get("pending_pred") and cfg.get("auto") and not cfg.get("paused"):
        if int(s.get("bet_session") or 0) != int(s.get("pending_session") or 0):
            ok, rs = do_ws_bet(key, s, actions)
            if not ok:
                key_update(key, lambda d: {**d, "last_ws_error": rs})
    return actions

def worker_loop(key, tg_cb=None):
    while True:
        s = key_load(key)
        if not s:
            break
        cfg = s.get("config", {})
        if not cfg.get("auto") and not s.get("pending_pred"):
            time.sleep(2)
            continue
        try:
            acts = worker_step(key)
            if tg_cb:
                chat_id = s.get("chat_id")
                if chat_id:
                    for a in acts:
                        try:
                            tg_cb(chat_id, a["msg"])
                        except Exception:
                            pass
        except Exception as e:
            key_log(key, "error", f"[V10] 💥 {e}")
        time.sleep(1)

WORKERS = {}

def ensure_worker(key, chat_id=None, tg_cb=None):
    t = WORKERS.get(key)
    if t and t.is_alive():
        if chat_id:
            key_update(key, lambda d: {**d, "chat_id": chat_id})
        return
    if chat_id:
        key_update(key, lambda d: {**d, "chat_id": chat_id})
    t = threading.Thread(target=worker_loop, args=(key, tg_cb or tg_send), daemon=True)
    WORKERS[key] = t
    t.start()

# ═══════ TELEGRAM ═══════
def tg(method, **kw):
    try:
        return requests.post(f"https://api.telegram.org/bot{TG_CFG['token']}/{method}", json=kw, timeout=15).json()
    except Exception:
        return {}

def tg_send(chat_id, text):
    return tg("sendMessage", chat_id=chat_id, text=text, parse_mode="HTML")

def fmt_state(s):
    cfg = s.get("config", {})
    hist = s.get("history", [])[:10]
    w = int(s.get("win_count_total") or 0)
    l = int(s.get("loss_count_total") or 0)
    lines = [f"<b>👤 {s.get('nickname', '?')}</b> | Số dư: {int(s.get('balance') or 0):,}đ",
             f"✅ {w} / ❌ {l} | Lãi: <b>{int(s.get('profit_total') or 0):+,}đ</b>",
             f"Auto: {'🟢 ON' if cfg.get('auto') and not cfg.get('paused') else '🔴 OFF'}"
             f" | Base: {int(cfg.get('base_bet') or 0):,}đ | Mục tiêu: {int(cfg.get('profit_stop') or 0):,}đ",
             f"Lose streak: {cfg.get('lose_streak', 0)} | Bet streak: {cfg.get('bet_streak', 0)}"
             + (f" | STUCK: {cfg['stuck_pred']}" if cfg.get("stuck_pred") else "")]
    if hist:
        lines.append("\n<b>Lịch sử gần nhất:</b>")
        for h in hist:
            icon = "✅" if h["win"] else "❌"
            lines.append(f"{icon} #{h['session']} {h['pred']} → {h['result']} "
                         f"({'-'.join(map(str, h['dices']))}) {int(h['amount']):,}đ")
    return "\n".join(lines)

def user_index():
    p = os.path.join(DATA_DIR, "user_index.json")
    try:
        with open(p) as f:
            return json.load(f)
    except Exception:
        return {}

def save_user_index(m):
    with open(os.path.join(DATA_DIR, "user_index.json"), "w") as f:
        json.dump(m, f)

def resolve_key(uid):
    return user_index().get(uid)

def handle_update(upd):
    msg = upd.get("message") or upd.get("edited_message")
    if not msg:
        return
    chat_id = msg["chat"]["id"]
    uid = str(msg["from"]["id"])
    text = (msg.get("text") or "").strip()

    # admin AUTO-adopt
    admin = TG_CFG["admin_id"]
    apath = os.path.join(DATA_DIR, "admin.json")
    if admin == "AUTO":
        if not os.path.exists(apath):
            with open(apath, "w") as f:
                json.dump(uid, f)
            tg_send(chat_id, "👑 Bạn là ADMIN đầu tiên!")
        else:
            with open(apath) as f:
                admin = json.load(f)

    if text.startswith("/start") or text.startswith("/help"):
        tg_send(chat_id,
                "🤖 <b>DENIUS BOT v10.0-MD5</b>\n\n"
                "/key &lt;KEY&gt; — nhập key kích hoạt\n"
                "/login &lt;user&gt; &lt;pass&gt; — đăng nhập game\n"
                "/pred — dự đoán phiên kế\n"
                "/auto on|off — bật/tắt auto bet\n"
                "/base &lt;số&gt; — cược gốc\n"
                "/target &lt;số&gt; — mục tiêu lãi (đạt là dừng)\n"
                "/status — trạng thái\n"
                "/logout — thoát")
        return

    if text.startswith("/key"):
        parts = text.split(maxsplit=1)
        if len(parts) < 2:
            tg_send(chat_id, "Dùng: /key KEY_CỦA_BẠN")
            return
        k = parts[1].strip()
        if check_key(k):
            m = user_index()
            m[uid] = k
            save_user_index(m)
            key_update(k, lambda d: {**d, "user": uid, "chat_id": chat_id})
            tg_send(chat_id, f"✅ Key <code>{k}</code> HỢP LỆ! Giờ dùng /login user pass")
        else:
            tg_send(chat_id, "❌ Key không hợp lệ hoặc hết hạn.")
        return

    if text.startswith("/logout"):
        k = resolve_key(uid)
        if k:
            key_update(k, lambda d: {**d, "config": {**d.get("config", {}), "auto": False, "paused": True}, "token": None})
            m = user_index()
            m.pop(uid, None)
            save_user_index(m)
            tg_send(chat_id, "👋 Đã logout, dừng auto.")
        else:
            tg_send(chat_id, "Chưa đăng nhập.")
        return

    # mọi lệnh dưới đây cần key hợp lệ
    k = resolve_key(uid)
    if not k:
        tg_send(chat_id, "🔒 Nhập key trước: /key KEY")
        return
    s = key_load(k)

    if text.startswith("/login"):
        parts = text.split()
        if len(parts) < 3:
            tg_send(chat_id, "Dùng: /login user pass")
            return
        res = game_login(parts[1], parts[2])
        if "_error" in res:
            tg_send(chat_id, "❌ " + res["_error"])
            return

        def f(d):
            d["token"] = res["token"]
            d["nickname"] = res["nickname"]
            d["balance"] = int(res.get("money") or 0)
            d.setdefault("config", {"base_bet": 10000, "profit_stop": 0, "auto": False,
                                    "paused": False, "lose_streak": 0, "bet_streak": 0, "stuck_pred": None})
            return d

        key_update(k, f)
        tg_send(chat_id, f"✅ Đăng nhập: <b>{res['nickname']}</b> | Số dư: {int(res.get('money') or 0):,}đ")
        return

    if text.startswith("/pred"):
        data = fetch_sessions()
        if not data or not data.get("list"):
            tg_send(chat_id, "⚠️ Không lấy được sessions")
            return
        sessions = data["list"]
        latest = 0
        for row in sessions:
            if map_result(row.get("resultTruyenThong")) is not None:
                latest = int(row["id"])
                break
        res = denius_compute(sessions, latest)
        if res["skip"]:
            tg_send(chat_id, f"⏭ BỎ TAY #{latest+1} — {res['reason']}")
            return
        if res["prediction"] is None:
            tg_send(chat_id, f"⚠️ Không predict — {res['reason']}")
            return
        pred = "TÀI 🟢" if res["prediction"] == "TAI" else "XỈU 🔴"
        streak = f"bệt {res['streak_side']} ×{res['streak']}" if res["streak"] >= 2 else "không bệt"
        tg_send(chat_id, f"🎯 <b>MD5 #{latest+1}: {pred}</b>\n"
                         f"A={res['A']} B={res['B']} K={res['K']} R={res['R']}\n"
                         f"{res['formula']}\nBệt: {streak}\n<i>{res['reason']}</i>")
        return

    if text.startswith("/auto"):
        arg = text.split()[-1].lower() if len(text.split()) > 1 else ""
        if not s.get("token"):
            tg_send(chat_id, "🔒 Chưa /login.")
            return
        if arg == "on":
            key_update(k, lambda d: {**d, "config": {**d["config"], "auto": True, "paused": False}})
            ensure_worker(k, chat_id)
            tg_send(chat_id, "🟢 AUTO BET BẬT!")
        elif arg == "off":
            key_update(k, lambda d: {**d, "config": {**d["config"], "auto": False}})
            tg_send(chat_id, "🔴 Auto OFF.")
        else:
            tg_send(chat_id, "Dùng: /auto on hoặc /auto off")
        return

    if text.startswith("/base"):
        try:
            v = max(1000, int(text.split()[1]))
        except Exception:
            tg_send(chat_id, "Dùng: /base 10000")
            return
        key_update(k, lambda d: {**d, "config": {**d["config"], "base_bet": v}})
        tg_send(chat_id, f"✅ Cược gốc: {v:,}đ")
        return

    if text.startswith("/target"):
        try:
            v = max(0, int(text.split()[1]))
        except Exception:
            tg_send(chat_id, "Dùng: /target 50000")
            return
        key_update(k, lambda d: {**d, "config": {**d["config"], "profit_stop": v}})
        tg_send(chat_id, f"✅ Mục tiêu lãi: {v:,}đ")
        return

    if text.startswith("/status"):
        if not s:
            tg_send(chat_id, "Chưa có dữ liệu.")
            return
        ensure_worker(k, chat_id)
        tg_send(chat_id, fmt_state(s))
        return

# ═══════ MAIN ═══════
def test_engine():
    data = fetch_sessions()
    if not data:
        print("❌ sessions API fail")
        return
    sessions = data["list"]
    latest = 0
    for row in sessions:
        if map_result(row.get("resultTruyenThong")) is not None:
            latest = int(row["id"])
            break
    print(json.dumps(denius_compute(sessions, latest), ensure_ascii=False, indent=1))

def main():
    if len(sys.argv) > 1 and sys.argv[1] == "test":
        test_engine()
        return
    print("🤖 DENIUS BOT long-poll started (Ctrl+C để dừng)")
    offset = 0
    while True:
        try:
            r = requests.get(f"https://api.telegram.org/bot{TG_CFG['token']}/getUpdates",
                             params={"offset": offset, "timeout": 30}, timeout=40)
            for upd in r.json().get("result", []):
                offset = upd["update_id"] + 1
                handle_update(upd)
        except KeyboardInterrupt:
            print("bye")
            break
        except Exception as e:
            print("poll err:", e)
            time.sleep(3)

if __name__ == "__main__":
    main()
