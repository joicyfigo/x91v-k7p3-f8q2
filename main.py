import os
import re
import time
import math
import html
import sqlite3
import uuid
import asyncio
import logging
import requests
import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt

from datetime import datetime, timezone, timedelta
from html.parser import HTMLParser
from urllib.parse import unquote
from io import BytesIO

from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes


# ============================================================
# FEDE AI ULTIMATE — INTELLIGENT PAPER ENGINE
# ============================================================

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
ADMIN_USER_ID = os.getenv("ADMIN_USER_ID", "")
DB_FILE = "paper_trading.db"

CHANNEL_URL = "https://t.me/s/solearlytrending"
DEX_BASE = "https://api.dexscreener.com"

START_BALANCE = 10.00
TRADE_AMOUNT = 0.50

FEE_RATE = float(os.getenv("SWAP_FEE_RATE", "0.003"))
PAPER_SLIPPAGE_RATE = float(os.getenv("PAPER_SLIPPAGE_RATE", "0.005"))

SOL_NETWORK_FEE = 0.000005
SOL_PRIORITY_FEE = float(os.getenv("SOL_PRIORITY_FEE_SOL", "0"))

SOL_PRICE_CACHE_SECONDS = 60
_sol_price_cache = {"price": 0.0, "updated": 0.0}

SCAN_INTERVAL = 60
TOP_TRADES_INTERVAL = 3600

# Filtri meno rigidi, ma con protezione minima.
MIN_MARKET_CAP = 10_000
MAX_MARKET_CAP = 8_000_000
MIN_LIQUIDITY = 5_000
MIN_VOLUME_5M = 500
MIN_BUYS_5M = 3
MIN_LIQUIDITY_MC_RATIO = 0.025

# Punteggio minimo dinamico.
MIN_SCORE = 65

MAX_OPEN_POSITIONS = 5
MAX_BUYS_PER_SCAN = 1
REBUY_COOLDOWN_HOURS = 6

# Gestione rischio.
STOP_LOSS = 0.10
TRAILING_ACTIVATION = 0.12

# Vendite progressive: percentuali della quantità residua.
TAKE_PROFIT_TARGETS = (
    (12, 25),
    (25, 33.333333),
    (45, 50)
)

SCAN_HISTORY_HOURS = 24
TIME_STOP_HOURS = 5

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)

log = logging.getLogger("FEDE_AI")

session = requests.Session()
session.headers.update({
    "User-Agent": "FEDE-AI-ULTIMATE/6.0"
})

latest_candidates = {}
telegram_candidates = set()
pending_events = []
scan_lock = asyncio.Lock()


# ============================================================
# DATABASE
# ============================================================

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

        con.execute("""
            CREATE TABLE IF NOT EXISTS trade_sessions (
                session_id TEXT PRIMARY KEY,
                address TEXT NOT NULL,
                symbol TEXT,
                opened TEXT NOT NULL,
                closed TEXT,
                invested_total REAL NOT NULL DEFAULT 0,
                realized_proceeds REAL NOT NULL DEFAULT 0,
                realized_pnl REAL NOT NULL DEFAULT 0,
                is_closed INTEGER NOT NULL DEFAULT 0
            )
        """)

        # Memoria dei segnali analizzati.
        con.execute("""
            CREATE TABLE IF NOT EXISTS signal_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                address TEXT NOT NULL,
                symbol TEXT,
                timestamp TEXT NOT NULL,
                score REAL,
                price REAL,
                change_5m REAL,
                change_1h REAL,
                change_6h REAL,
                volume_5m REAL,
                buy_ratio REAL,
                buy_ratio_1h REAL,
                liquidity REAL,
                market_cap REAL
            )
        """)

        position_columns = {
            r[1] for r in con.execute(
                "PRAGMA table_info(positions)"
            )
        }

        if "session_id" not in position_columns:
            con.execute(
                "ALTER TABLE positions ADD COLUMN session_id TEXT"
            )

        trade_columns = {
            r[1] for r in con.execute(
                "PRAGMA table_info(trades)"
            )
        }

        if "session_id" not in trade_columns:
            con.execute(
                "ALTER TABLE trades ADD COLUMN session_id TEXT"
            )

        # Migrazione delle posizioni già presenti.
        for address, symbol, opened, invested, session_id in con.execute("""
            SELECT address, symbol, opened, invested, session_id
            FROM positions
        """).fetchall():

            if not session_id:

                session_id = str(uuid.uuid4())

                con.execute("""
                    INSERT OR IGNORE INTO trade_sessions
                    (session_id, address, symbol, opened, invested_total)
                    VALUES (?, ?, ?, ?, ?)
                """, (
                    session_id,
                    address,
                    symbol,
                    opened,
                    invested
                ))

                con.execute("""
                    UPDATE positions
                    SET session_id=?
                    WHERE address=?
                """, (session_id, address))

        row = con.execute(
            "SELECT balance FROM account WHERE id=1"
        ).fetchone()

        if row is None:
            con.execute("""
                INSERT INTO account (id, balance)
                VALUES (1, ?)
            """, (START_BALANCE,))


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
                   quantity, invested, highest, opened, session_id
            FROM positions
        """).fetchall()


def save_snapshot(address, price):

    with db() as con:
        con.execute("""
            INSERT INTO snapshots (address, price, timestamp)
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


# ============================================================
# AUTORIZZAZIONE
# ============================================================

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


# ============================================================
# API E UTILITÀ
# ============================================================

def get_json(url):

    try:
        response = session.get(url, timeout=15)
        response.raise_for_status()
        return response.json()

    except Exception as e:
        log.warning("Errore API: %s", e)
        return None


def safe_float(value, default=0.0):

    try:
        result = float(value or 0)

        if not math.isfinite(result):
            return default

        return result

    except (ValueError, TypeError):
        return default


def clamp(value, minimum, maximum):
    return max(minimum, min(maximum, value))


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


# ============================================================
# SCANNER TELEGRAM
# ============================================================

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

        for address in SOLANA_ADDRESS_PATTERN.findall(data):
            self.addresses.add(address)


def scan_telegram_channel():

    try:

        response = session.get(CHANNEL_URL, timeout=20)
        response.raise_for_status()

        parser = TelegramParser()
        parser.feed(response.text)

        addresses = set(parser.addresses)

        addresses.update(
            SOLANA_ADDRESS_PATTERN.findall(
                html.unescape(response.text)
            )
        )

        log.info(
            "Telegram: %s indirizzi trovati",
            len(addresses)
        )

        return addresses

    except Exception as e:

        log.warning("Errore scanner Telegram: %s", e)
        return set()


# ============================================================
# SCOPERTA TOKEN
# ============================================================

def discover_tokens():

    global telegram_candidates

    addresses = set()

    telegram_candidates = scan_telegram_channel()
    addresses.update(telegram_candidates)

    profiles = get_json(
        f"{DEX_BASE}/token-profiles/latest/v1"
    )

    if isinstance(profiles, list):

        for item in profiles:

            if item.get("chainId") == "solana":

                address = item.get("tokenAddress")

                if address:
                    addresses.add(address)

    boosts = get_json(
        f"{DEX_BASE}/token-boosts/latest/v1"
    )

    if isinstance(boosts, list):

        for item in boosts:

            if item.get("chainId") == "solana":

                address = item.get("tokenAddress")

                if address:
                    addresses.add(address)

    log.info("Token scoperti: %s", len(addresses))

    return addresses


# ============================================================
# MEMORIA DEI SEGNALI
# ============================================================

def save_signal(token):

    try:

        with db() as con:
            con.execute("""
                INSERT INTO signal_history (
                    address, symbol, timestamp, score, price,
                    change_5m, change_1h, change_6h,
                    volume_5m, buy_ratio, buy_ratio_1h,
                    liquidity, market_cap
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                token["address"],
                token["symbol"],
                datetime.now(timezone.utc).isoformat(),
                token["score"],
                token["price"],
                token["change_5m"],
                token["change_1h"],
                token["change_6h"],
                token["volume_5m"],
                token["buy_ratio"],
                token["buy_ratio_1h"],
                token["liquidity"],
                token["market_cap"]
            ))

    except Exception as e:
        log.warning("Errore salvataggio segnale: %s", e)


def get_learning_adjustment(score):

    """
    Usa i risultati delle operazioni concluse per misurare
    il comportamento storico delle fasce di score.

    Non modifica automaticamente la strategia sulla base
    di pochi trade: servono almeno 10 sessioni concluse.
    """

    lower = max(0, score - 10)
    upper = min(100, score + 10)

    with db() as con:

        rows = con.execute("""
            SELECT realized_pnl
            FROM trade_sessions
            WHERE is_closed=1
              AND opened >= ?
        """, ((
            datetime.now(timezone.utc)
            - timedelta(days=30)
        ).isoformat(),)).fetchall()

    if len(rows) < 10:
        return 0

    wins = sum(
        1 for row in rows
        if safe_float(row[0]) > 0
    )

    win_rate = wins / len(rows)

    if win_rate >= 0.65:
        return 2

    if win_rate <= 0.35:
        return -2

    return 0


# ============================================================
# ANALISI INTELLIGENTE
# ============================================================

def analyze_pair(address):

    pair = get_token_pair(address)

    if not pair:
        return None

    liquidity = safe_float(
        (pair.get("liquidity") or {}).get("usd")
    )

    market_cap = safe_float(pair.get("marketCap"))

    if market_cap <= 0:
        market_cap = safe_float(pair.get("fdv"))

    volume = pair.get("volume") or {}

    volume_5m = safe_float(volume.get("m5"))
    volume_1h = safe_float(volume.get("h1"))
    volume_6h = safe_float(volume.get("h6"))
    volume_24h = safe_float(volume.get("h24"))

    txns = pair.get("txns") or {}

    tx5 = txns.get("m5") or {}
    tx1 = txns.get("h1") or {}
    tx6 = txns.get("h6") or {}

    buys = safe_float(tx5.get("buys"))
    sells = safe_float(tx5.get("sells"))

    buys_1h = safe_float(tx1.get("buys"))
    sells_1h = safe_float(tx1.get("sells"))

    buys_6h = safe_float(tx6.get("buys"))
    sells_6h = safe_float(tx6.get("sells"))

    price_change = pair.get("priceChange") or {}

    change_5m = safe_float(price_change.get("m5"))
    change_1h = safe_float(price_change.get("h1"))
    change_6h = safe_float(price_change.get("h6"))
    change_24h = safe_float(price_change.get("h24"))

    price = safe_float(pair.get("priceUsd"))

    if price <= 0 or market_cap <= 0:
        return None

    # Filtri di sicurezza di base.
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

    if buy_ratio < 0.45:
        return None

    liquidity_mc_ratio = liquidity / market_cap

    if liquidity_mc_ratio < MIN_LIQUIDITY_MC_RATIO:
        return None

    total_1h = buys_1h + sells_1h
    buy_ratio_1h = (
        buys_1h / total_1h
        if total_1h > 0 else 0
    )

    total_6h = buys_6h + sells_6h
    buy_ratio_6h = (
        buys_6h / total_6h
        if total_6h > 0 else 0
    )

    created = safe_float(pair.get("pairCreatedAt"))
    age_minutes = None

    if created > 0:
        age_minutes = max(
            0,
            (time.time() * 1000 - created) / 60000
        )

    volume_ratio = volume_1h / max(liquidity, 1)

    average_5m_volume = volume_1h / 12
    volume_acceleration = (
        volume_5m / max(average_5m_volume, 1)
    )

    # Esclude situazioni estreme, non normali rialzi.
    if change_5m > 55:
        return None

    if change_1h > 180:
        return None

    if change_5m < -18 and change_1h < -25:
        return None

    if volume_1h <= 0:
        return None

    # --------------------------------------------------------
    # SCORE MULTIFATTORE
    # --------------------------------------------------------

    score = 0

    # Liquidità.
    if liquidity >= 100_000:
        score += 15
    elif liquidity >= 50_000:
        score += 13
    elif liquidity >= 20_000:
        score += 11
    elif liquidity >= 10_000:
        score += 9
    else:
        score += 6

    # Volume.
    if volume_5m >= 20_000:
        score += 13
    elif volume_5m >= 10_000:
        score += 11
    elif volume_5m >= 5_000:
        score += 9
    elif volume_5m >= 2_000:
        score += 7
    else:
        score += 5

    # Pressione acquisti breve.
    if buy_ratio >= 0.75:
        score += 12
    elif buy_ratio >= 0.65:
        score += 10
    elif buy_ratio >= 0.55:
        score += 7
    else:
        score += 3

    # Pressione acquisti 1h.
    if buy_ratio_1h >= 0.65:
        score += 10
    elif buy_ratio_1h >= 0.58:
        score += 7
    elif buy_ratio_1h >= 0.50:
        score += 4

    # Pressione acquisti 6h.
    if buy_ratio_6h >= 0.62:
        score += 7
    elif buy_ratio_6h >= 0.55:
        score += 5
    elif buy_ratio_6h >= 0.50:
        score += 2

    # Momentum multi-timeframe.
    if change_5m > 0 and change_1h > 0 and change_6h > 0:
        score += 12
    elif change_5m > 0 and change_1h > 0:
        score += 9
    elif change_1h > 0 and change_6h > 0:
        score += 7
    elif change_1h > 0:
        score += 4

    # Accelerazione volume.
    if 1.5 <= volume_acceleration <= 4:
        score += 9
    elif 1.1 <= volume_acceleration < 1.5:
        score += 6
    elif volume_acceleration > 4:
        score += 3

    # Volume rapportato alla liquidità.
    if 0.5 <= volume_ratio <= 4:
        score += 7
    elif 4 < volume_ratio <= 7:
        score += 4
    elif volume_ratio > 7:
        score += 1

    # Liquidità rispetto alla capitalizzazione.
    if liquidity_mc_ratio >= 0.15:
        score += 7
    elif liquidity_mc_ratio >= 0.08:
        score += 5
    else:
        score += 3

    # Età della coppia.
    if age_minutes is not None:

        if 20 <= age_minutes <= 360:
            score += 7
        elif 360 < age_minutes <= 1440:
            score += 5
        elif age_minutes < 20:
            score += 2
        else:
            score += 1

    # Penalità per eccesso di rialzo.
    if change_5m > 25:
        score -= 8

    if change_1h > 80:
        score -= 7

    if change_24h < -35:
        score -= 5

    # Penalità per pressione di vendita crescente.
    if buy_ratio < 0.50:
        score -= 8

    if buy_ratio_1h < 0.48:
        score -= 5

    # Bonus fonte Telegram.
    if address in telegram_candidates:
        score += 2

    score = clamp(score, 0, 100)

    # Piccolo aggiustamento statistico, solo con dati sufficienti.
    score += get_learning_adjustment(score)
    score = int(clamp(score, 0, 100))

    token = {
        "address": address,
        "symbol": (pair.get("baseToken") or {}).get("symbol", "???"),
        "name": (pair.get("baseToken") or {}).get("name", "Unknown"),
        "price": price,
        "market_cap": market_cap,
        "liquidity": liquidity,
        "volume_5m": volume_5m,
        "volume_1h": volume_1h,
        "volume_6h": volume_6h,
        "volume_24h": volume_24h,
        "buys": int(buys),
        "sells": int(sells),
        "buy_ratio": buy_ratio,
        "buy_ratio_1h": buy_ratio_1h,
        "buy_ratio_6h": buy_ratio_6h,
        "change_5m": change_5m,
        "change_1h": change_1h,
        "change_6h": change_6h,
        "change_24h": change_24h,
        "liquidity_mc_ratio": liquidity_mc_ratio,
        "volume_ratio": volume_ratio,
        "volume_acceleration": volume_acceleration,
        "age_minutes": age_minutes,
        "score": score,
        "url": pair.get("url", ""),
        "image": (pair.get("info") or {}).get("imageUrl", "")
    }

    save_signal(token)

    return token


# ============================================================
# COSTI PAPER
# ============================================================

def get_sol_usd_price():

    now = time.time()

    if (
        _sol_price_cache["price"] > 0
        and now - _sol_price_cache["updated"] < SOL_PRICE_CACHE_SECONDS
    ):
        return _sol_price_cache["price"]

    data = get_json(
        "https://api.coingecko.com/api/v3/simple/price?ids=solana&vs_currencies=usd"
    )

    price = safe_float(
        (data or {}).get("solana", {}).get("usd")
    )

    if price > 0:
        _sol_price_cache["price"] = price
        _sol_price_cache["updated"] = now
        return price

    log.warning("Prezzo SOL non disponibile.")
    return _sol_price_cache["price"]


def paper_network_fee_usd():

    sol_price = get_sol_usd_price()

    if sol_price <= 0:
        return 0.0

    return (
        SOL_NETWORK_FEE + SOL_PRIORITY_FEE
    ) * sol_price


# ============================================================
# CONTROLLO RIACQUISTI
# ============================================================

def recently_traded(address):

    cutoff = (
        datetime.now(timezone.utc)
        - timedelta(hours=REBUY_COOLDOWN_HOURS)
    ).isoformat()

    with db() as con:
        row = con.execute("""
            SELECT session_id
            FROM trade_sessions
            WHERE address=? AND opened>=?
            ORDER BY opened DESC
            LIMIT 1
        """, (address, cutoff)).fetchone()

    return row is not None


# ============================================================
# ACQUISTO PAPER
# ============================================================

def paper_buy(token):

    address = token["address"]
    price = safe_float(token.get("price"))

    if price <= 0:
        return False

    if token.get("score", 0) < MIN_SCORE:
        return False

    # Non compra dopo un pump troppo rapido.
    if token.get("change_5m", 0) > 35:
        return False

    if token.get("change_1h", 0) > 120:
        return False

    # Richiede conferma minima del momentum.
    if (
        token.get("buy_ratio", 0) < 0.52
        and token.get("buy_ratio_1h", 0) < 0.55
    ):
        return False

    if recently_traded(address):
        return False

    network_fee = paper_network_fee_usd()
    total_debit = TRADE_AMOUNT + network_fee

    execution_price = price * (1 + PAPER_SLIPPAGE_RATE)
    session_id = str(uuid.uuid4())

    with db() as con:

        balance_row = con.execute(
            "SELECT balance FROM account WHERE id=1"
        ).fetchone()

        if not balance_row:
            return False

        balance = float(balance_row[0])

        if balance < total_debit:
            return False

        count = con.execute(
            "SELECT COUNT(*) FROM positions"
        ).fetchone()[0]

        if count >= MAX_OPEN_POSITIONS:
            return False

        existing = con.execute(
            "SELECT address FROM positions WHERE address=?",
            (address,)
        ).fetchone()

        if existing:
            return False

        quantity = (
            TRADE_AMOUNT * (1 - FEE_RATE)
        ) / execution_price

        now = datetime.now(timezone.utc).isoformat()

        con.execute("""
            UPDATE account
            SET balance=balance-?
            WHERE id=1
        """, (total_debit,))

        con.execute("""
            INSERT INTO trade_sessions
            (session_id, address, symbol, opened, invested_total)
            VALUES (?, ?, ?, ?, ?)
        """, (
            session_id,
            address,
            token["symbol"],
            now,
            total_debit
        ))

        con.execute("""
            INSERT INTO positions
            (address, symbol, name, entry, quantity,
             invested, highest, opened, session_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            address,
            token["symbol"],
            token["name"],
            execution_price,
            quantity,
            total_debit,
            execution_price,
            now,
            session_id
        ))

        con.execute("""
            INSERT INTO trades
            (address, symbol, side, price, quantity, pnl, timestamp, session_id)
            VALUES (?, ?, 'BUY', ?, ?, 0, ?, ?)
        """, (
            address,
            token["symbol"],
            execution_price,
            quantity,
            now,
            session_id
        ))

    pending_events.append({
        "side": "BUY",
        "symbol": token["symbol"],
        "name": token["name"],
        "address": address,
        "price": execution_price,
        "market_price": price,
        "amount": TRADE_AMOUNT,
        "network_fee": network_fee,
        "score": token["score"],
        "url": token.get("url", ""),
        "image": token.get("image", "")
    })

    log.info(
        "PAPER BUY %s | Score %s | Prezzo %.10f",
        token["symbol"],
        token["score"],
        execution_price
    )

    return True


# ============================================================
# AGGIORNAMENTO MASSIMO
# ============================================================

def update_highest(address, price):

    with db() as con:
        con.execute("""
            UPDATE positions
            SET highest=MAX(highest, ?)
            WHERE address=?
        """, (price, address))


# ============================================================
# VENDITA COMPLETA PAPER
# ============================================================

def paper_sell(position, price, reason, image=""):

    address = position[0]
    symbol = position[1]
    quantity = safe_float(position[4])
    invested = safe_float(position[5])
    session_id = position[8] if len(position) > 8 else None

    price = safe_float(price)

    if price <= 0 or quantity <= 0:
        return False

    network_fee = paper_network_fee_usd()
    execution_price = price * (1 - PAPER_SLIPPAGE_RATE)

    proceeds = max(
        0.0,
        quantity * execution_price * (1 - FEE_RATE) - network_fee
    )

    pnl = proceeds - invested
    now = datetime.now(timezone.utc).isoformat()

    with db() as con:

        current = con.execute(
            "SELECT address FROM positions WHERE address=?",
            (address,)
        ).fetchone()

        if not current:
            return False

        con.execute("""
            UPDATE account
            SET balance=balance+?
            WHERE id=1
        """, (proceeds,))

        con.execute(
            "DELETE FROM positions WHERE address=?",
            (address,)
        )

        con.execute("""
            INSERT INTO trades
            (address, symbol, side, price, quantity, pnl, timestamp, session_id)
            VALUES (?, ?, 'SELL', ?, ?, ?, ?, ?)
        """, (
            address,
            symbol,
            execution_price,
            quantity,
            pnl,
            now,
            session_id
        ))

        if session_id:
            con.execute("""
                UPDATE trade_sessions
                SET realized_proceeds=realized_proceeds+?,
                    realized_pnl=realized_pnl+?,
                    closed=?,
                    is_closed=1
                WHERE session_id=?
            """, (proceeds, pnl, now, session_id))

    pending_events.append({
        "side": "SELL",
        "symbol": symbol,
        "address": address,
        "price": execution_price,
        "proceeds": proceeds,
        "pnl": pnl,
        "network_fee": network_fee,
        "reason": reason,
        "image": image
    })

    log.info(
        "PAPER SELL %s | PNL %.4f | %s",
        symbol,
        pnl,
        reason
    )

    return True


# ============================================================
# VENDITA PARZIALE PAPER
# ============================================================

def paper_sell_partial(position, price, percent, reason, image=""):

    address = position[0]
    symbol = position[1]
    quantity = safe_float(position[4])
    invested = safe_float(position[5])
    session_id = position[8] if len(position) > 8 else None

    price = safe_float(price)
    percent = safe_float(percent)

    if price <= 0 or quantity <= 0 or percent <= 0 or percent > 100:
        return False

    sell_quantity = quantity * percent / 100
    remaining_quantity = quantity - sell_quantity

    allocated_invested = invested * percent / 100
    remaining_invested = invested - allocated_invested

    network_fee = paper_network_fee_usd()
    execution_price = price * (1 - PAPER_SLIPPAGE_RATE)

    proceeds = max(
        0.0,
        sell_quantity * execution_price * (1 - FEE_RATE) - network_fee
    )

    pnl = proceeds - allocated_invested
    now = datetime.now(timezone.utc).isoformat()

    with db() as con:

        current = con.execute(
            "SELECT quantity FROM positions WHERE address=?",
            (address,)
        ).fetchone()

        if not current:
            return False

        con.execute("""
            UPDATE account
            SET balance=balance+?
            WHERE id=1
        """, (proceeds,))

        con.execute("""
            UPDATE positions
            SET quantity=?, invested=?
            WHERE address=?
        """, (
            remaining_quantity,
            remaining_invested,
            address
        ))

        con.execute("""
            INSERT INTO trades
            (address, symbol, side, price, quantity, pnl, timestamp, session_id)
            VALUES (?, ?, 'SELL', ?, ?, ?, ?, ?)
        """, (
            address,
            symbol,
            execution_price,
            sell_quantity,
            pnl,
            now,
            session_id
        ))

        if session_id:
            con.execute("""
                UPDATE trade_sessions
                SET realized_proceeds=realized_proceeds+?,
                    realized_pnl=realized_pnl+?
                WHERE session_id=?
            """, (proceeds, pnl, session_id))

    pending_events.append({
        "side": "SELL",
        "symbol": symbol,
        "address": address,
        "price": execution_price,
        "proceeds": proceeds,
        "pnl": pnl,
        "network_fee": network_fee,
        "reason": reason,
        "image": image
    })

    log.info(
        "PAPER PARTIAL SELL %s | %.1f%% | PNL %.4f",
        symbol,
        percent,
        pnl
    )

    return True


# ============================================================
# ANALISI DELLA POSIZIONE
# ============================================================

def get_position_signal(pair):

    price_change = pair.get("priceChange") or {}
    volume = pair.get("volume") or {}
    txns = pair.get("txns") or {}

    change_5m = safe_float(price_change.get("m5"))
    change_1h = safe_float(price_change.get("h1"))

    volume_5m = safe_float(volume.get("m5"))
    volume_1h = safe_float(volume.get("h1"))

    tx5 = txns.get("m5") or {}
    tx1 = txns.get("h1") or {}

    buys_5m = safe_float(tx5.get("buys"))
    sells_5m = safe_float(tx5.get("sells"))

    buys_1h = safe_float(tx1.get("buys"))
    sells_1h = safe_float(tx1.get("sells"))

    total_5m = buys_5m + sells_5m
    total_1h = buys_1h + sells_1h

    ratio_5m = (
        buys_5m / total_5m
        if total_5m > 0 else 0
    )

    ratio_1h = (
        buys_1h / total_1h
        if total_1h > 0 else 0
    )

    volume_acceleration = (
        volume_5m / max(volume_1h / 12, 1)
    )

    # Indebolimento del trend.
    weakening = 0

    if change_5m < 0:
        weakening += 1

    if change_1h < 0:
        weakening += 1

    if ratio_5m < 0.45:
        weakening += 1

    if ratio_1h < 0.48:
        weakening += 1

    if volume_acceleration < 0.65:
        weakening += 1

    return {
        "change_5m": change_5m,
        "change_1h": change_1h,
        "volume_5m": volume_5m,
        "volume_1h": volume_1h,
        "ratio_5m": ratio_5m,
        "ratio_1h": ratio_1h,
        "volume_acceleration": volume_acceleration,
        "weakening": weakening
    }


# ============================================================
# GESTIONE INTELLIGENTE POSIZIONI
# ============================================================

def manage_positions():

    positions = get_positions()

    for position in positions:

        address = position[0]
        entry = safe_float(position[3])
        highest = safe_float(position[6])
        opened = position[7]

        if entry <= 0:
            continue

        pair = get_token_pair(address)

        if not pair:
            continue

        price = safe_float(pair.get("priceUsd"))

        if price <= 0:
            continue

        image = (pair.get("info") or {}).get("imageUrl", "")

        save_snapshot(address, price)
        update_highest(address, price)

        highest = max(highest, price)

        pnl_percent = (price - entry) / entry * 100
        peak_percent = (highest - entry) / entry * 100

        signal = get_position_signal(pair)

        # ----------------------------------------------------
        # STOP LOSS
        # ----------------------------------------------------

        if pnl_percent <= -STOP_LOSS * 100:

            paper_sell(
                position,
                price,
                f"STOP LOSS -{STOP_LOSS * 100:.0f}%",
                image
            )

            continue

        # ----------------------------------------------------
        # TAKE PROFIT PROGRESSIVO
        # ----------------------------------------------------

        partial_executed = False

        for target, percent in TAKE_PROFIT_TARGETS:

            profit_key = (
                f"partial_{address}_{opened}_profit_{target}"
            )

            if (
                pnl_percent >= target
                and get_state(profit_key, "0") != "1"
            ):

                if paper_sell_partial(
                    position,
                    price,
                    percent,
                    f"TAKE PROFIT +{target}%",
                    image
                ):
                    set_state(profit_key, "1")
                    partial_executed = True

                break

        position = next(
            (p for p in get_positions() if p[0] == address),
            None
        )

        if position is None:
            continue

        # ----------------------------------------------------
        # TRAILING STOP ADATTIVO
        # ----------------------------------------------------

        if peak_percent >= TRAILING_ACTIVATION * 100:

            if peak_percent >= 100:
                trailing_distance = 0.035

            elif peak_percent >= 50:
                trailing_distance = 0.045

            elif peak_percent >= 25:
                trailing_distance = 0.055

            else:
                trailing_distance = 0.075

            # Se il momentum è debole, protegge prima il profitto.
            if signal["weakening"] >= 3:
                trailing_distance *= 0.75

            trailing_price = highest * (1 - trailing_distance)

            if price <= trailing_price:

                paper_sell(
                    position,
                    price,
                    "TRAILING STOP ADATTIVO",
                    image
                )

                continue

        # ----------------------------------------------------
        # USCITA PER INDEBOLIMENTO DEL MOMENTUM
        # ----------------------------------------------------

        if (
            pnl_percent > 8
            and signal["weakening"] >= 4
            and signal["change_5m"] < 0
        ):

            paper_sell(
                position,
                price,
                "MOMENTUM INDEBOLITO",
                image
            )

            continue

        # Se il prezzo è ancora positivo, ma la pressione
        # di vendita cresce, protegge una parte del guadagno.
        if (
            pnl_percent >= 15
            and signal["weakening"] >= 3
            and signal["ratio_5m"] < 0.40
        ):

            if get_state(
                f"weakening_partial_{address}_{opened}",
                "0"
            ) != "1":

                if paper_sell_partial(
                    position,
                    price,
                    30,
                    "PROTEZIONE PROFITTO",
                    image
                ):
                    set_state(
                        f"weakening_partial_{address}_{opened}",
                        "1"
                    )

        # ----------------------------------------------------
        # TIME STOP
        # ----------------------------------------------------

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

        if (
            age_hours >= TIME_STOP_HOURS
            and pnl_percent < -3
            and signal["weakening"] >= 3
        ):

            paper_sell(
                position,
                price,
                "TIME STOP E TREND DEBOLE",
                image
            )

            continue

        # Dopo molte ore, se il trend è negativo,
        # non mantiene indefinitamente una posizione.
        if (
            age_hours >= TIME_STOP_HOURS * 2
            and pnl_percent < 2
            and signal["weakening"] >= 4
        ):

            paper_sell(
                position,
                price,
                "USCITA PER INATTIVITA",
                image
            )

            continue


# ============================================================
# CLASSIFICA CANDIDATE
# ============================================================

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

            log.warning(
                "Analisi fallita %s: %s",
                address,
                e
            )

    candidates.sort(
        key=lambda item: (
            item["score"],
            item["buy_ratio"],
            item["volume_acceleration"],
            item["volume_5m"],
            item["liquidity"]
        ),
        reverse=True
    )

    return candidates


# ============================================================
# NOTIFICHE TELEGRAM
# ============================================================

async def send_event_notifications(context):

    global pending_events

    if not ADMIN_USER_ID:
        return

    events = list(pending_events)
    pending_events.clear()

    for event in events:

        side = event["side"]
        symbol = html.escape(str(event["symbol"]))
        address = event["address"]

        if side == "BUY":

            message = (
                "🟢 <b>FEDE AI — NUOVO ACQUISTO PAPER</b>\n\n"
                f"🪙 Moneta: <b>{symbol}</b>\n"
                f"💵 Importo: ${event['amount']:.2f}\n"
                f"📈 Prezzo: ${event['price']:.10f}\n"
                f"🧠 Score: {event['score']}/100\n"
                f"📍 Indirizzo: <code>{address}</code>\n\n"
                f"🔗 <a href=\"{html.escape(event.get('url', ''))}\">Apri DexScreener</a>\n\n"
                "Modalità: PAPER"
            )

        else:

            pnl = event["pnl"]
            result = (
                "🟢 PROFITTO"
                if pnl >= 0 else "🔴 PERDITA"
            )

            message = (
                "🔔 <b>FEDE AI — VENDITA PAPER</b>\n\n"
                f"🪙 Moneta: <b>{symbol}</b>\n"
                f"💵 Prezzo vendita: ${event['price']:.10f}\n"
                f"💰 Incasso: ${event['proceeds']:.4f}\n"
                f"{result}: <b>${pnl:+.4f}</b>\n"
                f"📋 Motivo: {html.escape(event['reason'])}\n\n"
                "Modalità: PAPER"
            )

        try:

            image_url = event.get("image", "")

            if image_url:

                try:

                    await context.bot.send_photo(
                        chat_id=int(ADMIN_USER_ID),
                        photo=image_url,
                        caption=message,
                        parse_mode="HTML"
                    )

                except Exception:

                    await context.bot.send_message(
                        chat_id=int(ADMIN_USER_ID),
                        text=message,
                        parse_mode="HTML",
                        disable_web_page_preview=True
                    )

            else:

                await context.bot.send_message(
                    chat_id=int(ADMIN_USER_ID),
                    text=message,
                    parse_mode="HTML",
                    disable_web_page_preview=True
                )

        except Exception as e:

            log.error("Errore notifica Telegram: %s", e)
            pending_events.append(event)


# ============================================================
# SCANSIONE BOT
# ============================================================

async def run_scan(context=None):

    global latest_candidates

    if scan_lock.locked():
        log.info("Scansione già in corso.")
        return

    async with scan_lock:

        try:

            log.info("Avvio scansione FEDE AI")

            addresses = await asyncio.to_thread(
                discover_tokens
            )

            latest_candidates = {}

            candidates = await asyncio.to_thread(
                rank_candidates,
                addresses
            )

            for token in candidates:
                latest_candidates[token["address"]] = token

            await asyncio.to_thread(
                manage_positions
            )

            bought = 0

            for token in candidates:

                if bought >= MAX_BUYS_PER_SCAN:
                    break

                if len(get_positions()) >= MAX_OPEN_POSITIONS:
                    break

                success = await asyncio.to_thread(
                    paper_buy,
                    token
                )

                if success:
                    bought += 1

            if context is not None:
                await send_event_notifications(context)

            log.info(
                "Scansione: %s token, %s candidate, %s acquisti.",
                len(addresses),
                len(candidates),
                bought
            )

        except Exception as e:

            log.exception("Errore scansione: %s", e)

            if context is not None and ADMIN_USER_ID:

                try:
                    await context.bot.send_message(
                        chat_id=int(ADMIN_USER_ID),
                        text=(
                            "⚠️ FEDE AI: errore durante "
                            "la scansione. Controlla i log GitHub Actions."
                        )
                    )

                except Exception:
                    pass


# ============================================================
# REPORT ORARIO TOP 5
# ============================================================

async def send_top_trades_report(context):

    if not ADMIN_USER_ID:
        return

    since = (
        datetime.now(timezone.utc)
        - timedelta(seconds=TOP_TRADES_INTERVAL)
    ).isoformat()

    with db() as con:
        rows = con.execute("""
            SELECT symbol, invested_total,
                   realized_proceeds, realized_pnl
            FROM trade_sessions
            WHERE is_closed=1 AND closed>=?
            ORDER BY realized_pnl DESC
            LIMIT 5
        """, (since,)).fetchall()

    lines = [
        "🏆 <b>FEDE AI — TOP 5 TRADE PAPER DELL'ULTIMA ORA</b>",
        ""
    ]

    if not rows:

        lines.append(
            "Nessuna posizione chiusa nell'ultima ora."
        )

    else:

        for i, (symbol, invested, proceeds, pnl) in enumerate(
            rows, 1
        ):

            icon = (
                "🟢"
                if safe_float(pnl) >= 0
                else "🔴"
            )

            lines.append(
                f"<b>{i}. {html.escape(str(symbol or '???'))}</b> {icon}\n"
                f"Profitto netto: <b>${safe_float(pnl):+.4f}</b>\n"
                f"Investito: ${safe_float(invested):.4f} | "
                f"Incassato: ${safe_float(proceeds):.4f}\n"
            )

    lines.append(
        "<i>Simulazione PAPER con costi stimati.</i>"
    )

    try:

        await context.bot.send_message(
            chat_id=int(ADMIN_USER_ID),
            text="\n".join(lines),
            parse_mode="HTML",
            disable_web_page_preview=True
        )

    except Exception as e:
        log.error("Errore report TOP 5: %s", e)


# ============================================================
# COMANDI TELEGRAM
# ============================================================

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not authorized(update):
        await deny(update)
        return

    await update.message.reply_text(
        "🤖 FEDE AI — TRADING BOT\n\n"
        "Modalità: PAPER\n"
        "Capitale iniziale: $10\n\n"
        "COMANDI DISPONIBILI:\n\n"
        "/status - Stato del bot\n"
        "/balance - Saldo disponibile\n"
        "/portfolio - Posizioni aperte\n"
        "/stats - Statistiche trading\n"
        "/grafico - Grafico risultati\n"
        "/market - Migliori candidate\n"
        "/scan - Scansione manuale\n"
        "/help - Aiuto"
    )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await start(update, context)


async def status(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not authorized(update):
        await deny(update)
        return

    positions = get_positions()

    await update.message.reply_text(
        "🤖 FEDE AI — STATUS\n\n"
        "🟢 Bot operativo\n"
        "🧪 Modalità PAPER\n"
        f"💰 Saldo: ${get_balance():.2f}\n"
        f"📊 Posizioni aperte: {len(positions)}/{MAX_OPEN_POSITIONS}\n"
        f"🔎 Candidate selezionate: {len(latest_candidates)}"
    )


async def balance(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not authorized(update):
        await deny(update)
        return

    positions = get_positions()
    invested = sum(
        safe_float(p[5]) for p in positions
    )

    await update.message.reply_text(
        "💰 CONTO PAPER\n\n"
        f"Saldo disponibile: ${get_balance():.2f}\n"
        f"Capitale investito: ${invested:.2f}\n"
        f"Valore iniziale: ${START_BALANCE:.2f}\n"
        f"Posizioni aperte: {len(positions)}"
    )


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

    lines = ["📊 FEDE AI — PORTAFOGLIO\n"]

    for p in positions:

        address = p[0]
        symbol = html.escape(str(p[1]))
        entry = safe_float(p[3])
        invested = safe_float(p[5])

        pair = await asyncio.to_thread(
            get_token_pair,
            address
        )

        price = (
            safe_float(pair.get("priceUsd"))
            if pair else 0
        )

        if entry > 0 and price > 0:
            pnl = (price - entry) / entry * 100
            result = f"{pnl:+.2f}%"
        else:
            result = "Prezzo non disponibile"

        lines.append(
            f"🪙 <b>{symbol}</b>\n"
            f"Investito: ${invested:.2f}\n"
            f"Prezzo entrata: ${entry:.10f}\n"
            f"Risultato: {result}\n"
        )

    await update.message.reply_text(
        "\n".join(lines),
        parse_mode="HTML"
    )


async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not authorized(update):
        await deny(update)
        return

    with db() as con:

        row = con.execute("""
            SELECT
                COUNT(*),
                SUM(CASE WHEN pnl>0 THEN 1 ELSE 0 END),
                SUM(CASE WHEN pnl<=0 THEN 1 ELSE 0 END),
                COALESCE(SUM(pnl), 0)
            FROM trades
            WHERE side='SELL'
        """).fetchone()

        sessions = con.execute("""
            SELECT
                COUNT(*),
                SUM(CASE WHEN realized_pnl>0 THEN 1 ELSE 0 END),
                COALESCE(AVG(realized_pnl), 0)
            FROM trade_sessions
            WHERE is_closed=1
        """).fetchone()

    total = row[0] or 0
    wins = row[1] or 0
    losses = row[2] or 0
    pnl = row[3] or 0

    win_rate = (
        wins / total * 100
        if total > 0 else 0
    )

    closed_sessions = sessions[0] or 0
    session_wins = sessions[1] or 0
    average_pnl = sessions[2] or 0

    session_win_rate = (
        session_wins / closed_sessions * 100
        if closed_sessions > 0 else 0
    )

    await update.message.reply_text(
        "📈 FEDE AI — STATISTICHE\n\n"
        f"Vendite parziali/completate: {total}\n"
        f"Vendite positive: {wins}\n"
        f"Vendite negative: {losses}\n"
        f"Win rate vendite: {win_rate:.1f}%\n"
        f"Profitto/perdita realizzata: ${pnl:+.4f}\n\n"
        f"Operazioni concluse: {closed_sessions}\n"
        f"Win rate operazioni: {session_win_rate:.1f}%\n"
        f"Profitto medio per operazione: ${average_pnl:+.4f}\n\n"
        f"Saldo disponibile: ${get_balance():.2f}\n"
        "🧪 Risultati simulati PAPER."
    )


async def market(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not authorized(update):
        await deny(update)
        return

    candidates = sorted(
        latest_candidates.values(),
        key=lambda x: x["score"],
        reverse=True
    )[:10]

    if not candidates:
        await update.message.reply_text(
            "🔎 Nessuna candidata disponibile.\nProva /scan."
        )
        return

    lines = [
        "🧠 FEDE AI — MIGLIORI CANDIDATE\n"
    ]

    for token in candidates:

        symbol = html.escape(str(token["symbol"]))

        lines.append(
            f"🪙 <b>{symbol}</b>\n"
            f"Score: {token['score']}/100\n"
            f"Market cap: ${token['market_cap']:,.0f}\n"
            f"Liquidità: ${token['liquidity']:,.0f}\n"
            f"Volume 5m: ${token['volume_5m']:,.0f}\n"
            f"Acquisti 5m: {token['buy_ratio'] * 100:.1f}%\n"
            f"Acquisti 1h: {token['buy_ratio_1h'] * 100:.1f}%\n"
            f"Accelerazione volume: {token['volume_acceleration']:.2f}x\n"
            f"Momentum 1h: {token['change_1h']:+.2f}%\n"
            f"<a href=\"{html.escape(token['url'])}\">DexScreener</a>\n"
        )

    await update.message.reply_text(
        "\n".join(lines),
        parse_mode="HTML",
        disable_web_page_preview=True
    )


async def scan_command(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not authorized(update):
        await deny(update)
        return

    await update.message.reply_text(
        "🔎 FEDE AI: avvio scansione..."
    )

    await run_scan(context)

    await update.message.reply_text(
        "✅ Scansione terminata. Usa /market per vedere le candidate."
    )


# ============================================================
# GRAFICO RISULTATI
# ============================================================

async def grafico(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not authorized(update):
        await deny(update)
        return

    with db() as con:

        rows = con.execute("""
            SELECT timestamp, pnl
            FROM trades
            WHERE side='SELL'
            ORDER BY id ASC
        """).fetchall()

    if not rows:
        await update.message.reply_text(
            "📊 Non ci sono ancora vendite sufficienti per creare il grafico."
        )
        return

    cumulative = []
    total = 0

    for row in rows:
        total += safe_float(row[1])
        cumulative.append(total)

    plt.figure(figsize=(9, 5))
    plt.plot(range(1, len(cumulative) + 1), cumulative)
    plt.axhline(0)
    plt.title("FEDE AI — Profitto/Perdita PAPER")
    plt.xlabel("Vendite")
    plt.ylabel("Profitto / Perdita ($)")
    plt.grid(True)

    buffer = BytesIO()

    plt.tight_layout()
    plt.savefig(buffer, format="png")
    plt.close()

    buffer.seek(0)

    await update.message.reply_photo(
        photo=buffer,
        caption=f"📈 Risultato realizzato: ${total:+.4f}"
    )


# ============================================================
# AVVIO BOT
# ============================================================

def main():

    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN mancante.")

    if not ADMIN_USER_ID:
        raise RuntimeError("ADMIN_USER_ID mancante.")

    if not 0 <= FEE_RATE < 1:
        raise RuntimeError("SWAP_FEE_RATE non valido.")

    if not 0 <= PAPER_SLIPPAGE_RATE < 1:
        raise RuntimeError("PAPER_SLIPPAGE_RATE non valido.")

    init_db()

    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .build()
    )

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("status", status))
    app.add_handler(CommandHandler("balance", balance))
    app.add_handler(CommandHandler("portfolio", portfolio))
    app.add_handler(CommandHandler("stats", stats))
    app.add_handler(CommandHandler("market", market))
    app.add_handler(CommandHandler("scan", scan_command))
    app.add_handler(CommandHandler("grafico", grafico))

    app.job_queue.run_repeating(
        run_scan,
        interval=SCAN_INTERVAL,
        first=10
    )

    app.job_queue.run_repeating(
        send_top_trades_report,
        interval=TOP_TRADES_INTERVAL,
        first=TOP_TRADES_INTERVAL
    )

    log.info(
        "FEDE AI INTELLIGENT ENGINE avviato in modalità PAPER."
    )

    app.run_polling()


if __name__ == "__main__":
    main()
