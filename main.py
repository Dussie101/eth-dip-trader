import time
import json
import csv
import requests
import os

# =========================
# SETTINGS
# =========================
START_BALANCE = 50.0
balance = START_BALANCE
peak_balance = START_BALANCE

position = None

FEE = 0.001           # Binance fee is 0.1%
SLIPPAGE = 0.002       # 0.2% slippage buffer

TRADE_SIZE = 0.60      # 60% of balance per trade

BUY_DIP = 0.015        # 1.5% dip from 5-bar high triggers buy
SELL_TARGET = 0.02     # 2% gain activates trailing stop
TRAILING_STOP = 0.005  # 0.5% drop from peak exits position
STOP_LOSS = 0.012      # 1.2% loss auto-exits

COOLDOWN = 900         # 15 min between trades
last_trade_time = 0

MAX_TRADES_PER_HOUR = 5
trade_timestamps = []

prices = []

# =========================
# BANKR CONFIG
# =========================
# Set to True to execute real trades via Bankr. False = paper trading only.
LIVE_TRADING = False
BANKR_API_KEY = os.environ.get("BANKR_API_KEY", "")
BANKR_BASE = "https://api.bankr.bot"

# =========================
# CSV LOGGING
# =========================
with open("trades.csv", "w", newline="") as f:
    writer = csv.writer(f)
    writer.writerow(["time", "type", "price", "balance", "mode"])

# =========================
# PRICE FEED (Binance — fast, free, no auth)
# =========================
def get_price():
    url = "https://api.binance.com/api/v3/ticker/price?symbol=ETHUSDT"
    try:
        res = requests.get(url, timeout=10)
        res.raise_for_status()
        return float(res.json()["price"])
    except Exception as e:
        print(f"Price fetch error: {e}")
        return None

# =========================
# BANKR TRADE EXECUTION
# =========================
def bankr_submit(prompt):
    """Submit a trade prompt to Bankr. Returns jobId."""
    res = requests.post(
        f"{BANKR_BASE}/agent/prompt",
        headers={"X-API-Key": BANKR_API_KEY, "Content-Type": "application/json"},
        json={"prompt": prompt},
        timeout=15,
    )
    res.raise_for_status()
    data = res.json()
    if not data.get("jobId"):
        raise Exception(f"No jobId: {data}")
    return data["jobId"]

def bankr_poll(job_id, max_wait=120):
    """Poll a Bankr job until completed. Returns result."""
    started = time.time()
    while time.time() - started < max_wait:
        time.sleep(5)
        res = requests.get(
            f"{BANKR_BASE}/agent/job/{job_id}",
            headers={"X-API-Key": BANKR_API_KEY},
            timeout=15,
        )
        res.raise_for_status()
        data = res.json()
        status = data.get("status")
        if status == "completed":
            return data
        if status in ("failed", "error"):
            raise Exception(f"Job failed: {data}")
    raise Exception(f"Job {job_id} timed out")

def bankr_buy(usd_amount):
    """Buy ETH with USDC via Bankr."""
    print(f"  📤 Bankr: buying ${usd_amount:.2f} of ETH...")
    job_id = bankr_submit(f"buy ${usd_amount:.2f} of ETH")
    print(f"  ⏳ Job {job_id} — polling...")
    result = bankr_poll(job_id)
    print(f"  ✅ Bankr buy completed")
    return result

def bankr_sell():
    """Sell all ETH via Bankr."""
    print(f"  📤 Bankr: selling all ETH...")
    job_id = bankr_submit("sell all ETH")
    print(f"  ⏳ Job {job_id} — polling...")
    result = bankr_poll(job_id)
    print(f"  ✅ Bankr sell completed")
    return result

# =========================
# HELPERS
# =========================
def is_uptrend():
    if len(prices) < 20:
        return False
    return prices[-1] > sum(prices[-20:]) / 20

def is_volatile():
    if len(prices) < 10:
        return False
    return (max(prices[-10:]) - min(prices[-10:])) / min(prices[-10:]) > 0.02

def log_trade(t, typ, price, bal, mode="PAPER"):
    with open("trades.csv", "a", newline="") as f:
        writer = csv.writer(f)
        writer.writerow([t, typ, price, bal, mode])

def can_trade():
    global trade_timestamps
    now = time.time()
    trade_timestamps = [t for t in trade_timestamps if now - t < 3600]
    return len(trade_timestamps) < MAX_TRADES_PER_HOUR

# =========================
# MAIN LOOP
# =========================
mode = "LIVE" if LIVE_TRADING else "PAPER"
print(f"🚀 ETH Dip Trader starting... [{mode}]")
print(f"   Balance: ${balance:.2f} | Trade size: {TRADE_SIZE*100:.0f}%")
print(f"   Buy dip: {BUY_DIP*100}% | Sell target: {SELL_TARGET*100}% | Stop loss: {STOP_LOSS*100}%")
print(f"   Trailing stop: {TRAILING_STOP*100}% | Cooldown: {COOLDOWN}s | Max trades/hr: {MAX_TRADES_PER_HOUR}")
if LIVE_TRADING:
    print(f"   ⚠️  LIVE TRADING ENABLED via Bankr")
else:
    print(f"   📝 Paper trading (set LIVE_TRADING=True for real trades)")
print()

while True:
    try:
        price = get_price()
        if price is None:
            time.sleep(10)
            continue

        prices.append(price)
        if len(prices) > 100:
            prices.pop(0)

        trend = "↗️ UP" if is_uptrend() else "↘️ DOWN"
        vol = "⚡" if is_volatile() else "😴"
        pos_str = ""

        if position:
            change = (price - position["entry"]) / position["entry"] * 100
            pos_str = f" | POS: ${position['amount']:.2f} @ ${position['entry']:.2f} ({change:+.2f}%)"

        print(f"ETH: ${price:.2f} | Cash: ${balance:.2f} | {trend} {vol}{pos_str}")

        # Drawdown protection — pause if down 10% from peak
        peak_balance = max(peak_balance, balance)
        if balance < peak_balance * 0.90:
            dd = ((peak_balance - balance) / peak_balance) * 100
            print(f"⚠️  Drawdown limit hit ({dd:.1f}%) — pausing for 60s")
            time.sleep(60)
            continue

        # =========================
        # ENTRY
        # =========================
        if position is None:
            if time.time() - last_trade_time < COOLDOWN:
                continue

            if not can_trade():
                print(f"Trade limit reached ({len(trade_timestamps)}/{MAX_TRADES_PER_HOUR})")
                time.sleep(10)
                continue

            if len(prices) > 5:
                recent_high = max(prices[-5:])
                dip = (recent_high - price) / recent_high

                if dip >= BUY_DIP and is_uptrend() and is_volatile():
                    trade_amount = balance * TRADE_SIZE
                    entry_price = price * (1 + SLIPPAGE)

                    # Execute via Bankr if live
                    if LIVE_TRADING:
                        try:
                            bankr_buy(trade_amount)
                        except Exception as e:
                            print(f"  ❌ Bankr buy failed: {e}")
                            time.sleep(30)
                            continue

                    position = {
                        "entry": entry_price,
                        "amount": trade_amount,
                        "peak": entry_price
                    }

                    balance -= trade_amount
                    trade_timestamps.append(time.time())
                    last_trade_time = time.time()

                    log_trade(time.time(), "BUY", entry_price, balance, mode)
                    print(f"\n🟢 BUY at ${entry_price:.2f} (dip {dip*100:.2f}%) — ${trade_amount:.2f} invested [{mode}]\n")

        # =========================
        # EXIT
        # =========================
        else:
            entry = position["entry"]
            position["peak"] = max(position["peak"], price)
            change = (price - entry) / entry

            # Stop loss
            if change <= -STOP_LOSS:
                exit_price = price * (1 - SLIPPAGE)
                pnl = position["amount"] * (1 + change - FEE)
                balance += pnl
                profit = pnl - position["amount"]

                if LIVE_TRADING:
                    try:
                        bankr_sell()
                    except Exception as e:
                        print(f"  ❌ Bankr sell failed: {e}")

                log_trade(time.time(), "STOP", exit_price, balance, mode)
                print(f"\n🔴 STOP LOSS at ${exit_price:.2f} — P&L: ${profit:+.2f}\n")

                position = None
                last_trade_time = time.time()

            # Take profit + trailing stop
            elif change >= SELL_TARGET:
                drop = (position["peak"] - price) / position["peak"]

                if drop >= TRAILING_STOP:
                    exit_price = price * (1 - SLIPPAGE)
                    pnl = position["amount"] * (1 + change - FEE)
                    balance += pnl
                    profit = pnl - position["amount"]

                    if LIVE_TRADING:
                        try:
                            bankr_sell()
                        except Exception as e:
                            print(f"  ❌ Bankr sell failed: {e}")

                    log_trade(time.time(), "SELL", exit_price, balance, mode)
                    print(f"\n🔔 SELL at ${exit_price:.2f} (trailing) — P&L: ${profit:+.2f}\n")

                    position = None
                    last_trade_time = time.time()

        time.sleep(10)

    except KeyboardInterrupt:
        print(f"\n\nStopped. Final balance: ${balance:.2f} (P&L: ${balance - START_BALANCE:+.2f}) [{mode}]")
        break
    except Exception as e:
        print(f"❌ Error: {e}")
        time.sleep(10)
