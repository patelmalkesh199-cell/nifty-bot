"""
╔══════════════════════════════════════════════════════════════════════════════╗
║  NIFTY LIVE PRO — Signal Bot  (TradingView Webhook → Telegram)              ║
║  Strategy: EMA + RSI + VWAP + 9:20 | Win Rate: 88.29% | PF: 8.595          ║
║──────────────────────────────────────────────────────────────────────────────║
║  Architecture:                                                               ║
║    TradingView Alert → POST /webhook → Parse → Validate → Telegram Push     ║
║                                                                              ║
║  Requirements:  pip install flask requests python-dotenv pytz               ║
║  Run:           python nifty_signal_bot.py                                  ║
║  Expose:        ngrok http 5000  (copy URL → TradingView alert webhook)     ║
╚══════════════════════════════════════════════════════════════════════════════╝
"""

import os
import json
import logging
import threading
import time
from datetime import datetime, timedelta
from collections import deque

import pytz
import requests
from flask import Flask, request, jsonify
from dotenv import load_dotenv

# ─── Load .env ────────────────────────────────────────────────────────────────
load_dotenv()

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "YOUR_BOT_TOKEN_HERE")
TELEGRAM_CHAT_ID   = os.getenv("TELEGRAM_CHAT_ID",   "YOUR_CHAT_ID_HERE")
WEBHOOK_SECRET     = os.getenv("WEBHOOK_SECRET",     "nifty_secret_2024")
PORT               = int(os.getenv("PORT", 5000))

# ─── Logging ──────────────────────────────────────────────────────────────────
logging.basicConfig(
    level   = logging.INFO,
    format  = "%(asctime)s [%(levelname)s] %(message)s",
    handlers= [
        logging.StreamHandler(),
        logging.FileHandler("signal_bot.log", encoding="utf-8")
    ]
)
log = logging.getLogger("NiftyBot")

# ─── Flask App ────────────────────────────────────────────────────────────────
app = Flask(__name__)

# ─── State Tracking ──────────────────────────────────────────────────────────
IST = pytz.timezone("Asia/Kolkata")

class BotState:
    def __init__(self):
        self.daily_trades      = 0
        self.daily_pnl_pts     = 0.0
        self.active_trade      = None          # dict with current trade info
        self.last_signal_time  = None
        self.signal_history    = deque(maxlen=50)
        self.last_reset_date   = datetime.now(IST).date()

    def reset_daily(self):
        today = datetime.now(IST).date()
        if today != self.last_reset_date:
            self.daily_trades   = 0
            self.daily_pnl_pts  = 0.0
            self.active_trade   = None
            self.last_reset_date = today
            log.info("Daily state reset for %s", today)

    def can_trade(self):
        self.reset_daily()
        if self.daily_trades >= 3:
            return False, "Max 3 trades/day reached"
        if self.daily_pnl_pts <= -150:
            return False, "Daily drawdown limit hit (-150 pts)"
        if self.active_trade is not None:
            return False, "Trade already open"
        now_ist = datetime.now(IST)
        if now_ist.hour < 9 or (now_ist.hour == 9 and now_ist.minute < 20):
            return False, "Before 9:20 AM IST — no trades"
        if now_ist.hour >= 15:
            return False, "After 3:00 PM IST — EOD, no new trades"
        return True, "OK"

state = BotState()

# ══════════════════════════════════════════════════════════════════════════════
#  TELEGRAM HELPERS
# ══════════════════════════════════════════════════════════════════════════════

def send_telegram(message: str, parse_mode: str = "HTML") -> bool:
    """Send a message to Telegram. Returns True on success."""
    if TELEGRAM_BOT_TOKEN == "YOUR_BOT_TOKEN_HERE":
        log.warning("Telegram not configured — printing to console instead")
        print("\n" + "="*60)
        print(message)
        print("="*60 + "\n")
        return True

    url  = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    data = {
        "chat_id"   : TELEGRAM_CHAT_ID,
        "text"      : message,
        "parse_mode": parse_mode
    }
    try:
        resp = requests.post(url, data=data, timeout=10)
        resp.raise_for_status()
        log.info("Telegram message sent successfully")
        return True
    except requests.RequestException as e:
        log.error("Telegram send failed: %s", e)
        return False


def format_entry_signal(data: dict) -> str:
    """Format a rich Telegram HTML message for a new trade signal."""
    direction  = data.get("direction", "").upper()
    price      = float(data.get("price", 0))
    sl         = float(data.get("sl", 0))
    t1         = float(data.get("t1", 0))
    t2         = float(data.get("t2", 0))
    setup      = data.get("setup", "")
    rsi        = data.get("rsi", "")
    vol_ratio  = data.get("vol_ratio", "")
    ema_trend  = data.get("ema_trend", "")

    # Calculate distances
    sl_pts  = abs(price - sl)
    t1_pts  = abs(t1 - price)
    t2_pts  = abs(t2 - price)
    rr1     = round(t1_pts / sl_pts, 2) if sl_pts > 0 else 0
    rr2     = round(t2_pts / sl_pts, 2) if sl_pts > 0 else 0

    ist_now = datetime.now(IST).strftime("%d-%b-%Y %H:%M IST")
    arrow   = "🟢 BUY  ▲" if direction == "BUY" else "🔴 SELL ▼"

    msg = f"""<b>━━━ NIFTY LIVE PRO SIGNAL ━━━</b>

{arrow}

📍 <b>Entry :</b>  <code>{price:.1f}</code>
🛑 <b>SL    :</b>  <code>{sl:.1f}</code>  <i>({sl_pts:.0f} pts)</i>
🎯 <b>T1    :</b>  <code>{t1:.1f}</code>  <i>(1:{rr1} R:R)</i>
🏆 <b>T2    :</b>  <code>{t2:.1f}</code>  <i>(1:{rr2} R:R)</i>

📊 <b>Setup :</b>  {setup}
📈 <b>Trend :</b>  {ema_trend}
📉 <b>RSI   :</b>  {rsi}
🔊 <b>Vol   :</b>  {vol_ratio}×

⏰ <i>{ist_now}</i>
📅 Trades today: {state.daily_trades + 1}/3

<i>Exit 60% at T1 → Move SL to entry → Trail remainder</i>
<b>Close all by 3:00 PM IST.</b>"""
    return msg


def format_exit_signal(data: dict) -> str:
    """Format exit / SL hit message."""
    exit_type = data.get("exit_type", "EXIT").upper()
    price     = float(data.get("price", 0))
    pnl_pts   = float(data.get("pnl_pts", 0))
    ist_now   = datetime.now(IST).strftime("%d-%b-%Y %H:%M IST")

    if pnl_pts > 0:
        emoji  = "✅"
        result = f"+{pnl_pts:.0f} pts PROFIT"
    elif pnl_pts < 0:
        emoji  = "❌"
        result = f"{pnl_pts:.0f} pts LOSS"
    else:
        emoji  = "⚪"
        result = "BREAKEVEN"

    msg = f"""<b>━━━ TRADE CLOSED ━━━</b>

{emoji} <b>{exit_type}</b>

💰 <b>Exit price:</b> <code>{price:.1f}</code>
📊 <b>Result    :</b> {result}
📅 <b>Daily P&L :</b> {state.daily_pnl_pts + pnl_pts:+.0f} pts

⏰ <i>{ist_now}</i>"""
    return msg


def format_status_message() -> str:
    """Daily status / heartbeat message."""
    ist_now = datetime.now(IST).strftime("%d-%b-%Y %H:%M IST")
    trade   = state.active_trade

    active_txt = "None"
    if trade:
        active_txt = (
            f"{trade['direction']} @ {trade['price']:.1f} | "
            f"SL: {trade['sl']:.1f} | T1: {trade['t1']:.1f}"
        )

    msg = f"""<b>━━━ NIFTY BOT STATUS ━━━</b>

🤖 Bot is <b>live and running</b>
⏰ {ist_now}

📊 <b>Today</b>
  Trades  : {state.daily_trades}/3
  P&L     : {state.daily_pnl_pts:+.0f} pts

📍 <b>Active Trade</b>
  {active_txt}

✅ <b>Strategy</b>: EMA + RSI + VWAP 9:20
📈 <b>Backtest</b>: 88.29% win rate | PF 8.595"""
    return msg


# ══════════════════════════════════════════════════════════════════════════════
#  SIGNAL PROCESSING
# ══════════════════════════════════════════════════════════════════════════════

def calculate_sl_targets(direction: str, price: float, atr: float) -> dict:
    """
    Server-side SL/target calculation as a fallback if Pine doesn't send them.
    Uses ATR × 1.2 for SL, 2R and 3R for targets.
    """
    sl_dist = round(atr * 1.2, 1)
    if direction == "BUY":
        sl  = round(price - sl_dist, 1)
        t1  = round(price + sl_dist * 2, 1)
        t2  = round(price + sl_dist * 3, 1)
    else:
        sl  = round(price + sl_dist, 1)
        t1  = round(price - sl_dist * 2, 1)
        t2  = round(price - sl_dist * 3, 1)
    return {"sl": sl, "t1": t1, "t2": t2}


def process_entry(data: dict):
    """Handle a new trade signal."""
    ok, reason = state.can_trade()
    if not ok:
        log.warning("Signal ignored: %s", reason)
        send_telegram(f"⚠️ <b>Signal received but blocked:</b>\n{reason}", "HTML")
        return

    price = float(data.get("price", 0))
    atr   = float(data.get("atr", 50))

    # If Pine script sends SL/targets, use them; otherwise calculate
    if "sl" not in data or float(data["sl"]) == 0:
        calculated = calculate_sl_targets(data["direction"], price, atr)
        data.update(calculated)

    # Update state
    state.active_trade = {
        "direction": data["direction"],
        "price"    : price,
        "sl"       : float(data["sl"]),
        "t1"       : float(data["t1"]),
        "t2"       : float(data["t2"]),
        "entry_time": datetime.now(IST).isoformat()
    }
    state.daily_trades += 1
    state.signal_history.append({"type": "ENTRY", "data": data, "ts": datetime.now(IST).isoformat()})

    log.info("New %s signal: entry=%.1f, SL=%.1f, T1=%.1f, T2=%.1f",
             data["direction"], price, float(data["sl"]), float(data["t1"]), float(data["t2"]))

    send_telegram(format_entry_signal(data), "HTML")


def process_exit(data: dict):
    """Handle a trade exit."""
    price   = float(data.get("price", 0))
    pnl_pts = float(data.get("pnl_pts", 0))

    if state.active_trade:
        entry_px = state.active_trade["price"]
        direction = state.active_trade["direction"]
        if pnl_pts == 0:
            pnl_pts = (price - entry_px) if direction == "BUY" else (entry_px - price)
            data["pnl_pts"] = round(pnl_pts, 1)

    state.daily_pnl_pts += pnl_pts
    state.active_trade   = None
    state.signal_history.append({"type": "EXIT", "data": data, "ts": datetime.now(IST).isoformat()})

    log.info("Exit signal: price=%.1f, P&L=%.1f pts", price, pnl_pts)
    send_telegram(format_exit_signal(data), "HTML")


# ══════════════════════════════════════════════════════════════════════════════
#  FLASK ROUTES
# ══════════════════════════════════════════════════════════════════════════════

@app.route("/", methods=["GET"])
def home():
    """Health check."""
    ist_now = datetime.now(IST).strftime("%d-%b-%Y %H:%M:%S IST")
    return jsonify({
        "status"       : "live",
        "bot"          : "NIFTY LIVE PRO Signal Bot",
        "time_ist"     : ist_now,
        "daily_trades" : state.daily_trades,
        "daily_pnl_pts": state.daily_pnl_pts,
        "active_trade" : state.active_trade is not None
    })


@app.route("/webhook", methods=["POST"])
def webhook():
    """
    TradingView sends a POST here when an alert fires.

    Expected JSON payload (set in TradingView alert message):
    {
      "secret"     : "nifty_secret_2024",
      "type"       : "entry",             ← "entry" | "exit" | "eod_close"
      "direction"  : "BUY",               ← "BUY" | "SELL"
      "price"      : {{close}},
      "sl"         : 0,                   ← 0 = let server calculate
      "t1"         : 0,
      "t2"         : 0,
      "atr"        : {{plot("ATR")}},
      "rsi"        : "{{plot("RSI")}}",
      "vol_ratio"  : "{{plot("Vol Ratio")}}",
      "ema_trend"  : "Bullish",
      "setup"      : "VWAP Pullback"
    }
    """
    try:
        data = request.get_json(force=True, silent=True)
        if data is None:
            # TradingView sometimes sends text — try to parse
            raw = request.get_data(as_text=True)
            data = json.loads(raw)
    except Exception as e:
        log.error("Failed to parse webhook body: %s", e)
        return jsonify({"error": "Invalid JSON"}), 400

    log.info("Webhook received: %s", json.dumps(data, indent=2))

    # ── Secret validation ────────────────────────────────────────────────────
    if data.get("secret") != WEBHOOK_SECRET:
        log.warning("Invalid webhook secret!")
        return jsonify({"error": "Unauthorized"}), 403

    signal_type = data.get("type", "").lower()

    # ── Route by type ────────────────────────────────────────────────────────
    if signal_type == "entry":
        threading.Thread(target=process_entry, args=(data,), daemon=True).start()

    elif signal_type in ("exit", "sl_hit", "t1_hit", "t2_hit", "eod_close", "trail_exit"):
        threading.Thread(target=process_exit, args=(data,), daemon=True).start()

    elif signal_type == "status":
        threading.Thread(target=lambda: send_telegram(format_status_message(), "HTML"), daemon=True).start()

    else:
        log.warning("Unknown signal type: %s", signal_type)
        return jsonify({"error": f"Unknown type: {signal_type}"}), 400

    return jsonify({"status": "ok", "type": signal_type}), 200


@app.route("/status", methods=["GET"])
def status_route():
    """Push a status message to Telegram."""
    send_telegram(format_status_message(), "HTML")
    return jsonify({"status": "sent"})


@app.route("/history", methods=["GET"])
def history():
    """Return last 20 signals as JSON."""
    return jsonify(list(state.signal_history)[-20:])


@app.route("/test", methods=["GET"])
def test_signal():
    """Send a test BUY signal to verify Telegram connection."""
    test_data = {
        "secret"   : WEBHOOK_SECRET,
        "type"     : "entry",
        "direction": "BUY",
        "price"    : 22912.40,
        "sl"       : 22852.40,
        "t1"       : 23032.40,
        "t2"       : 23092.40,
        "atr"      : "50.0",
        "rsi"      : "57.2",
        "vol_ratio": "1.65",
        "ema_trend": "Bullish (EMA 9>20>50>200)",
        "setup"    : "TEST — VWAP Pullback"
    }
    process_entry(test_data)
    return jsonify({"status": "test signal sent"})


# ══════════════════════════════════════════════════════════════════════════════
#  EOD AUTO-CLOSE REMINDER  (runs in background thread)
# ══════════════════════════════════════════════════════════════════════════════

def eod_monitor():
    """Background thread: sends a reminder at 2:55 PM IST if a trade is open."""
    while True:
        try:
            now    = datetime.now(IST)
            target = now.replace(hour=14, minute=55, second=0, microsecond=0)
            if now > target:
                target += timedelta(days=1)
            wait   = (target - now).total_seconds()
            time.sleep(wait)

            if state.active_trade:
                send_telegram(
                    "⚠️ <b>EOD WARNING — 2:55 PM IST</b>\n\n"
                    "You have an open trade! Close it before 3:00 PM.\n"
                    f"Entry: {state.active_trade['price']:.1f} | "
                    f"SL: {state.active_trade['sl']:.1f}",
                    "HTML"
                )
                log.info("EOD reminder sent for open trade")
        except Exception as e:
            log.error("EOD monitor error: %s", e)
            time.sleep(60)


def daily_summary():
    """Send a daily summary at 3:30 PM IST."""
    while True:
        try:
            now    = datetime.now(IST)
            target = now.replace(hour=15, minute=30, second=0, microsecond=0)
            if now > target:
                target += timedelta(days=1)
            wait   = (target - now).total_seconds()
            time.sleep(wait)

            ist_now = datetime.now(IST).strftime("%d-%b-%Y")
            msg = (
                f"<b>━━━ DAY SUMMARY {ist_now} ━━━</b>\n\n"
                f"📊 Trades: {state.daily_trades}/3\n"
                f"💰 Day P&L: {state.daily_pnl_pts:+.0f} pts\n\n"
                f"<i>Session closed. Bot monitoring off-hours.</i>"
            )
            send_telegram(msg, "HTML")
            log.info("Daily summary sent")
        except Exception as e:
            log.error("Daily summary error: %s", e)
            time.sleep(60)


# ══════════════════════════════════════════════════════════════════════════════
#  STARTUP
# ══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    log.info("Starting NIFTY LIVE PRO Signal Bot on port %d", PORT)

    # Start background threads
    threading.Thread(target=eod_monitor,    daemon=True, name="EOD-Monitor").start()
    threading.Thread(target=daily_summary,  daemon=True, name="Daily-Summary").start()

    # Startup Telegram message
    send_telegram(
        "🤖 <b>NIFTY LIVE PRO Bot Started</b>\n\n"
        "✅ Webhook receiver: <b>LIVE</b>\n"
        "📡 Waiting for TradingView signals...\n\n"
        f"⏰ {datetime.now(IST).strftime('%d-%b-%Y %H:%M IST')}",
        "HTML"
    )

    app.run(host="0.0.0.0", port=PORT, debug=False, threaded=True)
