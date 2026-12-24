#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
A13TOOLS v12 — A13 CORE UNIFIED ENGINE v2 + BACKTEST 100 PHIÊN + INLINE UI + MULTI-STRATEGY
Chạy:  python3 bot.py            (long-poll Telegram + worker auto + web log)
       python3 bot.py test       (chỉ test thuật toán với sessions API)
       python3 bot.py backtest   (backtest 100 phiên gần nhất)
"""

import base64, hashlib, json, os, random, socket, ssl, struct, sys, threading, time
from datetime import datetime

try:
    import requests
except ImportError:
    print("Thiếu requests: pip install requests")
    sys.exit(1)

import urllib3
urllib3.disable_warnings()

# ═══════ CONFIG ═══════
TG_CFG = {
    "token":    "8619108310:AAFGiq48HDjmRCq_V6lDa2yQD14gCXgmJFg",
    "admin_id": "8588555065",
}
CHECKKEY_URL = "https://ptavqamod.x10.mx/checkkey.php?key={key}&device_id=1"

MIN_BET = 1_000
MAX_BET = 1_000_000_000
MAX_TARGET = 1_000_000_000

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


# ═══════ GAME 2 (LC79) — thêm V17 ═══════
GAME1 = dict(GAME)  # giữ lại game 1
GAME2 = {
    "login_url":    "https://apifo88daigia.tele68.com/api?c=3&un={USER}&pw={PASS_MD5}&cp=R&cl=R&pf=web&at=",
    "lobby_url":    "https://wlb.tele68.com/v1/lobby/auth/login",
    "account_url":  "https://athirdparty.tele68.com/v1/via/account",
    "sessions_api": "https://wtx.tele68.com/v1/tx/sessions",
    "ws_host":      "wtx.tele68.com",
    "ws_path":      "/tx",
    "b_offset":     22,
}
ACTIVE_GAME = {1: GAME1, 2: GAME2}

def active_game(s=None, cfg=None):
    """Trả về dict GAME tương ứng game đang chọn (cfg['game'] = 1 hoặc 2)."""
    try:
        g = int((cfg if cfg is not None else (s or {}).get("config", {})).get("game") or 1)
    except Exception:
        g = 1
    return ACTIVE_GAME.get(g, GAME1)

# ═══════ THUẬT TOÁN LC79 (game 2) ═══════
def lc79_predict(results):
    """
    results: list 'TAI'/'XIU' cũ -> mới. Trả (bên, tên_cầu) hoặc (None, "").
    Cầu bệt: 3 phiên liền -> theo; bệt dài 5+ -> bẻ ngược.
    1-1: đảo; 2-1: theo đa số; không rõ -> theo tay cuối.
    """
    if len(results) < 10:
        return None, ""
    last = results[-1]
    opp = "XIU" if last == "TAI" else "TAI"
    if len(set(results[-3:])) == 1:
        if len(set(results[-5:])) == 1:
            return opp, "bệt dài (bẻ)"
        return last, "bệt (theo)"
    r = results[-4:]
    if r[0] == r[2] and r[1] == r[3] and r[0] != r[1]:
        return opp, "cầu 1-1"
    if r[0] == r[1] != r[2] and r[2] == r[3] and r[1] != r[2]:
        return r[3], "cầu 2-2"
    if r[1] == r[2] and r[0] != r[1] and r[3] != r[1] and r[0] == r[3]:
        return r[3], "cầu 1-1 (muộn)"
    if r[0] == r[1] == r[2] and r[3] != r[2]:
        return r[3], "2-1 (theo đuôi)"
    return last, "theo tay"

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
SESSION.verify = False

DEFAULT_CFG = {
    "base_bet": 10_000,
    "max_bet": MAX_BET,
    "profit_stop": 0,
    "loss_stop": 0,
    "strategy": "martingale",      # martingale | flat | fib | dalembert | paroli
    "stuck_mode": "follow",        # follow | skip | reset
    "min_confidence": 45,          # A13 CORE: ngưỡng tin cậy tối thiểu
    "auto": False,
    "paused": False,
    "lose_streak": 0,
    "win_streak": 0,
    "bet_streak": 0,
    "stuck_pred": None,
    "backtest_mode": "auto",       # auto | always | off
    "backtest_window": 100,        # số phiên backtest
}

STRATEGY_LABELS = {
    "martingale": "Gấp thếp ×2",
    "flat": "Đánh đều",
    "fib": "Fibonacci",
    "dalembert": "D'Alembert",
    "paroli": "Paroli (thắng ×2)",
}

STUCK_LABELS = {
    "follow": "Theo tay thua 3",
    "skip": "Bỏ qua kẹt",
    "reset": "Tự reset",
}

def clamp_bet(v, lo=MIN_BET, hi=MAX_BET):
    return max(lo, min(hi, int(v)))

def fmt_short(n):
    n = int(n or 0)
    sign = "-" if n < 0 else ""
    a = abs(n)
    if a >= 1_000_000_000:
        s = f"{a/1_000_000_000:.2f}".rstrip("0").rstrip(".") + "tỷ"
    elif a >= 1_000_000:
        s = f"{a/1_000_000:.2f}".rstrip("0").rstrip(".") + "M"
    elif a >= 1_000:
        s = f"{a/1_000:.1f}".rstrip("0").rstrip(".") + "k"
    else:
        s = str(a)
    return sign + s

def parse_money_vn(text):
    t = (text or "").strip().lower().replace(",", "").replace(".", "").replace("đ", "").replace(" ", "")
    if not t:
        return None
    mult = 1
    if t.endswith("ty") or t.endswith("tỷ") or t.endswith("b"):
        mult = 1_000_000_000
        t = t[:-2] if t.endswith(("ty", "tỷ")) else t[:-1]
    elif t.endswith("m"):
        mult = 1_000_000
        t = t[:-1]
    elif t.endswith("k"):
        mult = 1_000
        t = t[:-1]
    try:
        val = float(t) * mult
        return int(round(val))
    except Exception:
        return None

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
        cfg = dict(DEFAULT_CFG)
        cfg.update(d.get("config") or {})
        cfg["base_bet"] = clamp_bet(cfg.get("base_bet", 10_000))
        cfg["max_bet"] = clamp_bet(cfg.get("max_bet", MAX_BET))
        cfg["profit_stop"] = max(0, min(MAX_TARGET, int(cfg.get("profit_stop") or 0)))
        cfg["loss_stop"] = max(0, min(MAX_TARGET, int(cfg.get("loss_stop") or 0)))
        cfg["min_confidence"] = max(0, min(100, int(cfg.get("min_confidence") or 45)))
        cfg["backtest_window"] = max(20, min(200, int(cfg.get("backtest_window") or 100)))
        d["config"] = cfg
        key_save(key, d)
        return d

def key_log(key, lvl, msg):
    def f(d):
        d.setdefault("logs", []).insert(0, {"ts": datetime.now().strftime("%H:%M:%S %d/%m"), "level": lvl, "msg": msg})
        d["logs"] = d["logs"][:300]
        return d
    key_update(key, f)

def state_path():
    return os.path.join(DATA_DIR, "ui_state.json")

def ui_state_load():
    try:
        with open(state_path(), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}

def ui_state_save(m):
    with LOCKM:
        with open(state_path(), "w", encoding="utf-8") as f:
            json.dump(m, f, ensure_ascii=False)

def set_awaiting(uid, mode):
    m = ui_state_load()
    if mode:
        m[str(uid)] = mode
    else:
        m.pop(str(uid), None)
    ui_state_save(m)

def get_awaiting(uid):
    return ui_state_load().get(str(uid))

def user_index():
    p = os.path.join(DATA_DIR, "user_index.json")
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}

def save_user_index(m):
    with open(os.path.join(DATA_DIR, "user_index.json"), "w", encoding="utf-8") as f:
        json.dump(m, f)

def resolve_key(uid):
    return user_index().get(str(uid))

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
        j = SESSION.get(active_game()["sessions_api"], timeout=6).json()
        return j if isinstance(j, dict) and j.get("list") else None
    except Exception:
        return None

# ══════════════════════════════════════════════════════════════════
# ═════════════ A13 CORE v2 — UNIFIED ALGORITHM + BACKTEST ═══════
# ══════════════════════════════════════════════════════════════════
MAPR = {"Tài": "TAI", "T": "TAI", "Xỉu": "XIU", "X": "XIU",
        "tai": "TAI", "xiu": "XIU", "TAI": "TAI", "XIU": "XIU",
        "TÀI": "TAI", "XỈU": "XIU"}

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

def _a13_axes(sessions, latest_id, offset=22):
    """Tính 3 trục tín hiệu: A, B, K, R + streak"""
    out = {"ok": False, "A": 0, "B": 0, "K": 0, "R": 0,
           "streak": 0, "streak_side": None, "prev_side": None,
           "bActual": 0, "reason": ""}
    prev = find_session(sessions, latest_id)
    if not prev:
        out["reason"] = f"Không tìm phiên #{latest_id}"
        return out
    prev_side = map_result(prev.get("resultTruyenThong"))
    if prev_side is None:
        out["reason"] = f"Phiên #{latest_id} chưa có kết quả"
        return out
    out["prev_side"] = prev_side

    dices = prev.get("dices") or [0, 0, 0]
    A = int(dices[0] or 0) + (latest_id % 10)
    out["A"] = A

    brow = find_session(sessions, latest_id - offset)
    if brow:
        out["bActual"] = latest_id - offset
    else:
        cand = [r for r in sessions if int(r.get("id", 0)) < latest_id]
        if not cand:
            out["reason"] = f"Không tìm phiên thứ {offset} (#{latest_id - offset})"
            return out
        brow = min(cand, key=lambda r: int(r["id"]))
        out["bActual"] = int(brow["id"])
    bd = brow.get("dices") or [0, 0, 0]
    B = int(bd[0] or 0)
    out["B"] = B

    if B > A:
        K, R = B - A, B - A - 2
    elif A > B:
        K, R = A - B, A - B
    else:
        K, R = 0, 0
    out["K"], out["R"] = K, R

    side, ln = count_streak(sessions)
    out["streak"], out["streak_side"] = ln, side
    out["ok"] = True
    return out

def _a13_base_prediction(axes):
    """Trả về (prediction, skip, parts) từ axes cơ bản"""
    prev_side = axes["prev_side"]
    side, ln = axes["streak_side"], axes["streak"]
    K, R = axes["K"], axes["R"]
    pred = None
    skip = False
    parts = []

    if R == 4:
        skip = True
        parts.append("R=4 → nhiễu, BỎ TAY")
    elif R == 5:
        pred = prev_side
        parts.append(f"R=5 → theo phiên trước ({prev_side})")
    elif 0 <= R < 10:
        pred = "XIU" if prev_side == "TAI" else "TAI"
        parts.append(f"R={R} → bẻ phiên trước ({prev_side}→{pred})")
    elif R >= 10:
        pred = "XIU" if R % 2 == 0 else "TAI"
        parts.append(f"R={R}≥10 → {'chẵn' if R % 2 == 0 else 'lẻ'}→{pred}")
    else:
        pred = "XIU" if abs(R) % 2 == 0 else "TAI"
        parts.append(f"R={R}<0 → |R|={abs(R)} {'chẵn' if abs(R) % 2 == 0 else 'lẻ'}→{pred}")

    if not skip and pred and ln >= 2 and side:
        # THUẬN MODE: bệt luôn theo tay, KHÔNG bẻ
        pred = side
        parts.append(f"THUẬN BỆT (bệt {side}×{ln}): theo tay bệt")

    return pred, skip, parts

# ══════════════════════════════════════════════════════════════════
# ═════════════ BACKTEST 100 PHIÊN ════════════════════════════════
# ══════════════════════════════════════════════════════════════════
def a13_backtest(sessions, window=100):
    """
    Backtest thuật toán trên N phiên gần nhất.
    Trả về dict: {total, win, loss, skip, win_rate, profit_units, details}
    Mỗi phiên i (từ cũ → mới), dùng dữ liệu tới i-1 để dự đoán kết quả i.
    """
    # Lọc các phiên đã có kết quả, sắp xếp id tăng dần
    valid = []
    for r in sessions:
        sid = int(r.get("id", 0))
        res = map_result(r.get("resultTruyenThong"))
        if res in ("TAI", "XIU") and sid > 0:
            valid.append((sid, r, res))
    valid.sort(key=lambda x: x[0])
    if len(valid) < 30:
        return {"ok": False, "reason": "Không đủ dữ liệu (cần ≥30 phiên)"}

    # Lấy window phiên cuối
    valid = valid[-window:] if len(valid) > window else valid
    # Cần ít nhất offset+1 phiên trước để tính axes
    offset = active_game(cfg=cfg)["b_offset"]
    if len(valid) <= offset + 2:
        return {"ok": False, "reason": "Không đủ phiên để backtest (cần > offset)"}

    total = 0
    win = 0
    loss = 0
    skip = 0
    profit_units = 0.0
    details = []

    # Duyệt từ phiên thứ offset+1 trở đi (đủ dữ liệu quá khứ)
    for idx in range(offset + 1, len(valid)):
        target_sid, target_row, target_res = valid[idx]
        # Tập sessions quá khứ: các phiên có id < target_sid
        past = [r for (sid, r, _) in valid[:idx]]
        # Tìm latest_id trong quá khứ (phiên gần nhất trước target)
        past_ids = [int(r.get("id", 0)) for r in past if map_result(r.get("resultTruyenThong")) is not None]
        if not past_ids:
            continue
        latest_id = max(past_ids)
        axes = _a13_axes(past, latest_id, offset)
        if not axes["ok"]:
            skip += 1
            continue
        pred, skip_flag, _ = _a13_base_prediction(axes)
        if skip_flag or pred is None:
            skip += 1
            continue
        total += 1
        if pred == target_res:
            win += 1
            profit_units += 0.98  # giả sử ăn 0.98 đơn vị
        else:
            loss += 1
            profit_units -= 1.0
        if len(details) < 10:
            details.append({"sid": target_sid, "pred": pred, "res": target_res, "win": pred == target_res})

    if total == 0:
        return {"ok": False, "reason": "Không có tín hiệu nào trong backtest"}

    wr = win / total
    return {
        "ok": True,
        "total": total,
        "win": win,
        "loss": loss,
        "skip": skip,
        "win_rate": wr,
        "profit_units": profit_units,
        "details": details,
    }

def a13_confidence(axes, history=None, backtest=None):
    """Điểm tin cậy 0-100, kết hợp backtest nếu có"""
    conf = 50
    R = axes["R"]
    ln = axes["streak"]
    ar = abs(R)
    if ar >= 10:
        conf += 20
    elif ar >= 6:
        conf += 14
    elif ar >= 3:
        conf += 8
    elif ar == 0:
        conf -= 12

    if ln >= 5:
        conf += 16
    elif ln >= 3:
        conf += 10
    elif ln >= 2:
        conf += 6

    if history:
        recent = history[:12]
        if recent:
            wins = sum(1 for h in recent if h.get("win"))
            wr = wins / len(recent)
            if wr >= 0.65:
                conf += 10
            elif wr >= 0.55:
                conf += 5
            elif wr <= 0.35:
                conf -= 10
            elif wr <= 0.45:
                conf -= 5

    if backtest and backtest.get("ok"):
        wr = backtest.get("win_rate", 0.5)
        if wr >= 0.65:
            conf += 15
        elif wr >= 0.55:
            conf += 8
        elif wr <= 0.35:
            conf -= 15
        elif wr <= 0.45:
            conf -= 8

    return max(0, min(100, conf))

def a13_compute(sessions, latest_id, cfg=None, history=None, use_backtest=None):
    """
    A13 CORE v2 — thuật toán hợp nhất + backtest tự động khi cầu không rõ.
    """
    cfg = cfg or {}
    offset = active_game(cfg=cfg)["b_offset"]
    out = {
        "ok": False, "skip": True, "prediction": None,
        "confidence": 0, "formula": "", "reason": "",
        "current": latest_id + 1, "prev": latest_id,
        "s22": latest_id - offset,
        "A": 0, "B": 0, "K": 0, "R": 0,
        "streak": 0, "streak_side": None,
        "bet_triggered": False, "bet_result": None,
        "backtest": None,
    }

    # ═══════ LC79 ALGO (cfg algo=lc79 hoặc game=2) ═══════
    if (cfg.get("algo") or ("lc79" if str(cfg.get("game")) == "2" else "a13")) == "lc79":
        seq = []
        for r in sorted(sessions, key=lambda x: int(x.get("id", 0))):
            m = map_result(r.get("resultTruyenThong"))
            if m:
                seq.append(m)
        side, name = lc79_predict(seq)
        if side is None:
            out["reason"] = f"LC79: {name or 'chưa đủ 10 phiên'} → bỏ tay"
            return out
        out["ok"] = True
        out["skip"] = False
        out["prediction"] = "Tài" if side == "TAI" else "Xỉu"
        out["confidence"] = 60
        out["reason"] = f"LC79 cầu: {name} → {out['prediction']}"
        return out

    axes = _a13_axes(sessions, latest_id, offset)
    out.update({k: axes[k] for k in ("A", "B", "K", "R", "streak", "streak_side")})
    out["formula"] = f"B({axes['B']}) vs A({axes['A']}) → K={axes['K']} → R={axes['R']}"
    if not axes["ok"]:
        out["reason"] = axes["reason"]
        return out

    pred, skip, parts = _a13_base_prediction(axes)
    R = axes["R"]
    prev_side = axes["prev_side"]
    side, ln = axes["streak_side"], axes["streak"]
    K = axes["K"]

    # ═══════ BACKTEST khi cầu không rõ ═══════
    bt_mode = cfg.get("backtest_mode", "auto")
    need_bt = False
    if bt_mode == "always":
        need_bt = True
    elif bt_mode == "auto":
        # Cầu không rõ: R trong khoảng không chắc chắn, hoặc R=4, hoặc confidence thấp
        if R == 4 or (0 <= R < 3) or (R < 0 and abs(R) < 3):
            need_bt = True
        # Hoặc khi chưa có tín hiệu rõ
        if skip:
            need_bt = True

    if need_bt:
        bt = a13_backtest(sessions, int(cfg.get("backtest_window") or 100))
        out["backtest"] = bt
        if bt.get("ok"):
            bt_wr = bt["win_rate"]
            bt_total = bt["total"]
            parts.append(f"BT{bt_total}p: WR={bt_wr*100:.1f}% (W{bt['win']}/L{bt['loss']})")
            # Nếu backtest cho thấy win rate thấp → bỏ tay
            if bt_wr < 0.45 and bt_total >= 20:
                skip = True
                pred = None
                parts.append(f"BT WR thấp ({bt_wr*100:.1f}%) → BỎ TAY")
            # Nếu backtest rất tốt và có tín hiệu → tăng confidence
            elif bt_wr >= 0.60 and not skip:
                parts.append(f"BT tốt → tăng độ tin cậy")
        else:
            parts.append(f"BT fail: {bt.get('reason','?')}")

    # ═══════ THUẬN BỆT (theo tay bệt, KHÔNG bẻ) ═══════
    if not skip and pred and ln >= 2 and side:
        out["bet_triggered"] = True
        out["bet_result"] = side
        pred = side
        parts.append(f"THUẬN BỆT (bệt {side}×{ln}): theo tay bệt, conf+)")

    # ═══════ Confidence ═══════
    conf = a13_confidence(axes, history, out.get("backtest"))
    out["confidence"] = conf

    min_conf = int(cfg.get("min_confidence") or 45)
    if not skip and pred and conf < min_conf:
        parts.append(f"conf={conf}% < {min_conf}% → BỎ TAY")
        skip = True
        pred = None

    out["skip"] = skip
    out["prediction"] = pred
    out["ok"] = True
    out["reason"] = " | ".join(parts) if parts else "Không tín hiệu"
    return out

def a13_size(cfg, bal, streak_loss, streak_win, streak_bet):
    """Kích thước cược thích ứng"""
    base = clamp_bet(cfg.get("base_bet") or 10_000)
    cap = clamp_bet(cfg.get("max_bet") or MAX_BET)
    strat = cfg.get("strategy") or "martingale"

    if strat == "flat":
        amt = base
    elif strat == "fib":
        fib = [1, 1, 2, 3, 5, 8, 13, 21, 34, 55, 89, 144, 233, 377, 610, 987]
        idx = min(streak_bet, len(fib) - 1)
        amt = base * fib[idx]
    elif strat == "dalembert":
        units = max(1, 1 + streak_loss - (streak_win // 2))
        amt = base * units
    elif strat == "paroli":
        amt = base * (2 ** min(streak_win, 6))
    else:
        amt = base * (2 ** min(streak_bet, 30))

    if streak_loss >= 5:
        amt = int(amt * 0.5)
    elif streak_win >= 3:
        amt = int(amt * 1.25)

    amt = min(amt, cap)
    if bal > 0:
        amt = min(amt, bal)
    return clamp_bet(amt)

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
    amount = clamp_bet(s.get("pending_bet_amount") or 10_000)

    gm = active_game(s)
    NS = "/" + gm["ws_path"].strip("/")  # '/txmd5' (game 1) hoặc '/tx' (game 2)
    ws = TinyWS(gm["ws_host"], 443, gm["ws_path"].rstrip("/") + "/?EIO=4&transport=websocket",
                ["Authorization: Bearer " + s["token"]])
    if not ws.connect():
        key_log(key, "error", f"[A13-WS] ❌ Connect fail: {ws.error}")
        return False, "Connect: " + ws.error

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
                    ws.send_raw("40" + NS + "," + auth)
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
                if sio.startswith("0" + NS + ","):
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
                if body.startswith(NS + ","):
                    body = body[len(NS) + 1:]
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
                        ws.send_raw("42" + NS + "," + json.dumps(["bet", {"type": side, "amount": amount}], ensure_ascii=False))
                        done = True
                        key_log(key, "success", f"[A13-WS] 💰 Bet SENT #{ps} {side} {amount:,}")
                        actions.append({"type": "bet", "msg": f"💰 Bet #{ps} {side} {amount:,}đ"})
                        key_update(key, lambda dd: {**dd, "bet_session": ps, "bet_amount": amount})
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
                                if b2.startswith(NS + ","):
                                    b2 = b2[len(NS) + 1:]
                                try:
                                    m2 = json.loads(b2)
                                except Exception:
                                    continue
                                if isinstance(m2, list) and m2 and m2[0] == "bet-result":
                                    key_log(key, "success", "[A13-WS] ✅ Bet ACK")
                                    if isinstance(m2[1], dict) and "postBalance" in m2[1]:
                                        pb = m2[1]["postBalance"]
                                        key_update(key, lambda dd: {**dd, "last_post_balance": pb})
                        return True, "Bet sent + ack"
                if ev == "session-result":
                    return False, "Session settled before bet"
        reason = f"Timeout 8s — stage={stage}"
        if joined and not saw_betting:
            reason += " (không bắt được BETTING)"
        key_log(key, "error", "[A13-WS] ❌ " + reason)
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

    profit_now = int(s.get("profit_total") or 0)
    p_target = int(cfg.get("profit_stop") or 0)
    l_stop = int(cfg.get("loss_stop") or 0)

    if not s.get("pending_pred"):
        if p_target > 0 and profit_now >= p_target:
            key_update(key, lambda d: {**d, "config": {**d["config"], "auto": False, "paused": True}})
            key_log(key, "success", f"🎉 ĐẠT MỤC TIÊU +{p_target:,}đ")
            actions.append({"type": "stop", "msg": f"🎉 Đạt mục tiêu lãi +{p_target:,}đ — tự dừng auto."})
            return actions
        if l_stop > 0 and profit_now <= -l_stop:
            key_update(key, lambda d: {**d, "config": {**d["config"], "auto": False, "paused": True}})
            key_log(key, "error", f"🛑 CHẠM CẮT LỖ -{l_stop:,}đ")
            actions.append({"type": "stop", "msg": f"🛑 Chạm ngưỡng cắt lỗ -{l_stop:,}đ — tự dừng auto."})
            return actions

    data = fetch_sessions()
    if not data or not data.get("list"):
        if time.time() - float(s.get("last_api_fail_log") or 0) > 60:
            key_log(key, "warn", "[A13] ⚠️ sessions API fail")
            key_update(key, lambda d: {**d, "last_api_fail_log": time.time()})
        return actions
    sessions = data["list"]

    latest_id = 0
    for row in sessions:
        if map_result(row.get("resultTruyenThong")) is not None:
            latest_id = int(row["id"])
            break
    if latest_id == 0:
        return actions

    last_id = int(s.get("last_session_id") or 0)
    if last_id == 0:
        key_update(key, lambda d: {**d, "last_session_id": latest_id})
        key_log(key, "info", f"[A13] 📡 Baseline #{latest_id}")
        return actions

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
                    key_log(key, "error", f"[A13] ⚠️ Phiên #{sid} KHÔNG đặt được cược")
                    key_update(key, _clear_pending)
                    s = key_load(key)
                    continue

                win = (pred in ("Tài", "T") and result == "TAI") or (pred in ("Xỉu", "X") and result == "XIU")

                def settle(d):
                    c = dict(d.get("config", {}))
                    st = int(c.get("lose_streak") or 0)
                    wst = int(c.get("win_streak") or 0)
                    bst = int(c.get("bet_streak") or 0)
                    if win:
                        st, bst = 0, 0
                        wst += 1
                        c["stuck_pred"] = None
                        d["win_count_total"] = int(d.get("win_count_total") or 0) + 1
                    else:
                        d["loss_count_total"] = int(d.get("loss_count_total") or 0) + 1
                        st += 1
                        wst = 0
                        bst += 1
                        if bst >= 3 and not c.get("stuck_pred"):
                            c["stuck_pred"] = pred
                    c["lose_streak"], c["win_streak"], c["bet_streak"] = st, wst, bst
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
                    pt = int(c.get("profit_stop") or 0)
                    ls = int(c.get("loss_stop") or 0)
                    if (pt > 0 and int(d["profit_total"]) >= pt) or (ls > 0 and int(d["profit_total"]) <= -ls):
                        c["auto"] = False
                        c["paused"] = True
                    d["config"] = c
                    return d

                key_update(key, settle)
                icon = "✅" if win else "❌"
                log = f"{icon} #{sid}: {pred} → {result} ({'-'.join(map(str, dices))})" + (" 🎰" if jackpot else "")
                key_log(key, "success" if win else "error", log)
                actions.append({"type": "result", "msg": log})
                s = key_load(key)
        key_update(key, lambda d: {**d, "last_session_id": latest_id})
        s = key_load(key)

    if s.get("pending_session") and int(s["pending_session"]) <= latest_id:
        key_update(key, _clear_pending)
        s = key_load(key)

    cfg = s.get("config", {})
    if cfg.get("auto") and not cfg.get("paused") and not s.get("pending_pred"):
        stuck = cfg.get("stuck_pred")
        stuck_mode = cfg.get("stuck_mode") or "follow"
        should_log = int(s.get("last_compute_id") or 0) != latest_id
        conf_shown = 0

        if stuck in ("Tài", "T", "Xỉu", "X") and stuck_mode == "follow":
            pred_str = "Tài" if stuck in ("Tài", "T") else "Xỉu"
            conf_shown = 100
        else:
            if stuck and stuck_mode == "reset":
                key_update(key, lambda d: {**d, "config": {**d["config"], "stuck_pred": None, "bet_streak": 0, "lose_streak": 0}})
                s = key_load(key)
                cfg = s.get("config", {})
            res = a13_compute(sessions, latest_id, cfg, s.get("history"))
            if res["skip"] or res["prediction"] is None:
                if should_log:
                    key_log(key, "info", f"[A13] ⏭ BỎ TAY #{latest_id+1} — {res['reason']}")
                    key_update(key, lambda d: {**d, "last_compute_id": latest_id})
                return actions
            pred_str = "Tài" if res["prediction"] == "TAI" else "Xỉu"
            conf_shown = res["confidence"]

        bal = int(s.get("balance") or 0)
        if bal < MIN_BET:
            key_update(key, lambda d: {**d, "config": {**d["config"], "auto": False, "paused": True}})
            key_log(key, "error", f"[A13] 🛑 Balance < {MIN_BET:,}đ — dừng auto")
            return actions

        amount = a13_size(cfg, bal,
                          int(cfg.get("lose_streak") or 0),
                          int(cfg.get("win_streak") or 0),
                          int(cfg.get("bet_streak") or 0))
        key_update(key, lambda d: {**d, "pending_pred": pred_str, "pending_session": latest_id + 1,
                                   "pending_bet_amount": amount, "last_compute_id": latest_id})
        if should_log:
            log = f"[A13] 🎯 #{latest_id+1}: {pred_str} | Conf={conf_shown}% | {fmt_short(amount)} ({STRATEGY_LABELS.get(cfg.get('strategy'), 'martingale')})"
            key_log(key, "info", log)
            actions.append({"type": "predict", "msg": log})
        s = key_load(key)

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
            key_log(key, "error", f"[A13] 💥 {e}")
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

# ═══════ TELEGRAM INLINE UI ═══════
def tg(method, **kw):
    try:
        return requests.post(f"https://api.telegram.org/bot{TG_CFG['token']}/{method}", json=kw, timeout=15).json()
    except Exception:
        return {}

def tg_send(chat_id, text, kb=None):
    kw = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
    if kb is not None:
        kw["reply_markup"] = {"inline_keyboard": kb}
    return tg("sendMessage", **kw)

def tg_edit(chat_id, message_id, text, kb):
    res = tg("editMessageText", chat_id=chat_id, message_id=message_id, text=text,
             parse_mode="HTML", reply_markup={"inline_keyboard": kb})
    if not res.get("ok"):
        return tg_send(chat_id, text, kb)
    return res

def tg_answer_cb(cb_id, text=None, alert=False):
    kw = {"callback_query_id": cb_id, "show_alert": alert}
    if text:
        kw["text"] = text[:190]
    return tg("answerCallbackQuery", **kw)

def kb_auth():
    return [
        [{"text": "🔑 Nhập Key kích hoạt", "callback_data": "ui:ask_key"}],
        [{"text": "🔄 Kiểm tra lại", "callback_data": "ui:home"}],
    ]

def kb_login():
    return [
        [{"text": "🎮 Đăng nhập game", "callback_data": "ui:ask_login"}],
        [{"text": "🔑 Đổi Key", "callback_data": "ui:ask_key"}, {"text": "👋 Thoát", "callback_data": "ui:logout"}],
    ]

def kb_home(s):
    cfg = s.get("config", {})
    gsel = int(cfg.get("game") or 1)
    algo_lbl = "LC79" if (int(cfg.get("game") or 1) == 2 or cfg.get("algo") == "lc79") else "A13"
    game_rows = [[
        {"text": f"🎮 Game 1 (MD5)", "callback_data": "ui:game:1"},
        {"text": f"🎮 Game 2 (LC79)", "callback_data": "ui:game:2"},
    ], [
        {"text": f"🧠 Thuật toán: {algo_lbl}", "callback_data": "ui:algo"},
    ]]

    auto_on = bool(cfg.get("auto")) and not bool(cfg.get("paused"))
    return game_rows + [
        [
            {"text": "🟢 BẬT AUTO" if not auto_on else "🔴 TẮT AUTO", "callback_data": f"ui:auto:{'off' if auto_on else 'on'}"},
            {"text": "🧠 Soi cầu A13", "callback_data": "ui:menu_a13"},
        ],
        [
            {"text": f"🎲 Cược: {fmt_short(cfg.get('base_bet', 10000))}", "callback_data": "ui:menu_base"},
            {"text": f"🏆 Mục tiêu: {fmt_short(cfg.get('profit_stop', 0)) if cfg.get('profit_stop') else 'OFF'}", "callback_data": "ui:menu_target"},
        ],
        [
            {"text": f"📈 Vốn: {STRATEGY_LABELS.get(cfg.get('strategy'), 'martingale')}", "callback_data": "ui:menu_strat"},
            {"text": "🛡️ Cắt lỗ & Trần", "callback_data": "ui:menu_risk"},
        ],
        [
            {"text": "📜 Lịch sử & Log", "callback_data": "ui:hist"},
            {"text": "🧠 Cấu hình AI", "callback_data": "ui:menu_ai"},
        ],
        [
            {"text": "📊 Backtest 100 phiên", "callback_data": "ui:backtest"},
            {"text": "🔄 Làm mới", "callback_data": "ui:home"},
        ],
        [
            {"text": "👋 Logout", "callback_data": "ui:logout"},
        ],
    ]

def kb_base():
    presets = [
        [("1k", 1_000), ("10k", 10_000), ("50k", 50_000), ("100k", 100_000)],
        [("500k", 500_000), ("1M", 1_000_000), ("5M", 5_000_000), ("10M", 10_000_000)],
        [("50M", 50_000_000), ("100M", 100_000_000), ("500M", 500_000_000), ("1 tỷ", 1_000_000_000)],
    ]
    rows = [[{"text": lbl, "callback_data": f"ui:set_base:{val}"} for lbl, val in row] for row in presets]
    rows.append([{"text": "✍️ Nhập số tùy chỉnh (1k - 1 tỷ)", "callback_data": "ui:ask_base"}])
    rows.append([{"text": "« Menu", "callback_data": "ui:home"}])
    return rows

def kb_target():
    presets = [
        [("Tắt", 0), ("50k", 50_000), ("100k", 100_000), ("500k", 500_000)],
        [("1M", 1_000_000), ("5M", 5_000_000), ("10M", 10_000_000), ("50M", 50_000_000)],
        [("100M", 100_000_000), ("500M", 500_000_000), ("1 tỷ", 1_000_000_000)],
    ]
    rows = [[{"text": lbl, "callback_data": f"ui:set_target:{val}"} for lbl, val in row] for row in presets]
    rows.append([{"text": "✍️ Nhập mục tiêu tùy chỉnh", "callback_data": "ui:ask_target"}])
    rows.append([{"text": "« Menu", "callback_data": "ui:home"}])
    return rows

def kb_strat(cur):
    rows = [
        [{"text": ("✅ " if cur == k else "") + v, "callback_data": f"ui:set_strat:{k}"}]
        for k, v in STRATEGY_LABELS.items()
    ]
    rows.append([{"text": "« Menu", "callback_data": "ui:home"}])
    return rows

def kb_risk(cfg):
    sm = cfg.get("stuck_mode") or "follow"
    return [
        [
            {"text": "🛑 Cắt lỗ 100k", "callback_data": "ui:set_loss:100000"},
            {"text": "🛑 500k", "callback_data": "ui:set_loss:500000"},
            {"text": "🛑 5M", "callback_data": "ui:set_loss:5000000"},
            {"text": "Tắt", "callback_data": "ui:set_loss:0"},
        ],
        [{"text": "✍️ Nhập ngưỡng cắt lỗ tùy chỉnh", "callback_data": "ui:ask_loss"}],
        [
            {"text": "🧱 Trần 10M", "callback_data": "ui:set_max:10000000"},
            {"text": "🧱 100M", "callback_data": "ui:set_max:100000000"},
            {"text": "🧱 1 tỷ", "callback_data": "ui:set_max:1000000000"},
        ],
        [
            {"text": ("✅ " if sm == k else "") + v, "callback_data": f"ui:set_stuck:{k}"}
            for k, v in STUCK_LABELS.items()
        ],
        [{"text": "« Menu", "callback_data": "ui:home"}],
    ]

def kb_ai(cfg):
    mc = int(cfg.get("min_confidence") or 45)
    btm = cfg.get("backtest_mode") or "auto"
    btw = int(cfg.get("backtest_window") or 100)
    return [
        [
            {"text": ("✅ " if mc == 30 else "") + "30% (Liều)", "callback_data": "ui:set_conf:30"},
            {"text": ("✅ " if mc == 45 else "") + "45% (Cân bằng)", "callback_data": "ui:set_conf:45"},
        ],
        [
            {"text": ("✅ " if mc == 60 else "") + "60% (Chắc)", "callback_data": "ui:set_conf:60"},
            {"text": ("✅ " if mc == 75 else "") + "75% (Rất chắc)", "callback_data": "ui:set_conf:75"},
        ],
        [{"text": "✍️ Nhập ngưỡng tùy chỉnh (0-100)", "callback_data": "ui:ask_conf"}],
        [
            {"text": ("✅ " if btm == "auto" else "") + "BT Auto", "callback_data": "ui:set_btm:auto"},
            {"text": ("✅ " if btm == "always" else "") + "BT Always", "callback_data": "ui:set_btm:always"},
            {"text": ("✅ " if btm == "off" else "") + "BT Off", "callback_data": "ui:set_btm:off"},
        ],
        [{"text": f"📊 Cửa sổ backtest: {btw} phiên", "callback_data": "ui:ask_btw"}],
        [{"text": "« Menu", "callback_data": "ui:home"}],
    ]

def fmt_home(s):
    cfg = s.get("config", {})
    w = int(s.get("win_count_total") or 0)
    l = int(s.get("loss_count_total") or 0)
    prof = int(s.get("profit_total") or 0)
    auto_on = bool(cfg.get("auto")) and not bool(cfg.get("paused"))
    target = int(cfg.get("profit_stop") or 0)
    loss_stop = int(cfg.get("loss_stop") or 0)
    pct = f" ({prof*100//target}%)" if target > 0 else ""
    lines = [
        f"🤖 <b>A13TOOLS v12</b> — <b>{s.get('nickname', '?')}</b>",
        f"💰 Số dư: <b>{int(s.get('balance') or 0):,}đ</b>",
        f"📊 Thắng/Thua: <b>{w}</b> / <b>{l}</b> | Lãi: <b>{prof:+,}đ</b>{pct}",
        f"⚙️ Auto: <b>{'🟢 ON' if auto_on else '🔴 OFF'}</b>",
        f"🎲 Cược gốc: <b>{int(cfg.get('base_bet') or 0):,}đ</b> | Trần: <b>{fmt_short(cfg.get('max_bet') or MAX_BET)}</b>",
        f"🎯 Mục tiêu: <b>{f'+{target:,}đ' if target else 'Không'}</b> | Cắt lỗ: <b>{f'-{loss_stop:,}đ' if loss_stop else 'Không'}</b>",
        f"📈 Vốn: <b>{STRATEGY_LABELS.get(cfg.get('strategy'), 'martingale')}</b> | 🧠 A13 CORE v2 (Conf≥{cfg.get('min_confidence', 45)}%)",
        f"🔥 Lose: {cfg.get('lose_streak', 0)} | Win: {cfg.get('win_streak', 0)} | Bet streak: {cfg.get('bet_streak', 0)}",
        f"📊 Backtest: <b>{cfg.get('backtest_mode', 'auto')}</b> | Cửa sổ: <b>{cfg.get('backtest_window', 100)}</b>",
    ]
    if s.get("pending_pred"):
        lines.append(f"⏳ Đang chờ #{s.get('pending_session')}: <b>{s.get('pending_pred')}</b> ({int(s.get('pending_bet_amount') or 0):,}đ)")
    return "\n".join(lines)

def render_ui(chat_id, uid, msg_id=None, notice=None):
    k = resolve_key(uid)
    prefix = f"<i>{notice}</i>\n\n" if notice else ""
    if not k:
        txt = prefix + "🔒 <b>Chào mừng đến A13TOOLS</b>\nBấm nút bên dưới để nhập Key kích hoạt."
        kb = kb_auth()
    else:
        s = key_load(k)
        if not s.get("token"):
            txt = prefix + f"✅ Key đã gắn.\nBấm <b>Đăng nhập game</b> để bắt đầu."
            kb = kb_login()
        else:
            txt = prefix + fmt_home(s)
            kb = kb_home(s)
    if msg_id:
        tg_edit(chat_id, msg_id, txt, kb)
    else:
        tg_send(chat_id, txt, kb)

def handle_callback(cb):
    chat_id = cb["message"]["chat"]["id"]
    msg_id = cb["message"]["message_id"]
    uid = str(cb["from"]["id"])
    data = cb.get("data") or ""

    if data == "ui:home":
        set_awaiting(uid, None)
        tg_answer_cb(cb["id"])
        render_ui(chat_id, uid, msg_id)
        return

    if data == "ui:ask_key":
        set_awaiting(uid, "key")
        tg_answer_cb(cb["id"])
        tg_edit(chat_id, msg_id, "🔑 <b>Nhập Key kích hoạt</b>\nGửi tin nhắn chứa Key của bạn (ví dụ: <code>ABC-123</code>).", [[{"text": "« Hủy", "callback_data": "ui:home"}]])
        return

    if data == "ui:ask_login":
        set_awaiting(uid, "login")
        tg_answer_cb(cb["id"])
        tg_edit(chat_id, msg_id, "🎮 <b>Đăng nhập game</b>\nGửi theo cú pháp: <code>taikhoan matkhau</code>", [[{"text": "« Hủy", "callback_data": "ui:home"}]])
        return

    if data == "ui:logout":
        set_awaiting(uid, None)
        k = resolve_key(uid)
        if k:
            key_update(k, lambda d: {**d, "config": {**d.get("config", {}), "auto": False, "paused": True}, "token": None})
            m = user_index()
            m.pop(uid, None)
            save_user_index(m)
        tg_answer_cb(cb["id"], "Đã đăng xuất")
        render_ui(chat_id, uid, msg_id, "👋 Đã thoát phiên và dừng auto.")
        return

    k = resolve_key(uid)
    if not k:
        tg_answer_cb(cb["id"], "Cần nhập Key trước", alert=True)
        render_ui(chat_id, uid, msg_id)
        return
    s = key_load(k)

    if data == "ui:menu_base":
        tg_answer_cb(cb["id"])
        tg_edit(chat_id, msg_id, f"🎲 <b>Chọn cược gốc (1.000đ – 1.000.000.000đ)</b>\nHiện tại: <b>{int(s.get('config',{}).get('base_bet',10000)):,}đ</b>", kb_base())
        return
    if data == "ui:ask_base":
        set_awaiting(uid, "base")
        tg_answer_cb(cb["id"])
        tg_edit(chat_id, msg_id, "✍️ <b>Nhập cược gốc</b>\nVD: <code>1000</code>, <code>250k</code>, <code>2.5m</code>, <code>1ty</code> (1k – 1 tỷ)", [[{"text": "« Quay lại", "callback_data": "ui:menu_base"}]])
        return
    if data.startswith("ui:set_base:"):
        v = clamp_bet(int(data.split(":")[2]))
        key_update(k, lambda d: {**d, "config": {**d.get("config", {}), "base_bet": v}})
        tg_answer_cb(cb["id"], f"Cược gốc: {fmt_short(v)}")
        render_ui(chat_id, uid, msg_id, f"✅ Đã đặt cược gốc: <b>{v:,}đ</b>")
        return

    if data == "ui:menu_target":
        tg_answer_cb(cb["id"])
        tg_edit(chat_id, msg_id, f"🎯 <b>Chọn mục tiêu lãi</b>\nHiện tại: <b>{int(s.get('config',{}).get('profit_stop',0)):,}đ</b>", kb_target())
        return
    if data == "ui:ask_target":
        set_awaiting(uid, "target")
        tg_answer_cb(cb["id"])
        tg_edit(chat_id, msg_id, "✍️ <b>Nhập mục tiêu lãi</b>\nGửi <code>0</code> để tắt, hoặc VD: <code>500k</code>, <code>10m</code>, <code>1ty</code>", [[{"text": "« Quay lại", "callback_data": "ui:menu_target"}]])
        return
    if data.startswith("ui:set_target:"):
        v = max(0, min(MAX_TARGET, int(data.split(":")[2])))
        key_update(k, lambda d: {**d, "config": {**d.get("config", {}), "profit_stop": v}})
        tg_answer_cb(cb["id"], f"Mục tiêu: {fmt_short(v) if v else 'OFF'}")
        render_ui(chat_id, uid, msg_id, f"✅ Đã đặt mục tiêu lãi: <b>{v:,}đ</b>")
        return

    if data == "ui:menu_strat":
        cur = s.get("config", {}).get("strategy", "martingale")
        tg_answer_cb(cb["id"])
        tg_edit(chat_id, msg_id, "📈 <b>Chọn chiến thuật quản lý vốn</b>", kb_strat(cur))
        return
    if data.startswith("ui:set_strat:"):
        st = data.split(":")[2]
        if st in STRATEGY_LABELS:
            key_update(k, lambda d: {**d, "config": {**d.get("config", {}), "strategy": st, "bet_streak": 0, "win_streak": 0}})
        tg_answer_cb(cb["id"], STRATEGY_LABELS.get(st, st))
        render_ui(chat_id, uid, msg_id, f"✅ Chiến thuật vốn: <b>{STRATEGY_LABELS.get(st, st)}</b>")
        return

    if data == "ui:menu_risk":
        tg_answer_cb(cb["id"])
        tg_edit(chat_id, msg_id, "🛡️ <b>Cắt lỗ, Trần cược & Xử lý kẹt</b>", kb_risk(s.get("config", {})))
        return
    if data == "ui:ask_loss":
        set_awaiting(uid, "loss")
        tg_answer_cb(cb["id"])
        tg_edit(chat_id, msg_id, "🛑 <b>Nhập ngưỡng cắt lỗ</b>\nGửi <code>0</code> để tắt, VD: <code>2m</code>, <code>50m</code>", [[{"text": "« Quay lại", "callback_data": "ui:menu_risk"}]])
        return
    if data.startswith("ui:set_loss:"):
        v = max(0, min(MAX_TARGET, int(data.split(":")[2])))
        key_update(k, lambda d: {**d, "config": {**d.get("config", {}), "loss_stop": v}})
        tg_answer_cb(cb["id"], f"Cắt lỗ: {fmt_short(v) if v else 'OFF'}")
        render_ui(chat_id, uid, msg_id, f"✅ Cắt lỗ: <b>{v:,}đ</b>")
        return
    if data.startswith("ui:set_max:"):
        v = clamp_bet(int(data.split(":")[2]))
        key_update(k, lambda d: {**d, "config": {**d.get("config", {}), "max_bet": v}})
        tg_answer_cb(cb["id"], f"Trần cược: {fmt_short(v)}")
        render_ui(chat_id, uid, msg_id, f"✅ Trần cược: <b>{v:,}đ</b>")
        return
    if data.startswith("ui:set_stuck:"):
        sm = data.split(":")[2]
        if sm in STUCK_LABELS:
            key_update(k, lambda d: {**d, "config": {**d.get("config", {}), "stuck_mode": sm}})
        tg_answer_cb(cb["id"], STUCK_LABELS.get(sm, sm))
        render_ui(chat_id, uid, msg_id, f"✅ Xử lý kẹt: <b>{STUCK_LABELS.get(sm, sm)}</b>")
        return

    # ═══════ A13 CORE UI ═══════
    if data == "ui:menu_ai":
        tg_answer_cb(cb["id"])
        cfg = s.get("config", {})
        tg_edit(chat_id, msg_id,
                f"🧠 <b>Cấu hình A13 CORE v2</b>\n"
                f"Ngưỡng tin cậy tối thiểu: <b>{int(cfg.get('min_confidence',45))}%</b>\n"
                f"Chế độ backtest: <b>{cfg.get('backtest_mode','auto')}</b>\n"
                f"Cửa sổ backtest: <b>{int(cfg.get('backtest_window',100))}</b> phiên\n"
                f"<i>Khi cầu không rõ, hệ thống tự chạy backtest để quyết định.</i>",
                kb_ai(cfg))
        return
    if data == "ui:ask_conf":
        set_awaiting(uid, "conf")
        tg_answer_cb(cb["id"])
        tg_edit(chat_id, msg_id, "✍️ <b>Nhập ngưỡng tin cậy (0-100)</b>\nVD: <code>55</code>", [[{"text": "« Quay lại", "callback_data": "ui:menu_ai"}]])
        return
    if data.startswith("ui:set_conf:"):
        v = max(0, min(100, int(data.split(":")[2])))
        key_update(k, lambda d: {**d, "config": {**d.get("config", {}), "min_confidence": v}})
        tg_answer_cb(cb["id"], f"Ngưỡng conf: {v}%")
        render_ui(chat_id, uid, msg_id, f"✅ Ngưỡng tin cậy: <b>{v}%</b>")
        return
    if data.startswith("ui:set_btm:"):
        mode = data.split(":")[2]
        if mode in ("auto", "always", "off"):
            key_update(k, lambda d: {**d, "config": {**d.get("config", {}), "backtest_mode": mode}})
        tg_answer_cb(cb["id"], f"Backtest mode: {mode}")
        render_ui(chat_id, uid, msg_id, f"✅ Chế độ backtest: <b>{mode}</b>")
        return
    if data == "ui:ask_btw":
        set_awaiting(uid, "btw")
        tg_answer_cb(cb["id"])
        tg_edit(chat_id, msg_id, "✍️ <b>Nhập cửa sổ backtest (20-200 phiên)</b>\nVD: <code>100</code>", [[{"text": "« Quay lại", "callback_data": "ui:menu_ai"}]])
        return

    if data == "ui:menu_a13":
        tg_answer_cb(cb["id"])
        data_api = fetch_sessions()
        if not data_api or not data_api.get("list"):
            render_ui(chat_id, uid, msg_id, "⚠️ Không lấy được dữ liệu phiên.")
            return
        sessions = data_api["list"]
        latest = 0
        for row in sessions:
            if map_result(row.get("resultTruyenThong")) is not None:
                latest = int(row["id"])
                break
        res = a13_compute(sessions, latest, s.get("config", {}), s.get("history"))
        bt_txt = ""
        if res.get("backtest"):
            bt = res["backtest"]
            if bt.get("ok"):
                bt_txt = (f"\n📊 <b>Backtest {bt['total']} phiên:</b> WR={bt['win_rate']*100:.1f}% "
                          f"(W{bt['win']}/L{bt['loss']}/S{bt['skip']})")
            else:
                bt_txt = f"\n📊 Backtest: {bt.get('reason','?')}"
        if res["skip"] or res["prediction"] is None:
            txt = (f"🧠 <b>A13 CORE — Phiên #{latest+1}</b>\n"
                   f"⏭ <b>BỎ TAY</b>\n"
                   f"A={res['A']} B={res['B']} K={res['K']} R={res['R']} | bệt {res['streak_side']}×{res['streak']}\n"
                   f"<i>{res['reason']}</i>{bt_txt}")
        else:
            pred = "TÀI 🟢" if res["prediction"] == "TAI" else "XỈU 🔴"
            amt = a13_size(s.get("config", {}), int(s.get("balance") or 0),
                           int(s.get("config", {}).get("lose_streak") or 0),
                           int(s.get("config", {}).get("win_streak") or 0),
                           int(s.get("config", {}).get("bet_streak") or 0))
            txt = (f"🧠 <b>A13 CORE — Phiên #{latest+1}</b>\n"
                   f"🎯 <b>{pred}</b> | Confidence: <b>{res['confidence']}%</b>\n"
                   f"A={res['A']} B={res['B']} K={res['K']} R={res['R']} | bệt {res['streak_side']}×{res['streak']}\n"
                   f"Gợi ý cược: <b>{amt:,}đ</b>\n"
                   f"<i>{res['reason']}</i>{bt_txt}")
        tg_edit(chat_id, msg_id, txt, [[{"text": "🔄 Soi lại", "callback_data": "ui:menu_a13"}, {"text": "« Menu", "callback_data": "ui:home"}]])
        return

    if data == "ui:backtest":
        tg_answer_cb(cb["id"])
        data_api = fetch_sessions()
        if not data_api or not data_api.get("list"):
            render_ui(chat_id, uid, msg_id, "⚠️ Không lấy được dữ liệu phiên.")
            return
        sessions = data_api["list"]
        bt = a13_backtest(sessions, int(s.get("config", {}).get("backtest_window", 100)))
        if not bt.get("ok"):
            tg_edit(chat_id, msg_id, f"📊 <b>Backtest thất bại</b>\n<i>{bt.get('reason','?')}</i>",
                    [[{"text": "« Menu", "callback_data": "ui:home"}]])
            return
        wr = bt["win_rate"] * 100
        profit = bt["profit_units"]
        lines = [
            f"📊 <b>BACKTEST {bt['total']} PHIÊN GẦN NHẤT</b>",
            f"🏆 Thắng: <b>{bt['win']}</b> | ❌ Thua: <b>{bt['loss']}</b> | ⏭ Bỏ: <b>{bt['skip']}</b>",
            f"📈 Tỷ lệ thắng: <b>{wr:.1f}%</b>",
            f"💰 Lãi giả lập: <b>{profit:+.1f} đơn vị</b>",
            "",
            "📋 <b>10 phiên gần nhất:</b>",
        ]
        for d in bt["details"]:
            icon = "✅" if d["win"] else "❌"
            lines.append(f"{icon} #{d['sid']}: {d['pred']} → {d['res']}")
        tg_edit(chat_id, msg_id, "\n".join(lines),
                [[{"text": "🔄 Backtest lại", "callback_data": "ui:backtest"}, {"text": "« Menu", "callback_data": "ui:home"}]])
        return

    if data.startswith("ui:game:"):
        g = int(data.split(":")[2])
        key_update(k, lambda d: {**d, "config": {**d.get("config", {}), "game": g}})
        algo_lbl = "LC79" if g == 2 else "A13 CORE"
        tg_answer_cb(cb["id"], f"Đã chọn Game {g} — thuật toán {algo_lbl}")
        render_ui(chat_id, uid, msg_id, f"🎮 Đã chuyển sang Game {g} ({algo_lbl}).")
        return

    if data.startswith("ui:auto:"):
        mode = data.split(":")[2]
        if not s.get("token"):
            tg_answer_cb(cb["id"], "Cần đăng nhập game trước", alert=True)
            render_ui(chat_id, uid, msg_id)
            return
        if mode == "on":
            key_update(k, lambda d: {**d, "config": {**d.get("config", {}), "auto": True, "paused": False}})
            ensure_worker(k, chat_id)
            tg_answer_cb(cb["id"], "Đã BẬT AUTO")
            render_ui(chat_id, uid, msg_id, "🟢 AUTO BET ĐÃ BẬT!")
        else:
            key_update(k, lambda d: {**d, "config": {**d.get("config", {}), "auto": False}})
            tg_answer_cb(cb["id"], "Đã TẮT AUTO")
            render_ui(chat_id, uid, msg_id, "🔴 AUTO BET ĐÃ TẮT.")
        return

    if data == "ui:hist":
        tg_answer_cb(cb["id"])
        hist = (s.get("history") or [])[:8]
        logs = (s.get("logs") or [])[:8]
        lines = ["📜 <b>LỊCH SỬ GẦN NHẤT</b>"]
        if hist:
            for h in hist:
                icon = "✅" if h["win"] else "❌"
                lines.append(f"{icon} #{h['session']} {h['pred']}→{h['result']} ({int(h['amount']):,}đ)")
        else:
            lines.append("<i>Chưa có phiên cược.</i>")
        lines.append("\n🧾 <b>LOG GẦN ĐÂY</b>")
        for l in logs:
            lines.append(f"• [{l['ts'][:5]}] {l['msg']}")
        tg_edit(chat_id, msg_id, "\n".join(lines), [[{"text": "🔄 Làm mới", "callback_data": "ui:hist"}, {"text": "« Menu", "callback_data": "ui:home"}]])
        return

def handle_update(upd):
    if upd.get("callback_query"):
        handle_callback(upd["callback_query"])
        return
    msg = upd.get("message") or upd.get("edited_message")
    if not msg:
        return
    chat_id = msg["chat"]["id"]
    uid = str(msg["from"]["id"])
    text = (msg.get("text") or "").strip()

    admin = TG_CFG["admin_id"]
    apath = os.path.join(DATA_DIR, "admin.json")
    if admin == "AUTO":
        if not os.path.exists(apath):
            with open(apath, "w") as f:
                json.dump(uid, f)
            tg_send(chat_id, "👑 Bạn là ADMIN đầu tiên!")

    awaiting = get_awaiting(uid)
    if awaiting == "key":
        set_awaiting(uid, None)
        if check_key(text):
            m = user_index()
            m[uid] = text
            save_user_index(m)
            key_update(text, lambda d: {**d, "user": uid, "chat_id": chat_id})
            render_ui(chat_id, uid, notice=f"✅ Key <code>{text}</code> hợp lệ!")
        else:
            tg_send(chat_id, "❌ Key không hợp lệ hoặc hết hạn.", kb_auth())
        return

    if awaiting == "login":
        set_awaiting(uid, None)
        k = resolve_key(uid)
        parts = text.split()
        if not k or len(parts) < 2:
            tg_send(chat_id, "❌ Sai định dạng. Gửi <code>taikhoan matkhau</code>.", kb_login())
            return
        res = game_login(parts[0], parts[1])
        if "_error" in res:
            tg_send(chat_id, "❌ " + res["_error"], kb_login())
            return
        def f(d):
            d["token"] = res["token"]
            d["nickname"] = res["nickname"]
            d["balance"] = int(res.get("money") or 0)
            return d
        key_update(k, f)
        render_ui(chat_id, uid, notice=f"✅ Đăng nhập <b>{res['nickname']}</b> thành công!")
        return

    if awaiting in ("base", "target", "loss", "conf", "btw"):
        set_awaiting(uid, None)
        k = resolve_key(uid)
        if awaiting == "conf":
            try:
                v = int(float(text))
            except Exception:
                render_ui(chat_id, uid, notice="⚠️ Giá trị không hợp lệ.")
                return
            v = max(0, min(100, v))
            key_update(k, lambda d: {**d, "config": {**d.get("config", {}), "min_confidence": v}})
            render_ui(chat_id, uid, notice=f"✅ Ngưỡng tin cậy: <b>{v}%</b>")
            return
        if awaiting == "btw":
            try:
                v = int(float(text))
            except Exception:
                render_ui(chat_id, uid, notice="⚠️ Giá trị không hợp lệ.")
                return
            v = max(20, min(200, v))
            key_update(k, lambda d: {**d, "config": {**d.get("config", {}), "backtest_window": v}})
            render_ui(chat_id, uid, notice=f"✅ Cửa sổ backtest: <b>{v}</b> phiên")
            return
        val = parse_money_vn(text)
        if not k or val is None:
            render_ui(chat_id, uid, notice="⚠️ Giá trị không hợp lệ.")
            return
        if awaiting == "base":
            v = clamp_bet(val)
            key_update(k, lambda d: {**d, "config": {**d.get("config", {}), "base_bet": v}})
            render_ui(chat_id, uid, notice=f"✅ Cược gốc: <b>{v:,}đ</b>")
        elif awaiting == "target":
            v = max(0, min(MAX_TARGET, val))
            key_update(k, lambda d: {**d, "config": {**d.get("config", {}), "profit_stop": v}})
            render_ui(chat_id, uid, notice=f"✅ Mục tiêu lãi: <b>{v:,}đ</b>")
        else:
            v = max(0, min(MAX_TARGET, val))
            key_update(k, lambda d: {**d, "config": {**d.get("config", {}), "loss_stop": v}})
            render_ui(chat_id, uid, notice=f"✅ Ngưỡng cắt lỗ: <b>{v:,}đ</b>")
        return

    render_ui(chat_id, uid)

# ═══════ WEB LOG VIEWER ═══════
def web_main(port=8080):
    import glob
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from urllib.parse import urlparse

    PASS = os.environ.get("DENIUS_WEB_PASS", "")
    HTML = """<!DOCTYPE html><html lang="vi"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>A13TOOLS</title><style>body{font-family:system-ui;background:#0b0e14;color:#dbe2ef;padding:20px}pre{background:#11151f;padding:12px;border-radius:10px;overflow:auto}</style></head><body><h2>A13TOOLS Web Log</h2><div id="app">Loading...</div><script>async function r(){const j=await(await fetch('/api/users')).json();document.getElementById('app').innerHTML='<pre>'+JSON.stringify(j,null,2)+'</pre>';}r();setInterval(r,5000);</script></body></html>"""

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            u = urlparse(self.path)
            if u.path == "/api/users":
                users = []
                for f in glob.glob(os.path.join(DATA_DIR, "*.json")):
                    bn = os.path.basename(f)
                    if bn in ("user_index.json", "admin.json", "ui_state.json"): continue
                    try:
                        d = json.load(open(f, encoding="utf-8"))
                        if d.get("user"):
                            users.append({"user": d.get("user"), "nick": d.get("nickname"), "balance": d.get("balance"), "profit": d.get("profit_total"), "config": d.get("config")})
                    except Exception: pass
                body = json.dumps({"users": users}, ensure_ascii=False).encode()
                self.send_response(200); self.send_header("Content-Type", "application/json; charset=utf-8"); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body); return
            body = HTML.encode()
            self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8"); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

    srv = ThreadingHTTPServer(("0.0.0.0", port), H)
    print(f"🌐 Web Log: http://0.0.0.0:{port}" + (" (có mật khẩu)" if PASS else ""))
    try: srv.serve_forever()
    except Exception: pass

# ═══════ MAIN ═══════
def test_engine():
    data = fetch_sessions()
    if not data:
        print("❌ sessions API fail")
        return
    sessions = data["list"]
    latest = max((int(r["id"]) for r in sessions if map_result(r.get("resultTruyenThong")) is not None), default=0)
    res = a13_compute(sessions, latest, DEFAULT_CFG)
    print("═" * 60)
    print("A13 CORE v2 — Live prediction")
    print("═" * 60)
    print(json.dumps(res, ensure_ascii=False, indent=1))
    print("\n" + "═" * 60)
    print("BACKTEST 100 phiên")
    print("═" * 60)
    bt = a13_backtest(sessions, 100)
    print(json.dumps(bt, ensure_ascii=False, indent=1))

def main():
    if len(sys.argv) > 1:
        if sys.argv[1] == "test":
            test_engine()
            return
        if sys.argv[1] == "backtest":
            data = fetch_sessions()
            if not data:
                print("❌ sessions API fail")
                return
            w = int(sys.argv[2]) if len(sys.argv) > 2 else 100
            bt = a13_backtest(data["list"], w)
            print(json.dumps(bt, ensure_ascii=False, indent=1))
            return
    print("🤖 A13TOOLS v12 — A13 CORE v2 + Backtest started")
    web_port = int(os.environ.get("A13_WEB_PORT", os.environ.get("DENIUS_WEB_PORT", "8080")))
    threading.Thread(target=web_main, args=(web_port,), daemon=True).start()
    offset = 0
    while True:
        try:
            r = requests.get(f"https://api.telegram.org/bot{TG_CFG['token']}/getUpdates",
                             params={"offset": offset, "timeout": 30}, timeout=40)
            for upd in r.json().get("result", []):
                offset = upd["update_id"] + 1
                handle_update(upd)
        except KeyboardInterrupt:
            break
        except Exception as e:
            print("poll err:", e)
            time.sleep(3)

if __name__ == "__main__":
    main()