
import os
import time
import sqlite3
import asyncio
import logging
from datetime import datetime, timezone
from io import BytesIO

import requests
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
)

# ============================================================
# FEDE AI — SOLANA PAPER TRADING
# Nessuna transazione reale viene eseguita.
# ============================================================

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_USER_ID = os.getenv("ADMIN_USER_ID", "").strip()

DB_FILE = "paper_trading.db"

START_BALANCE = 10.00
TRADE_SIZE = 0.50
FEE_RATE = 0.005

SCAN_INTERVAL = 60

MIN_MARKET_CAP = 15000
MAX_MARKET_CAP = 500000
MIN_LIQUIDITY = 5000
MIN_VOLUME_5M = 1000
MIN_TRANSACTIONS_5M = 8
MIN_BUY_RATIO = 1.10
MAX_TOKEN_AGE_HOURS = 48

STOP_LOSS = 0.18
TAKE_PROFIT = 0.40
TRAILING_ACTIVATION = 0.25
TRAILING_DISTANCE = 0.15

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)
log = logging.getLogger("FEDE_AI")

session = requests.Session()
session.headers.update({
    "User-Agent": "FEDE-AI-Paper-Trading/1.0"
})

latest_candidates = {}
last_scan_time = "Non ancora avviato"


# ============================================================
# DATABASE
# ============================================================

def db():
    return sqlite3.connect(DB_FILE)


def init_db():
    with db() as con:
        con.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                name TEXT PRIMARY KEY,
                value REAL NOT NULL
            )
        """)

        con.execute("""
            CREATE TABLE IF NOT EXISTS positions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                address TEXT UNIQUE NOT NULL,
                symbol TEXT,
                name TEXT,
                entry_price REAL NOT NULL,
                quantity REAL NOT NULL,
                invested REAL NOT NULL,
                highest_price REAL NOT NULL,
                opened_at TEXT NOT NULL
            )
        """)

        con.execute("""
            CREATE TABLE IF NOT EXISTS trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                address TEXT,
                symbol TEXT,
                side TEXT,
                price REAL,
                amount REAL,
                pnl REAL DEFAULT 0,
                timestamp TEXT
            )
        """)

        con.execute("""
            CREATE TABLE IF NOT EXISTS snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                address TEXT,
                price REAL,
                timestamp TEXT
            )
        """)

        con.execute("""
            INSERT OR IGNORE INTO settings(name, value)
            VALUES('balance', ?)
        """, (START_BALANCE,))


def get_balance():
    with db() as con:
        row = con.execute(
            "SELECT value FROM settings WHERE name='balance'"
        ).fetchone()
        return float(row[0])


def set_balance(value):
    with db() as con:
        con.execute(
            "UPDATE settings SET value=? WHERE name='balance'",
            (value,)
        )


def get_positions():
    with db() as con:
        return con.execute("""
            SELECT address, symbol, name, entry_price,
                   quantity, invested, highest_price, opened_at
            FROM positions
        """).fetchall()


def save_snapshot(address, price):
    with db() as con:
        con.execute("""
            INSERT INTO snapshots(address, price, timestamp)
            VALUES(?, ?, ?)
        """, (address, price, datetime.now(timezone.utc).isoformat()))


# ============================================================
# DEXSCREENER
# ============================================================

def get_json(url):
    try:
        response = session.get(url, timeout=15)
        if response.status_code != 200:
            return None
        return response.json()
    except Exception as exc:
        log.warning("Errore API: %s", exc)
        return None


def discover_addresses():
    addresses = set()

    endpoints = [
        "https://api.dexscreener.com/token-profiles/latest/v1",
        "https://api.dexscreener.com/token-boosts/latest/v1",
    ]

    for endpoint in endpoints:
        data = get_json(endpoint)

        if not isinstance(data, list):
            continue

        for item in data:
            if not isinstance(item, dict):
                continue

            if item.get("chainId") != "solana":
                continue

            address = item.get("tokenAddress")

            if address:
                addresses.add(address)

    return list(addresses)[:35]


def get_token_pair(address):
    url = (
        "https://api.dexscreener.com/token-pairs/v1/"
        f"solana/{address}"
    )

    data = get_json(url)

    if not isinstance(data, list) or not data:
        return None

    pairs = [
        p for p in data
        if isinstance(p, dict)
        and p.get("chainId") == "solana"
        and p.get("baseToken")
    ]

    if not pairs:
        return None

    pairs.sort(
        key=lambda p: float(
            (p.get("liquidity") or {}).get("usd") or 0
        ),
        reverse=True
    )

    return pairs[0]


def analyze_pair(pair):
    try:
        token = pair.get("baseToken") or {}
        liquidity = pair.get("liquidity") or {}
        volume = pair.get("volume") or {}
        txns = pair.get("txns") or {}
        m5 = txns.get("m5") or {}

        address = token.get("address")
        symbol = token.get("symbol") or "UNKNOWN"
        name = token.get("name") or symbol

        price = float(pair.get("priceUsd") or 0)
        market_cap = float(
            pair.get("marketCap")
            or pair.get("fdv")
            or 0
        )
        liq = float(liquidity.get("usd") or 0)
        vol5 = float(volume.get("m5") or 0)

        buys = int(m5.get("buys") or 0)
        sells = int(m5.get("sells") or 0)
        transactions = buys + sells

        if not address or price <= 0:
            return None

        if not MIN_MARKET_CAP <= market_cap <= MAX_MARKET_CAP:
            return None

        if liq < MIN_LIQUIDITY:
            return None

        if vol5 < MIN_VOLUME_5M:
            return None

        if transactions < MIN_TRANSACTIONS_5M:
            return None

        if sells == 0:
            buy_ratio = float(buys)
        else:
            buy_ratio = buys / sells

        if buy_ratio < MIN_BUY_RATIO:
            return None

        created = pair.get("pairCreatedAt")

        if created:
            age_hours = (
                time.time() - (float(created) / 1000)
            ) / 3600

            if age_hours < 0 or age_hours > MAX_TOKEN_AGE_HOURS:
                return None
        else:
            age_hours = None

        # Punteggio euristico: non è una previsione.
        score = 0

        if buy_ratio >= 1.5:
            score += 25
        elif buy_ratio >= 1.2:
            score += 18
        else:
            score += 10

        if vol5 >= 10000:
            score += 20
        elif vol5 >= 3000:
            score += 15
        else:
            score += 10

        if liq >= 20000:
            score += 20
        elif liq >= 10000:
            score += 15
        else:
            score += 10

        if transactions >= 30:
            score += 20
        elif transactions >= 15:
            score += 15
        else:
            score += 10

        if age_hours is not None and age_hours <= 6:
            score += 15
        elif age_hours is not None and age_hours <= 24:
            score += 10

        return {
            "address": address,
            "symbol": symbol,
            "name": name,
            "price": price,
            "market_cap": market_cap,
            "liquidity": liq,
            "volume": vol5,
            "buys": buys,
            "sells": sells,
            "buy_ratio": buy_ratio,
            "transactions": transactions,
            "score": score,
            "age": age_hours,
            "url": pair.get("url") or (
                "https://dexscreener.com/solana/" + address
            ),
            "image": (pair.get("info") or {}).get("imageUrl"),
        }

    except Exception as exc:
        log.warning("Analisi token fallita: %s", exc)
        return None


# ============================================================
# PAPER BUY
# ============================================================

def paper_buy(token):
    address = token["address"]

    with db() as con:
        existing = con.execute(
            "SELECT 1 FROM positions WHERE address=?",
            (address,)
        ).fetchone()

        if existing:
            return False

        balance = con.execute(
            "SELECT value FROM settings WHERE name='balance'"
        ).fetchone()[0]

        cost = TRADE_SIZE
        fee = cost * FEE_RATE

        if balance < cost:
            return False

        quantity = (cost - fee) / token["price"]

        con.execute(
            "UPDATE settings SET value=? WHERE name='balance'",
            (balance - cost,)
        )

        con.execute("""
            INSERT INTO positions(
                address, symbol, name, entry_price,
                quantity, invested, highest_price, opened_at
            )
            VALUES(?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            address,
            token["symbol"],
            token["name"],
            token["price"],
            quantity,
            cost,
            token["price"],
            datetime.now(timezone.utc).isoformat()
        ))

        con.execute("""
            INSERT INTO trades(
                address, symbol, side, price,
                amount, pnl, timestamp
            )
            VALUES(?, ?, 'BUY', ?, ?, 0, ?)
        """, (
            address,
            token["symbol"],
            token["price"],
            cost,
            datetime.now(timezone.utc).isoformat()
        ))

    return True


# ============================================================
# PAPER SELL
# ============================================================

def paper_sell(address, price, reason):
    with db() as con:
        position = con.execute("""
            SELECT symbol, quantity, invested
            FROM positions WHERE address=?
        """, (address,)).fetchone()

        if not position:
            return None

        symbol, quantity, invested = position

        gross = quantity * price
        fee = gross * FEE_RATE
        proceeds = gross - fee
        pnl = proceeds - invested

        balance = con.execute(
            "SELECT value FROM settings WHERE name='balance'"
        ).fetchone()[0]

        con.execute(
            "UPDATE settings SET value=? WHERE name='balance'",
            (balance + proceeds,)
        )

        con.execute(
            "DELETE FROM positions WHERE address=?",
            (address,)
        )

        con.execute("""
            INSERT INTO trades(
                address, symbol, side, price,
                amount, pnl, timestamp
            )
            VALUES(?, ?, 'SELL', ?, ?, ?, ?)
        """, (
            address,
            symbol,
            price,
            proceeds,
            pnl,
            datetime.now(timezone.utc).isoformat()
        ))

    return {
        "symbol": symbol,
        "invested": invested,
        "proceeds": proceeds,
        "pnl": pnl,
        "reason": reason,
        "price": price,
    }


# ============================================================
# GRAFICO PREZZO
# ============================================================

def create_chart(address, symbol):
    with db() as con:
        rows = con.execute("""
            SELECT price FROM snapshots
            WHERE address=?
            ORDER BY id DESC LIMIT 50
        """, (address,)).fetchall()

    prices = [r[0] for r in reversed(rows)]

    if len(prices) < 2:
        return None

    try:
        fig, ax = plt.subplots(figsize=(8, 4))
        ax.plot(prices, linewidth=2)
        ax.set_title(f"{symbol} — FEDE AI")
        ax.set_ylabel("Prezzo USD")
        ax.grid(True, alpha=0.25)

        output = BytesIO()
        fig.tight_layout()
        fig.savefig(output, format="png", dpi=130)
        plt.close(fig)
        output.seek(0)
        return output

    except Exception as exc:
        log.warning("Grafico non disponibile: %s", exc)
        return None


# ============================================================
# TELEGRAM NOTIFICHE
# ============================================================

async def send_message(context, text):
    try:
        await context.bot.send_message(
            chat_id=int(ADMIN_USER_ID),
            text=text,
            disable_web_page_preview=True
        )
    except Exception as exc:
        log.warning("Invio Telegram fallito: %s", exc)


async def notify_buy(context, token):
    text = (
        "🟢 ACQUISTO PAPER — FEDE AI\n\n"
        f"Token: {token['name']} ({token['symbol']})\n"
        f"Prezzo: ${token['price']:.10f}\n"
        f"Market cap: ${token['market_cap']:,.0f}\n"
        f"Liquidità: ${token['liquidity']:,.0f}\n"
        f"Volume 5m: ${token['volume']:,.0f}\n"
        f"Acquisti 5m: {token['buys']}\n"
        f"Vendite 5m: {token['sells']}\n"
        f"Rapporto acquisti/vendite: {token['buy_ratio']:.2f}\n"
        f"Punteggio: {token['score']}/100\n"
        f"Capitale simulato: ${TRADE_SIZE:.2f}\n\n"
        f"Motivo: momentum e filtri superati.\n"
        f"Indirizzo:\n{token['address']}\n\n"
        f"DexScreener: {token['url']}\n\n"
        "⚠️ Operazione virtuale, non reale."
    )

    await send_message(context, text)

    chart = create_chart(token["address"], token["symbol"])

    if chart:
        try:
            await context.bot.send_photo(
                chat_id=int(ADMIN_USER_ID),
                photo=chart,
                caption=f"Grafico FEDE AI — {token['symbol']}"
            )
        except Exception:
            pass

    if token.get("image"):
        try:
            await context.bot.send_photo(
                chat_id=int(ADMIN_USER_ID),
                photo=token["image"],
                caption=f"Logo token: {token['symbol']}"
            )
        except Exception:
            pass


async def notify_sell(context, result):
    pnl = result["pnl"]
    emoji = "🟢" if pnl >= 0 else "🔴"

    text = (
        f"{emoji} VENDITA PAPER — FEDE AI\n\n"
        f"Token: {result['symbol']}\n"
        f"Prezzo vendita: ${result['price']:.10f}\n"
        f"Investimento: ${result['invested']:.2f}\n"
        f"Incasso: ${result['proceeds']:.4f}\n"
        f"Risultato: {'+' if pnl >= 0 else ''}${pnl:.4f}\n"
        f"Motivo: {result['reason']}\n\n"
        "⚠️ Operazione virtuale, non reale."
    )

    await send_message(context, text)


# ============================================================
# GESTIONE POSIZIONI APERTE
# ============================================================

async def manage_positions(context):
    positions = get_positions()

    for position in positions:
        address = position[0]
        symbol = position[1]
        entry = float(position[3])
        quantity = float(position[4])
        invested = float(position[5])
        highest = float(position[6])

        pair = await asyncio.to_thread(get_token_pair, address)

        if not pair:
            continue

        price = float(pair.get("priceUsd") or 0)

        if price <= 0:
            continue

        save_snapshot(address, price)

        highest = max(highest, price)

        with db() as con:
            con.execute("""
                UPDATE positions
                SET highest_price=?
                WHERE address=?
            """, (highest, address))

        change = (price / entry) - 1
        peak_change = (highest / entry) - 1

        reason = None

        if change <= -STOP_LOSS:
            reason = "Stop loss"

        elif change >= TAKE_PROFIT:
            reason = "Obiettivo di profitto"

        elif (
            peak_change >= TRAILING_ACTIVATION
            and price <= highest * (1 - TRAILING_DISTANCE)
        ):
            reason = "Trailing stop"

        if reason:
            result = paper_sell(address, price, reason)

            if result:
                await notify_sell(context, result)


# ============================================================
# SCANNER
# ============================================================

async def scanner(context):
    global latest_candidates, last_scan_time

    try:
        log.info("Avvio scansione mercato")

        addresses = await asyncio.to_thread(discover_addresses)

        found = []

        for address in addresses:
            pair = await asyncio.to_thread(get_token_pair, address)

            if not pair:
                continue

            token = analyze_pair(pair)

            if token:
                found.append(token)
                save_snapshot(token["address"], token["price"])

        found.sort(
            key=lambda t: t["score"],
            reverse=True
        )

        latest_candidates = {
            token["address"]: token for token in found
        }

        # Prima gestisce le posizioni già aperte.
        await manage_positions(context)

        # Poi valuta nuove opportunità.
        for token in found:
            if token["score"] < 65:
                continue

            if paper_buy(token):
                await notify_buy(context, token)

        last_scan_time = datetime.now().strftime("%d/%m/%Y %H:%M:%S")

        log.info(
            "Scansione completata: %s token validi",
            len(found)
        )

    except Exception as exc:
        log.exception("Errore scanner: %s", exc)


# ============================================================
# SICUREZZA TELEGRAM
# ============================================================

def authorized(update):
    if not update.effective_user:
        return False

    return str(update.effective_user.id) == ADMIN_USER_ID


async def deny(update):
    if update.message:
        await update.message.reply_text(
            "⛔ Accesso non autorizzato."
        )


# ============================================================
# COMANDI TELEGRAM
# ============================================================

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not authorized(update):
        await deny(update)
        return

    await update.message.reply_text(
        "🟢 FEDE AI ATTIVO\n\n"
        "Modalità: PAPER TRADING\n"
        "Rete: Solana\n"
        "Capitale iniziale: $10\n"
        "Acquisto virtuale: $0.50\n"
        "Limite operazioni giornaliere: nessuno\n"
        "Limite posizioni aperte: nessuno\n"
        "Denaro reale: NO\n\n"
        "Comandi disponibili:\n"
        "/status\n"
        "/balance\n"
        "/portfolio\n"
        "/stats\n"
        "/market\n"
        "/help"
    )


async def status(update, context):
    if not authorized(update):
        await deny(update)
        return

    positions = get_positions()
    balance = get_balance()

    await update.message.reply_text(
        "🟢 FEDE AI — STATO\n\n"
        "Modalità: PAPER TRADING\n"
        f"Saldo disponibile: ${balance:.2f}\n"
        f"Posizioni aperte: {len(positions)}\n"
        "Limite posizioni: nessuno\n"
        "Limite acquisti giornalieri: nessuno\n"
        "Denaro reale: NO\n"
        f"Ultima scansione: {last_scan_time}"
    )


async def balance(update, context):
    if not authorized(update):
        await deny(update)
        return

    positions = get_positions()

    invested = sum(float(p[5]) for p in positions)

    await update.message.reply_text(
        "💰 CONTO PAPER\n\n"
        f"Saldo disponibile: ${get_balance():.2f}\n"
  
async def balance(update, context):
    if not authorized(update):
        await deny(update)
        return

    positions = get_positions()
    invested = sum(float(p[5]) for p in positions)

    await update.message.reply_text(
        "💰 CONTO PAPER\n\n"
        f"Saldo disponibile: ${get_balance():.2f}\n"
        f"Capitale investito: ${invested:.2f}\n"
        f"Numero posizioni: {len(positions)}\n"
        f"Patrimonio al costo: ${get_balance() + invested:.2f}"
    )


async def portfolio(update, context):
    if not authorized(update):
        await deny(update)
        return

    positions = get_positions()

    if not positions:
        await update.message.reply_text("📂 Nessuna posizione aperta.")
        return

    lines = ["📂 PORTAFOGLIO PAPER\n"]

    for p in positions:
        address, symbol, name, entry, quantity, invested, highest, opened = p
        pair = await asyncio.to_thread(get_token_pair, address)
        current = entry

        if pair:
            current = float(pair.get("priceUsd") or entry)

        pnl = quantity * current - invested
        percentage = (current / entry - 1) * 100

        lines.append(
            f"\n{symbol}\n"
            f"Investito: ${invested:.2f}\n"
            f"Prezzo ingresso: ${entry:.10f}\n"
            f"Prezzo attuale: ${current:.10f}\n"
            f"P/L stimato: ${pnl:+.4f} ({percentage:+.2f}%)\n"
            f"Indirizzo: {address}"
        )

    await update.message.reply_text(
        "\n".join(lines),
        disable_web_page_preview=True
    )


async def stats(update, context):
    if not authorized(update):
        await deny(update)
        return

    with db() as con:
        trades = con.execute(
            "SELECT side, pnl FROM trades"
        ).fetchall()

    sells = [t for t in trades if t[0] == "SELL"]
    wins = [t for t in sells if t[1] > 0]
    losses = [t for t in sells if t[1] <= 0]
    total_pnl = sum(float(t[1]) for t in sells)

    win_rate = len(wins) / len(sells) * 100 if sells else 0

    await update.message.reply_text(
        "📊 STATISTICHE PAPER\n\n"
        f"Operazioni totali: {len(trades)}\n"
        f"Vendite concluse: {len(sells)}\n"
        f"Trade positivi: {len(wins)}\n"
        f"Trade negativi: {len(losses)}\n"
        f"Win rate: {win_rate:.1f}%\n"
        f"P/L realizzato: ${total_pnl:+.4f}\n"
        f"Saldo: ${get_balance():.2f}\n\n"
        "I risultati passati non garantiscono quelli futuri."
    )


async def market(update, context):
    if not authorized(update):
        await deny(update)
        return

    if not latest_candidates:
        await update.message.reply_text(
            "🔎 Non ci sono ancora token validi. Attendi la prossima scansione."
        )
        return

    ordered = sorted(
        latest_candidates.values(),
        key=lambda t: t["score"],
        reverse=True
    )[:10]

    lines = ["🔎 MIGLIORI TOKEN RILEVATI\n"]

    for token in ordered:
        lines.append(
            f"\n{token['symbol']} — {token['score']}/100\n"
            f"MC: ${token['market_cap']:,.0f}\n"
            f"Liquidità: ${token['liquidity']:,.0f}\n"
            f"Volume 5m: ${token['volume']:,.0f}\n"
            f"Acquisti/vendite: {token['buy_ratio']:.2f}\n"
            f"{token['url']}"
        )

    await update.message.reply_text(
        "\n".join(lines),
        disable_web_page_preview=True
    )


async def help_command(update, context):
    if not authorized(update):
        await deny(update)
        return

    await update.message.reply_text(
        "🤖 FEDE AI — GUIDA\n\n"
        "/start — Avvia il bot\n"
        "/status — Stato sistema\n"
        "/balance — Saldo virtuale\n"
        "/portfolio — Posizioni aperte\n"
        "/stats — Statistiche\n"
        "/market — Token individuati\n"
        "/help — Questa guida\n\n"
        "Il bot opera esclusivamente in paper trading."
    )


async def post_init(application):
    init_db()

    await application.bot.send_message(
        chat_id=int(ADMIN_USER_ID),
        text=(
            "🟢 FEDE AI AVVIATO\n\n"
            "Modalità: PAPER TRADING\n"
            "Saldo virtuale: $10\n"
            "Scansione: ogni 60 secondi\n"
            "Denaro reale: NO\n\n"
            "Usa /help per i comandi."
        )
    )

    application.job_queue.run_repeating(
        scanner,
        interval=SCAN_INTERVAL,
        first=5,
        name="fede_ai_scanner"
    )


def main():
    if not BOT_TOKEN:
        raise RuntimeError("Secret BOT_TOKEN mancante.")

    if not ADMIN_USER_ID or not ADMIN_USER_ID.isdigit():
        raise RuntimeError("Secret ADMIN_USER_ID mancante o non valido.")

    init_db()

    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .post_init(post_init)
        .build()
    )

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("status", status))
    app.add_handler(CommandHandler("balance", balance))
    app.add_handler(CommandHandler("portfolio", portfolio))
    app.add_handler(CommandHandler("stats", stats))
    app.add_handler(CommandHandler("market", market))
    app.add_handler(CommandHandler("help", help_command))

    log.info("FEDE AI in avvio")

    app.run_polling(
        drop_pending_updates=True,
        allowed_updates=Update.ALL_TYPES
    )


if __name__ == "__main__":
    main()
      
