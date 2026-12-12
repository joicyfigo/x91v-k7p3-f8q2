
# ============================================================
# FEDE AI — SOLANA INTELLIGENCE & PAPER TRADING BOT
# VERSIONE 3.0
# PARTE 1/10 — CONFIGURAZIONE, FUNZIONI BASE E DATABASE
# ============================================================

import os
import re
import json
import time
import math
import html
import sqlite3
import asyncio
import logging
import statistics
import requests

from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Optional

# ------------------------------------------------------------
# CONFIGURAZIONE
# ------------------------------------------------------------

BOT_NAME = "FEDE AI"
BOT_VERSION = "3.0"

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_USER_ID = int(os.getenv("ADMIN_USER_ID", "0") or 0)

SOLANA_RPC_URL = os.getenv("SOLANA_RPC_URL", "").strip()
RUGCHECK_API_KEY = os.getenv("RUGCHECK_API_KEY", "").strip()

DATABASE_PATH = os.getenv(
    "DATABASE_PATH",
    "data/fede_ai.sqlite3"
)

MODEL_PATH = os.getenv(
    "MODEL_PATH",
    "data/fede_ai_model.joblib"
)

TRADING_MODE = os.getenv("TRADING_MODE", "PAPER").upper()

SCAN_INTERVAL = int(os.getenv("SCAN_INTERVAL", "60"))
SCAN_BATCH_SIZE = int(os.getenv("SCAN_BATCH_SIZE", "60"))

STARTING_BALANCE = float(os.getenv("STARTING_BALANCE", "10"))

MAX_OPEN_POSITIONS = int(
    os.getenv("MAX_OPEN_POSITIONS", "5")
)

MAX_BUYS_PER_SCAN = int(
    os.getenv("MAX_BUYS_PER_SCAN", "1")
)

MAX_POSITION_PERCENT = float(
    os.getenv("MAX_POSITION_PERCENT", "10")
)

RISK_PER_TRADE_PERCENT = float(
    os.getenv("RISK_PER_TRADE_PERCENT", "5")
)

MIN_LIQUIDITY = float(
    os.getenv("MIN_LIQUIDITY", "3000")
)

MAX_MARKET_CAP = float(
    os.getenv("MAX_MARKET_CAP", "15000000")
)

MIN_OPPORTUNITY_SCORE = float(
    os.getenv("MIN_OPPORTUNITY_SCORE", "62")
)

MIN_SAFETY_SCORE = float(
    os.getenv("MIN_SAFETY_SCORE", "55")
)

MAX_RUGCHECK_SCORE = float(
    os.getenv("MAX_RUGCHECK_SCORE", "55")
)

PAPER_FEE_RATE = float(
    os.getenv("PAPER_FEE_RATE", "0.003")
)

PAPER_SLIPPAGE_RATE = float(
    os.getenv("PAPER_SLIPPAGE_RATE", "0.01")
)

# Il bot non permette modalità LIVE in questa versione.
if TRADING_MODE != "PAPER":
    raise RuntimeError(
        "FEDE AI 3.0 supporta esclusivamente TRADING_MODE=PAPER"
    )

# ------------------------------------------------------------
# LOGGING
# ------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)

logger = logging.getLogger("FEDE_AI")

# ------------------------------------------------------------
# SESSIONE HTTP
# ------------------------------------------------------------

HTTP = requests.Session()

HTTP.headers.update({
    "User-Agent": "FEDE-AI/3.0",
    "Accept": "application/json"
})

HTTP_TIMEOUT = 15

# ------------------------------------------------------------
# FUNZIONI GENERALI
# ------------------------------------------------------------

def utc_now():
    return datetime.now(timezone.utc).isoformat()


def safe_float(value, default=0.0):
    try:
        if value is None:
            return default

        result = float(value)

        if not math.isfinite(result):
            return default

        return result

    except (TypeError, ValueError, OverflowError):
        return default


def safe_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def clamp(value, minimum, maximum):
    return max(minimum, min(maximum, value))


def percentage_change(old_value, new_value):
    old_value = safe_float(old_value)
    new_value = safe_float(new_value)

    if old_value <= 0:
        return 0.0

    return ((new_value - old_value) / old_value) * 100


def safe_json(value):
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            separators=(",", ":")
        )
    except (TypeError, ValueError):
        return "{}"


def parse_json(value, default=None):
    if default is None:
        default = {}

    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def shorten_address(address, size=6):
    if not address:
        return "N/D"

    address = str(address)

    if len(address) <= size * 2:
        return address

    return address[:size] + "..." + address[-size:]


def valid_solana_address(address):
    if not isinstance(address, str):
        return False

    # Controllo preliminare della forma Base58.
    # La validazione crittografica verrà effettuata
    # durante la verifica specifica degli indirizzi.
    if not 32 <= len(address) <= 44:
        return False

    return bool(
        re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]+", address)
    )


def ensure_directories():
    Path(DATABASE_PATH).parent.mkdir(
        parents=True,
        exist_ok=True
    )

    Path(MODEL_PATH).parent.mkdir(
        parents=True,
        exist_ok=True
    )


# ------------------------------------------------------------
# DATABASE SQLITE
# ------------------------------------------------------------

def db_connection():
    ensure_directories()

    con = sqlite3.connect(
        DATABASE_PATH,
        timeout=30
    )

    con.row_factory = sqlite3.Row

    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA busy_timeout=30000")

    return con


def init_db():

    with db_connection() as con:

        # ----------------------------------------------------
        # ACCOUNT
        # ----------------------------------------------------

        con.execute("""
            CREATE TABLE IF NOT EXISTS account (
                id INTEGER PRIMARY KEY CHECK(id = 1),
                balance REAL NOT NULL,
                initial_balance REAL NOT NULL,
                updated TEXT NOT NULL
            )
        """)

        con.execute("""
            INSERT OR IGNORE INTO account (
                id,
                balance,
                initial_balance,
                updated
            )
            VALUES (1, ?, ?, ?)
        """, (
            STARTING_BALANCE,
            STARTING_BALANCE,
            utc_now()
        ))

        # ----------------------------------------------------
        # CANDIDATI SCOPERTI
        # ----------------------------------------------------

        con.execute("""
            CREATE TABLE IF NOT EXISTS candidates (
                address TEXT PRIMARY KEY,
                symbol TEXT,
                name TEXT,
                pair_address TEXT,
                dex_id TEXT,
                price REAL DEFAULT 0,
                liquidity REAL DEFAULT 0,
                market_cap REAL DEFAULT 0,
                fdv REAL DEFAULT 0,
                volume_5m REAL DEFAULT 0,
                volume_1h REAL DEFAULT 0,
                volume_24h REAL DEFAULT 0,
                buys_5m INTEGER DEFAULT 0,
                sells_5m INTEGER DEFAULT 0,
                opportunity_score REAL DEFAULT 0,
                safety_score REAL DEFAULT 0,
                early_score REAL DEFAULT 0,
                rugcheck_score REAL,
                risk_status TEXT DEFAULT 'UNKNOWN',
                first_seen TEXT NOT NULL,
                last_seen TEXT NOT NULL,
                raw_data TEXT
            )
        """)

        # ----------------------------------------------------
        # STORICO PREZZI E METRICHE
        # ----------------------------------------------------

        con.execute("""
            CREATE TABLE IF NOT EXISTS snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                address TEXT NOT NULL,
                price REAL DEFAULT 0,
                liquidity REAL DEFAULT 0,
                market_cap REAL DEFAULT 0,
                volume_5m REAL DEFAULT 0,
                volume_1h REAL DEFAULT 0,
                volume_24h REAL DEFAULT 0,
                buys_5m INTEGER DEFAULT 0,
                sells_5m INTEGER DEFAULT 0,
                opportunity_score REAL DEFAULT 0,
                safety_score REAL DEFAULT 0,
                created TEXT NOT NULL
            )
        """)

        con.execute("""
            CREATE INDEX IF NOT EXISTS
            idx_snapshots_address_created
            ON snapshots(address, created)
        """)

        # ----------------------------------------------------
        # POSIZIONI PAPER APERTE
        # ----------------------------------------------------

        con.execute("""
            CREATE TABLE IF NOT EXISTS positions (
                address TEXT PRIMARY KEY,
                symbol TEXT,
                name TEXT,
                entry REAL NOT NULL,
                quantity REAL NOT NULL,
                invested REAL NOT NULL,
                highest REAL NOT NULL,
                opened TEXT NOT NULL,
                remaining_percent REAL DEFAULT 100,
                last_price REAL DEFAULT 0,
                stop_price REAL DEFAULT 0,
                status TEXT DEFAULT 'OPEN'
            )
        """)

        # ----------------------------------------------------
        # OPERAZIONI PAPER
        # ----------------------------------------------------

        con.execute("""
            CREATE TABLE IF NOT EXISTS trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                address TEXT NOT NULL,
                symbol TEXT,
                side TEXT NOT NULL,
                price REAL NOT NULL,
                quantity REAL NOT NULL,
                value REAL NOT NULL,
                fee REAL DEFAULT 0,
                slippage REAL DEFAULT 0,
                pnl REAL DEFAULT 0,
                reason TEXT,
                created TEXT NOT NULL
            )
        """)

        # ----------------------------------------------------
        # SEGNALI GENERATI
        # ----------------------------------------------------

        con.execute("""
            CREATE TABLE IF NOT EXISTS signal_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                address TEXT NOT NULL,
                opportunity_score REAL DEFAULT 0,
                safety_score REAL DEFAULT 0,
                early_score REAL DEFAULT 0,
                predicted_direction TEXT DEFAULT 'UNKNOWN',
                actual_change REAL,
                outcome TEXT DEFAULT 'PENDING',
                created TEXT NOT NULL,
                evaluated TEXT
            )
        """)

        # ----------------------------------------------------
        # ETICHETTE PER APPRENDIMENTO
        # ----------------------------------------------------

        con.execute("""
            CREATE TABLE IF NOT EXISTS model_labels (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                address TEXT NOT NULL,
                features TEXT NOT NULL,
                entry_price REAL NOT NULL,
                future_price REAL,
                target INTEGER,
                created TEXT NOT NULL,
                evaluated TEXT
            )
        """)

        # ----------------------------------------------------
        # STATO DEL BOT
        # ----------------------------------------------------

        con.execute("""
            CREATE TABLE IF NOT EXISTS bot_state (
                key TEXT PRIMARY KEY,
                value TEXT,
                updated TEXT NOT NULL
            )
        """)

        con.execute("""
            INSERT OR IGNORE INTO bot_state (
                key,
                value,
                updated
            )
            VALUES ('version', ?, ?)
        """, (
            BOT_VERSION,
            utc_now()
        ))

        con.commit()

    logger.info("Database FEDE AI inizializzato")


# ------------------------------------------------------------
# LETTURA ACCOUNT
# ------------------------------------------------------------

def get_account():

    with db_connection() as con:

        row = con.execute("""
            SELECT *
            FROM account
            WHERE id = 1
        """).fetchone()

        return dict(row) if row else None


def get_balance():

    account = get_account()

    if not account:
        return 0.0

    return safe_float(account["balance"])


def update_balance(new_balance):

    new_balance = safe_float(new_balance)

    if new_balance < 0:
        raise ValueError("Saldo non può essere negativo")

    with db_connection() as con:

        con.execute("""
            UPDATE account
            SET balance = ?,
                updated = ?
            WHERE id = 1
        """, (
            new_balance,
            utc_now()
        ))

        con.commit()


# ============================================================
# FINE PARTE 1/10
# NELLA PARTE 2 CONTINUEREMO NELLO STESSO FILE.
# ============================================================

# ============================================================
# FEDE AI — PARTE 2/10
# PROVIDER, DEX SCREENER E SCOPERTA TOKEN SOLANA
# ============================================================

DEX_BASE_URL = "https://api.dexscreener.com"

DEX_PROFILES_URL = (
    DEX_BASE_URL + "/token-profiles/latest/v1"
)

DEX_BOOSTS_URL = (
    DEX_BASE_URL + "/token-boosts/latest/v1"
)

DEX_TOP_BOOSTS_URL = (
    DEX_BASE_URL + "/token-boosts/top/v1"
)

DEX_COMMUNITY_URL = (
    DEX_BASE_URL + "/community-takeovers/latest/v1"
)

DEX_PAIRS_URL = (
    DEX_BASE_URL + "/token-pairs/v1/solana/"
)

# ------------------------------------------------------------
# RICHIESTE HTTP
# ------------------------------------------------------------

def http_get_json(url, params=None, headers=None):

    try:
        response = HTTP.get(
            url,
            params=params,
            headers=headers,
            timeout=HTTP_TIMEOUT
        )

        if response.status_code != 200:
            logger.warning(
                "HTTP %s durante richiesta: %s",
                response.status_code,
                url
            )
            return None

        return response.json()

    except requests.RequestException as exc:
        logger.warning("Errore HTTP: %s", exc)
        return None

    except ValueError:
        logger.warning("Risposta JSON non valida: %s", url)
        return None


# ------------------------------------------------------------
# ESTRAZIONE INDIRIZZI SOLANA
# ------------------------------------------------------------

def extract_solana_addresses(data):

    addresses = set()

    if not isinstance(data, list):
        return []

    for item in data:

        if not isinstance(item, dict):
            continue

        if item.get("chainId") != "solana":
            continue

        address = item.get("tokenAddress")

        if not address:
            continue

        if valid_solana_address(address):
            addresses.add(address)

    return list(addresses)


# ------------------------------------------------------------
# FEED DEX SCREENER
# ------------------------------------------------------------

def discover_dex_tokens():

    sources = [
        DEX_PROFILES_URL,
        DEX_BOOSTS_URL,
        DEX_TOP_BOOSTS_URL,
        DEX_COMMUNITY_URL
    ]

    discovered = set()

    for url in sources:

        data = http_get_json(url)

        if not isinstance(data, list):
            continue

        for address in extract_solana_addresses(data):
            discovered.add(address)

    logger.info(
        "Token scoperti dai feed DEX Screener: %s",
        len(discovered)
    )

    return list(discovered)


# ------------------------------------------------------------
# RICERCA TOKEN PER INDIRIZZO
# ------------------------------------------------------------

def get_token_pairs(address):

    if not valid_solana_address(address):
        return []

    url = DEX_PAIRS_URL + address

    data = http_get_json(url)

    if not isinstance(data, list):
        return []

    return [
        pair
        for pair in data
        if isinstance(pair, dict)
        and pair.get("chainId") == "solana"
    ]


# ------------------------------------------------------------
# SELEZIONE DELLA COPPIA PRINCIPALE
# ------------------------------------------------------------

def select_best_pair(pairs):

    if not pairs:
        return None

    valid_pairs = []

    for pair in pairs:

        liquidity = pair.get("liquidity") or {}

        liquidity_usd = safe_float(
            liquidity.get("usd")
        )

        price = safe_float(
            pair.get("priceUsd")
        )

        if price <= 0:
            continue

        if liquidity_usd <= 0:
            continue

        valid_pairs.append(pair)

    if not valid_pairs:
        return None

    valid_pairs.sort(
        key=lambda pair: safe_float(
            (pair.get("liquidity") or {}).get("usd")
        ),
        reverse=True
    )

    return valid_pairs[0]


# ------------------------------------------------------------
# NORMALIZZAZIONE DATI DI MERCATO
# ------------------------------------------------------------

def normalize_pair(pair):

    if not isinstance(pair, dict):
        return None

    base = pair.get("baseToken") or {}
    liquidity = pair.get("liquidity") or {}
    volume = pair.get("volume") or {}
    txns = pair.get("txns") or {}

    m5 = txns.get("m5") or {}
    h1 = txns.get("h1") or {}
    h24 = txns.get("h24") or {}

    price = safe_float(
        pair.get("priceUsd")
    )

    liquidity_usd = safe_float(
        liquidity.get("usd")
    )

    market_cap = safe_float(
        pair.get("marketCap")
    )

    fdv = safe_float(
        pair.get("fdv")
    )

    volume_5m = safe_float(
        volume.get("m5")
    )

    volume_1h = safe_float(
        volume.get("h1")
    )

    volume_24h = safe_float(
        volume.get("h24")
    )

    buys_5m = safe_int(
        m5.get("buys")
    )

    sells_5m = safe_int(
        m5.get("sells")
    )

    buys_1h = safe_int(
        h1.get("buys")
    )

    sells_1h = safe_int(
        h1.get("sells")
    )

    buys_24h = safe_int(
        h24.get("buys")
    )

    sells_24h = safe_int(
        h24.get("sells")
    )

    price_change = pair.get("priceChange") or {}

    created_timestamp = safe_float(
        pair.get("pairCreatedAt")
    )

    age_minutes = None

    if created_timestamp > 0:

        created_seconds = (
            created_timestamp / 1000
            if created_timestamp > 10_000_000_000
            else created_timestamp
        )

        age_minutes = max(
            0,
            (time.time() - created_seconds) / 60
        )

    return {

        "address": base.get("address", ""),

        "symbol": str(
            base.get("symbol", "UNKNOWN")
        )[:30],

        "name": str(
            base.get("name", "Unknown")
        )[:80],

        "pair_address": pair.get(
            "pairAddress",
            ""
        ),

        "dex_id": pair.get(
            "dexId",
            ""
        ),

        "url": pair.get(
            "url",
            ""
        ),

        "price": price,

        "liquidity": liquidity_usd,

        "market_cap": market_cap,

        "fdv": fdv,

        "volume_5m": volume_5m,

        "volume_1h": volume_1h,

        "volume_24h": volume_24h,

        "buys_5m": buys_5m,

        "sells_5m": sells_5m,

        "buys_1h": buys_1h,

        "sells_1h": sells_1h,

        "buys_24h": buys_24h,

        "sells_24h": sells_24h,

        "change_5m": safe_float(
            price_change.get("m5")
        ),

        "change_1h": safe_float(
            price_change.get("h1")
        ),

        "change_6h": safe_float(
            price_change.get("h6")
        ),

        "change_24h": safe_float(
            price_change.get("h24")
        ),

        "age_minutes": age_minutes,

        "pair_created_at": created_timestamp,

        "fdv_liquidity_ratio": (
            fdv / liquidity_usd
            if liquidity_usd > 0 and fdv > 0
            else 0
        ),

        "volume_liquidity_ratio": (
            volume_1h / liquidity_usd
            if liquidity_usd > 0
            else 0
        ),

        "buy_sell_ratio_5m": (
            buys_5m / max(sells_5m, 1)
        ),

        "buy_sell_ratio_1h": (
            buys_1h / max(sells_1h, 1)
        ),

        "raw_pair": pair
    }


# ------------------------------------------------------------
# RECUPERO DATI COMPLETI DI UN TOKEN
# ------------------------------------------------------------

def fetch_token_market_data(address):

    pairs = get_token_pairs(address)

    pair = select_best_pair(pairs)

    if not pair:
        return None

    market = normalize_pair(pair)

    if not market:
        return None

    if market["address"] != address:
        logger.warning(
            "Indirizzo token non corrispondente alla richiesta"
        )
        return None

    return market


# ------------------------------------------------------------
# SALVATAGGIO CANDIDATI
# ------------------------------------------------------------

def save_candidate(market):

    if not isinstance(market, dict):
        return False

    address = market.get("address", "")

    if not valid_solana_address(address):
        return False

    now = utc_now()

    raw_data = safe_json(
        market.get("raw_pair", {})
    )

    with db_connection() as con:

        con.execute("""
            INSERT INTO candidates (
                address,
                symbol,
                name,
                pair_address,
                dex_id,
                price,
                liquidity,
                market_cap,
                fdv,
                volume_5m,
                volume_1h,
                volume_24h,
                buys_5m,
                sells_5m,
                first_seen,
                last_seen,
                raw_data
            )
            VALUES (
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?, ?, ?
            )
            ON CONFLICT(address)
            DO UPDATE SET

                symbol = excluded.symbol,
                name = excluded.name,
                pair_address = excluded.pair_address,
                dex_id = excluded.dex_id,
                price = excluded.price,
                liquidity = excluded.liquidity,
                market_cap = excluded.market_cap,
                fdv = excluded.fdv,
                volume_5m = excluded.volume_5m,
                volume_1h = excluded.volume_1h,
                volume_24h = excluded.volume_24h,
                buys_5m = excluded.buys_5m,
                sells_5m = excluded.sells_5m,
                last_seen = excluded.last_seen,
                raw_data = excluded.raw_data
        """, (

            address,

            market.get("symbol"),

            market.get("name"),

            market.get("pair_address"),

            market.get("dex_id"),

            market.get("price", 0),

            market.get("liquidity", 0),

            market.get("market_cap", 0),

            market.get("fdv", 0),

            market.get("volume_5m", 0),

            market.get("volume_1h", 0),

            market.get("volume_24h", 0),

            market.get("buys_5m", 0),

            market.get("sells_5m", 0),

            now,

            now,

            raw_data

        ))

        con.commit()

    return True


# ------------------------------------------------------------
# REGISTRAZIONE SNAPSHOT
# ------------------------------------------------------------

def save_market_snapshot(market):

    if not isinstance(market, dict):
        return False

    address = market.get("address", "")

    if not valid_solana_address(address):
        return False

    with db_connection() as con:

        con.execute("""
            INSERT INTO snapshots (
                address,
                price,
                liquidity,
                market_cap,
                volume_5m,
                volume_1h,
                volume_24h,
                buys_5m,
                sells_5m,
                created
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (

            address,

            market.get("price", 0),

            market.get("liquidity", 0),

            market.get("market_cap", 0),

            market.get("volume_5m", 0),

            market.get("volume_1h", 0),

            market.get("volume_24h", 0),

            market.get("buys_5m", 0),

            market.get("sells_5m", 0),

            utc_now()

        ))

        con.commit()

    return True


# ------------------------------------------------------------
# LETTURA STORICO RECENTE
# ------------------------------------------------------------

def get_market_history(address, limit=100):

    if not valid_solana_address(address):
        return []

    limit = int(clamp(limit, 1, 1000))

    with db_connection() as con:

        rows = con.execute("""
            SELECT *
            FROM snapshots
            WHERE address = ?
            ORDER BY id DESC
            LIMIT ?
        """, (
            address,
            limit
        )).fetchall()

    return [
        dict(row)
        for row in reversed(rows)
    ]


# ------------------------------------------------------------
# SCOPERTA COMPLETA
# ------------------------------------------------------------

def discover_and_collect_tokens():

    addresses = discover_dex_tokens()

    addresses = addresses[:SCAN_BATCH_SIZE]

    collected = []

    for address in addresses:

        try:

            market = fetch_token_market_data(
                address
            )

            if not market:
                continue

            # Salviamo anche i candidati che non
            # superano successivamente i filtri.
            save_candidate(market)

            save_market_snapshot(market)

            collected.append(market)

        except Exception:

            logger.exception(
                "Errore raccolta token %s",
                shorten_address(address)
            )

    logger.info(
        "Raccolta completata: %s token",
        len(collected)
    )

    return collected


# ============================================================
# FINE PARTE 2/10
# NELLA PARTE 3 AGGIUNGEREMO ANALISI INTELLIGENTE,
# SCORING, MOMENTUM E RILEVAMENTO DELLE ANOMALIE.
# ============================================================

# ============================================================
# FEDE AI — PARTE 3/10
# INTELLIGENCE ENGINE, MOMENTUM E OPPORTUNITY SCORING
# ============================================================

# ------------------------------------------------------------
# ANALISI DELLO STORICO
# ------------------------------------------------------------

def calculate_history_metrics(address):

    history = get_market_history(address, limit=100)

    if len(history) < 2:
        return {
            "history_count": len(history),
            "price_momentum": 0.0,
            "volume_acceleration": 0.0,
            "liquidity_change": 0.0,
            "price_volatility": 0.0,
            "data_quality": "LOW"
        }

    prices = [
        safe_float(item["price"])
        for item in history
        if safe_float(item["price"]) > 0
    ]

    volumes = [
        safe_float(item["volume_5m"])
        for item in history
    ]

    liquidities = [
        safe_float(item["liquidity"])
        for item in history
    ]

    price_momentum = 0.0

    if len(prices) >= 2:
        price_momentum = percentage_change(
            prices[0],
            prices[-1]
        )

    volume_acceleration = 0.0

    if len(volumes) >= 6:

        recent = statistics.mean(
            volumes[-3:]
        )

        previous = statistics.mean(
            volumes[-6:-3]
        )

        if previous > 0:
            volume_acceleration = percentage_change(
                previous,
                recent
            )

    liquidity_change = 0.0

    if len(liquidities) >= 2:

        liquidity_change = percentage_change(
            liquidities[0],
            liquidities[-1]
        )

    returns = []

    for index in range(1, len(prices)):

        previous = prices[index - 1]
        current = prices[index]

        if previous > 0:
            returns.append(
                percentage_change(previous, current)
            )

    volatility = (
        statistics.pstdev(returns)
        if len(returns) >= 2
        else 0.0
    )

    return {
        "history_count": len(history),
        "price_momentum": price_momentum,
        "volume_acceleration": volume_acceleration,
        "liquidity_change": liquidity_change,
        "price_volatility": volatility,
        "data_quality": (
            "HIGH" if len(history) >= 20
            else "MEDIUM" if len(history) >= 6
            else "LOW"
        )
    }


# ------------------------------------------------------------
# ANALISI DELLA PRESSIONE ACQUISTI/VENDITE
# ------------------------------------------------------------

def calculate_buy_pressure(market):

    buys = safe_float(
        market.get("buys_5m")
    )

    sells = safe_float(
        market.get("sells_5m")
    )

    total = buys + sells

    if total <= 0:
        return {
            "buy_pressure": 0.0,
            "sell_pressure": 0.0,
            "imbalance": 0.0
        }

    buy_pressure = buys / total * 100
    sell_pressure = sells / total * 100

    imbalance = (
        (buys - sells) / total
    )

    return {
        "buy_pressure": buy_pressure,
        "sell_pressure": sell_pressure,
        "imbalance": imbalance
    }


# ------------------------------------------------------------
# ANALISI DEL VOLUME
# ------------------------------------------------------------

def calculate_volume_metrics(market):

    volume_5m = safe_float(
        market.get("volume_5m")
    )

    volume_1h = safe_float(
        market.get("volume_1h")
    )

    volume_24h = safe_float(
        market.get("volume_24h")
    )

    liquidity = safe_float(
        market.get("liquidity")
    )

    average_5m_from_hour = (
        volume_1h / 12
        if volume_1h > 0
        else 0
    )

    acceleration = 0.0

    if average_5m_from_hour > 0:

        acceleration = percentage_change(
            average_5m_from_hour,
            volume_5m
        )

    volume_liquidity_ratio = (
        volume_1h / liquidity
        if liquidity > 0
        else 0
    )

    return {
        "volume_acceleration": acceleration,
        "volume_liquidity_ratio": volume_liquidity_ratio,
        "volume_5m": volume_5m,
        "volume_1h": volume_1h,
        "volume_24h": volume_24h
    }


# ------------------------------------------------------------
# RILEVAMENTO DI ATTIVITÀ ANOMALA
# ------------------------------------------------------------

def detect_market_anomalies(market, history_metrics):

    anomalies = []

    price = safe_float(
        market.get("price")
    )

    liquidity = safe_float(
        market.get("liquidity")
    )

    market_cap = safe_float(
        market.get("market_cap")
    )

    volume_5m = safe_float(
        market.get("volume_5m")
    )

    buys = safe_int(
        market.get("buys_5m")
    )

    sells = safe_int(
        market.get("sells_5m")
    )

    age = market.get("age_minutes")

    if price <= 0:
        anomalies.append("PREZZO_NON_VALIDO")

    if liquidity <= 0:
        anomalies.append("LIQUIDITA_ASSENTE")

    if market_cap <= 0:
        anomalies.append("MARKET_CAP_NON_DISPONIBILE")

    if liquidity > 0 and volume_5m > liquidity * 3:
        anomalies.append("VOLUME_ELEVATO_RISPETTO_LIQUIDITA")

    if buys + sells > 0:

        if buys > 0 and sells == 0:
            anomalies.append("SOLO_ACQUISTI_NEL_CAMPIONE")

        elif sells > buys * 5:
            anomalies.append("PRESSIONE_VENDITE_ELEVATA")

    if age is not None and age < 3:
        anomalies.append("COPPIA_APPENA_CREATA")

    if (
        history_metrics["price_volatility"] > 30
        and history_metrics["history_count"] >= 5
    ):
        anomalies.append("VOLATILITA_ESTREMA")

    if (
        history_metrics["liquidity_change"] < -30
        and history_metrics["history_count"] >= 3
    ):
        anomalies.append("LIQUIDITA_IN_FORTE_CALO")

    return anomalies


# ------------------------------------------------------------
# PUNTEGGIO MOMENTUM
# ------------------------------------------------------------

def calculate_momentum_score(market, history_metrics):

    score = 0.0

    change_5m = safe_float(
        market.get("change_5m")
    )

    change_1h = safe_float(
        market.get("change_1h")
    )

    change_6h = safe_float(
        market.get("change_6h")
    )

    change_24h = safe_float(
        market.get("change_24h")
    )

    if 0 < change_5m < 15:
        score += 12

    elif change_5m >= 15:
        score += 7

    elif change_5m < -10:
        score -= 10

    if 0 < change_1h < 40:
        score += 15

    elif change_1h >= 40:
        score += 6

    elif change_1h < -20:
        score -= 12

    if 0 < change_6h < 80:
        score += 10

    elif change_6h >= 80:
        score += 3

    elif change_6h < -30:
        score -= 10

    if change_24h > 0:
        score += 5

    elif change_24h < -50:
        score -= 8

    historical_momentum = safe_float(
        history_metrics["price_momentum"]
    )

    if historical_momentum > 0:
        score += min(
            10,
            historical_momentum / 5
        )

    elif historical_momentum < 0:
        score -= min(
            10,
            abs(historical_momentum) / 5
        )

    return clamp(score, 0, 40)


# ------------------------------------------------------------
# PUNTEGGIO ATTIVITÀ E VOLUME
# ------------------------------------------------------------

def calculate_activity_score(market, volume_metrics):

    score = 0.0

    volume_5m = safe_float(
        market.get("volume_5m")
    )

    volume_1h = safe_float(
        market.get("volume_1h")
    )

    buys = safe_int(
        market.get("buys_5m")
    )

    sells = safe_int(
        market.get("sells_5m")
    )

    total_transactions = buys + sells

    acceleration = safe_float(
        volume_metrics["volume_acceleration"]
    )

    if volume_5m > 100:
        score += 5

    if volume_5m > 1000:
        score += 5

    if volume_1h > 5000:
        score += 5

    if acceleration > 50:
        score += 8

    if acceleration > 150:
        score += 5

    if total_transactions >= 10:
        score += 5

    if total_transactions >= 30:
        score += 5

    if buys > sells and total_transactions > 0:
        score += 5

    elif sells > buys * 2:
        score -= 8

    return clamp(score, 0, 35)


# ------------------------------------------------------------
# PUNTEGGIO LIQUIDITÀ E STRUTTURA
# ------------------------------------------------------------

def calculate_market_structure_score(market):

    score = 0.0

    liquidity = safe_float(
        market.get("liquidity")
    )

    market_cap = safe_float(
        market.get("market_cap")
    )

    fdv = safe_float(
        market.get("fdv")
    )

    if liquidity >= 3000:
        score += 5

    if liquidity >= 10000:
        score += 5

    if liquidity >= 50000:
        score += 5

    if market_cap > 0 and liquidity > 0:

        ratio = market_cap / liquidity

        if 2 <= ratio <= 20:
            score += 10

        elif ratio <= 40:
            score += 5

    if fdv > 0 and market_cap > 0:

        if fdv / market_cap <= 1.5:
            score += 5

    return clamp(score, 0, 30)


# ------------------------------------------------------------
# PUNTEGGIO EARLY OPPORTUNITY
# ------------------------------------------------------------

def calculate_early_score(market, history_metrics):

    score = 0.0

    age = market.get("age_minutes")

    liquidity = safe_float(
        market.get("liquidity")
    )

    volume = safe_float(
        market.get("volume_1h")
    )

    acceleration = safe_float(
        history_metrics["volume_acceleration"]
    )

    if age is not None:

        if 5 <= age <= 60:
            score += 20

        elif 60 < age <= 240:
            score += 15

        elif 240 < age <= 720:
            score += 8

        elif age < 5:
            score += 5

    if liquidity >= 5000:
        score += 10

    if volume >= 1000:
        score += 10

    if acceleration >= 50:
        score += 15

    elif acceleration >= 20:
        score += 8

    if safe_float(market.get("buys_5m")) > safe_float(
        market.get("sells_5m")
    ):
        score += 10

    if history_metrics["history_count"] >= 6:
        score += 10

    return clamp(score, 0, 100)


# ------------------------------------------------------------
# ANALISI COMPLETA DEL TOKEN
# ------------------------------------------------------------

def analyze_token(market):

    if not isinstance(market, dict):
        return None

    address = market.get("address", "")

    if not valid_solana_address(address):
        return None

    history_metrics = calculate_history_metrics(
        address
    )

    pressure = calculate_buy_pressure(
        market
    )

    volume_metrics = calculate_volume_metrics(
        market
    )

    anomalies = detect_market_anomalies(
        market,
        history_metrics
    )

    momentum_score = calculate_momentum_score(
        market,
        history_metrics
    )

    activity_score = calculate_activity_score(
        market,
        volume_metrics
    )

    structure_score = calculate_market_structure_score(
        market
    )

    # La sicurezza viene completata nella PARTE 4.
    # Per ora non viene considerata verificata.
    safety_score = 0.0

    opportunity_score = (
        momentum_score
        + activity_score
        + structure_score
    )

    # Penalità per anomalie di mercato.
    if "LIQUIDITA_IN_FORTE_CALO" in anomalies:
        opportunity_score -= 20

    if "PRESSIONE_VENDITE_ELEVATA" in anomalies:
        opportunity_score -= 10

    if "VOLATILITA_ESTREMA" in anomalies:
        opportunity_score -= 10

    opportunity_score = clamp(
        opportunity_score,
        0,
        100
    )

    early_score = calculate_early_score(
        market,
        history_metrics
    )

    result = {

        **market,

        "opportunity_score": round(
            opportunity_score,
            2
        ),

        "safety_score": safety_score,

        "early_score": round(
            early_score,
            2
        ),

        "momentum_score": round(
            momentum_score,
            2
        ),

        "activity_score": round(
            activity_score,
            2
        ),

        "structure_score": round(
            structure_score,
            2
        ),

        "buy_pressure": round(
            pressure["buy_pressure"],
            2
        ),

        "sell_pressure": round(
            pressure["sell_pressure"],
            2
        ),

        "volume_acceleration": round(
            volume_metrics["volume_acceleration"],
            2
        ),

        "history_metrics": history_metrics,

        "anomalies": anomalies,

        "analysis_time": utc_now()
    }

    return result


# ------------------------------------------------------------
# CLASSIFICAZIONE DEL SEGNALE
# ------------------------------------------------------------

def classify_opportunity(analysis):

    if not analysis:
        return "UNKNOWN"

    opportunity = safe_float(
        analysis.get("opportunity_score")
    )

    early = safe_float(
        analysis.get("early_score")
    )

    anomalies = analysis.get("anomalies", [])

    if "LIQUIDITA_IN_FORTE_CALO" in anomalies:
        return "HIGH_RISK"

    if opportunity >= 85 and early >= 70:
        return "EXCEPTIONAL_CANDIDATE"

    if opportunity >= 75:
        return "STRONG_CANDIDATE"

    if opportunity >= 62:
        return "WATCHLIST"

    return "LOW_PRIORITY"


# ------------------------------------------------------------
# SALVATAGGIO RISULTATI ANALISI
# ------------------------------------------------------------

def save_analysis(analysis):

    if not analysis:
        return False

    address = analysis.get("address")

    if not valid_solana_address(address):
        return False

    with db_connection() as con:

        con.execute("""
            UPDATE candidates
            SET opportunity_score = ?,
                safety_score = ?,
                early_score = ?,
                last_seen = ?
            WHERE address = ?
        """, (

            analysis["opportunity_score"],

            analysis["safety_score"],

            analysis["early_score"],

            utc_now(),

            address

        ))

        con.execute("""
            INSERT INTO signal_history (
                address,
                opportunity_score,
                safety_score,
                early_score,
                predicted_direction,
                outcome,
                created
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (

            address,

            analysis["opportunity_score"],

            analysis["safety_score"],

            analysis["early_score"],

            "UNKNOWN",

            "PENDING",

            utc_now()

        ))

        con.commit()

    return True


# ============================================================
# FINE PARTE 3/10
# NELLA PARTE 4 AGGIUNGEREMO RUGCHECK,
# ANALISI ON-CHAIN E PROTEZIONE ANTI-RUG.
# ============================================================

# ============================================================
# FEDE AI — PARTE 4/10
# RUGCHECK, ON-CHAIN INTELLIGENCE E ANTI-RUG
# ============================================================

RUGCHECK_BASE_URL = "https://api.rugcheck.xyz"


# ------------------------------------------------------------
# RUGCHECK: RECUPERO REPORT
# ------------------------------------------------------------

def fetch_rugcheck_report(address):

    if not valid_solana_address(address):
        return None

    url = (
        RUGCHECK_BASE_URL
        + "/v1/tokens/"
        + address
        + "/report"
    )

    headers = {}

    if RUGCHECK_API_KEY:
        headers["Authorization"] = (
            "Bearer " + RUGCHECK_API_KEY
        )

    return http_get_json(
        url,
        headers=headers
    )


# ------------------------------------------------------------
# NORMALIZZAZIONE RISCHI RUGCHECK
# ------------------------------------------------------------

def normalize_rugcheck_risks(report):

    if not isinstance(report, dict):
        return None

    risks = report.get("risks")

    if not isinstance(risks, list):
        return None

    normalized = []

    for risk in risks:

        if not isinstance(risk, dict):
            continue

        normalized.append({

            "name": str(
                risk.get("name", "Unknown")
            ),

            "description": str(
                risk.get("description", "")
            ),

            "level": str(
                risk.get("level", "unknown")
            ).lower(),

            "score": safe_float(
                risk.get("score")
            )

        })

    return normalized


# ------------------------------------------------------------
# ESTRAZIONE HOLDER
# ------------------------------------------------------------

def extract_holder_metrics(report):

    if not isinstance(report, dict):
        return None

    top_holders = report.get("topHolders")

    if not isinstance(top_holders, list):
        return None

    percentages = []

    for holder in top_holders:

        if not isinstance(holder, dict):
            continue

        percentage = safe_float(
            holder.get("pct")
        )

        if percentage < 0:
            continue

        percentages.append(
            percentage
        )

    if not percentages:
        return None

    percentages.sort(reverse=True)

    return {

        "top_holder_percent": percentages[0],

        "top_5_percent": sum(
            percentages[:5]
        ),

        "top_10_percent": sum(
            percentages[:10]
        ),

        "holder_count_reported": len(
            percentages
        )

    }


# ------------------------------------------------------------
# ANALISI DEL REPORT
# ------------------------------------------------------------

def analyze_rugcheck_report(report):

    if not isinstance(report, dict):
        return {
            "verified": False,
            "safety_score": 0,
            "risk_score": None,
            "mint_authority": None,
            "freeze_authority": None,
            "risks": [],
            "holders": None,
            "critical_reasons": [
                "REPORT_RUGCHECK_NON_DISPONIBILE"
            ]
        }

    score_raw = report.get("score")

    if score_raw is None:
        score_raw = report.get("score_normalised")

    if score_raw is None:
        return {
            "verified": False,
            "safety_score": 0,
            "risk_score": None,
            "mint_authority": None,
            "freeze_authority": None,
            "risks": [],
            "holders": None,
            "critical_reasons": [
                "PUNTEGGIO_RUGCHECK_MANCANTE"
            ]
        }

    risk_score = safe_float(
        score_raw,
        default=-1
    )

    if risk_score < 0:
        return {
            "verified": False,
            "safety_score": 0,
            "risk_score": None,
            "mint_authority": None,
            "freeze_authority": None,
            "risks": [],
            "holders": None,
            "critical_reasons": [
                "PUNTEGGIO_RUGCHECK_NON_VALIDO"
            ]
        }

    risks = normalize_rugcheck_risks(
        report
    )

    if risks is None:
        return {
            "verified": False,
            "safety_score": 0,
            "risk_score": risk_score,
            "mint_authority": None,
            "freeze_authority": None,
            "risks": [],
            "holders": None,
            "critical_reasons": [
                "DATI_RISCHI_INCOMPLETI"
            ]
        }

    mint_authority = report.get(
        "mintAuthority"
    )

    freeze_authority = report.get(
        "freezeAuthority"
    )

    holders = extract_holder_metrics(
        report
    )

    critical_reasons = []

    if mint_authority:
        critical_reasons.append(
            "MINT_AUTHORITY_ATTIVA"
        )

    if freeze_authority:
        critical_reasons.append(
            "FREEZE_AUTHORITY_ATTIVA"
        )

    for risk in risks:

        level = risk["level"]

        if level in (
            "danger",
            "critical"
        ):
            critical_reasons.append(
                "RISCHIO_CRITICO: "
                + risk["name"]
            )

    if holders:

        if holders["top_holder_percent"] >= 40:
            critical_reasons.append(
                "HOLDER_PRINCIPALE_TROPPO_CONCENTRATO"
            )

        if holders["top_10_percent"] >= 85:
            critical_reasons.append(
                "CONCENTRAZIONE_TOP_10_ELEVATA"
            )

    # Il punteggio RugCheck viene convertito
    # in un punteggio di sicurezza indicativo.
    # Non è una probabilità di assenza di rug pull.
    safety_score = clamp(
        100 - risk_score,
        0,
        100
    )

    # Penalità per i rischi segnalati.
    for risk in risks:

        if risk["level"] in ("danger", "critical"):
            safety_score -= 20

        elif risk["level"] == "warn":
            safety_score -= 5

    if mint_authority:
        safety_score -= 15

    if freeze_authority:
        safety_score -= 15

    if holders is None:
        safety_score -= 10

    safety_score = clamp(
        safety_score,
        0,
        100
    )

    return {

        "verified": True,

        "safety_score": round(
            safety_score,
            2
        ),

        "risk_score": risk_score,

        "mint_authority": mint_authority,

        "freeze_authority": freeze_authority,

        "risks": risks,

        "holders": holders,

        "critical_reasons": critical_reasons

    }


# ------------------------------------------------------------
# SOLANA RPC
# ------------------------------------------------------------

def solana_rpc(method, params):

    if not SOLANA_RPC_URL:
        return None

    payload = {

        "jsonrpc": "2.0",

        "id": 1,

        "method": method,

        "params": params

    }

    try:

        response = HTTP.post(
            SOLANA_RPC_URL,
            json=payload,
            timeout=HTTP_TIMEOUT
        )

        if response.status_code != 200:
            return None

        data = response.json()

        if "error" in data:
            logger.warning(
                "Errore Solana RPC: %s",
                data["error"]
            )
            return None

        return data.get("result")

    except (
        requests.RequestException,
        ValueError
    ):

        logger.exception(
            "Errore durante richiesta Solana RPC"
        )

        return None


# ------------------------------------------------------------
# PRINCIPALI ACCOUNT TOKEN
# ------------------------------------------------------------

def fetch_largest_token_accounts(address):

    if not valid_solana_address(address):
        return None

    result = solana_rpc(
        "getTokenLargestAccounts",
        [
            address,
            {"commitment": "confirmed"}
        ]
    )

    if not isinstance(result, dict):
        return None

    accounts = result.get("value")

    if not isinstance(accounts, list):
        return None

    holders = []

    for account in accounts:

        if not isinstance(account, dict):
            continue

        amount_data = account.get("amount")

        amount = safe_float(
            amount_data
        )

        ui_amount = account.get("uiAmount")

        if ui_amount is None:

            decimals = safe_int(
                account.get("decimals")
            )

            ui_amount = (
                amount / (10 ** decimals)
                if decimals >= 0
                else 0
            )

        holders.append({

            "address": account.get("address"),

            "amount": safe_float(
                ui_amount
            ),

            "raw_amount": amount,

            "decimals": safe_int(
                account.get("decimals")
            )

        })

    return holders


# ------------------------------------------------------------
# ANALISI HOLDER ON-CHAIN
# ------------------------------------------------------------

def analyze_onchain_holders(address):

    holders = fetch_largest_token_accounts(
        address
    )

    if holders is None:
        return {
            "verified": False,
            "holder_count": 0,
            "top_1_percent": None,
            "top_5_percent": None,
            "top_10_percent": None,
            "holders": [],
            "reason": "RPC_NON_DISPONIBILE"
        }

    total = sum(
        safe_float(holder["amount"])
        for holder in holders
    )

    if total <= 0:
        return {
            "verified": False,
            "holder_count": len(holders),
            "top_1_percent": None,
            "top_5_percent": None,
            "top_10_percent": None,
            "holders": holders,
            "reason": "SUPPLY_NON_CALCOLABILE"
        }

    percentages = []

    for holder in holders:

        percentage = (
            safe_float(holder["amount"])
            / total
            * 100
        )

        percentages.append(
            percentage
        )

    percentages.sort(reverse=True)

    return {

        "verified": True,

        "holder_count": len(holders),

        "top_1_percent": sum(
            percentages[:1]
        ),

        "top_5_percent": sum(
            percentages[:5]
        ),

        "top_10_percent": sum(
            percentages[:10]
        ),

        "holders": holders,

        # ATTENZIONE:
        # Questi dati riguardano i maggiori account
        # token restituiti dall'RPC.
        # Non sono necessariamente proprietari distinti
        # e non rappresentano l'intera distribuzione.

        "reason": None

    }


# ------------------------------------------------------------
# VALUTAZIONE FINALE DELLA SICUREZZA
# ------------------------------------------------------------

def evaluate_token_safety(address, market):

    report = fetch_rugcheck_report(
        address
    )

    rugcheck = analyze_rugcheck_report(
        report
    )

    onchain = analyze_onchain_holders(
        address
    )

    reasons = list(
        rugcheck["critical_reasons"]
    )

    if not rugcheck["verified"]:
        reasons.append(
            "SICUREZZA_NON_VERIFICABILE"
        )

    if not onchain["verified"]:
        reasons.append(
            "ANALISI_HOLDER_ONCHAIN_NON_DISPONIBILE"
        )

    if onchain["verified"]:

        if onchain["top_1_percent"] >= 50:
            reasons.append(
                "CONCENTRAZIONE_ACCOUNT_PRINCIPALE_ELEVATA"
            )

        if onchain["top_10_percent"] >= 90:
            reasons.append(
                "CONCENTRAZIONE_ACCOUNT_TOP_10_ELEVATA"
            )

    liquidity = safe_float(
        market.get("liquidity")
    )

    if liquidity < MIN_LIQUIDITY:
        reasons.append(
            "LIQUIDITA_INFERIORE_ALLA_SOGLIA"
        )

    verified = (
        rugcheck["verified"]
        and onchain["verified"]
    )

    safety_score = (
        rugcheck["safety_score"]
        if rugcheck["verified"]
        else 0
    )

    if not onchain["verified"]:
        safety_score = min(
            safety_score,
            30
        )

    elif onchain["top_10_percent"] >= 90:
        safety_score -= 25

    safety_score = clamp(
        safety_score,
        0,
        100
    )

    critical = bool(reasons)

    return {

        "verified": verified,

        "safe_to_consider": (
            verified
            and not critical
            and safety_score >= MIN_SAFETY_SCORE
        ),

        "safety_score": round(
            safety_score,
            2
        ),

        "rugcheck": rugcheck,

        "onchain": onchain,

        "critical_reasons": reasons,

        "checked_at": utc_now()

    }


# ------------------------------------------------------------
# AGGIORNAMENTO SICUREZZA NEL DATABASE
# ------------------------------------------------------------

def save_safety_result(address, result):

    if not valid_solana_address(address):
        return False

    if not isinstance(result, dict):
        return False

    rugcheck = result.get("rugcheck") or {}

    risk_score = rugcheck.get(
        "risk_score"
    )

    status = (
        "VERIFIED"
        if result.get("verified")
        else "UNKNOWN"
    )

    with db_connection() as con:

        con.execute("""
            UPDATE candidates
            SET safety_score = ?,
                rugcheck_score = ?,
                risk_status = ?,
                last_seen = ?
            WHERE address = ?
        """, (

            result.get("safety_score", 0),

            risk_score,

            status,

            utc_now(),

            address

        ))

        con.commit()

    return True


# ------------------------------------------------------------
# ANALISI COMPLETA DI SICUREZZA
# ------------------------------------------------------------

def analyze_token_with_safety(market):

    analysis = analyze_token(
        market
    )

    if not analysis:
        return None

    address = analysis["address"]

    safety = evaluate_token_safety(
        address,
        market
    )

    analysis["safety_score"] = safety[
        "safety_score"
    ]

    analysis["safety_verified"] = safety[
        "verified"
    ]

    analysis["safe_to_consider"] = safety[
        "safe_to_consider"
    ]

    analysis["safety_reasons"] = safety[
        "critical_reasons"
    ]

    analysis["rugcheck"] = safety[
        "rugcheck"
    ]

    analysis["onchain"] = safety[
        "onchain"
    ]

    save_safety_result(
        address,
        safety
    )

    save_analysis(
        analysis
    )

    return analysis


# ============================================================
# FINE PARTE 4/10
# NELLA PARTE 5 AGGIUNGEREMO IL MODELLO DI APPRENDIMENTO,
# LA PREVISIONE STATISTICA E LA VALIDAZIONE TEMPORALE.
# ============================================================

# ============================================================
# FEDE AI — PARTE 5/10
# MACHINE LEARNING E APPRENDIMENTO DAI RISULTATI
# ============================================================

# Dipendenze:
# scikit-learn
# numpy
# joblib

MODEL_MIN_LABELS = 500
MODEL_MIN_TRAIN_LABELS = 300
MODEL_MIN_TEST_LABELS = 100
MODEL_MIN_AUC = 0.60

MODEL_TARGET_RETURN = 15.0
MODEL_TARGET_MINUTES = 60

_model = None
_model_enabled = False
_model_metrics = {}


# ------------------------------------------------------------
# IMPORT MODELLO
# ------------------------------------------------------------

def load_ml_dependencies():

    try:

        import numpy as np

        from sklearn.ensemble import RandomForestClassifier

        from sklearn.metrics import (
            roc_auc_score,
            precision_score,
            recall_score
        )

        import joblib

        return {
            "np": np,
            "RandomForestClassifier": RandomForestClassifier,
            "roc_auc_score": roc_auc_score,
            "precision_score": precision_score,
            "recall_score": recall_score,
            "joblib": joblib
        }

    except ImportError:

        logger.warning(
            "Librerie ML non disponibili: modello disattivato"
        )

        return None


# ------------------------------------------------------------
# ESTRAZIONE CARATTERISTICHE
# ------------------------------------------------------------

FEATURE_NAMES = [

    "opportunity_score",

    "early_score",

    "liquidity",

    "market_cap",

    "volume_5m",

    "volume_1h",

    "volume_24h",

    "buys_5m",

    "sells_5m",

    "buy_pressure",

    "change_5m",

    "change_1h",

    "change_6h",

    "change_24h",

    "volume_acceleration",

    "momentum_score",

    "activity_score",

    "structure_score",

    "age_minutes"

]


def extract_model_features(analysis):

    if not isinstance(analysis, dict):
        return None

    features = []

    for name in FEATURE_NAMES:

        if name == "age_minutes":

            value = analysis.get(
                "age_minutes"
            )

            if value is None:
                return None

        else:

            value = analysis.get(
                name
            )

        value = safe_float(
            value,
            default=float("nan")
        )

        if not math.isfinite(value):
            return None

        features.append(value)

    return features


# ------------------------------------------------------------
# SALVATAGGIO CAMPIONE PER APPRENDIMENTO
# ------------------------------------------------------------

def save_model_sample(analysis):

    if not isinstance(analysis, dict):
        return False

    address = analysis.get("address")

    if not valid_solana_address(address):
        return False

    features = extract_model_features(
        analysis
    )

    if features is None:
        return False

    entry_price = safe_float(
        analysis.get("price")
    )

    if entry_price <= 0:
        return False

    with db_connection() as con:

        con.execute("""
            INSERT INTO model_labels (
                address,
                features,
                entry_price,
                created
            )
            VALUES (?, ?, ?, ?)
        """, (

            address,

            safe_json(features),

            entry_price,

            utc_now()

        ))

        con.commit()

    return True


# ------------------------------------------------------------
# VALUTAZIONE FUTURA DEI CAMPIONI
# ------------------------------------------------------------

def evaluate_pending_model_samples():

    now = datetime.now(timezone.utc)

    with db_connection() as con:

        rows = con.execute("""
            SELECT *
            FROM model_labels
            WHERE target IS NULL
            ORDER BY id ASC
        """).fetchall()

    evaluated_count = 0

    for row in rows:

        try:

            created = datetime.fromisoformat(
                row["created"]
            )

            if created.tzinfo is None:
                created = created.replace(
                    tzinfo=timezone.utc
                )

            elapsed = (
                now - created
            ).total_seconds() / 60

            if elapsed < MODEL_TARGET_MINUTES:
                continue

            history = get_market_history(
                row["address"],
                limit=1000
            )

            if not history:
                continue

            target_time = (
                created
                + timedelta(
                    minutes=MODEL_TARGET_MINUTES
                )
            )

            future_candidates = []

            for snapshot in history:

                try:

                    snapshot_time = datetime.fromisoformat(
                        snapshot["created"]
                    )

                    if snapshot_time.tzinfo is None:
                        snapshot_time = snapshot_time.replace(
                            tzinfo=timezone.utc
                        )

                    if snapshot_time >= target_time:
                        future_candidates.append(
                            snapshot
                        )

                except (TypeError, ValueError):
                    continue

            if not future_candidates:
                continue

            future_candidates.sort(
                key=lambda item: item["created"]
            )

            future_price = safe_float(
                future_candidates[0]["price"]
            )

            entry_price = safe_float(
                row["entry_price"]
            )

            if future_price <= 0 or entry_price <= 0:
                continue

            actual_change = percentage_change(
                entry_price,
                future_price
            )

            target = int(
                actual_change >= MODEL_TARGET_RETURN
            )

            with db_connection() as con:

                con.execute("""
                    UPDATE model_labels
                    SET future_price = ?,
                        target = ?,
                        evaluated = ?
                    WHERE id = ?
                """, (

                    future_price,

                    target,

                    utc_now(),

                    row["id"]

                ))

                con.commit()

            evaluated_count += 1

        except Exception:

            logger.exception(
                "Errore valutazione campione ML"
            )

    return evaluated_count


# ------------------------------------------------------------
# RECUPERO DATASET
# ------------------------------------------------------------

def load_model_dataset():

    with db_connection() as con:

        rows = con.execute("""
            SELECT
                features,
                target,
                created
            FROM model_labels
            WHERE target IS NOT NULL
            ORDER BY created ASC, id ASC
        """).fetchall()

    samples = []

    for row in rows:

        features = parse_json(
            row["features"],
            default=None
        )

        if not isinstance(features, list):
            continue

        if len(features) != len(FEATURE_NAMES):
            continue

        values = [
            safe_float(value, default=float("nan"))
            for value in features
        ]

        if not all(
            math.isfinite(value)
            for value in values
        ):
            continue

        target = safe_int(
            row["target"],
            default=-1
        )

        if target not in (0, 1):
            continue

        samples.append({
            "features": values,
            "target": target,
            "created": row["created"]
        })

    return samples


# ------------------------------------------------------------
# ADDESTRAMENTO E VALIDAZIONE TEMPORALE
# ------------------------------------------------------------

def train_prediction_model():

    global _model
    global _model_enabled
    global _model_metrics

    dependencies = load_ml_dependencies()

    if dependencies is None:
        return False

    dataset = load_model_dataset()

    if len(dataset) < MODEL_MIN_LABELS:

        _model_enabled = False

        _model_metrics = {
            "enabled": False,
            "samples": len(dataset),
            "reason": "DATI_INSUFFICIENTI"
        }

        return False

    np = dependencies["np"]

    X = np.asarray(
        [item["features"] for item in dataset],
        dtype=float
    )

    y = np.asarray(
        [item["target"] for item in dataset],
        dtype=int
    )

    split = int(
        len(dataset) * 0.75
    )

    if split < MODEL_MIN_TRAIN_LABELS:
        return False

    if len(dataset) - split < MODEL_MIN_TEST_LABELS:
        return False

    X_train = X[:split]
    X_test = X[split:]

    y_train = y[:split]
    y_test = y[split:]

    if len(set(y_train.tolist())) < 2:
        return False

    if len(set(y_test.tolist())) < 2:
        return False

    model = dependencies[
        "RandomForestClassifier"
    ](
        n_estimators=300,
        max_depth=8,
        min_samples_leaf=5,
        class_weight="balanced",
        random_state=42,
        n_jobs=-1
    )

    try:

        model.fit(
            X_train,
            y_train
        )

        probabilities = model.predict_proba(
            X_test
        )[:, 1]

        predictions = (
            probabilities >= 0.5
        ).astype(int)

        auc = dependencies[
            "roc_auc_score"
        ](
            y_test,
            probabilities
        )

        precision = dependencies[
            "precision_score"
        ](
            y_test,
            predictions,
            zero_division=0
        )

        recall = dependencies[
            "recall_score"
        ](
            y_test,
            predictions,
            zero_division=0
        )

        _model_metrics = {

            "enabled": False,

            "samples": len(dataset),

            "train_samples": len(X_train),

            "test_samples": len(X_test),

            "auc": round(
                float(auc),
                4
            ),

            "precision": round(
                float(precision),
                4
            ),

            "recall": round(
                float(recall),
                4
            )

        }

        if auc < MODEL_MIN_AUC:

            _model_enabled = False

            _model_metrics["reason"] = (
                "VALIDAZIONE_INSUFFICIENTE"
            )

            return False

        joblib = dependencies["joblib"]

        joblib.dump(
            model,
            MODEL_PATH
        )

        _model = model
        _model_enabled = True

        _model_metrics["enabled"] = True

        logger.info(
            "Modello ML attivato. AUC: %.4f",
            auc
        )

        return True

    except Exception:

        logger.exception(
            "Errore addestramento modello ML"
        )

        _model_enabled = False

        return False


# ------------------------------------------------------------
# CARICAMENTO MODELLO PRECEDENTE
# ------------------------------------------------------------

def load_prediction_model():

    global _model
    global _model_enabled

    dependencies = load_ml_dependencies()

    if dependencies is None:
        return False

    if not os.path.exists(MODEL_PATH):
        return False

    try:

        model = dependencies["joblib"].load(
            MODEL_PATH
        )

        if not hasattr(model, "predict_proba"):
            return False

        _model = model
        _model_enabled = False

        # Il modello viene caricato, ma non considerato
        # valido finché non viene rivalutato sul dataset.
        return True

    except Exception:

        logger.exception(
            "Errore caricamento modello ML"
        )

        return False


# ------------------------------------------------------------
# PREVISIONE STATISTICA
# ------------------------------------------------------------

def predict_positive_movement(analysis):

    if not _model_enabled or _model is None:

        return {
            "available": False,
            "probability": None,
            "reason": "MODELLO_NON_VALIDATO"
        }

    features = extract_model_features(
        analysis
    )

    if features is None:

        return {
            "available": False,
            "probability": None,
            "reason": "FEATURE_INCOMPLETE"
        }

    try:

        probability = _model.predict_proba(
            [features]
        )[0][1]

        return {

            "available": True,

            "probability": round(
                float(probability),
                4
            ),

            "target_return_percent": (
                MODEL_TARGET_RETURN
            ),

            "target_minutes": (
                MODEL_TARGET_MINUTES
            ),

            "model_auc": _model_metrics.get(
                "auc"
            )

        }

    except Exception:

        logger.exception(
            "Errore previsione ML"
        )

        return {
            "available": False,
            "probability": None,
            "reason": "PREDICTION_ERROR"
        }


# ------------------------------------------------------------
# STATO APPRENDIMENTO
# ------------------------------------------------------------

def get_learning_status():

    dataset = load_model_dataset()

    positives = sum(
        item["target"]
        for item in dataset
    )

    negatives = len(dataset) - positives

    return {

        "total_samples": len(dataset),

        "positive_samples": positives,

        "negative_samples": negatives,

        "enabled": _model_enabled,

        "metrics": _model_metrics

    }


# ------------------------------------------------------------
# CICLO APPRENDIMENTO
# ------------------------------------------------------------

def run_learning_cycle():

    evaluated = evaluate_pending_model_samples()

    dataset = load_model_dataset()

    trained = False

    if len(dataset) >= MODEL_MIN_LABELS:

        trained = train_prediction_model()

    return {

        "evaluated_samples": evaluated,

        "total_samples": len(dataset),

        "trained": trained,

        "status": get_learning_status()

    }


# ============================================================
# FINE PARTE 5/10
# NELLA PARTE 6 AGGIUNGEREMO IL PAPER TRADING,
# LA GESTIONE DELLE POSIZIONI E DELLE USCITE.
# ============================================================

# ============================================================
# FEDE AI — PARTE 6/10
# PAPER TRADING ENGINE
# ============================================================

STOP_LOSS_PERCENT = 10.0

TRAILING_ACTIVATION_PERCENT = 12.0

TAKE_PROFIT_LEVELS = [
    (20.0, 20.0),
    (40.0, 25.0),
    (80.0, 25.0),
]

MINIMUM_TRADE_USD = 0.50


# ------------------------------------------------------------
# LETTURA POSIZIONI APERTE
# ------------------------------------------------------------

def get_open_positions():

    with db_connection() as con:

        rows = con.execute("""
            SELECT *
            FROM positions
            WHERE status = 'OPEN'
            ORDER BY opened ASC
        """).fetchall()

    return [
        dict(row)
        for row in rows
    ]


def get_position(address):

    with db_connection() as con:

        row = con.execute("""
            SELECT *
            FROM positions
            WHERE address = ?
              AND status = 'OPEN'
        """, (
            address
        )).fetchone()

    return dict(row) if row else None


# ------------------------------------------------------------
# REGISTRAZIONE OPERAZIONE
# ------------------------------------------------------------

def save_trade(
    address,
    symbol,
    side,
    price,
    quantity,
    value,
    fee,
    slippage,
    pnl=0.0,
    reason=""
):

    with db_connection() as con:

        con.execute("""
            INSERT INTO trades (
                address,
                symbol,
                side,
                price,
                quantity,
                value,
                fee,
                slippage,
                pnl,
                reason,
                created
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (

            address,
            symbol,
            side,
            price,
            quantity,
            value,
            fee,
            slippage,
            pnl,
            reason,
            utc_now()

        ))

        con.commit()


# ------------------------------------------------------------
# CALCOLO DIMENSIONE POSIZIONE
# ------------------------------------------------------------

def calculate_position_size(balance):

    balance = safe_float(balance)

    if balance <= 0:
        return 0.0

    risk_amount = (
        balance
        * RISK_PER_TRADE_PERCENT
        / 100
    )

    maximum_amount = (
        balance
        * MAX_POSITION_PERCENT
        / 100
    )

    amount = min(
        risk_amount,
        maximum_amount,
        balance
    )

    if amount < MINIMUM_TRADE_USD:
        return 0.0

    return round(
        amount,
        8
    )


# ------------------------------------------------------------
# APERTURA PAPER
# ------------------------------------------------------------

def paper_buy(analysis):

    if not isinstance(analysis, dict):
        return False

    address = analysis.get("address")

    if not valid_solana_address(address):
        return False

    price = safe_float(
        analysis.get("price")
    )

    if price <= 0:
        return False

    if not analysis.get("safe_to_consider", False):
        logger.info(
            "Acquisto bloccato: sicurezza non verificata"
        )
        return False

    if not analysis.get("safety_verified", False):
        return False

    if safe_float(
        analysis.get("opportunity_score")
    ) < MIN_OPPORTUNITY_SCORE:
        return False

    if safe_float(
        analysis.get("safety_score")
    ) < MIN_SAFETY_SCORE:
        return False

    if get_position(address):
        return False

    positions = get_open_positions()

    if len(positions) >= MAX_OPEN_POSITIONS:
        return False

    balance = get_balance()

    investment = calculate_position_size(
        balance
    )

    if investment <= 0:
        return False

    if investment > balance:
        return False

    fee = investment * PAPER_FEE_RATE

    execution_cost = (
        investment * PAPER_SLIPPAGE_RATE
    )

    total_cost = (
        investment
        + fee
    )

    if total_cost > balance:
        investment = (
            balance / (1 + PAPER_FEE_RATE)
        )

        fee = investment * PAPER_FEE_RATE

        execution_cost = (
            investment * PAPER_SLIPPAGE_RATE
        )

        total_cost = investment + fee

    execution_price = (
        price * (1 + PAPER_SLIPPAGE_RATE)
    )

    quantity = (
        investment / execution_price
    )

    if quantity <= 0:
        return False

    remaining_balance = (
        balance - total_cost
    )

    with db_connection() as con:

        con.execute("""
            INSERT INTO positions (
                address,
                symbol,
                name,
                entry,
                quantity,
                invested,
                highest,
                opened,
                remaining_percent,
                last_price,
                stop_price,
                status
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN')
        """, (

            address,

            analysis.get("symbol"),

            analysis.get("name"),

            execution_price,

            quantity,

            total_cost,

            execution_price,

            utc_now(),

            100.0,

            execution_price,

            execution_price * (
                1 - STOP_LOSS_PERCENT / 100
            )

        ))

        con.execute("""
            UPDATE account
            SET balance = ?,
                updated = ?
            WHERE id = 1
        """, (

            remaining_balance,

            utc_now()

        ))

        con.commit()

    save_trade(
        address,
        analysis.get("symbol"),
        "BUY",
        execution_price,
        quantity,
        investment,
        fee,
        execution_cost,
        0.0,
        "PAPER_ENTRY"
    )

    logger.info(
        "PAPER BUY %s | investimento %.4f",
        analysis.get("symbol"),
        investment
    )

    return True


# ------------------------------------------------------------
# CHIUSURA PARZIALE O COMPLETA
# ------------------------------------------------------------

def paper_sell(
    position,
    price,
    reason,
    sell_percent=100.0
):

    if not isinstance(position, dict):
        return False

    address = position.get("address")

    if not valid_solana_address(address):
        return False

    price = safe_float(price)

    sell_percent = clamp(
        safe_float(sell_percent),
        0,
        100
    )

    if price <= 0 or sell_percent <= 0:
        return False

    current = get_position(address)

    if not current:
        return False

    quantity_total = safe_float(
        current["quantity"]
    )

    remaining_percent = safe_float(
        current["remaining_percent"],
        100
    )

    actual_percent = min(
        sell_percent,
        remaining_percent
    )

    quantity_to_sell = (
        quantity_total
        * actual_percent
        / 100
    )

    if quantity_to_sell <= 0:
        return False

    execution_price = (
        price * (1 - PAPER_SLIPPAGE_RATE)
    )

    proceeds_before_fee = (
        quantity_to_sell
        * execution_price
    )

    fee = (
        proceeds_before_fee
        * PAPER_FEE_RATE
    )

    proceeds = (
        proceeds_before_fee - fee
    )

    allocated_cost = (
        safe_float(current["invested"])
        * actual_percent
        / remaining_percent
    )

    pnl = (
        proceeds - allocated_cost
    )

    new_quantity = (
        quantity_total - quantity_to_sell
    )

    new_remaining = (
        remaining_percent - actual_percent
    )

    balance = get_balance()

    new_balance = (
        balance + proceeds
    )

    with db_connection() as con:

        if new_remaining <= 0.000001:

            con.execute("""
                UPDATE positions
                SET quantity = 0,
                    remaining_percent = 0,
                    status = 'CLOSED'
                WHERE address = ?
            """, (
                address
            ))

        else:

            con.execute("""
                UPDATE positions
                SET quantity = ?,
                    remaining_percent = ?
                WHERE address = ?
            """, (

                new_quantity,

                new_remaining,

                address

            ))

        con.execute("""
            UPDATE account
            SET balance = ?,
                updated = ?
            WHERE id = 1
        """, (

            new_balance,

            utc_now()

        ))

        con.commit()

    save_trade(
        address,
        current.get("symbol"),
        "SELL",
        execution_price,
        quantity_to_sell,
        proceeds_before_fee,
        fee,
        quantity_to_sell * price * PAPER_SLIPPAGE_RATE,
        pnl,
        reason
    )

    logger.info(
        "PAPER SELL %s | PNL %.4f | %s",
        current.get("symbol"),
        pnl,
        reason
    )

    return True


# ------------------------------------------------------------
# PROFITTO CORRENTE
# ------------------------------------------------------------

def calculate_position_pnl(position, price):

    entry = safe_float(
        position.get("entry")
    )

    quantity = safe_float(
        position.get("quantity")
    )

    invested = safe_float(
        position.get("invested")
    )

    price = safe_float(price)

    if entry <= 0 or quantity <= 0:
        return {
            "pnl": 0.0,
            "pnl_percent": 0.0,
            "value": 0.0
        }

    estimated_value = (
        quantity
        * price
        * (1 - PAPER_SLIPPAGE_RATE)
        * (1 - PAPER_FEE_RATE)
    )

    pnl = (
        estimated_value - invested
    )

    pnl_percent = (
        pnl / invested * 100
        if invested > 0
        else 0
    )

    return {

        "pnl": pnl,

        "pnl_percent": pnl_percent,

        "value": estimated_value

    }


# ------------------------------------------------------------
# AGGIORNAMENTO PICCO POSIZIONE
# ------------------------------------------------------------

def update_position_peak(address, price):

    price = safe_float(price)

    if price <= 0:
        return

    with db_connection() as con:

        con.execute("""
            UPDATE positions
            SET highest = MAX(highest, ?),
                last_price = ?
            WHERE address = ?
              AND status = 'OPEN'
        """, (

            price,

            price,

            address

        ))

        con.commit()


# ------------------------------------------------------------
# STOP LOSS E TRAILING STOP
# ------------------------------------------------------------

def calculate_dynamic_stop(position):

    entry = safe_float(
        position.get("entry")
    )

    highest = safe_float(
        position.get("highest")
    )

    if entry <= 0:
        return 0.0

    peak_percent = percentage_change(
        entry,
        highest
    )

    if peak_percent < TRAILING_ACTIVATION_PERCENT:

        return (
            entry
            * (1 - STOP_LOSS_PERCENT / 100)
        )

    if peak_percent >= 100:
        trailing_distance = 0.12

    elif peak_percent >= 50:
        trailing_distance = 0.15

    elif peak_percent >= 25:
        trailing_distance = 0.18

    else:
        trailing_distance = 0.22

    trailing_stop = (
        highest * (1 - trailing_distance)
    )

    initial_stop = (
        entry * (
            1 - STOP_LOSS_PERCENT / 100
        )
    )

    return max(
        initial_stop,
        trailing_stop
    )


# ------------------------------------------------------------
# GESTIONE COMPLETA POSIZIONI
# ------------------------------------------------------------

def manage_position(position, price):

    if not isinstance(position, dict):
        return False

    address = position.get("address")

    price = safe_float(price)

    if not valid_solana_address(address):
        return False

    if price <= 0:
        return False

    current = get_position(address)

    if not current:
        return False

    update_position_peak(
        address,
        price
    )

    current = get_position(address)

    if not current:
        return False

    pnl_data = calculate_position_pnl(
        current,
        price
    )

    pnl_percent = safe_float(
        pnl_data["pnl_percent"]
    )

    highest = safe_float(
        current["highest"]
    )

    entry = safe_float(
        current["entry"]
    )

    peak_percent = percentage_change(
        entry,
        highest
    )

    stop_price = calculate_dynamic_stop(
        current
    )

    # STOP LOSS / TRAILING STOP
    if price <= stop_price:

        paper_sell(
            current,
            price,
            "STOP LOSS / TRAILING STOP",
            100
        )

        return True

    # TAKE PROFIT 1
    if (
        peak_percent >= 20
        and safe_float(
            current["remaining_percent"]
        ) >= 100
    ):

        paper_sell(
            current,
            price,
            "TAKE PROFIT 20%",
            20
        )

        return True

    # TAKE PROFIT 2
    if (
        peak_percent >= 40
        and safe_float(
            current["remaining_percent"]
        ) > 80
    ):

        paper_sell(
            current,
            price,
            "TAKE PROFIT 40%",
            25
        )

        return True

    # TAKE PROFIT 3
    if (
        peak_percent >= 80
        and safe_float(
            current["remaining_percent"]
        ) > 55
    ):

        paper_sell(
            current,
            price,
            "TAKE PROFIT 80%",
            25
        )

        return True

    return False


# ------------------------------------------------------------
# VALORE TOTALE PORTAFOGLIO PAPER
# ------------------------------------------------------------

def calculate_portfolio_value():

    balance = get_balance()

    positions = get_open_positions()

    open_value = 0.0

    for position in positions:

        price = safe_float(
            position.get("last_price")
        )

        if price <= 0:
            price = safe_float(
                position.get("entry")
            )

        quantity = safe_float(
            position.get("quantity")
        )

        open_value += (
            price
            * quantity
            * (1 - PAPER_SLIPPAGE_RATE)
            * (1 - PAPER_FEE_RATE)
        )

    return {

        "cash": balance,

        "open_positions_value": open_value,

        "total_equity": balance + open_value,

        "open_positions": len(positions)

    }


# ============================================================
# FINE PARTE 6/10
# NELLA PARTE 7 AGGIUNGEREMO LO SCANNER AUTOMATICO,
# LA SELEZIONE DEI MIGLIORI TOKEN E IL MOTORE DECISIONALE.
# ============================================================

# ============================================================
# FEDE AI — PARTE 7/10
# SCANNER AUTOMATICO E MOTORE DECISIONALE
# ============================================================

SAFETY_CACHE_SECONDS = 900
MAX_SAFETY_CHECKS_PER_SCAN = 8

_safety_cache = {}


# ------------------------------------------------------------
# CORREZIONE CONTABILITÀ VENDITE PARZIALI
# ------------------------------------------------------------

def paper_sell(
    position,
    price,
    reason,
    sell_percent=100.0
):

    if not isinstance(position, dict):
        return False

    address = position.get("address")

    if not valid_solana_address(address):
        return False

    price = safe_float(price)

    sell_percent = clamp(
        safe_float(sell_percent),
        0,
        100
    )

    if price <= 0 or sell_percent <= 0:
        return False

    current = get_position(address)

    if not current:
        return False

    quantity_total = safe_float(
        current["quantity"]
    )

    remaining_percent = safe_float(
        current["remaining_percent"],
        100
    )

    invested_remaining = safe_float(
        current["invested"]
    )

    if (
        quantity_total <= 0
        or remaining_percent <= 0
        or invested_remaining <= 0
    ):
        return False

    actual_percent = min(
        sell_percent,
        remaining_percent
    )

    quantity_to_sell = (
        quantity_total
        * actual_percent
        / remaining_percent
    )

    if quantity_to_sell <= 0:
        return False

    execution_price = (
        price * (1 - PAPER_SLIPPAGE_RATE)
    )

    proceeds_before_fee = (
        quantity_to_sell * execution_price
    )

    fee = (
        proceeds_before_fee * PAPER_FEE_RATE
    )

    proceeds = (
        proceeds_before_fee - fee
    )

    allocated_cost = (
        invested_remaining
        * actual_percent
        / remaining_percent
    )

    pnl = proceeds - allocated_cost

    new_quantity = max(
        0,
        quantity_total - quantity_to_sell
    )

    new_remaining = max(
        0,
        remaining_percent - actual_percent
    )

    new_invested = max(
        0,
        invested_remaining - allocated_cost
    )

    balance = get_balance()

    with db_connection() as con:

        if new_remaining <= 0.000001:

            con.execute("""
                UPDATE positions
                SET quantity = 0,
                    invested = 0,
                    remaining_percent = 0,
                    status = 'CLOSED'
                WHERE address = ?
                  AND status = 'OPEN'
            """, (
                address
            ))

        else:

            con.execute("""
                UPDATE positions
                SET quantity = ?,
                    invested = ?,
                    remaining_percent = ?
                WHERE address = ?
                  AND status = 'OPEN'
            """, (

                new_quantity,
                new_invested,
                new_remaining,
                address

            ))

        con.execute("""
            UPDATE account
            SET balance = ?,
                updated = ?
            WHERE id = 1
        """, (

            balance + proceeds,
            utc_now()

        ))

        con.commit()

    save_trade(
        address,
        current.get("symbol"),
        "SELL",
        execution_price,
        quantity_to_sell,
        proceeds_before_fee,
        fee,
        quantity_to_sell * price * PAPER_SLIPPAGE_RATE,
        pnl,
        reason
    )

    logger.info(
        "PAPER SELL %s | PNL %.4f | %s",
        current.get("symbol"),
        pnl,
        reason
    )

    return True


# ------------------------------------------------------------
# CACHE SICUREZZA
# ------------------------------------------------------------

def get_cached_safety(address):

    cached = _safety_cache.get(address)

    if not cached:
        return None

    checked_at = safe_float(
        cached.get("_timestamp")
    )

    if time.time() - checked_at > SAFETY_CACHE_SECONDS:

        _safety_cache.pop(
            address,
            None
        )

        return None

    return cached


def cache_safety(address, result):

    cached = dict(result)

    cached["_timestamp"] = time.time()

    _safety_cache[address] = cached


# ------------------------------------------------------------
# CONTROLLO SOGLIE DI MERCATO
# ------------------------------------------------------------

def market_passes_basic_filters(analysis):

    if not isinstance(analysis, dict):
        return False

    if safe_float(
        analysis.get("price")
    ) <= 0:
        return False

    if safe_float(
        analysis.get("liquidity")
    ) < MIN_LIQUIDITY:
        return False

    market_cap = safe_float(
        analysis.get("market_cap")
    )

    if market_cap <= 0:
        return False

    if market_cap > MAX_MARKET_CAP:
        return False

    if safe_float(
        analysis.get("opportunity_score")
    ) < MIN_OPPORTUNITY_SCORE:
        return False

    anomalies = analysis.get(
        "anomalies",
        []
    )

    if "LIQUIDITA_IN_FORTE_CALO" in anomalies:
        return False

    if "PRESSIONE_VENDITE_ELEVATA" in anomalies:
        return False

    return True


# ------------------------------------------------------------
# CONTROLLO SOGLIE DI SICUREZZA
# ------------------------------------------------------------

def safety_passes_filters(analysis, safety):

    if not isinstance(analysis, dict):
        return False

    if not isinstance(safety, dict):
        return False

    if not safety.get("verified"):
        return False

    if not safety.get("safe_to_consider"):
        return False

    if safe_float(
        safety.get("safety_score")
    ) < MIN_SAFETY_SCORE:
        return False

    rugcheck = safety.get(
        "rugcheck",
        {}
    )

    risk_score = rugcheck.get(
        "risk_score"
    )

    if risk_score is None:
        return False

    if safe_float(
        risk_score,
        default=999999
    ) > MAX_RUGCHECK_SCORE:
        return False

    if safety.get("critical_reasons"):
        return False

    return True


# ------------------------------------------------------------
# CONTROLLO CAMPIONAMENTO ML
# ------------------------------------------------------------

def save_model_sample_if_due(analysis):

    address = analysis.get("address")

    if not valid_solana_address(address):
        return False

    key = "last_model_sample:" + address

    with db_connection() as con:

        row = con.execute("""
            SELECT value
            FROM bot_state
            WHERE key = ?
        """, (
            key
        )).fetchone()

        if row:

            try:

                last_time = datetime.fromisoformat(
                    row["value"]
                )

                if last_time.tzinfo is None:
                    last_time = last_time.replace(
                        tzinfo=timezone.utc
                    )

                elapsed = (
                    datetime.now(timezone.utc)
                    - last_time
                ).total_seconds()

                if elapsed < MODEL_TARGET_MINUTES * 60:
                    return False

            except (TypeError, ValueError):
                pass

        saved = save_model_sample(
            analysis
        )

        if not saved:
            return False

        con.execute("""
            INSERT INTO bot_state (
                key,
                value,
                updated
            )
            VALUES (?, ?, ?)
            ON CONFLICT(key)
            DO UPDATE SET
                value = excluded.value,
                updated = excluded.updated
        """, (

            key,
            utc_now(),
            utc_now()

        ))

        con.commit()

    return True


# ------------------------------------------------------------
# AGGIORNAMENTO POSIZIONI APERTE
# ------------------------------------------------------------

def refresh_open_positions():

    positions = get_open_positions()

    updated = 0

    for position in positions:

        address = position["address"]

        try:

            market = fetch_token_market_data(
                address
            )

            if not market:
                continue

            price = safe_float(
                market.get("price")
            )

            if price <= 0:
                continue

            save_market_snapshot(
                market
            )

            update_position_peak(
                address,
                price
            )

            current = get_position(
                address
            )

            if current:

                manage_position(
                    current,
                    price
                )

            updated += 1

        except Exception:

            logger.exception(
                "Errore aggiornamento posizione %s",
                shorten_address(address)
            )

    return updated


# ------------------------------------------------------------
# ANALISI CANDIDATI
# ------------------------------------------------------------

def analyze_discovered_candidates(markets):

    analyses = []

    for market in markets:

        try:

            analysis = analyze_token(
                market
            )

            if not analysis:
                continue

            save_analysis(
                analysis
            )

            analyses.append(
                analysis
            )

        except Exception:

            logger.exception(
                "Errore analisi candidato"
            )

    analyses.sort(
        key=lambda item: (
            safe_float(item.get("opportunity_score")),
            safe_float(item.get("early_score"))
        ),
        reverse=True
    )

    return analyses


# ------------------------------------------------------------
# VERIFICA SICUREZZA DEI MIGLIORI CANDIDATI
# ------------------------------------------------------------

def verify_best_candidates(analyses):

    verified_candidates = []

    checks = 0

    for analysis in analyses:

        if not market_passes_basic_filters(
            analysis
        ):
            continue

        address = analysis["address"]

        safety = get_cached_safety(
            address
        )

        if safety is None:

            if checks >= MAX_SAFETY_CHECKS_PER_SCAN:
                continue

            safety = evaluate_token_safety(
                address,
                analysis
            )

            cache_safety(
                address,
                safety
            )

            checks += 1

        analysis["safety_score"] = safe_float(
            safety.get("safety_score")
        )

        analysis["safety_verified"] = bool(
            safety.get("verified")
        )

        analysis["safe_to_consider"] = bool(
            safety.get("safe_to_consider")
        )

        analysis["safety_reasons"] = safety.get(
            "critical_reasons",
            []
        )

        analysis["rugcheck"] = safety.get(
            "rugcheck",
            {}
        )

        analysis["onchain"] = safety.get(
            "onchain",
            {}
        )

        save_safety_result(
            address,
            safety
        )

        save_analysis(
            analysis
        )

        if safety_passes_filters(
            analysis,
            safety
        ):

            save_model_sample_if_due(
                analysis
            )

            verified_candidates.append(
                analysis
            )

    return verified_candidates


# ------------------------------------------------------------
# CLASSIFICA FINALE CANDIDATI
# ------------------------------------------------------------

def calculate_final_ranking(analysis):

    opportunity = safe_float(
        analysis.get("opportunity_score")
    )

    safety = safe_float(
        analysis.get("safety_score")
    )

    early = safe_float(
        analysis.get("early_score")
    )

    momentum = safe_float(
        analysis.get("momentum_score")
    )

    prediction = predict_positive_movement(
        analysis
    )

    probability = prediction.get(
        "probability"
    )

    # La previsione ML contribuisce soltanto quando
    # il modello è stato validato e attivato.
    ml_component = 0.0

    if probability is not None:

        ml_component = (
            safe_float(probability) * 100
        )

    else:

        ml_component = opportunity

    ranking = (
        opportunity * 0.30
        + safety * 0.25
        + early * 0.20
        + momentum * 0.10
        + ml_component * 0.15
    )

    analysis["final_ranking"] = round(
        clamp(ranking, 0, 100),
        2
    )

    analysis["prediction"] = prediction

    analysis["classification"] = (
        classify_opportunity(analysis)
    )

    return analysis


# ------------------------------------------------------------
# MOTORE DECISIONALE PAPER
# ------------------------------------------------------------

def select_best_paper_candidate(candidates):

    eligible = []

    for analysis in candidates:

        if not safety_passes_filters(
            analysis,
            {
                "verified": analysis.get(
                    "safety_verified"
                ),

                "safe_to_consider": analysis.get(
                    "safe_to_consider"
                ),

                "safety_score": analysis.get(
                    "safety_score"
                ),

                "rugcheck": analysis.get(
                    "rugcheck"
                ),

                "critical_reasons": analysis.get(
                    "safety_reasons",
                    []
                )
            }
        ):
            continue

        if not market_passes_basic_filters(
            analysis
        ):
            continue

        ranked = calculate_final_ranking(
            analysis
        )

        eligible.append(
            ranked
        )

    eligible.sort(
        key=lambda item: safe_float(
            item.get("final_ranking")
        ),
        reverse=True
    )

    if not eligible:
        return None

    return eligible[0]


# ------------------------------------------------------------
# ESECUZIONE DI UN CICLO COMPLETO
# ------------------------------------------------------------

def scan_once():

    started = time.time()

    result = {

        "discovered": 0,

        "collected": 0,

        "analyzed": 0,

        "verified": 0,

        "bought": 0,

        "position_updates": 0,

        "best_candidate": None,

        "errors": []

    }

    logger.info(
        "Avvio scansione FEDE AI"
    )

    try:

        # 1. Aggiorna prima le posizioni aperte.
        result["position_updates"] = (
            refresh_open_positions()
        )

        # 2. Scopre i nuovi token.
        addresses = discover_dex_tokens()

        result["discovered"] = len(
            addresses
        )

        # 3. Recupera i dati di mercato.
        markets = discover_and_collect_tokens()

        result["collected"] = len(
            markets
        )

        # 4. Analisi quantitativa.
        analyses = analyze_discovered_candidates(
            markets
        )

        result["analyzed"] = len(
            analyses
        )

        # 5. Verifica di sicurezza dei migliori.
        verified = verify_best_candidates(
            analyses
        )

        result["verified"] = len(
            verified
        )

        # 6. Selezione del miglior candidato.
        best = select_best_paper_candidate(
            verified
        )

        if best:

            result["best_candidate"] = {

                "symbol": best.get("symbol"),

                "address": best.get("address"),

                "ranking": best.get("final_ranking"),

                "opportunity": best.get(
                    "opportunity_score"
                ),

                "safety": best.get(
                    "safety_score"
                ),

                "early": best.get(
                    "early_score"
                )

            }

        # 7. Acquisto PAPER controllato.
        if best:

            if len(get_open_positions()) < MAX_OPEN_POSITIONS:

                bought = paper_buy(
                    best
                )

                result["bought"] = int(
                    bool(bought)
                )

        # 8. Apprendimento periodico.
        learning = run_learning_cycle()

        result["learning"] = {

            "evaluated": learning.get(
                "evaluated_samples"
            ),

            "samples": learning.get(
                "total_samples"
            ),

            "trained": learning.get(
                "trained"
            )

        }

    except Exception as exc:

        logger.exception(
            "Errore nel ciclo scanner"
        )

        result["errors"].append(
            str(exc)
        )

    result["duration_seconds"] = round(
        time.time() - started,
        2
    )

    result["completed_at"] = utc_now()

    logger.info(
        "Scansione completata: "
        "scoperti=%s raccolti=%s analizzati=%s "
        "verificati=%s acquisti=%s durata=%.2fs",
        result["discovered"],
        result["collected"],
        result["analyzed"],
        result["verified"],
        result["bought"],
        result["duration_seconds"]
    )

    return result


# ============================================================
# FINE PARTE 7/10
# NELLA PARTE 8 AGGIUNGEREMO STATISTICHE,
# PORTAFOGLIO, REPORT E STORICO DELLE OPERAZIONI.
# ============================================================

# ============================================================
# FEDE AI — PARTE 8/10
# PORTAFOGLIO, STATISTICHE E STORICO
# ============================================================


# ------------------------------------------------------------
# STATISTICHE GENERALI
# ------------------------------------------------------------

def get_trading_statistics():

    with db_connection() as con:

        trades = con.execute("""
            SELECT *
            FROM trades
            WHERE side = 'SELL'
            ORDER BY created DESC
        """).fetchall()

        open_positions = con.execute("""
            SELECT COUNT(*) AS total
            FROM positions
            WHERE status = 'OPEN'
        """).fetchone()

        total_trades = con.execute("""
            SELECT COUNT(*) AS total
            FROM trades
            WHERE side = 'SELL'
        """).fetchone()

    closed = [
        dict(row)
        for row in trades
    ]

    total = len(closed)

    wins = sum(
        1 for trade in closed
        if safe_float(trade.get("pnl")) > 0
    )

    losses = sum(
        1 for trade in closed
        if safe_float(trade.get("pnl")) < 0
    )

    total_pnl = sum(
        safe_float(trade.get("pnl"))
        for trade in closed
    )

    win_rate = (
        wins / total * 100
        if total > 0
        else 0
    )

    average_pnl = (
        total_pnl / total
        if total > 0
        else 0
    )

    winning_trades = [
        safe_float(trade.get("pnl"))
        for trade in closed
        if safe_float(trade.get("pnl")) > 0
    ]

    losing_trades = [
        safe_float(trade.get("pnl"))
        for trade in closed
        if safe_float(trade.get("pnl")) < 0
    ]

    average_win = (
        sum(winning_trades) / len(winning_trades)
        if winning_trades
        else 0
    )

    average_loss = (
        sum(losing_trades) / len(losing_trades)
        if losing_trades
        else 0
    )

    profit_factor = (
        sum(winning_trades)
        / abs(sum(losing_trades))
        if losing_trades and sum(losing_trades) != 0
        else None
    )

    return {

        "total_trades": total,

        "wins": wins,

        "losses": losses,

        "win_rate": round(
            win_rate,
            2
        ),

        "total_pnl": round(
            total_pnl,
            4
        ),

        "average_pnl": round(
            average_pnl,
            4
        ),

        "average_win": round(
            average_win,
            4
        ),

        "average_loss": round(
            average_loss,
            4
        ),

        "profit_factor": (
            round(profit_factor, 3)
            if profit_factor is not None
            else None
        ),

        "open_positions": safe_int(
            open_positions["total"]
        )

    }


# ------------------------------------------------------------
# STORICO COMPLETO DELLE OPERAZIONI
# ------------------------------------------------------------

def get_trade_history(limit=50):

    limit = max(
        1,
        min(
            safe_int(limit, 50),
            500
        )
    )

    with db_connection() as con:

        rows = con.execute("""
            SELECT
                address,
                symbol,
                side,
                price,
                quantity,
                value,
                fee,
                slippage,
                pnl,
                reason,
                created
            FROM trades
            ORDER BY created DESC
            LIMIT ?
        """, (
            limit
        )).fetchall()

    return [
        dict(row)
        for row in rows
    ]


# ------------------------------------------------------------
# MIGLIORI E PEGGIORI OPERAZIONI
# ------------------------------------------------------------

def get_best_and_worst_trades():

    with db_connection() as con:

        best = con.execute("""
            SELECT *
            FROM trades
            WHERE side = 'SELL'
            ORDER BY pnl DESC
            LIMIT 5
        """).fetchall()

        worst = con.execute("""
            SELECT *
            FROM trades
            WHERE side = 'SELL'
            ORDER BY pnl ASC
            LIMIT 5
        """).fetchall()

    return {

        "best": [
            dict(row)
            for row in best
        ],

        "worst": [
            dict(row)
            for row in worst
        ]

    }


# ------------------------------------------------------------
# PERFORMANCE PER TOKEN
# ------------------------------------------------------------

def get_token_performance():

    with db_connection() as con:

        rows = con.execute("""
            SELECT
                address,
                symbol,
                COUNT(*) AS operations,
                SUM(pnl) AS total_pnl,
                AVG(pnl) AS average_pnl,
                MAX(pnl) AS best_pnl,
                MIN(pnl) AS worst_pnl
            FROM trades
            WHERE side = 'SELL'
            GROUP BY address, symbol
            ORDER BY total_pnl DESC
            LIMIT 100
        """).fetchall()

    return [
        dict(row)
        for row in rows
    ]


# ------------------------------------------------------------
# RISULTATI DEL PORTAFOGLIO
# ------------------------------------------------------------

def get_portfolio_report():

    portfolio = calculate_portfolio_value()

    statistics = get_trading_statistics()

    balance = safe_float(
        portfolio.get("cash")
    )

    open_value = safe_float(
        portfolio.get("open_positions_value")
    )

    equity = safe_float(
        portfolio.get("total_equity")
    )

    with db_connection() as con:

        initial_row = con.execute("""
            SELECT value
            FROM bot_state
            WHERE key = 'initial_balance'
        """).fetchone()

    initial_balance = (
        safe_float(initial_row["value"])
        if initial_row
        else INITIAL_BALANCE
    )

    total_return = (
        (equity - initial_balance)
        / initial_balance
        * 100
        if initial_balance > 0
        else 0
    )

    return {

        "initial_balance": initial_balance,

        "cash": balance,

        "open_positions_value": open_value,

        "equity": equity,

        "realized_pnl": statistics["total_pnl"],

        "total_return_percent": round(
            total_return,
            2
        ),

        "win_rate": statistics["win_rate"],

        "total_trades": statistics["total_trades"],

        "open_positions": statistics["open_positions"],

        "profit_factor": statistics["profit_factor"]

    }


# ------------------------------------------------------------
# REPORT APPRENDIMENTO
# ------------------------------------------------------------

def get_model_report():

    status = get_learning_status()

    metrics = status.get(
        "metrics",
        {}
    )

    return {

        "enabled": status.get("enabled"),

        "samples": status.get("total_samples"),

        "positive_samples": status.get(
            "positive_samples"
        ),

        "negative_samples": status.get(
            "negative_samples"
        ),

        "auc": metrics.get("auc"),

        "precision": metrics.get("precision"),

        "recall": metrics.get("recall"),

        "reason": metrics.get("reason")

    }


# ------------------------------------------------------------
# REPORT GENERALE FEDE AI
# ------------------------------------------------------------

def generate_full_report():

    return {

        "generated_at": utc_now(),

        "portfolio": get_portfolio_report(),

        "trading": get_trading_statistics(),

        "learning": get_model_report(),

        "best_and_worst": get_best_and_worst_trades(),

        "token_performance": get_token_performance(),

        "recent_trades": get_trade_history(20)

    }


# ------------------------------------------------------------
# FORMATTAZIONE REPORT TELEGRAM
# ------------------------------------------------------------

def format_portfolio_report():

    report = get_portfolio_report()

    return (
        "📊 <b>FEDE AI — PORTAFOGLIO</b>\n\n"

        f"💰 Capitale iniziale: "
        f"${report['initial_balance']:.2f}\n"

        f"💵 Liquidità: "
        f"${report['cash']:.2f}\n"

        f"📈 Posizioni aperte: "
        f"${report['open_positions_value']:.2f}\n"

        f"🏦 Equity: "
        f"${report['equity']:.2f}\n\n"

        f"✅ Profitto realizzato: "
        f"${report['realized_pnl']:.2f}\n"

        f"📊 Rendimento totale: "
        f"{report['total_return_percent']:.2f}%\n"

        f"🎯 Win rate: "
        f"{report['win_rate']:.2f}%\n"

        f"🔄 Operazioni chiuse: "
        f"{report['total_trades']}\n"

        f"📂 Posizioni aperte: "
        f"{report['open_positions']}\n"
    )


def format_learning_report():

    report = get_model_report()

    status = (
        "ATTIVO"
        if report["enabled"]
        else "IN APPRENDIMENTO"
    )

    auc = report["auc"]

    auc_text = (
        f"{auc:.3f}"
        if auc is not None
        else "Non disponibile"
    )

    return (
        "🧠 <b>FEDE AI — INTELLIGENZA</b>\n\n"

        f"Stato: {status}\n"

        f"Campioni: {report['samples']}\n"

        f"Positivi: {report['positive_samples']}\n"

        f"Negativi: {report['negative_samples']}\n"

        f"AUC: {auc_text}\n"

        f"Precision: {report['precision']}\n"

        f"Recall: {report['recall']}\n"

        f"Motivo: {report['reason'] or 'Nessuno'}"
    )


# ------------------------------------------------------------
# REPORT SCANNER
# ------------------------------------------------------------

def format_scan_report(result):

    best = result.get(
        "best_candidate"
    )

    message = (
        "🔎 <b>FEDE AI — SCANSIONE</b>\n\n"

        f"Token scoperti: {result.get('discovered', 0)}\n"

        f"Token raccolti: {result.get('collected', 0)}\n"

        f"Token analizzati: {result.get('analyzed', 0)}\n"

        f"Token verificati: {result.get('verified', 0)}\n"

        f"Acquisti PAPER: {result.get('bought', 0)}\n"

        f"Posizioni aggiornate: "
        f"{result.get('position_updates', 0)}\n\n"
    )

    if best:

        message += (
            "🏆 <b>Miglior candidato</b>\n"

            f"Token: {html.escape(str(best.get('symbol')))}\n"

            f"Ranking: {best.get('ranking', 0):.2f}/100\n"

            f"Opportunità: {best.get('opportunity', 0):.2f}\n"

            f"Sicurezza: {best.get('safety', 0):.2f}\n"

            f"Early: {best.get('early', 0):.2f}\n"
        )

    else:

        message += (
            "Nessun candidato ha superato "
            "tutti i controlli."
        )

    return message


# ============================================================
# FINE PARTE 8/10
# NELLA PARTE 9 AGGIUNGEREMO IL BOT TELEGRAM,
# I COMANDI E I PULSANTI DI CONTROLLO.
# ============================================================

# ============================================================
# FEDE AI — PARTE 9/10
# TELEGRAM CONTROL CENTER
# ============================================================

from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup
)

from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    ContextTypes
)


# ------------------------------------------------------------
# STATO DEL BOT
# ------------------------------------------------------------

BOT_PAUSED = False
SCAN_RUNNING = False


def set_bot_paused(value):

    global BOT_PAUSED

    BOT_PAUSED = bool(value)


def is_bot_paused():

    return BOT_PAUSED


# ------------------------------------------------------------
# AUTORIZZAZIONE UTENTE
# ------------------------------------------------------------

def is_authorized_user(user_id):

    admin_id = os.getenv(
        "ADMIN_USER_ID",
        ""
    ).strip()

    if not admin_id:
        return False

    return str(user_id) == admin_id


async def reject_unauthorized(update):

    if update.effective_message:

        await update.effective_message.reply_text(
            "⛔ Non sei autorizzato a controllare FEDE AI."
        )

    return True


# ------------------------------------------------------------
# PANNELLO PRINCIPALE
# ------------------------------------------------------------

def main_keyboard():

    return InlineKeyboardMarkup([

        [
            InlineKeyboardButton(
                "🔎 SCANSIONA",
                callback_data="scan"
            ),

            InlineKeyboardButton(
                "📊 PORTAFOGLIO",
                callback_data="portfolio"
            )
        ],

        [
            InlineKeyboardButton(
                "📈 STATISTICHE",
                callback_data="stats"
            ),

            InlineKeyboardButton(
                "🧠 INTELLIGENZA AI",
                callback_data="learning"
            )
        ],

        [
            InlineKeyboardButton(
                "💼 POSIZIONI",
                callback_data="positions"
            ),

            InlineKeyboardButton(
                "📜 STORICO",
                callback_data="history"
            )
        ],

        [
            InlineKeyboardButton(
                "⏸ PAUSA",
                callback_data="pause"
            ),

            InlineKeyboardButton(
                "▶ RIPRENDI",
                callback_data="resume"
            )
        ],

        [
            InlineKeyboardButton(
                "🔄 AGGIORNA",
                callback_data="refresh"
            )
        ]

    ])


def get_main_menu_text():

    status = (
        "⏸ IN PAUSA"
        if is_bot_paused()
        else "🟢 ATTIVO"
    )

    return (
        "🤖 <b>FEDE AI — CONTROL CENTER</b>\n\n"

        f"Stato: {status}\n"

        "Modalità: PAPER TRADING\n\n"

        "Seleziona un'operazione:"
    )


# ------------------------------------------------------------
# COMANDO START
# ------------------------------------------------------------

async def start_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    if await reject_unauthorized(update):
        return

    await update.effective_message.reply_text(
        get_main_menu_text(),
        reply_markup=main_keyboard(),
        parse_mode="HTML"
    )


# ------------------------------------------------------------
# COMANDO MENU
# ------------------------------------------------------------

async def menu_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    if await reject_unauthorized(update):
        return

    await update.effective_message.reply_text(
        get_main_menu_text(),
        reply_markup=main_keyboard(),
        parse_mode="HTML"
    )


# ------------------------------------------------------------
# COMANDO SCAN
# ------------------------------------------------------------

async def scan_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    global SCAN_RUNNING

    if await reject_unauthorized(update):
        return

    if is_bot_paused():

        await update.effective_message.reply_text(
            "⏸ FEDE AI è in pausa."
        )

        return

    if SCAN_RUNNING:

        await update.effective_message.reply_text(
            "⏳ È già in corso una scansione."
        )

        return

    await update.effective_message.reply_text(
        "🔎 Scansione avviata..."
    )

    try:

        SCAN_RUNNING = True

        result = await asyncio.to_thread(
            scan_once
        )

        message = format_scan_report(
            result
        )

        await update.effective_message.reply_text(
            message,
            parse_mode="HTML"
        )

    except Exception as exc:

        logging.exception(
            "Errore comando scan"
        )

        await update.effective_message.reply_text(
            "❌ Errore durante la scansione."
        )

    finally:

        SCAN_RUNNING = False


# ------------------------------------------------------------
# COMANDO PORTAFOGLIO
# ------------------------------------------------------------

async def portfolio_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    if await reject_unauthorized(update):
        return

    try:

        message = format_portfolio_report()

        await update.effective_message.reply_text(
            message,
            parse_mode="HTML"
        )

    except Exception:

        logging.exception(
            "Errore report portafoglio"
        )

        await update.effective_message.reply_text(
            "❌ Impossibile recuperare il portafoglio."
        )


# ------------------------------------------------------------
# COMANDO STATISTICHE
# ------------------------------------------------------------

async def stats_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    if await reject_unauthorized(update):
        return

    try:

        stats = get_trading_statistics()

        message = (
            "📈 <b>STATISTICHE FEDE AI</b>\n\n"

            f"Operazioni chiuse: "
            f"{stats['total_trades']}\n"

            f"Operazioni vincenti: "
            f"{stats['wins']}\n"

            f"Operazioni perdenti: "
            f"{stats['losses']}\n"

            f"Win rate: "
            f"{stats['win_rate']:.2f}%\n\n"

            f"Profitto realizzato: "
            f"${stats['total_pnl']:.4f}\n"

            f"Profitto medio: "
            f"${stats['average_pnl']:.4f}\n"

            f"Media vincite: "
            f"${stats['average_win']:.4f}\n"

            f"Media perdite: "
            f"${stats['average_loss']:.4f}\n"

            f"Profit factor: "
            f"{stats['profit_factor']}\n"
        )

        await update.effective_message.reply_text(
            message,
            parse_mode="HTML"
        )

    except Exception:

        logging.exception(
            "Errore statistiche"
        )

        await update.effective_message.reply_text(
            "❌ Errore nel caricamento delle statistiche."
        )


# ------------------------------------------------------------
# COMANDO LEARNING
# ------------------------------------------------------------

async def learning_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    if await reject_unauthorized(update):
        return

    try:

        await update.effective_message.reply_text(
            format_learning_report(),
            parse_mode="HTML"
        )

    except Exception:

        logging.exception(
            "Errore report AI"
        )

        await update.effective_message.reply_text(
            "❌ Impossibile recuperare lo stato AI."
        )


# ------------------------------------------------------------
# COMANDO POSIZIONI
# ------------------------------------------------------------

async def positions_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    if await reject_unauthorized(update):
        return

    try:

        positions = get_open_positions()

        if not positions:

            await update.effective_message.reply_text(
                "💼 Non ci sono posizioni aperte."
            )

            return

        message = (
            "💼 <b>POSIZIONI APERTE</b>\n\n"
        )

        for position in positions[:30]:

            address = position[0]
            symbol = position[1]
            entry = safe_float(position[3])
            quantity = safe_float(position[4])

            message += (
                f"🪙 <b>{html.escape(str(symbol))}</b>\n"

                f"Entry: ${entry:.8f}\n"

                f"Quantità: {quantity:.6f}\n"

                f"<code>{html.escape(str(address))}</code>\n\n"
            )

        await update.effective_message.reply_text(
            message,
            parse_mode="HTML"
        )

    except Exception:

        logging.exception(
            "Errore posizioni"
        )

        await update.effective_message.reply_text(
            "❌ Errore nel recupero delle posizioni."
        )


# ------------------------------------------------------------
# COMANDO STORICO
# ------------------------------------------------------------

async def history_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    if await reject_unauthorized(update):
        return

    try:

        trades = get_trade_history(10)

        if not trades:

            await update.effective_message.reply_text(
                "📜 Nessuna operazione registrata."
            )

            return

        message = (
            "📜 <b>ULTIME OPERAZIONI</b>\n\n"
        )

        for trade in trades:

            pnl = safe_float(
                trade.get("pnl")
            )

            emoji = (
                "🟢"
                if pnl > 0
                else "🔴"
                if pnl < 0
                else "⚪"
            )

            message += (
                f"{emoji} <b>"
                f"{html.escape(str(trade.get('symbol', 'TOKEN')))}"
                f"</b>\n"

                f"Tipo: {html.escape(str(trade.get('side')))}\n"

                f"Prezzo: ${safe_float(trade.get('price')):.8f}\n"

                f"P&L: ${pnl:.4f}\n"

                f"Motivo: "
                f"{html.escape(str(trade.get('reason') or '-'))}\n\n"
            )

        await update.effective_message.reply_text(
            message,
            parse_mode="HTML"
        )

    except Exception:

        logging.exception(
            "Errore storico"
        )

        await update.effective_message.reply_text(
            "❌ Errore nel recupero dello storico."
        )


# ------------------------------------------------------------
# PAUSA E RIPRESA
# ------------------------------------------------------------

async def pause_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    if await reject_unauthorized(update):
        return

    set_bot_paused(True)

    await update.effective_message.reply_text(
        "⏸ FEDE AI è in pausa.\n"
        "Le nuove operazioni automatiche sono sospese."
    )


async def resume_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    if await reject_unauthorized(update):
        return

    set_bot_paused(False)

    await update.effective_message.reply_text(
        "▶ FEDE AI è stato riattivato."
    )


# ------------------------------------------------------------
# GESTIONE PULSANTI
# ------------------------------------------------------------

async def button_callback(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    query = update.callback_query

    await query.answer()

    if not query.from_user or not is_authorized_user(
        query.from_user.id
    ):

        await query.edit_message_text(
            "⛔ Accesso non autorizzato."
        )

        return

    action = query.data

    if action == "scan":

        if is_bot_paused():

            await query.edit_message_text(
                "⏸ FEDE AI è in pausa.",
                reply_markup=main_keyboard()
            )

            return

        await query.edit_message_text(
            "Per avviare la scansione usa /scan."
        )

        return

    elif action == "portfolio":

        message = format_portfolio_report()

    elif action == "stats":

        stats = get_trading_statistics()

        message = (
            "📈 <b>STATISTICHE</b>\n\n"

            f"Win rate: {stats['win_rate']:.2f}%\n"

            f"Operazioni: {stats['total_trades']}\n"

            f"Profitto: ${stats['total_pnl']:.4f}\n"

            f"Profit factor: {stats['profit_factor']}"
        )

    elif action == "learning":

        message = format_learning_report()

    elif action == "positions":

        positions = get_open_positions()

        message = (
            f"💼 Posizioni aperte: {len(positions)}"
        )

    elif action == "history":

        trades = get_trade_history(5)

        message = "📜 <b>ULTIME OPERAZIONI</b>\n\n"

        for trade in trades:

            message += (
                f"{html.escape(str(trade.get('symbol')))} — "

                f"${safe_float(trade.get('pnl')):.4f}\n"
            )

        if not trades:

            message += "Nessuna operazione."

    elif action == "pause":

        set_bot_paused(True)

        message = (
            "⏸ FEDE AI è in pausa.\n"
            "Le nuove operazioni automatiche sono sospese."
        )

    elif action == "resume":

        set_bot_paused(False)

        message = (
            "▶ FEDE AI è stato riattivato."
        )

    elif action == "refresh":

        message = get_main_menu_text()

    else:

        message = "Comando non riconosciuto."

    await query.edit_message_text(
        message,
        reply_markup=main_keyboard(),
        parse_mode="HTML"
    )


# ------------------------------------------------------------
# REGISTRAZIONE COMANDI TELEGRAM
# ------------------------------------------------------------

def register_telegram_handlers(application):

    application.add_handler(
        CommandHandler(
            "start",
            start_command
        )
    )

    application.add_handler(
        CommandHandler(
            "menu",
            menu_command
        )
    )

    application.add_handler(
        CommandHandler(
            "scan",
            scan_command
        )
    )

    application.add_handler(
        CommandHandler(
            "portfolio",
            portfolio_command
        )
    )

    application.add_handler(
        CommandHandler(
            "stats",
            stats_command
        )
    )

    application.add_handler(
        CommandHandler(
            "learning",
            learning_command
        )
    )

    application.add_handler(
        CommandHandler(
            "positions",
            positions_command
        )
    )

    application.add_handler(
        CommandHandler(
            "history",
            history_command
        )
    )

    application.add_handler(
        CommandHandler(
            "pause",
            pause_command
        )
    )

    application.add_handler(
        CommandHandler(
            "resume",
            resume_command
        )
    )

    application.add_handler(
        CallbackQueryHandler(
            button_callback
        )
    )


# ============================================================
# FINE PARTE 9/10
# NELLA PARTE 10 COLLEGHEREMO TUTTI I COMPONENTI,
# IL CICLO AUTOMATICO E L'AVVIO DEFINITIVO.
# ============================================================

# ============================================================
# FEDE AI — PARTE 10/10
# AVVIO, AUTOMAZIONE E CONTROLLO GENERALE
# ============================================================

# ------------------------------------------------------------
# CONFIGURAZIONE AVVIO
# ------------------------------------------------------------

AUTOMATIC_SCAN_INTERVAL = max(
    30,
    safe_int(
        os.getenv("SCAN_INTERVAL_SECONDS", "60"),
        60
    )
)

AUTOMATIC_SCAN_ENABLED = (
    os.getenv(
        "AUTOMATIC_SCAN_ENABLED",
        "true"
    ).lower() == "true"
)


# ------------------------------------------------------------
# CICLO AUTOMATICO
# ------------------------------------------------------------

async def automatic_scan_loop(application):

    global SCAN_RUNNING

    logging.info(
        "FEDE AI: ciclo automatico avviato."
    )

    while True:

        try:

            if not AUTOMATIC_SCAN_ENABLED:

                await asyncio.sleep(
                    AUTOMATIC_SCAN_INTERVAL
                )

                continue

            if is_bot_paused():

                await asyncio.sleep(
                    AUTOMATIC_SCAN_INTERVAL
                )

                continue

            if SCAN_RUNNING:

                await asyncio.sleep(5)

                continue

            SCAN_RUNNING = True

            try:

                logging.info(
                    "FEDE AI: nuova scansione."
                )

                result = await asyncio.to_thread(
                    scan_once
                )

                logging.info(
                    "FEDE AI: scansione completata: %s",
                    result
                )

            finally:

                SCAN_RUNNING = False

        except asyncio.CancelledError:

            logging.info(
                "FEDE AI: ciclo automatico arrestato."
            )

            raise

        except Exception:

            logging.exception(
                "FEDE AI: errore nel ciclo automatico."
            )

            SCAN_RUNNING = False

        await asyncio.sleep(
            AUTOMATIC_SCAN_INTERVAL
        )


# ------------------------------------------------------------
# AVVIO SERVIZI TELEGRAM
# ------------------------------------------------------------

async def fede_ai_post_init(application):

    logging.info(
        "FEDE AI: inizializzazione Telegram."
    )

    application.bot_data["automatic_scan_task"] = (
        asyncio.create_task(
            automatic_scan_loop(application)
        )
    )

    logging.info(
        "FEDE AI: servizi avviati."
    )


# ------------------------------------------------------------
# ARRESTO SICURO
# ------------------------------------------------------------

async def fede_ai_post_shutdown(application):

    task = application.bot_data.get(
        "automatic_scan_task"
    )

    if task:

        task.cancel()

        try:

            await task

        except asyncio.CancelledError:

            pass

    logging.info(
        "FEDE AI: arresto completato."
    )


# ------------------------------------------------------------
# AVVIO PRINCIPALE
# ------------------------------------------------------------

def main():

    logging.basicConfig(
        level=logging.INFO,
        format=(
            "%(asctime)s | "
            "%(levelname)s | "
            "%(message)s"
        )
    )

    token = (
        os.getenv("TELEGRAM_BOT_TOKEN")
        or os.getenv("BOT_TOKEN")
    )

    if not token:

        raise RuntimeError(
            "TELEGRAM_BOT_TOKEN non configurato."
        )

    if not os.getenv("ADMIN_USER_ID"):

        raise RuntimeError(
            "ADMIN_USER_ID non configurato."
        )

    logging.info(
        "FEDE AI: inizializzazione database."
    )

    init_db()

    logging.info(
        "FEDE AI: caricamento modello predittivo."
    )

    try:

        load_prediction_model()

    except Exception:

        logging.exception(
            "Modello non disponibile: "
            "si procederà senza predizioni ML."
        )

    application = (
        Application.builder()
        .token(token)
        .post_init(fede_ai_post_init)
        .post_shutdown(fede_ai_post_shutdown)
        .build()
    )

    register_telegram_handlers(
        application
    )

    logging.info(
        "======================================"
    )

    logging.info(
        "       FEDE AI TRADING BOT"
    )

    logging.info(
        "======================================"
    )

    logging.info(
        "Modalità: PAPER TRADING"
    )

    logging.info(
        "Scansione automatica: %s",
        AUTOMATIC_SCAN_ENABLED
    )

    logging.info(
        "Intervallo: %s secondi",
        AUTOMATIC_SCAN_INTERVAL
    )

    application.run_polling(
        drop_pending_updates=True
    )


# ------------------------------------------------------------
# ENTRY POINT
# ------------------------------------------------------------

if __name__ == "__main__":

    main()


# ============================================================
# FEDE AI — FINE CODICE
# ============================================================
