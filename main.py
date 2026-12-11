import os
import re
import time
import math
import html
import sqlite3
import asyncio
import logging
import requests
import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt

from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import unquote
from io import BytesIO

from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
)

# ==========================================
# FEDE AI ULTIMATE — ADVANCED PAPER SYSTEM
# ==========================================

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

MIN_SCORE = 75

# Gestione rischio
STOP_LOSS = 0.10
TRAILING_ACTIVATION = 0.15
TRAILING_DISTANCE = 0.12

TIME_STOP_HOURS = 4
TIME_STOP_MIN_PNL = -5.0

# Filtri aggiuntivi
MIN_BUYS_5M = 3
MAX_BUY_RATIO = 0.95
MIN_LIQUIDITY_MC_RATIO = 0.03

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)

log = logging.getLogger("FEDE_AI")

session = requests.Session()

session.headers.update({
    "User-Agent": "FEDE-AI-ULTIMATE/4.0"
})

latest_candidates = {}

scan_lock = asyncio.Lock()
# ==========================================
# DATABASE FEDE AI
# ==========================================

def db():
    con = sqlite3.connect(DB_FILE, timeout=30)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA busy_timeout=30000")
    return con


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
                "INSERT INTO account (id, balance) VALUES (1, ?)",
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
        return con.execute("""
            SELECT address, symbol, name, entry,
                   quantity, invested, highest, opened
            FROM positions
        """).fetchall()


def save_snapshot(address, price):

    with db() as con:
        con.execute("""
            INSERT INTO snapshots
            (address, price, timestamp)
            VALUES (?, ?, ?)
        """, (
            address,
            float(price),
            datetime.now(timezone.utc).isoformat()
        ))


def get_state(key, default=None):

    with db() as con:
        row = con.execute(
            "SELECT value FROM bot_state WHERE key=?",
            (key,)
        ).fetchone()

    return row[0] if row else default


def set_state(key, value):

    with db() as con:
        con.execute("""
            INSERT INTO bot_state (key, value)
            VALUES (?, ?)
            ON CONFLICT(key)
            DO UPDATE SET value=excluded.value
        """, (key, str(value)))


# ==========================================
# FINE DATABASE
# ==========================================

# ==========================================
# SICUREZZA E AUTORIZZAZIONE
# ==========================================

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
        # ==========================================
# API DEXSCREENER
# ==========================================

def get_json(url):

    try:

        response = session.get(
            url,
            timeout=15
        )

        response.raise_for_status()

        return response.json()

    except Exception as e:

        log.warning(
            "Errore API: %s",
            e
        )

        return None


def safe_float(value, default=0.0):

    try:

        result = float(value or 0)

        if not math.isfinite(result):
            return default

        return result

    except (ValueError, TypeError):
        return default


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

        liquidity = safe_float(
            (pair.get("liquidity") or {}).get("usd")
        )

        if liquidity >= MIN_LIQUIDITY:
            pairs.append(pair)

    if not pairs:
        return None

    return max(
        pairs,
        key=lambda p: safe_float(
            (p.get("liquidity") or {}).get("usd")
        )
    )


# ==========================================
# FINE API
# ==========================================

# ==========================================
# SCANNER TELEGRAM AVANZATO
# ==========================================

SOLANA_ADDRESS_PATTERN = re.compile(
    r"(?<![1-9A-HJ-NP-Za-km-z])"
    r"[1-9A-HJ-NP-Za-km-z]{32,44}"
    r"(?![1-9A-HJ-NP-Za-km-z])"
)


class TelegramParser(HTMLParser):

    def __init__(self):
        super().__init__()
        self.addresses = set()

    def handle_starttag(self, tag, attrs):

        attrs = dict(attrs)

        href = attrs.get("href", "")

        if "start=" in href:

            value = unquote(
                href.split("start=", 1)[1]
            ).split("&", 1)[0]

            if SOLANA_ADDRESS_PATTERN.fullmatch(value):
                self.addresses.add(value)

    def handle_data(self, data):

        found = SOLANA_ADDRESS_PATTERN.findall(data)

        for address in found:
            self.addresses.add(address)


def scan_telegram_channel():

    try:

        response = session.get(
            CHANNEL_URL,
            timeout=20
        )

        response.raise_for_status()

        parser = TelegramParser()

        parser.feed(response.text)

        addresses = set(parser.addresses)

        # Ricerca supplementare nell'HTML completo
        found = SOLANA_ADDRESS_PATTERN.findall(
            html.unescape(response.text)
        )

        addresses.update(found)

        log.info(
            "FEDE AI Telegram: %s indirizzi trovati",
            len(addresses)
        )

        return addresses

    except Exception as e:

        log.warning(
            "Errore scanner Telegram: %s",
            e
        )

        return set()


# ==========================================
# FINE SCANNER TELEGRAM
# ==========================================
# ==========================================
# SCOPERTA TOKEN SOLANA
# ==========================================

telegram_candidates = set()


def discover_tokens():

    global telegram_candidates

    addresses = set()

    # Token dal canale Telegram
    telegram_candidates = scan_telegram_channel()

    addresses.update(telegram_candidates)

    # Ultimi token DexScreener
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
        "FEDE AI: %s token scoperti",
        len(addresses)
    )

    return addresses


# ==========================================
# ANALISI AVANZATA DEI TOKEN
# ==========================================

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

    if market_cap <= 0:
        market_cap = safe_float(pair.get("fdv"))

    volume = pair.get("volume") or {}

    volume_5m = safe_float(volume.get("m5"))
    volume_1h = safe_float(volume.get("h1"))
    volume_24h = safe_float(volume.get("h24"))

    txns = pair.get("txns") or {}
    txns_5m = txns.get("m5") or {}

    buys = safe_float(txns_5m.get("buys"))
    sells = safe_float(txns_5m.get("sells"))

    price_change = pair.get("priceChange") or {}

    change_5m = safe_float(price_change.get("m5"))
    change_1h = safe_float(price_change.get("h1"))
    change_24h = safe_float(price_change.get("h24"))

    price = safe_float(pair.get("priceUsd"))

    if price <= 0 or market_cap <= 0:
        return None

    # Filtri di base
    if not MIN_MARKET_CAP <= market_cap <= MAX_MARKET_CAP:
        return None

    if liquidity < MIN_LIQUIDITY:
        return None

    if volume_5m < MIN_VOLUME_5M:
        return None

    if buys < MIN_BUYS_5M:
        return None

    total_transactions = buys + sells

    if total_transactions < 5:
        return None

    buy_ratio = buys / total_transactions

    # Scarta squilibri estremi che possono indicare
    # dati anomali o attività poco naturale.
    if buy_ratio > MAX_BUY_RATIO:
        return None

    liquidity_mc_ratio = liquidity / market_cap

    if liquidity_mc_ratio < MIN_LIQUIDITY_MC_RATIO:
        return None

    # Età della coppia
    created = safe_float(pair.get("pairCreatedAt"))
    age_minutes = None

    if created > 0:

        age_minutes = max(
            0,
            (time.time() * 1000 - created) / 60000
        )

    # ======================================
    # PUNTEGGIO DA 0 A 100
    # ======================================

    score = 0

    # Liquidità
    if liquidity >= 50_000:
        score += 15
    elif liquidity >= 20_000:
        score += 13
    elif liquidity >= 10_000:
        score += 11
    else:
        score += 8

    # Volume recente
    if volume_5m >= 10_000:
        score += 15
    elif volume_5m >= 5_000:
        score += 12
    elif volume_5m >= 2_000:
        score += 9
    else:
        score += 6

    # Pressione acquisti
    if 0.60 <= buy_ratio <= 0.85:
        score += 15
    elif 0.52 <= buy_ratio < 0.60:
        score += 11
    elif 0.85 < buy_ratio <= MAX_BUY_RATIO:
        score += 8
    else:
        score += 4

    # Momentum
    if change_5m > 0 and change_1h > 0:
        score += 15
    elif change_5m > 0 or change_1h > 0:
        score += 8

    # Rapporto volume/liquidità
    volume_ratio = volume_1h / max(liquidity, 1)

    if 1 <= volume_ratio <= 5:
        score += 10
    elif volume_ratio > 5:
        score += 6
    elif volume_ratio >= 0.5:
        score += 7

    # Market cap iniziale
    if market_cap <= 50_000:
        score += 10
    elif market_cap <= 100_000:
        score += 8
    elif market_cap <= 300_000:
        score += 6
    elif market_cap <= 1_000_000:
        score += 3

    # Rapporto liquidità / market cap
    if liquidity_mc_ratio >= 0.15:
        score += 10
    elif liquidity_mc_ratio >= 0.08:
        score += 7
    else:
        score += 4

    # Età: preferisce coppie non troppo vecchie,
    # ma evita di premiare eccessivamente quelle appena create.
    if age_minutes is not None:

        if 10 <= age_minutes <= 360:
            score += 10
        elif age_minutes < 10:
            score += 4
        elif age_minutes <= 1440:
            score += 7
        else:
            score += 3

    # Penalità per rialzi estremi già avvenuti
    if change_5m > 50:
        score -= 15

    if change_1h > 150:
        score -= 15

    # Bonus provenienza dal canale Telegram
    if address in telegram_candidates:
        score += 3

    score = max(0, min(100, score))

    return {
        "address": address,
        "symbol": (pair.get("baseToken") or {}).get("symbol", "???"),
        "name": (pair.get("baseToken") or {}).get("name", "Unknown"),
        "price": price,
        "market_cap": market_cap,
        "liquidity": liquidity,
        "volume_5m": volume_5m,
        "volume_1h": volume_1h,
        "volume_24h": volume_24h,
        "buys": int(buys),
        "sells": int(sells),
        "buy_ratio": buy_ratio,
        "change_5m": change_5m,
        "change_1h": change_1h,
        "change_24h": change_24h,
        "liquidity_mc_ratio": liquidity_mc_ratio,
        "age_minutes": age_minutes,
        "score": score,
        "url": pair.get("url", ""),
        "image": (pair.get("info") or {}).get("imageUrl", "")
    }


# ==========================================
# FINE ANALISI TOKEN
# ==========================================
# ==========================================
# EVENTI PER NOTIFICHE TELEGRAM
# ==========================================

pending_events = []


# ==========================================
# ACQUISTO PAPER
# ==========================================

def paper_buy(token):

    address = token["address"]
    price = safe_float(token.get("price"))

    if price <= 0:
        return False

    with db() as con:

        balance_row = con.execute(
            "SELECT balance FROM account WHERE id=1"
        ).fetchone()

        if not balance_row:
            return False

        balance = float(balance_row[0])

        if balance < TRADE_AMOUNT:
            return False

        existing = con.execute(
            "SELECT address FROM positions WHERE address=?",
            (address,)
        ).fetchone()

        if existing:
            return False

        quantity = (
            TRADE_AMOUNT * (1 - FEE_RATE)
        ) / price

        now = datetime.now(timezone.utc).isoformat()

        con.execute(
            "UPDATE account SET balance=balance-? WHERE id=1",
            (TRADE_AMOUNT,)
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

    pending_events.append({
        "side": "BUY",
        "symbol": token["symbol"],
        "name": token["name"],
        "address": address,
        "price": price,
        "amount": TRADE_AMOUNT,
        "score": token["score"],
        "url": token.get("url", ""),
        "image": token.get("image", "")
    })

    log.info(
        "PAPER BUY %s | Score %s",
        token["symbol"],
        token["score"]
    )

    return True


# ==========================================
# AGGIORNAMENTO PREZZO MASSIMO
# ==========================================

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


# ==========================================
# VENDITA PAPER
# ==========================================

def paper_sell(position, price, reason):

    address = position[0]
    symbol = position[1]
    quantity = safe_float(position[4])
    invested = safe_float(position[5])

    price = safe_float(price)

    if price <= 0 or quantity <= 0:
        return False

    proceeds = quantity * price * (1 - FEE_RATE)

    pnl = proceeds - invested

    now = datetime.now(timezone.utc).isoformat()

    with db() as con:

        current = con.execute(
            "SELECT address FROM positions WHERE address=?",
            (address,)
        ).fetchone()

        if not current:
            return False

        con.execute(
            """
            UPDATE account
            SET balance = balance + ?
            WHERE id = 1
            """,
            (proceeds,)
        )

        con.execute(
            "DELETE FROM positions WHERE address=?",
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

    pending_events.append({
        "side": "SELL",
        "symbol": symbol,
        "address": address,
        "price": price,
        "proceeds": proceeds,
        "pnl": pnl,
        "reason": reason
    })

    log.info(
        "PAPER SELL %s | PNL %.4f | %s",
        symbol,
        pnl,
        reason
    )

    return True


# ==========================================
# FINE MOTORE PAPER
# ==========================================
# ==========================================
# GESTIONE AVANZATA DELLE POSIZIONI
# ==========================================

def manage_positions():

    positions = get_positions()

    for position in positions:

        address = position[0]
        entry = safe_float(position[3])
        quantity = safe_float(position[4])
        invested = safe_float(position[5])
        highest = safe_float(position[6])
        opened = position[7]

        if entry <= 0 or quantity <= 0 or invested <= 0:
            continue

        pair = get_token_pair(address)

        if not pair:
            continue

        price = safe_float(pair.get("priceUsd"))

        if price <= 0:
            continue

        # Salva lo storico dei prezzi
        save_snapshot(address, price)

        # Aggiorna il massimo raggiunto
        update_highest(address, price)

        highest = max(highest, price)

        # ==================================
        # CALCOLO PROFITTO NETTO
        # INCLUSE LE COMMISSIONI
        # ==================================

        net_proceeds = (
            quantity * price * (1 - FEE_RATE)
        )

        pnl_percent = (
            (net_proceeds - invested) / invested
        ) * 100

        peak_percent = (
            (highest - entry) / entry
        ) * 100

        # ==================================
        # STOP LOSS MASSIMO 10%
        # ==================================

        if pnl_percent <= -STOP_LOSS * 100:

            paper_sell(
                position,
                price,
                "STOP LOSS 10%"
            )

            continue

        # ==================================
        # ANALISI SEGNALI RIBASSISTI
        # ==================================

        price_change = pair.get("priceChange") or {}

        change_5m = safe_float(
            price_change.get("m5")
        )

        change_1h = safe_float(
            price_change.get("h1")
        )

        txns = pair.get("txns") or {}
        txns_5m = txns.get("m5") or {}

        buys = safe_float(txns_5m.get("buys"))
        sells = safe_float(txns_5m.get("sells"))

        total_transactions = buys + sells

        buy_ratio = (
            buys / total_transactions
            if total_transactions > 0 else 0
        )

        # ==================================
        # GRUPPO 1: MOMENTUM NEGATIVO
        # ==================================

        bearish_momentum = (
            (change_5m <= -4 and change_1h < 0)
            or change_1h <= -8
        )

        # ==================================
        # GRUPPO 2: PRESSIONE VENDITORI
        # ==================================

        bearish_selling_pressure = (
            total_transactions >= 8
            and sells / max(total_transactions, 1) >= 0.65
        )

        # ==================================
        # GRUPPO 3: DISCESA DAL MASSIMO
        # ==================================

        drawdown_from_peak = (
            (highest - price) / highest * 100
            if highest > 0 else 0
        )

        bearish_drawdown = (
            drawdown_from_peak >= 6
            or (
                peak_percent >= 15
                and drawdown_from_peak >= 4
            )
        )

        # ==================================
        # DECISIONE INTELLIGENTE DI VENDITA
        # ==================================

        bearish_signals = []

        if bearish_momentum:
            bearish_signals.append(
                "MOMENTUM NEGATIVO"
            )

        if bearish_selling_pressure:
            bearish_signals.append(
                "PRESSIONE VENDITORI"
            )

        if bearish_drawdown:
            bearish_signals.append(
                "DISCESA DAL MASSIMO"
            )

        # Richiede almeno 2 segnali indipendenti.
        # Una forte ripresa può evitare una vendita anticipata.
        strong_recovery = (
            change_5m > 5
            and buy_ratio >= 0.65
        )

        if (
            len(bearish_signals) >= 2
            and not strong_recovery
        ):

            reason = (
                "ALLERTA RIBASSISTA: "
                + ", ".join(bearish_signals)
            )

            paper_sell(
                position,
                price,
                reason
            )

            continue

        # ==================================
        # TRAILING STOP DINAMICO ORIGINALE
        # ==================================

        if peak_percent >= 15:

            if peak_percent >= 100:
                trailing_distance = 0.06

            elif peak_percent >= 50:
                trailing_distance = 0.08

            else:
                trailing_distance = TRAILING_DISTANCE

            trailing_price = (
                highest * (1 - trailing_distance)
            )

            if price <= trailing_price:

                paper_sell(
                    position,
                    price,
                    "TRAILING STOP DINAMICO"
                )

                continue

        # ==================================
        # TIME STOP ORIGINALE
        # ==================================

        try:

            opened_at = datetime.fromisoformat(opened)

            if opened_at.tzinfo is None:
                opened_at = opened_at.replace(
                    tzinfo=timezone.utc
                )

            age_hours = (
                datetime.now(timezone.utc) - opened_at
            ).total_seconds() / 3600

        except Exception:

            age_hours = 0

        if age_hours >= TIME_STOP_HOURS:

            if pnl_percent <= TIME_STOP_MIN_PNL:

                paper_sell(
                    position,
                    price,
                    "TIME STOP"
                )

                continue

            # Se la posizione è debole e perde momentum
            if (
                pnl_percent < 5
                and change_5m < 0
                and change_1h < 0
                and age_hours >= TIME_STOP_HOURS * 2
            ):

                paper_sell(
                    position,
                    price,
                    "MOMENTUM DEBOLE"
                )


# ==========================================
# FINE GESTIONE POSIZIONI
# ==========================================
# ==========================================
# CLASSIFICA DEI MIGLIORI TOKEN
# ==========================================

def rank_candidates(addresses):

    candidates = []

    for address in addresses:

        try:

            token = analyze_pair(address)

            if not token:
                continue

            if token["score"] < MIN_SCORE:
                continue

            candidates.append(token)

        except Exception as e:

            logging.error(
                f"Errore analisi token {address}: {e}"
            )

    candidates.sort(
        key=lambda x: x["score"],
        reverse=True
    )

    return candidates


# ==========================================
# INVIO NOTIFICHE TELEGRAM
# ==========================================

async def send_event_notifications(context):

    global pending_events

    if not pending_events:
        return

    events = pending_events[:]
    pending_events.clear()

    for event in events:

        try:

            event_type = event.get("type")

            if event_type == "BUY":

                message = (
                    "🟢 <b>FEDE AI — ACQUISTO PAPER</b>\n\n"
                    f"Token: <b>{html.escape(str(event.get('symbol', 'N/A')))}</b>\n"
                    f"Prezzo: <code>{event.get('price', 0):.10f}</code>\n"
                    f"Importo: <b>${event.get('amount', 0):.2f}</b>\n"
                )

            elif event_type == "SELL":

                pnl = event.get("pnl", 0)

                emoji = "🟢" if pnl >= 0 else "🔴"

                message = (
                    f"{emoji} <b>FEDE AI — VENDITA PAPER</b>\n\n"
                    f"Token: <b>{html.escape(str(event.get('symbol', 'N/A')))}</b>\n"
                    f"Prezzo: <code>{event.get('price', 0):.10f}</code>\n"
                    f"Profitto/Perdita: <b>${pnl:.4f}</b>\n"
                    f"Motivo: {html.escape(str(event.get('reason', 'N/A')))}\n"
                )

            else:

                continue

            await context.bot.send_message(
                chat_id=int(ADMIN_USER_ID),
                text=message,
                parse_mode="HTML"
            )

        except Exception as e:

            logging.error(
                f"Errore invio notifica: {e}"
            )

            pending_events.append(event)


# ==========================================
# FINE PARTE 7
# ==========================================
# ==========================================
# SCANSIONE AUTOMATICA
# ==========================================

async def run_scan(context=None):

    global latest_candidates

    if scan_lock.locked():
        return

    async with scan_lock:

        try:

            logging.info("Avvio scansione FEDE AI")

            addresses = await asyncio.to_thread(
                discover_tokens
            )

            if not addresses:
                logging.info("Nessun token trovato")
                return

            candidates = await asyncio.to_thread(
                rank_candidates,
                addresses
            )

            latest_candidates = {
                token["address"]: token
                for token in candidates
            }

            # Gestione delle posizioni aperte
            await asyncio.to_thread(
                manage_positions
            )

            # Acquisto dei migliori candidati
            for token in candidates:

                try:

                    await asyncio.to_thread(
                        paper_buy,
                        token
                    )

                except Exception as e:

                    logging.error(
                        f"Errore acquisto paper: {e}"
                    )

            if context:
                await send_event_notifications(context)

            logging.info(
                f"Scansione completata: "
                f"{len(candidates)} candidati"
            )

        except Exception as e:

            logging.exception(
                f"Errore durante la scansione: {e}"
            )


# ==========================================
# COMANDO START
# ==========================================

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not authorized(update):
        await deny(update)
        return

    await update.message.reply_text(
        "🤖 FEDE AI TRADING BOT\n\n"
        "Bot attivo in modalità PAPER.\n"
        "Usa /help per vedere i comandi."
    )


# ==========================================
# COMANDO HELP
# ==========================================

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not authorized(update):
        await deny(update)
        return

    await update.message.reply_text(
        "🤖 FEDE AI — COMANDI\n\n"
        "/start - Avvia il bot\n"
        "/help - Mostra i comandi\n"
        "/status - Stato del bot\n"
        "/balance - Saldo disponibile\n"
        "/portfolio - Posizioni aperte\n"
        "/stats - Statistiche trading\n"
        "/market - Migliori token trovati\n"
        "/scan - Avvia scansione manuale\n"
        "/grafico - Grafico del saldo"
    )


# ==========================================
# COMANDO STATUS
# ==========================================

async def status(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not authorized(update):
        await deny(update)
        return

    balance = get_balance()
    positions = get_positions()

    await update.message.reply_text(
        "🤖 FEDE AI — STATUS\n\n"
        "Stato: ATTIVO\n"
        "Modalità: PAPER\n"
        f"Saldo: ${balance:.2f}\n"
        f"Posizioni aperte: {len(positions)}"
    )


# ==========================================
# COMANDO BALANCE
# ==========================================

async def balance_command(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not authorized(update):
        await deny(update)
        return

    balance = get_balance()

    await update.message.reply_text(
        f"💰 Saldo disponibile: ${balance:.2f}"
    )


# ==========================================
# FINE PARTE 8
# ==========================================
# ==========================================
# COMANDO PORTFOLIO
# ==========================================

async def portfolio(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not authorized(update):
        await deny(update)
        return

    positions = get_positions()

    if not positions:

        await update.message.reply_text(
            "📂 Nessuna posizione aperta."
        )

        return

    message = "📊 FEDE AI — PORTFOLIO\n\n"

    for position in positions:

        address = position[0]
        symbol = position[1]
        entry = safe_float(position[3])
        quantity = safe_float(position[4])
        invested = safe_float(position[5])

        pair = get_token_pair(address)

        if pair:
            price = safe_float(pair.get("priceUsd"))
        else:
            price = entry

        value = quantity * price * (1 - FEE_RATE)

        pnl = value - invested

        pnl_percent = (
            pnl / invested * 100
            if invested > 0 else 0
        )

        emoji = "🟢" if pnl >= 0 else "🔴"

        message += (
            f"{emoji} <b>{html.escape(str(symbol))}</b>\n"
            f"Investito: ${invested:.2f}\n"
            f"Valore netto: ${value:.2f}\n"
            f"P/L: ${pnl:.4f} ({pnl_percent:.2f}%)\n\n"
        )

    await update.message.reply_text(
        message,
        parse_mode="HTML"
    )


# ==========================================
# COMANDO STATS
# ==========================================

async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not authorized(update):
        await deny(update)
        return

    conn = db()
    cur = conn.cursor()

    cur.execute(
        "SELECT COUNT(*), SUM(pnl) FROM trades WHERE type='SELL'"
    )

    result = cur.fetchone()

    conn.close()

    total_trades = result[0] or 0
    total_pnl = result[1] or 0

    await update.message.reply_text(
        "📈 FEDE AI — STATISTICHE\n\n"
        f"Operazioni chiuse: {total_trades}\n"
        f"Profitto/Perdita totale: ${total_pnl:.4f}"
    )


# ==========================================
# COMANDO MARKET
# ==========================================

async def market(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not authorized(update):
        await deny(update)
        return

    if not latest_candidates:

        await update.message.reply_text(
            "🔎 Nessun candidato disponibile. "
            "Attendi la prossima scansione."
        )

        return

    candidates = sorted(
        latest_candidates.values(),
        key=lambda x: x["score"],
        reverse=True
    )

    message = "🚀 FEDE AI — MIGLIORI TOKEN\n\n"

    for token in candidates[:10]:

        message += (
            f"⭐ <b>{html.escape(str(token['symbol']))}</b>\n"
            f"Score: {token['score']}/100\n"
            f"Prezzo: {token['price']:.10f}\n"
            f"Market Cap: ${token['market_cap']:,.0f}\n"
            f"Liquidità: ${token['liquidity']:,.0f}\n\n"
        )

    await update.message.reply_text(
        message,
        parse_mode="HTML"
    )


# ==========================================
# COMANDO SCAN
# ==========================================

async def scan_command(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not authorized(update):
        await deny(update)
        return

    await update.message.reply_text(
        "🔍 Scansione manuale avviata..."
    )

    await run_scan(context)

    await update.message.reply_text(
        "✅ Scansione completata."
    )


# ==========================================
# COMANDO GRAFICO
# ==========================================

async def grafico(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not authorized(update):
        await deny(update)
        return

    conn = db()
    cur = conn.cursor()

    cur.execute(
        "SELECT timestamp, balance FROM snapshots ORDER BY id ASC"
    )

    rows = cur.fetchall()

    conn.close()

    if len(rows) < 2:

        await update.message.reply_text(
            "📉 Non ci sono ancora dati sufficienti "
            "per creare il grafico."
        )

        return

    timestamps = [
        row[0] for row in rows
    ]

    balances = [
        row[1] for row in rows
    ]

    plt.figure(figsize=(10, 5))

    plt.plot(
        timestamps,
        balances,
        marker="o"
    )

    plt.title("FEDE AI — Andamento saldo PAPER")
    plt.xlabel("Tempo")
    plt.ylabel("Saldo ($)")
    plt.grid(True)

    buffer = BytesIO()

    plt.tight_layout()

    plt.savefig(
        buffer,
        format="png"
    )

    plt.close()

    buffer.seek(0)

    await update.message.reply_photo(
        photo=buffer,
        caption="📊 FEDE AI — Grafico saldo"
    )


# ==========================================
# FINE PARTE 9
# ==========================================
# ==========================================
# AVVIO FEDE AI
# ==========================================

def main():

    if not BOT_TOKEN:
        raise RuntimeError(
            "BOT_TOKEN non configurato."
        )

    if not ADMIN_USER_ID:
        raise RuntimeError(
            "ADMIN_USER_ID non configurato."
        )

    init_db()

    application = (
        Application.builder()
        .token(BOT_TOKEN)
        .build()
    )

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
        CommandHandler("balance", balance_command)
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

    application.add_handler(
        CommandHandler("grafico", grafico)
    )

    application.job_queue.run_repeating(
        run_scan,
        interval=SCAN_INTERVAL,
        first=10
    )

    logging.info(
        "FEDE AI TRADING BOT avviato."
    )

    application.run_polling()


if __name__ == "__main__":
    main()
