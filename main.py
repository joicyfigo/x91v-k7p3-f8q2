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

# ==========================================
# CONFIGURAZIONE FEDE AI
# ==========================================

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
ADMIN_USER_ID = os.getenv("ADMIN_USER_ID", "")

DB_FILE = "paper_trading.db"

START_BALANCE = 10.00
TRADE_AMOUNT = 0.50

SCAN_INTERVAL = 60

FEE_RATE = 0.01

MIN_MARKET_CAP = 15_000
MAX_MARKET_CAP = 5_000_000

MIN_LIQUIDITY = 5_000
MIN_VOLUME_5M = 500

MIN_SCORE = 65

TAKE_PROFIT = 0.30
STOP_LOSS = 0.20

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)

log = logging.getLogger("FEDE_AI")

session = requests.Session()

latest_candidates = {}

# ==========================================
# DATABASE
# ==========================================

def db():
    return sqlite3.connect(DB_FILE)


def init_db():

    with db() as con:

        con.execute("""
            CREATE TABLE IF NOT EXISTS account (
                id INTEGER PRIMARY KEY,
                balance REAL NOT NULL
            )
        """)

        con.execute("""
            CREATE TABLE IF NOT EXISTS positions (
                address TEXT PRIMARY KEY,
                symbol TEXT,
                name TEXT,
                entry REAL,
                quantity REAL,
                invested REAL,
                highest REAL,
                opened TEXT
            )
        """)

        con.execute("""
            CREATE TABLE IF NOT EXISTS trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                address TEXT,
                symbol TEXT,
                side TEXT,
                price REAL,
                quantity REAL,
                pnl REAL,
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

        row = con.execute(
            "SELECT balance FROM account WHERE id = 1"
        ).fetchone()

        if row is None:
            con.execute(
                "INSERT INTO account (id, balance) VALUES (1, ?)",
                (START_BALANCE,)
            )


def get_balance():

    with db() as con:
        row = con.execute(
            "SELECT balance FROM account WHERE id = 1"
        ).fetchone()

    return float(row[0]) if row else START_BALANCE


def set_balance(value):

    with db() as con:
        con.execute(
            "UPDATE account SET balance = ? WHERE id = 1",
            (float(value),)
        )


def get_positions():

    with db() as con:
        return con.execute(
            "SELECT address, symbol, name, entry, quantity, "
            "invested, highest, opened FROM positions"
        ).fetchall()


def save_snapshot(address, price):

    with db() as con:
        con.execute(
            "INSERT INTO snapshots (address, price, timestamp) "
            "VALUES (?, ?, ?)",
            (
                address,
                float(price),
                datetime.now(timezone.utc).isoformat()
            )
        )


# ==========================================
# AUTORIZZAZIONE
# ==========================================

def authorized(update):

    if not update.effective_user:
        return False

    return str(update.effective_user.id) == ADMIN_USER_ID


async def deny(update):

    if update.message:
        await update.message.reply_text(
            "⛔ Accesso non autorizzato."
                )
        # ==========================================
# DEXSCREENER
# ==========================================

DEX_BASE = "https://api.dexscreener.com"


def get_json(url, params=None):

    try:
        response = session.get(
            url,
            params=params,
            timeout=15
        )

        response.raise_for_status()
        return response.json()

    except Exception as e:
        log.warning("Errore API: %s", e)
        return None


def get_token_pair(address):

    data = get_json(
        f"{DEX_BASE}/token-pairs/v1/solana/{address}"
    )

    if not isinstance(data, list) or not data:
        return None

    pairs = [
        p for p in data
        if p.get("chainId") == "solana"
        and float((p.get("liquidity") or {}).get("usd") or 0) > 0
    ]

    if not pairs:
        return None

    return max(
        pairs,
        key=lambda p: float(
            (p.get("liquidity") or {}).get("usd") or 0
        )
    )


def get_candidates():

    endpoints = [
        f"{DEX_BASE}/token-profiles/latest/v1",
        f"{DEX_BASE}/token-boosts/latest/v1",
    ]

    addresses = set()

    for endpoint in endpoints:

        data = get_json(endpoint)

        if not isinstance(data, list):
            continue

        for item in data:

            if item.get("chainId") != "solana":
                continue

            address = item.get("tokenAddress")

            if address:
                addresses.add(address)

    return list(addresses)[:35]


# ==========================================
# ANALISI TOKEN
# ==========================================

def analyze_pair(pair):

    try:

        base = pair.get("baseToken") or {}
        liquidity = float(
            (pair.get("liquidity") or {}).get("usd") or 0
        )

        volume = pair.get("volume") or {}
        txns = pair.get("txns") or {}
        price_change = pair.get("priceChange") or {}

        volume_5m = float(volume.get("m5") or 0)
        volume_1h = float(volume.get("h1") or 0)

        buys_5m = int(
            (txns.get("m5") or {}).get("buys") or 0
        )

        sells_5m = int(
            (txns.get("m5") or {}).get("sells") or 0
        )

        market_cap = float(
            pair.get("marketCap")
            or pair.get("fdv")
            or 0
        )

        price = float(pair.get("priceUsd") or 0)

        change_5m = float(price_change.get("m5") or 0)
        change_1h = float(price_change.get("h1") or 0)

        if price <= 0:
            return None

        if market_cap < MIN_MARKET_CAP:
            return None

        if market_cap > MAX_MARKET_CAP:
            return None

        if liquidity < MIN_LIQUIDITY:
            return None

        if volume_5m < MIN_VOLUME_5M:
            return None

        total_txns = buys_5m + sells_5m

        if total_txns < 3:
            return None

        buy_ratio = buys_5m / max(sells_5m, 1)

        score = 0

        # Pressione acquisti
        if buy_ratio >= 2:
            score += 25
        elif buy_ratio >= 1.3:
            score += 18
        elif buy_ratio >= 1:
            score += 10

        # Volume
        if volume_5m >= 5000:
            score += 20
        elif volume_5m >= 2000:
            score += 15
        else:
            score += 8

        # Liquidità
        if liquidity >= 50000:
            score += 20
        elif liquidity >= 20000:
            score += 15
        else:
            score += 8

        # Momentum
        if change_5m > 0 and change_1h > 0:
            score += 15
        elif change_5m > 0:
            score += 10

        # Attività
        if total_txns >= 30:
            score += 10
        elif total_txns >= 10:
            score += 5

        # Volume rispetto alla liquidità
        if volume_1h > 0 and liquidity > 0:
            ratio = volume_1h / liquidity

            if ratio >= 0.5:
                score += 10

        return {
            "address": base.get("address", ""),
            "symbol": base.get("symbol", "UNKNOWN"),
            "name": base.get("name", "Unknown"),
            "price": price,
            "market_cap": market_cap,
            "liquidity": liquidity,
            "volume": volume_5m,
            "buy_ratio": buy_ratio,
            "score": min(score, 100),
            "url": pair.get("url", ""),
            "image": base.get("logoURI", "")
        }

    except Exception as e:

        log.warning("Analisi token fallita: %s", e)
        return None
        # ==========================================
# ACQUISTI PAPER
# ==========================================

async def paper_buy(token, context):

    address = token["address"]

    if not address or token["price"] <= 0:
        return

    if any(p[0] == address for p in get_positions()):
        return

    balance = get_balance()

    cost = min(TRADE_AMOUNT, balance)

    if cost <= 0:
        return

    fee = cost * FEE_RATE
    quantity = (cost - fee) / token["price"]

    if quantity <= 0:
        return

    now = datetime.now(timezone.utc).isoformat()

    with db() as con:

        con.execute(
            "UPDATE account SET balance = balance - ? WHERE id = 1",
            (cost,)
        )

        con.execute(
            """
            INSERT INTO positions
            (address, symbol, name, entry, quantity,
             invested, highest, opened)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                address,
                token["symbol"],
                token["name"],
                token["price"],
                quantity,
                cost,
                token["price"],
                now
            )
        )

        con.execute(
            """
            INSERT INTO trades
            (address, symbol, side, price, quantity, pnl, timestamp)
            VALUES (?, ?, 'BUY', ?, ?, 0, ?)
            """,
            (
                address,
                token["symbol"],
                token["price"],
                quantity,
                now
            )
        )

    save_snapshot(address, token["price"])

    message = (
        "🟢 ACQUISTO PAPER\n\n"
        f"Token: {token['name']} ({token['symbol']})\n"
        f"Prezzo: ${token['price']:.10f}\n"
        f"Market cap: ${token['market_cap']:,.0f}\n"
        f"Liquidità: ${token['liquidity']:,.0f}\n"
        f"Score: {token['score']}/100\n"
        f"Investimento: ${cost:.2f}\n"
        f"Quantità: {quantity:.4f}\n\n"
        f"Indirizzo:\n{address}\n\n"
        f"{token['url']}\n\n"
        "⚠️ Operazione simulata, nessun denaro reale."
    )

    await context.bot.send_message(
        chat_id=int(ADMIN_USER_ID),
        text=message,
        disable_web_page_preview=True
    )


# ==========================================
# VENDITE PAPER
# ==========================================

async def paper_sell(position, price, reason, context):

    address, symbol, name, entry, quantity, invested, highest, opened = position

    if price <= 0:
        return

    gross = quantity * price
    fee = gross * FEE_RATE
    proceeds = gross - fee

    pnl = proceeds - invested

    with db() as con:

        con.execute(
            "UPDATE account SET balance = balance + ? WHERE id = 1",
            (proceeds,)
        )

        con.execute(
            "DELETE FROM positions WHERE address = ?",
            (address,)
        )

        con.execute(
            """
            INSERT INTO trades
            (address, symbol, side, price, quantity, pnl, timestamp)
            VALUES (?, ?, 'SELL', ?, ?, ?, ?)
            """,
            (
                address,
                symbol,
                price,
                quantity,
                pnl,
                datetime.now(timezone.utc).isoformat()
            )
        )

    percentage = pnl / invested * 100 if invested else 0

    await context.bot.send_message(
        chat_id=int(ADMIN_USER_ID),
        text=(
            "🔴 VENDITA PAPER\n\n"
            f"Token: {name} ({symbol})\n"
            f"Prezzo vendita: ${price:.10f}\n"
            f"Investito: ${invested:.2f}\n"
            f"Incasso netto: ${proceeds:.4f}\n"
            f"P/L: ${pnl:+.4f} ({percentage:+.2f}%)\n"
            f"Motivo: {reason}\n\n"
            "Operazione simulata."
        )
    )


# ==========================================
# GRAFICO PREZZO
# ==========================================

def make_chart(address, symbol):

    with db() as con:

        rows = con.execute(
            """
            SELECT price FROM snapshots
            WHERE address = ?
            ORDER BY id DESC LIMIT 60
            """,
            (address,)
        ).fetchall()

    if len(rows) < 2:
        return None

    prices = [float(r[0]) for r in reversed(rows)]

    output = BytesIO()

    plt.figure(figsize=(9, 4))
    plt.plot(prices)
    plt.title(f"{symbol} — FEDE AI")
    plt.xlabel("Rilevazioni")
    plt.ylabel("Prezzo USD")
    plt.grid(True, alpha=0.3)
    plt.tight_layout()

    plt.savefig(output, format="png", dpi=130)
    plt.close()
    # ==========================================
# GESTIONE POSIZIONI
# ==========================================

async def manage_positions(context):

    positions = get_positions()

    for position in positions:

        address = position[0]

        pair = await asyncio.to_thread(
            get_token_pair,
            address
        )

        if not pair:
            continue

        try:
            price = float(pair.get("priceUsd") or 0)
        except (TypeError, ValueError):
            continue

        if price <= 0:
            continue

        save_snapshot(address, price)

        address, symbol, name, entry, quantity, invested, highest, opened = position

        highest = max(float(highest), price)

        with db() as con:
            con.execute(
                "UPDATE positions SET highest = ? WHERE address = ?",
                (highest, address)
            )

        percentage = (price / float(entry) - 1) * 100
        drawdown = (price / highest - 1) * 100 if highest > 0 else 0

        if percentage >= TAKE_PROFIT * 100:
            await paper_sell(
                position,
                price,
                "Take profit",
                context
            )

        elif percentage <= -STOP_LOSS * 100:
            await paper_sell(
                position,
                price,
                "Stop loss",
                context
            )

        elif drawdown <= -15:
            await paper_sell(
                position,
                price,
                "Trailing stop",
                context
            )


# ==========================================
# SCANNER AUTOMATICO
# ==========================================

async def scanner(context):

    log.info("Avvio scansione token Solana")

    try:

        addresses = await asyncio.to_thread(get_candidates)

        for address in addresses:

            pair = await asyncio.to_thread(
                get_token_pair,
                address
            )

            if not pair:
                continue

            token = analyze_pair(pair)

            if not token:
                continue

            latest_candidates[address] = token

            save_snapshot(address, token["price"])

            if token["score"] >= MIN_SCORE:

                await paper_buy(token, context)

        await manage_positions(context)

    except Exception:

        log.exception("Errore durante la scansione")


# ==========================================
# COMANDI TELEGRAM
# ==========================================

async def start(update, context):

    if not authorized(update):
        await deny(update)
        return

    await update.message.reply_text(
        "🟢 FEDE AI TRADING BOT\n\n"
        "Sistema attivo.\n"
        "Modalità: PAPER TRADING\n"
        "Saldo virtuale: $10.00\n"
        "Denaro reale: NO\n\n"
        "Usa /help per i comandi."
    )


async def status(update, context):

    if not authorized(update):
        await deny(update)
        return

    positions = get_positions()

    invested = sum(float(p[5]) for p in positions)

    await update.message.reply_text(
        "🟢 FEDE AI — STATO\n\n"
        "Modalità: PAPER TRADING\n"
        f"Saldo disponibile: ${get_balance():.2f}\n"
        f"Capitale investito: ${invested:.2f}\n"
        f"Posizioni aperte: {len(positions)}\n"
        "Limite numero posizioni: nessuno\n"
        "Denaro reale: NO"
    )
    # ==========================================
# PORTAFOGLIO E SALDO
# ==========================================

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
        await update.message.reply_text(
            "📂 Nessuna posizione aperta."
        )
        return

    lines = ["📂 PORTAFOGLIO PAPER\n"]

    for p in positions:

        address, symbol, name, entry, quantity, invested, highest, opened = p

        pair = await asyncio.to_thread(
            get_token_pair,
            address
        )

        current = float(pair.get("priceUsd") or entry) if pair else entry

        pnl = quantity * current - invested
        percentage = (current / entry - 1) * 100 if entry else 0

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


# ==========================================
# STATISTICHE
# ==========================================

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

    win_rate = (
        len(wins) / len(sells) * 100
        if sells else 0
    )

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


# ==========================================
# MIGLIORI TOKEN
# ==========================================

async def market(update, context):

    if not authorized(update):
        await deny(update)
        return

    if not latest_candidates:

        await update.message.reply_text(
            "🔎 Non ci sono ancora token rilevati. Attendi una scansione."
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


# ==========================================
# GUIDA
# ==========================================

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


# ==========================================
# AVVIO
# ==========================================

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

    output.seek(0)

    return output
