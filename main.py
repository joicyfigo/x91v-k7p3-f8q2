import os
import re
import time
import html
import sqlite3
import asyncio
import logging
import urllib.request

from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import unquote

import requests
from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
)

# FEDE AI ULTIMATE

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
ADMIN_USER_ID = os.getenv("ADMIN_USER_ID", "")

DB_FILE = "paper_trading.db"
CHANNEL_URL = "https://t.me/s/solearlytrending"
DEX_BASE = "https://api.dexscreener.com"

START_BALANCE = 10.00
TRADE_AMOUNT = 0.50
FEE_RATE = 0.01

SCAN_INTERVAL = 60

MIN_MARKET_CAP = 15_000
MAX_MARKET_CAP = 5_000_000
MIN_LIQUIDITY = 5_000
MIN_VOLUME_5M = 500

MIN_SCORE = 72

STOP_LOSS = 0.20
TRAILING_ACTIVATION = 0.15
TRAILING_DISTANCE = 0.12
TIME_STOP_HOURS = 4
TIME_STOP_MIN_PNL = -5.0

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)

log = logging.getLogger("FEDE_AI")

session = requests.Session()
session.headers.update({"User-Agent": "FEDE-AI/3.0"})

latest_candidates = {}
scan_lock = asyncio.Lock()

# =====================================================
# DATABASE — COMPATIBILE CON IL VECCHIO BOT
# =====================================================

def db():
    return sqlite3.connect(DB_FILE, timeout=30)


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

        con.execute("""
            CREATE TABLE IF NOT EXISTS bot_state (
                key TEXT PRIMARY KEY,
                value TEXT
            )
        """)

        row = con.execute(
            "SELECT balance FROM account WHERE id=1"
        ).fetchone()

        if row is None:
            con.execute(
                "INSERT INTO account VALUES (1, ?)",
                (START_BALANCE,)
            )


def get_balance():
    with db() as con:
        row = con.execute(
            "SELECT balance FROM account WHERE id=1"
        ).fetchone()

    return float(row[0]) if row else START_BALANCE


def get_positions():
    with db() as con:
        return con.execute(
            """
            SELECT address, symbol, name, entry,
                   quantity, invested, highest, opened
            FROM positions
            """
        ).fetchall()


def save_snapshot(address, price):
    with db() as con:
        con.execute(
            """
            INSERT INTO snapshots
            (address, price, timestamp)
            VALUES (?, ?, ?)
            """,
            (
                address,
                float(price),
                datetime.now(timezone.utc).isoformat()
            )
        )
        
# =====================================================
# SICUREZZA E AUTORIZZAZIONE
# =====================================================

def authorized(update):
    if not update.effective_user:
        return False

    return (
        ADMIN_USER_ID != ""
        and str(update.effective_user.id) == ADMIN_USER_ID
    )


async def deny(update):
    if update.message:
        await update.message.reply_text(
            "⛔ Accesso non autorizzato."
        )


# =====================================================
# API DEXSCREENER
# =====================================================

def get_json(url):
    try:
        response = session.get(url, timeout=15)
        response.raise_for_status()
        return response.json()

    except Exception as e:
        log.warning("API error: %s", e)
        return None


def get_token_pair(address):
    data = get_json(
        f"{DEX_BASE}/token-pairs/v1/solana/{address}"
    )

    if not isinstance(data, list):
        return None

    pairs = []

    for pair in data:
        if pair.get("chainId") != "solana":
            continue

        try:
            liquidity = float(
                (pair.get("liquidity") or {}).get("usd") or 0
            )
        except (ValueError, TypeError):
            continue

        if liquidity > 0:
            pairs.append(pair)

    if not pairs:
        return None

    return max(
        pairs,
        key=lambda p: float(
            (p.get("liquidity") or {}).get("usd") or 0
        )
    )
    # =====================================================
# SCANSIONE CANALE TELEGRAM
# =====================================================

class TelegramParser(HTMLParser):

    def __init__(self):
        super().__init__()
        self.addresses = set()

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return

        attrs = dict(attrs)
        href = attrs.get("href", "")

        if "start=" in href:
            value = unquote(href.split("start=", 1)[1])
            value = value.split("&", 1)[0]

            if re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]{32,44}", value):
                self.addresses.add(value)


def scan_telegram_channel():
    try:
        response = session.get(
            CHANNEL_URL,
            timeout=20
        )
        response.raise_for_status()

        parser = TelegramParser()
        parser.feed(response.text)

        addresses = parser.addresses

        log.info(
            "Telegram: trovati %s indirizzi",
            len(addresses)
        )

        return addresses

    except Exception as e:
        log.warning(
            "Errore scansione Telegram: %s",
            e
        )
        return set()
        # =====================================================
# SCOPERTA NUOVI TOKEN
# =====================================================

def discover_tokens():

    addresses = set()

    # Token segnalati dal canale Telegram
    addresses.update(scan_telegram_channel())

    # Ultimi token pubblicati su DexScreener
    profiles = get_json(
        f"{DEX_BASE}/token-profiles/latest/v1"
    )

    if isinstance(profiles, list):
        for item in profiles:
            if item.get("chainId") == "solana":
                address = item.get("tokenAddress")

                if address:
                    addresses.add(address)

    # Token recentemente potenziati
    boosts = get_json(
        f"{DEX_BASE}/token-boosts/latest/v1"
    )

    if isinstance(boosts, list):
        for item in boosts:
            if item.get("chainId") == "solana":
                address = item.get("tokenAddress")

                if address:
                    addresses.add(address)

    log.info(
        "Totale token scoperti: %s",
        len(addresses)
    )

    return addresses


# =====================================================
# ANALISI DATI DI MERCATO
# =====================================================

def safe_float(value, default=0.0):

    try:
        return float(value or 0)
    except (ValueError, TypeError):
        return default


def analyze_pair(address):

    pair = get_token_pair(address)

    if not pair:
        return None

    liquidity = safe_float(
        (pair.get("liquidity") or {}).get("usd")
    )

    market_cap = safe_float(
        pair.get("marketCap")
    )

    volume = pair.get("volume") or {}
    volume_5m = safe_float(volume.get("m5"))
    volume_1h = safe_float(volume.get("h1"))

    txns = pair.get("txns") or {}
    txns_5m = txns.get("m5") or {}

    buys = safe_float(txns_5m.get("buys"))
    sells = safe_float(txns_5m.get("sells"))

    price_change = pair.get("priceChange") or {}
    change_5m = safe_float(price_change.get("m5"))
    change_1h = safe_float(price_change.get("h1"))

    price = safe_float(pair.get("priceUsd"))

    if price <= 0:
        return None

    if not MIN_MARKET_CAP <= market_cap <= MAX_MARKET_CAP:
        return None

    if liquidity < MIN_LIQUIDITY:
        return None

    if volume_5m < MIN_VOLUME_5M:
        return None

    if buys + sells < 3:
        return None

    score = 0

    # Liquidità
    if liquidity >= 10_000:
        score += 15
    elif liquidity >= 5_000:
        score += 10

    # Volume
    if volume_5m >= 5_000:
        score += 20
    elif volume_5m >= 2_000:
        score += 15
    else:
        score += 8

    # Pressione acquisti
    buy_ratio = buys / max(buys + sells, 1)

    if buy_ratio >= 0.70:
        score += 20
    elif buy_ratio >= 0.60:
        score += 15
    elif buy_ratio >= 0.50:
        score += 8

    # Momentum
    if change_5m > 0 and change_1h > 0:
        score += 15
    elif change_5m > 0:
        score += 8

    # Rapporto volume/liquidità
    volume_ratio = volume_1h / max(liquidity, 1)

    if volume_ratio >= 2:
        score += 10
    elif volume_ratio >= 1:
        score += 6

    # Bonus per market cap iniziale
    if market_cap <= 100_000:
        score += 10
    elif market_cap <= 300_000:
        score += 6

    # Bonus segnalazione Telegram
    if address in latest_candidates:
        score += 5

    return {
        "address": address,
        "symbol": pair.get("baseToken", {}).get("symbol", "???"),
        "name": pair.get("baseToken", {}).get("name", "Unknown"),
        "price": price,
        "market_cap": market_cap,
        "liquidity": liquidity,
        "volume_5m": volume_5m,
        "volume_1h": volume_1h,
        "buys": int(buys),
        "sells": int(sells),
        "buy_ratio": buy_ratio,
        "change_5m": change_5m,
        "change_1h": change_1h,
        "score": score,
        "url": pair.get("url", "")
    }
    # =====================================================
# ACQUISTO PAPER
# =====================================================

def paper_buy(token):

    address = token["address"]

    if any(p[0] == address for p in get_positions()):
        return False

    balance = get_balance()

    if balance < TRADE_AMOUNT:
        return False

    price = float(token["price"])

    if price <= 0:
        return False

    quantity = (
        TRADE_AMOUNT * (1 - FEE_RATE)
    ) / price

    now = datetime.now(timezone.utc).isoformat()

    with db() as con:

        con.execute(
            """
            UPDATE account
            SET balance = balance - ?
            WHERE id = 1
            """,
            (TRADE_AMOUNT,)
        )

        con.execute(
            """
            INSERT INTO positions
            (
                address, symbol, name, entry,
                quantity, invested, highest, opened
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                address,
                token["symbol"],
                token["name"],
                price,
                quantity,
                TRADE_AMOUNT,
                price,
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
                price,
                quantity,
                now
            )
        )

    log.info(
        "PAPER BUY %s | score %s",
        token["symbol"],
        token["score"]
    )

    return True


# =====================================================
# AGGIORNAMENTO MASSIMO PREZZO
# =====================================================

def update_highest(address, price):

    with db() as con:

        con.execute(
            """
            UPDATE positions
            SET highest = MAX(highest, ?)
            WHERE address = ?
            """,
            (price, address)
        )


# =====================================================
# VENDITA PAPER
# =====================================================

def paper_sell(position, price, reason):

    address = position[0]
    symbol = position[1]
    quantity = float(position[4])
    invested = float(position[5])

    if price <= 0 or quantity <= 0:
        return False

    proceeds = (
        quantity * price * (1 - FEE_RATE)
    )

    pnl = proceeds - invested

    now = datetime.now(timezone.utc).isoformat()

    with db() as con:

        con.execute(
            """
            UPDATE account
            SET balance = balance + ?
            WHERE id = 1
            """,
            (proceeds,)
        )

        con.execute(
            """
            DELETE FROM positions
            WHERE address = ?
            """,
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
                now
            )
        )

    log.info(
        "PAPER SELL %s | PNL %.4f | %s",
        symbol,
        pnl,
        reason
    )

    return True
    # =====================================================
# GESTIONE INTELLIGENTE DELLE POSIZIONI
# =====================================================

def manage_positions():

    positions = get_positions()

    for position in positions:

        address = position[0]
        entry = float(position[3])
        highest = float(position[6])
        opened = position[7]

        pair = get_token_pair(address)

        if not pair:
            continue

        price = safe_float(pair.get("priceUsd"))

        if price <= 0 or entry <= 0:
            continue

        save_snapshot(address, price)

        update_highest(address, price)

        highest = max(highest, price)

        pnl_percent = (price - entry) / entry

        peak_percent = (highest - entry) / entry

        # STOP LOSS: limita le perdite
        if pnl_percent <= -STOP_LOSS:
            paper_sell(
                position,
                price,
                "STOP LOSS"
            )
            continue

        # TRAILING STOP: protegge i guadagni
        if peak_percent >= TRAILING_ACTIVATION:

            trailing_price = (
                highest * (1 - TRAILING_DISTANCE)
            )

            if price <= trailing_price:
                paper_sell(
                    position,
                    price,
                    "TRAILING STOP"
                )
                continue

        # TIME STOP: chiude posizioni deboli
        try:
            opened_at = datetime.fromisoformat(opened)

            age_hours = (
                datetime.now(timezone.utc) - opened_at
            ).total_seconds() / 3600

        except Exception:
            age_hours = 0

        if (
            age_hours >= TIME_STOP_HOURS
            and pnl_percent <= TIME_STOP_MIN_PNL / 100
        ):
            paper_sell(
                position,
                price,
                "TIME STOP"
            )


# =====================================================
# SCELTA DEI MIGLIORI TOKEN
# =====================================================

def rank_candidates(addresses):

    candidates = []

    for address in addresses:

        token = analyze_pair(address)

        if not token:
            continue

        if token["score"] < MIN_SCORE:
            continue

        candidates.append(token)

    candidates.sort(
        key=lambda item: (
            item["score"],
            item["volume_5m"],
            item["liquidity"]
        ),
        reverse=True
    )

    return candidates


# =====================================================
# SCANSIONE COMPLETA
# =====================================================

async def run_scan(context=None):

    global latest_candidates

    if scan_lock.locked():
        return

    async with scan_lock:

        log.info("Avvio scansione FEDE AI")

        try:
            addresses = await asyncio.to_thread(
                discover_tokens
            )

            latest_candidates = {
                address: True
                for address in addresses
            }

            candidates = await asyncio.to_thread(
                rank_candidates,
                addresses
            )

            await asyncio.to_thread(
                manage_positions
            )

            for token in candidates:

                if token["address"] in {
                    p[0] for p in get_positions()
                }:
                    continue

                bought = await asyncio.to_thread(
                    paper_buy,
                    token
                )

                if bought:
                    log.info(
                        "Nuovo acquisto PAPER: %s | Score: %s",
                        token["symbol"],
                        token["score"]
                    )

            log.info(
                "Scansione terminata: %s candidati validi",
                len(candidates)
            )

        except Exception:
            log.exception("Errore durante la scansione")
            # =====================================================
# COMANDO START E HELP
# =====================================================

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not authorized(update):
        await deny(update)
        return

    await update.message.reply_text(
        "🟢 FEDE AI ULTIMATE\n\n"
        "Bot attivo in modalità PAPER.\n"
        "Il capitale è virtuale.\n\n"
        "Comandi disponibili:\n"
        "/status - Stato del bot\n"
        "/balance - Saldo e capitale\n"
        "/portfolio - Posizioni aperte\n"
        "/stats - Risultati operazioni\n"
        "/market - Migliori candidati\n"
        "/scan - Avvia scansione"
    )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not authorized(update):
        await deny(update)
        return

    await start(update, context)


# =====================================================
# STATO DEL BOT
# =====================================================

async def status(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not authorized(update):
        await deny(update)
        return

    positions = get_positions()

    await update.message.reply_text(
        "🟢 FEDE AI — STATUS\n\n"
        f"Saldo: ${get_balance():.2f}\n"
        f"Posizioni aperte: {len(positions)}\n"
        f"Trade size: ${TRADE_AMOUNT:.2f}\n"
        f"Market cap minimo: ${MIN_MARKET_CAP:,}\n"
        f"Market cap massimo: ${MAX_MARKET_CAP:,}\n"
        f"Score minimo: {MIN_SCORE}/100\n"
        "Modalità: PAPER"
    )


# =====================================================
# SALDO
# =====================================================

async def balance(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not authorized(update):
        await deny(update)
        return

    positions = get_positions()

    invested = sum(
        float(position[5])
        for position in positions
    )

    await update.message.reply_text(
        "💰 CONTO PAPER\n\n"
        f"Saldo disponibile: ${get_balance():.2f}\n"
        f"Capitale investito: ${invested:.2f}\n"
        f"Numero posizioni: {len(positions)}"
    )


# =====================================================
# PORTAFOGLIO
# =====================================================

async def portfolio(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not authorized(update):
        await deny(update)
        return

    positions = get_positions()

    if not positions:
        await update.message.reply_text(
            "📭 Nessuna posizione aperta."
        )
        return

    lines = ["📊 PORTAFOGLIO FEDE AI\n"]

    for position in positions:

        lines.append(
            f"🪙 {position[1]}\n"
            f"Nome: {position[2]}\n"
            f"Prezzo entrata: ${position[3]:.8f}\n"
            f"Investito: ${position[5]:.2f}\n"
        )

    await update.message.reply_text(
        "\n".join(lines)
    )
    # =====================================================
# STATISTICHE
# =====================================================

async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not authorized(update):
        await deny(update)
        return

    with db() as con:

        trades = con.execute(
            """
            SELECT COUNT(*), SUM(pnl)
            FROM trades
            WHERE side = 'SELL'
            """
        ).fetchone()

        wins = con.execute(
            """
            SELECT COUNT(*)
            FROM trades
            WHERE side = 'SELL' AND pnl > 0
            """
        ).fetchone()[0]

    total = trades[0] or 0
    pnl = trades[1] or 0

    win_rate = (
        wins / total * 100
        if total > 0 else 0
    )

    await update.message.reply_text(
        "📈 FEDE AI — STATISTICHE\n\n"
        f"Operazioni chiuse: {total}\n"
        f"Operazioni in profitto: {wins}\n"
        f"Win rate: {win_rate:.1f}%\n"
        f"Profitto/perdita realizzato: ${pnl:.2f}\n"
        f"Saldo attuale: ${get_balance():.2f}"
    )


# =====================================================
# MIGLIORI OPPORTUNITÀ
# =====================================================

async def market(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not authorized(update):
        await deny(update)
        return

    await update.message.reply_text(
        "🔎 Analizzo il mercato, attendi..."
    )

    addresses = await asyncio.to_thread(
        discover_tokens
    )

    global latest_candidates

    latest_candidates = {
        address: True
        for address in addresses
    }

    candidates = await asyncio.to_thread(
        rank_candidates,
        addresses
    )

    if not candidates:
        await update.message.reply_text(
            "Nessuna opportunità supera i filtri attuali."
        )
        return

    lines = ["🏆 MIGLIORI CANDIDATI FEDE AI\n"]

    for token in candidates[:10]:

        lines.append(
            f"🪙 {token['symbol']} — Score {token['score']}/100\n"
            f"Market cap: ${token['market_cap']:,.0f}\n"
            f"Liquidità: ${token['liquidity']:,.0f}\n"
            f"Volume 5m: ${token['volume_5m']:,.0f}\n"
            f"Acquisti/vendite: {token['buys']}/{token['sells']}\n"
            f"Prezzo: ${token['price']:.8f}\n"
            f"{token['url']}\n"
        )

    await update.message.reply_text(
        "\n".join(lines),
        disable_web_page_preview=True
    )


# =====================================================
# SCANSIONE MANUALE
# =====================================================

async def scan_command(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not authorized(update):
        await deny(update)
        return

    await update.message.reply_text(
        "🔄 Scansione FEDE AI avviata..."
    )

    await run_scan(context)

    await update.message.reply_text(
        "✅ Scansione terminata. Controlla /market e /portfolio."
    )
    # =====================================================
# AVVIO FEDE AI ULTIMATE
# =====================================================

def main():

    if not BOT_TOKEN:
        raise RuntimeError(
            "BOT_TOKEN mancante nelle variabili GitHub."
        )

    if not ADMIN_USER_ID:
        raise RuntimeError(
            "ADMIN_USER_ID mancante nelle variabili GitHub."
        )

    init_db()

    application = (
        Application.builder()
        .token(BOT_TOKEN)
        .build()
    )

    # Comandi Telegram
    application.add_handler(
        CommandHandler("start", start)
    )

    application.add_handler(
        CommandHandler("help", help_command)
    )

    application.add_handler(
        CommandHandler("status", status)
    )

    application.add_handler(
        CommandHandler("balance", balance)
    )

    application.add_handler(
        CommandHandler("portfolio", portfolio)
    )

    application.add_handler(
        CommandHandler("stats", stats)
    )

    application.add_handler(
        CommandHandler("market", market)
    )

    application.add_handler(
        CommandHandler("scan", scan_command)
    )

    # Scansione automatica ogni 60 secondi
    if application.job_queue is None:
        raise RuntimeError(
            "JobQueue mancante. Installa python-telegram-bot[job-queue]."
        )

    application.job_queue.run_repeating(
        run_scan,
        interval=SCAN_INTERVAL,
        first=10
    )

    log.info("FEDE AI ULTIMATE avviato.")

    application.run_polling()


if __name__ == "__main__":
    main()
