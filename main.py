# ============================================================
# FEDE AI — SOLANA INTELLIGENCE & PAPER TRADING BOT
# VERSIONE 4.0 — ADAPTIVE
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
BOT_VERSION = "4.0-ADAPTIVE"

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
    os.getenv("MAX_OPEN_POSITIONS", "10")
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
    os.getenv("MIN_OPPORTUNITY_SCORE", "55")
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
        "FEDE AI supporta esclusivamente TRADING_MODE=PAPER"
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
# ============================================================
# ============================================================
# PARTE 2/10 — RACCOLTA TOKEN E DATI DI MERCATO
# ============================================================

DEXSCREENER_API = "https://api.dexscreener.com"

DEX_SEARCH_URL = (
    DEXSCREENER_API + "/latest/dex/search"
)

DEX_TOKEN_URL = (
    DEXSCREENER_API + "/latest/dex/tokens/"
)

# ------------------------------------------------------------
# RICHIESTE HTTP
# ------------------------------------------------------------

def http_get_json(url, params=None, timeout=HTTP_TIMEOUT):

    try:
        response = HTTP.get(
            url,
            params=params,
            timeout=timeout
        )

        response.raise_for_status()

        return response.json()

    except requests.RequestException as exc:

        logger.warning(
            "Errore HTTP %s: %s",
            url,
            exc
        )

    except ValueError:

        logger.warning(
            "Risposta JSON non valida: %s",
            url
        )

    return None


# ------------------------------------------------------------
# NORMALIZZAZIONE DATI DEXSCREENER
# ------------------------------------------------------------

def normalize_pair(pair):

    if not isinstance(pair, dict):
        return None

    base = pair.get("baseToken") or {}
    quote = pair.get("quoteToken") or {}

    address = base.get("address", "")

    if not valid_solana_address(address):
        return None

    if pair.get("chainId") != "solana":
        return None

    liquidity_data = pair.get("liquidity") or {}
    volume_data = pair.get("volume") or {}
    transactions = pair.get("txns") or {}

    tx5 = transactions.get("m5") or {}
    tx1h = transactions.get("h1") or {}
    tx24 = transactions.get("h24") or {}

    liquidity = safe_float(
        liquidity_data.get("usd")
    )

    volume5 = safe_float(
        volume_data.get("m5")
    )

    volume1h = safe_float(
        volume_data.get("h1")
    )

    volume24 = safe_float(
        volume_data.get("h24")
    )

    buys5 = safe_int(tx5.get("buys"))
    sells5 = safe_int(tx5.get("sells"))

    buys1h = safe_int(tx1h.get("buys"))
    sells1h = safe_int(tx1h.get("sells"))

    buys24 = safe_int(tx24.get("buys"))
    sells24 = safe_int(tx24.get("sells"))

    price = safe_float(
        pair.get("priceUsd")
    )

    fdv = safe_float(
        pair.get("fdv")
    )

    market_cap = safe_float(
        pair.get("marketCap")
    )

    if market_cap <= 0:
        market_cap = fdv

    if price <= 0:
        return None

    return {
        "address": address,
        "symbol": str(base.get("symbol") or "UNKNOWN"),
        "name": str(base.get("name") or "Unknown"),
        "pair_address": pair.get("pairAddress", ""),
        "dex_id": pair.get("dexId", ""),
        "price": price,
        "liquidity": liquidity,
        "market_cap": market_cap,
        "fdv": fdv,
        "volume_5m": volume5,
        "volume_1h": volume1h,
        "volume_24h": volume24,
        "buys_5m": buys5,
        "sells_5m": sells5,
        "buys_1h": buys1h,
        "sells_1h": sells1h,
        "buys_24h": buys24,
        "sells_24h": sells24,
        "price_change_5m": safe_float(
            (pair.get("priceChange") or {}).get("m5")
        ),
        "price_change_1h": safe_float(
            (pair.get("priceChange") or {}).get("h1")
        ),
        "price_change_6h": safe_float(
            (pair.get("priceChange") or {}).get("h6")
        ),
        "price_change_24h": safe_float(
            (pair.get("priceChange") or {}).get("h24")
        ),
        "pair_created_at": safe_int(
            pair.get("pairCreatedAt")
        ),
        "url": pair.get("url", ""),
        "website": "",
        "twitter": "",
        "telegram": "",
        "description": "",
        "raw": pair
    }


# ------------------------------------------------------------
# SELEZIONE MIGLIOR POOL
# ------------------------------------------------------------

def choose_best_pair(pairs):

    valid_pairs = []

    for pair in pairs or []:

        normalized = normalize_pair(pair)

        if not normalized:
            continue

        valid_pairs.append(normalized)

    if not valid_pairs:
        return None

    valid_pairs.sort(
        key=lambda item: (
            item["liquidity"],
            item["volume_24h"]
        ),
        reverse=True
    )

    return valid_pairs[0]


# ------------------------------------------------------------
# DATI TOKEN SINGOLO
# ------------------------------------------------------------

def fetch_token_data(address):

    if not valid_solana_address(address):
        return None

    data = http_get_json(
        DEX_TOKEN_URL + address
    )

    if not data:
        return None

    pairs = data.get("pairs") or []

    return choose_best_pair(pairs)


# ------------------------------------------------------------
# RICERCA TOKEN
# ------------------------------------------------------------

SEARCH_TERMS = [
    "solana",
    "pump",
    "meme",
    "AI",
    "community",
    "trending",
    "gaming",
    "dog",
    "cat",
    "degen",
    "crypto"
]


def search_tokens():

    found = {}

    for term in SEARCH_TERMS:

        data = http_get_json(
            DEX_SEARCH_URL,
            params={"q": term}
        )

        if not data:
            continue

        pairs = data.get("pairs") or []

        for pair in pairs:

            normalized = normalize_pair(pair)

            if not normalized:
                continue

            address = normalized["address"]

            if address not in found:
                found[address] = normalized

        time.sleep(0.15)

    return list(found.values())


# ------------------------------------------------------------
# SALVATAGGIO CANDIDATI
# ------------------------------------------------------------

def save_candidate(token):

    if not token:
        return False

    address = token["address"]

    now = utc_now()

    raw = safe_json(token.get("raw", {}))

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
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)

            ON CONFLICT(address) DO UPDATE SET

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
            token["symbol"],
            token["name"],
            token["pair_address"],
            token["dex_id"],
            token["price"],
            token["liquidity"],
            token["market_cap"],
            token["fdv"],
            token["volume_5m"],
            token["volume_1h"],
            token["volume_24h"],
            token["buys_5m"],
            token["sells_5m"],
            now,
            now,
            raw
        ))

        con.commit()

    return True


# ------------------------------------------------------------
# STORICO PREZZI E VOLUMI
# ------------------------------------------------------------

def save_snapshot(token):

    if not token:
        return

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
                opportunity_score,
                safety_score,
                created
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            token["address"],
            token["price"],
            token["liquidity"],
            token["market_cap"],
            token["volume_5m"],
            token["volume_1h"],
            token["volume_24h"],
            token["buys_5m"],
            token["sells_5m"],
            token.get("opportunity_score", 0),
            token.get("safety_score", 0),
            utc_now()
        ))

        con.commit()


# ------------------------------------------------------------
# LETTURA STORICO
# ------------------------------------------------------------

def get_token_history(address, limit=100):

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


def get_recent_candidates(limit=100):

    with db_connection() as con:

        rows = con.execute("""
            SELECT *
            FROM candidates
            ORDER BY last_seen DESC
            LIMIT ?
        """, (limit,)).fetchall()

        return [
            dict(row)
            for row in rows
        ]


# ------------------------------------------------------------
# FILTRI DI MERCATO INIZIALI
# ------------------------------------------------------------

def basic_market_filter(token):

    if not token:
        return False

    if token["price"] <= 0:
        return False

    if token["liquidity"] < MIN_LIQUIDITY:
        return False

    if token["market_cap"] > MAX_MARKET_CAP:
        return False

    if token["volume_24h"] <= 0:
        return False

    if (
        token["buys_5m"] == 0
        and token["sells_5m"] == 0
        and token["volume_5m"] == 0
    ):
        # Non è necessariamente una truffa:
        # semplicemente manca attività recente.
        return False

    return True


# ------------------------------------------------------------
# SCANNER COMPLETO
# ------------------------------------------------------------

def scan_market():

    logger.info("Avvio scansione mercato Solana")

    tokens = search_tokens()

    accepted = []

    for token in tokens:

        try:

            if not basic_market_filter(token):
                continue

            save_candidate(token)
            save_snapshot(token)

            accepted.append(token)

        except Exception:

            logger.exception(
                "Errore elaborazione token %s",
                token.get("address", "UNKNOWN")
            )

    logger.info(
        "Scansione completata: %s token trovati, %s candidati",
        len(tokens),
        len(accepted)
    )

    return accepted


# ============================================================
# FINE PARTE 2/10
# ============================================================
# ============================================================
# PARTE 3/10 — ANALISI INTELLIGENTE E NARRATIVA
# ============================================================

# ------------------------------------------------------------
# PESI DEL SISTEMA DI VALUTAZIONE
# ------------------------------------------------------------

SCORE_WEIGHTS = {
    "momentum": 0.20,
    "volume": 0.15,
    "liquidity": 0.15,
    "activity": 0.15,
    "narrative": 0.10,
    "popularity": 0.10,
    "early": 0.15
}


# ------------------------------------------------------------
# ANALISI MOMENTUM
# ------------------------------------------------------------

def analyze_momentum(token):

    changes = [
        safe_float(token.get("price_change_5m")),
        safe_float(token.get("price_change_1h")),
        safe_float(token.get("price_change_6h")),
        safe_float(token.get("price_change_24h"))
    ]

    short_term = changes[0]
    medium_term = changes[1]
    long_term = changes[2]

    score = 50

    if short_term > 0:
        score += min(short_term * 2, 15)
    else:
        score += max(short_term * 1.5, -20)

    if medium_term > 0:
        score += min(medium_term * 0.5, 15)
    else:
        score += max(medium_term * 0.5, -15)

    if long_term > 0:
        score += min(long_term * 0.15, 10)
    else:
        score += max(long_term * 0.15, -10)

    # Evita di premiare eccessivamente movimenti estremi.
    if short_term > 100:
        score -= 15

    if medium_term > 300:
        score -= 10

    return clamp(score, 0, 100)


# ------------------------------------------------------------
# ANALISI VOLUME
# ------------------------------------------------------------

def analyze_volume(token):

    volume_5m = safe_float(
        token.get("volume_5m")
    )

    volume_1h = safe_float(
        token.get("volume_1h")
    )

    volume_24h = safe_float(
        token.get("volume_24h")
    )

    liquidity = safe_float(
        token.get("liquidity")
    )

    score = 0

    if volume_24h > 0:

        ratio = volume_24h / max(liquidity, 1)

        score += clamp(ratio * 20, 0, 45)

    if volume_1h > 0 and volume_24h > 0:

        hourly_ratio = (
            volume_1h / max(volume_24h, 1)
        )

        score += clamp(hourly_ratio * 100, 0, 25)

    if volume_5m > 0 and volume_1h > 0:

        recent_ratio = (
            volume_5m * 12 / max(volume_1h, 1)
        )

        score += clamp(recent_ratio * 20, 0, 30)

    return clamp(score, 0, 100)


# ------------------------------------------------------------
# ANALISI LIQUIDITÀ
# ------------------------------------------------------------

def analyze_liquidity(token):

    liquidity = safe_float(
        token.get("liquidity")
    )

    market_cap = safe_float(
        token.get("market_cap")
    )

    if liquidity <= 0:
        return 0

    score = 0

    score += clamp(
        liquidity / 500,
        0,
        50
    )

    if market_cap > 0:

        ratio = liquidity / market_cap

        score += clamp(
            ratio * 250,
            0,
            50
        )

    return clamp(score, 0, 100)


# ------------------------------------------------------------
# ANALISI ATTIVITÀ ACQUISTI/VENDITE
# ------------------------------------------------------------

def analyze_activity(token):

    buys = safe_float(
        token.get("buys_5m")
    )

    sells = safe_float(
        token.get("sells_5m")
    )

    total = buys + sells

    if total <= 0:
        return 0

    buy_ratio = buys / total

    activity_score = clamp(
        total * 2,
        0,
        45
    )

    balance_score = buy_ratio * 55

    return clamp(
        activity_score + balance_score,
        0,
        100
    )


# ------------------------------------------------------------
# ANALISI NARRATIVA
# ------------------------------------------------------------

NARRATIVE_KEYWORDS = {

    "AI": [
        "ai",
        "artificial intelligence",
        "agent",
        "agents",
        "neural",
        "machine learning",
        "robot"
    ],

    "MEME": [
        "meme",
        "dog",
        "cat",
        "frog",
        "pepe",
        "bonk",
        "shib"
    ],

    "GAMING": [
        "gaming",
        "game",
        "play",
        "metaverse",
        "virtual world"
    ],

    "DEFI": [
        "defi",
        "finance",
        "swap",
        "yield",
        "liquidity",
        "staking"
    ],

    "COMMUNITY": [
        "community",
        "cult",
        "army",
        "movement",
        "holder"
    ],

    "DEPIN": [
        "depin",
        "infrastructure",
        "network",
        "compute",
        "physical"
    ]
}


def classify_narrative(token):

    text_data = " ".join([
        str(token.get("name", "")),
        str(token.get("symbol", "")),
        str(token.get("description", ""))
    ]).lower()

    scores = {}

    for category, keywords in NARRATIVE_KEYWORDS.items():

        matches = sum(
            1
            for keyword in keywords
            if keyword in text_data
        )

        scores[category] = matches

    if not scores or max(scores.values()) == 0:
        return {
            "category": "UNKNOWN",
            "matches": 0,
            "score": 15
        }

    category = max(
        scores,
        key=scores.get
    )

    matches = scores[category]

    return {
        "category": category,
        "matches": matches,
        "score": clamp(
            25 + matches * 15,
            0,
            70
        )
    }


def analyze_narrative(token):

    result = classify_narrative(token)

    # La presenza di parole chiave non dimostra
    # che una narrativa sia effettivamente popolare.
    return result["score"]


# ------------------------------------------------------------
# ANALISI POPOLARITÀ
# ------------------------------------------------------------

def analyze_popularity(token):

    volume = safe_float(
        token.get("volume_24h")
    )

    buys = safe_float(
        token.get("buys_24h")
    )

    sells = safe_float(
        token.get("sells_24h")
    )

    total_transactions = buys + sells

    volume_score = clamp(
        math.log10(max(volume, 1)) * 12,
        0,
        55
    )

    transaction_score = clamp(
        math.log10(max(total_transactions, 1)) * 15,
        0,
        45
    )

    return clamp(
        volume_score + transaction_score,
        0,
        100
    )


# ------------------------------------------------------------
# ANALISI TOKEN APPENA NATI
# ------------------------------------------------------------

def analyze_early_stage(token):

    created = safe_int(
        token.get("pair_created_at")
    )

    if created <= 0:
        return 20

    age_seconds = (
        time.time() - created / 1000
    )

    age_minutes = age_seconds / 60

    if age_minutes < 0:
        return 0

    if age_minutes < 5:
        return 45

    if age_minutes < 15:
        return 75

    if age_minutes < 60:
        return 95

    if age_minutes < 180:
        return 85

    if age_minutes < 360:
        return 65

    if age_minutes < 1440:
        return 40

    return 20


# ------------------------------------------------------------
# SCORE COMPLESSIVO
# ------------------------------------------------------------

def calculate_opportunity_score(token):

    components = {
        "momentum": analyze_momentum(token),
        "volume": analyze_volume(token),
        "liquidity": analyze_liquidity(token),
        "activity": analyze_activity(token),
        "narrative": analyze_narrative(token),
        "popularity": analyze_popularity(token),
        "early": analyze_early_stage(token)
    }

    weighted_score = sum(
        components[name] * SCORE_WEIGHTS[name]
        for name in components
    )

    # Penalizzazione in caso di pressione vendite.
    buys = safe_float(
        token.get("buys_5m")
    )

    sells = safe_float(
        token.get("sells_5m")
    )

    if sells > buys * 2:
        weighted_score -= 15

    # Penalizzazione per liquidità molto bassa.
    if safe_float(token.get("liquidity")) < 5000:
        weighted_score -= 10

    final_score = clamp(
        weighted_score,
        0,
        100
    )

    token["analysis_components"] = components
    token["opportunity_score"] = round(
        final_score,
        2
    )

    token["narrative"] = classify_narrative(token)

    return final_score


# ------------------------------------------------------------
# CLASSIFICAZIONE OPPORTUNITÀ
# ------------------------------------------------------------

def classify_opportunity(score):

    score = safe_float(score)

    if score >= 85:
        return "ECCELLENTE"

    if score >= 75:
        return "MOLTO INTERESSANTE"

    if score >= 65:
        return "INTERESSANTE"

    if score >= 55:
        return "DA MONITORARE"

    return "DEBOLE"


# ------------------------------------------------------------
# ANALISI COMPLETA DEL CANDIDATO
# ------------------------------------------------------------

def analyze_candidate(token):

    if not token:
        return None

    score = calculate_opportunity_score(token)

    token["classification"] = classify_opportunity(
        score
    )

    save_candidate(token)
    save_snapshot(token)

    return token


# ============================================================
# FINE PARTE 3/10
# ============================================================
# ============================================================
# PARTE 4/10 — ANALISI ON-CHAIN E SICUREZZA
# ============================================================

RUGCHECK_BASE_URL = "https://api.rugcheck.xyz/v1"

SOLSCAN_BASE_URL = "https://pro-api.solscan.io/v2.0"

SOLANA_TOKEN_PROGRAMS = {
    "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
    "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
}

# ------------------------------------------------------------
# SOLANA RPC
# ------------------------------------------------------------

def solana_rpc(method, params):

    if not SOLANA_RPC_URL:
        return None

    try:

        response = HTTP.post(
            SOLANA_RPC_URL,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": method,
                "params": params
            },
            timeout=HTTP_TIMEOUT
        )

        response.raise_for_status()

        data = response.json()

        if data.get("error"):
            logger.warning(
                "Solana RPC error: %s",
                data["error"]
            )
            return None

        return data.get("result")

    except Exception:

        logger.exception(
            "Errore chiamata Solana RPC"
        )

        return None


# ------------------------------------------------------------
# DATI MINT E AUTORITÀ
# ------------------------------------------------------------

def get_token_mint_info(address):

    result = solana_rpc(
        "getAccountInfo",
        [
            address,
            {"encoding": "jsonParsed"}
        ]
    )

    if not result:
        return None

    value = result.get("value")

    if not value:
        return None

    parsed = (
        value.get("data", {})
        .get("parsed", {})
    )

    info = parsed.get("info", {})

    if not info:
        return None

    return {
        "owner_program": value.get("owner"),
        "mint_authority": info.get("mintAuthority"),
        "freeze_authority": info.get("freezeAuthority"),
        "supply": safe_float(
            info.get("supply", {}).get("amount")
        ),
        "decimals": safe_int(
            info.get("decimals")
        ),
        "initialized": bool(
            info.get("isInitialized", False)
        )
    }


# ------------------------------------------------------------
# HOLDERS
# ------------------------------------------------------------

def get_token_largest_accounts(address):

    result = solana_rpc(
        "getTokenLargestAccounts",
        [
            address,
            {"commitment": "confirmed"}
        ]
    )

    if not result:
        return []

    return result.get("value", [])


def analyze_holder_concentration(address, supply):

    accounts = get_token_largest_accounts(
        address
    )

    if not accounts or supply <= 0:
        return {
            "available": False,
            "top1_percent": None,
            "top5_percent": None,
            "top10_percent": None,
            "holders_analyzed": 0
        }

    balances = sorted(
        [
            safe_float(item.get("amount"))
            for item in accounts
        ],
        reverse=True
    )

    top1 = sum(balances[:1])
    top5 = sum(balances[:5])
    top10 = sum(balances[:10])

    return {
        "available": True,
        "top1_percent": round(
            top1 / supply * 100,
            2
        ),
        "top5_percent": round(
            top5 / supply * 100,
            2
        ),
        "top10_percent": round(
            top10 / supply * 100,
            2
        ),
        "holders_analyzed": len(balances)
    }


# ------------------------------------------------------------
# RUGCHECK
# ------------------------------------------------------------

def fetch_rugcheck(address):

    url = (
        RUGCHECK_BASE_URL
        + "/tokens/"
        + address
        + "/report"
    )

    headers = {}

    if RUGCHECK_API_KEY:
        headers["Authorization"] = (
            "Bearer " + RUGCHECK_API_KEY
        )

    try:

        response = HTTP.get(
            url,
            headers=headers,
            timeout=HTTP_TIMEOUT
        )

        if response.status_code != 200:
            return None

        return response.json()

    except Exception:

        logger.exception(
            "Errore RugCheck per %s",
            shorten_address(address)
        )

        return None


def analyze_rugcheck(address):

    report = fetch_rugcheck(address)

    if not report:
        return {
            "available": False,
            "score": None,
            "risks": [],
            "status": "UNKNOWN"
        }

    score = safe_float(
        report.get("score")
    )

    risks = []

    for risk in report.get("risks", []):

        if isinstance(risk, dict):

            risks.append({
                "name": risk.get("name", "Unknown"),
                "level": risk.get("level", "Unknown"),
                "description": risk.get(
                    "description", ""
                )
            })

    critical = any(
        str(item["level"]).lower()
        in ("danger", "critical", "high")
        for item in risks
    )

    if critical:
        status = "HIGH_RISK"

    elif score >= 500:
        status = "HIGH_RISK"

    elif score >= 250:
        status = "MEDIUM_RISK"

    else:
        status = "LOWER_RISK"

    return {
        "available": True,
        "score": score,
        "risks": risks,
        "status": status
    }


# ------------------------------------------------------------
# ANALISI SICUREZZA COMPLESSIVA
# ------------------------------------------------------------

def analyze_onchain_security(address):

    mint = get_token_mint_info(address)

    rug = analyze_rugcheck(address)

    if not mint:
        return {
            "available": False,
            "safe": False,
            "score": 0,
            "mint": None,
            "holders": None,
            "rugcheck": rug,
            "warnings": [
                "Dati mint non disponibili"
            ]
        }

    supply = safe_float(
        mint.get("supply")
    )

    holders = analyze_holder_concentration(
        address,
        supply
    )

    warnings = []

    score = 100

    if mint.get("mint_authority"):

        score -= 30

        warnings.append(
            "Mint authority ancora attiva"
        )

    if mint.get("freeze_authority"):

        score -= 25

        warnings.append(
            "Freeze authority ancora attiva"
        )

    if not holders["available"]:

        score -= 15

        warnings.append(
            "Concentrazione holder non verificata"
        )

    else:

        top10 = holders["top10_percent"]

        if top10 >= 80:

            score -= 35

            warnings.append(
                "Concentrazione top 10 molto elevata"
            )

        elif top10 >= 60:

            score -= 20

            warnings.append(
                "Concentrazione top 10 elevata"
            )

        elif top10 >= 40:

            score -= 10

            warnings.append(
                "Concentrazione holder da monitorare"
            )

    if not rug["available"]:

        score -= 15

        warnings.append(
            "Report RugCheck non disponibile"
        )

    elif rug["status"] == "HIGH_RISK":

        score -= 40

        warnings.append(
            "RugCheck segnala rischi elevati"
        )

    elif rug["status"] == "MEDIUM_RISK":

        score -= 20

        warnings.append(
            "RugCheck segnala rischi moderati"
        )

    score = clamp(score, 0, 100)

    # La mancanza di dati non viene interpretata
    # come prova che il token sia sicuro.
    safe = (
        score >= MIN_SAFETY_SCORE
        and mint is not None
        and rug["available"]
        and rug["status"] != "HIGH_RISK"
    )

    return {
        "available": True,
        "safe": safe,
        "score": round(score, 2),
        "mint": mint,
        "holders": holders,
        "rugcheck": rug,
        "warnings": warnings
    }


# ------------------------------------------------------------
# MEMORIZZAZIONE ANALISI ON-CHAIN
# ------------------------------------------------------------

def save_onchain_analysis(address, analysis):

    if not analysis:
        return

    with db_connection() as con:

        con.execute("""
            INSERT INTO bot_state (
                key,
                value,
                updated
            )
            VALUES (?, ?, ?)

            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated = excluded.updated
        """, (
            "onchain_" + address,
            safe_json(analysis),
            utc_now()
        ))

        con.commit()


def get_saved_onchain_analysis(address):

    with db_connection() as con:

        row = con.execute("""
            SELECT value
            FROM bot_state
            WHERE key = ?
        """, (
            "onchain_" + address,
        )).fetchone()

        if not row:
            return None

        return parse_json(row["value"])


# ------------------------------------------------------------
# CONTROLLO RISCHI BLOCCANTI
# ------------------------------------------------------------

def has_blocking_onchain_risk(analysis):

    if not analysis:
        return True

    if not analysis.get("available"):
        return True

    if not analysis.get("safe"):
        return True

    rug = analysis.get("rugcheck") or {}

    if not rug.get("available"):
        return True

    if rug.get("status") == "HIGH_RISK":
        return True

    return False


# ============================================================
# FINE PARTE 4/10
# ============================================================
# ============================================================
# PARTE 5/10 — COMMUNITY, SENTIMENT E WHALE
# ============================================================

LUNARCRUSH_API_KEY = os.getenv(
    "LUNARCRUSH_API_KEY", ""
).strip()

LUNARCRUSH_API_URL = (
    "https://lunarcrush.com/api4/public"
)

# ------------------------------------------------------------
# DATI SOCIAL
# ------------------------------------------------------------

def fetch_social_data(symbol):

    if not LUNARCRUSH_API_KEY:
        return {
            "available": False,
            "sentiment": None,
            "social_volume": None,
            "interactions": None,
            "galaxy_score": None,
            "reason": "API_KEY_NOT_CONFIGURED"
        }

    # L'endpoint e i campi dipendono dal piano
    # e dalla versione API disponibili.
    # Non vengono inventati valori se la richiesta fallisce.

    try:

        response = HTTP.get(
            LUNARCRUSH_API_URL + "/coins/list/v1",
            headers={
                "Authorization": (
                    "Bearer " + LUNARCRUSH_API_KEY
                )
            },
            params={
                "symbol": symbol
            },
            timeout=HTTP_TIMEOUT
        )

        if response.status_code != 200:
            return {
                "available": False,
                "sentiment": None,
                "social_volume": None,
                "interactions": None,
                "galaxy_score": None,
                "reason": "API_ERROR"
            }

        data = response.json()

        items = data.get("data") or []

        if not items:
            return {
                "available": False,
                "sentiment": None,
                "social_volume": None,
                "interactions": None,
                "galaxy_score": None,
                "reason": "NO_DATA"
            }

        item = items[0]

        return {
            "available": True,
            "sentiment": safe_float(
                item.get("sentiment")
            ),
            "social_volume": safe_float(
                item.get("social_volume")
            ),
            "interactions": safe_float(
                item.get("interactions")
            ),
            "galaxy_score": safe_float(
                item.get("galaxy_score")
            ),
            "reason": None
        }

    except Exception:

        logger.exception(
            "Errore dati social LunarCrush"
        )

        return {
            "available": False,
            "sentiment": None,
            "social_volume": None,
            "interactions": None,
            "galaxy_score": None,
            "reason": "REQUEST_FAILED"
        }


# ------------------------------------------------------------
# VALUTAZIONE SOCIAL
# ------------------------------------------------------------

def analyze_community(symbol):

    social = fetch_social_data(symbol)

    if not social["available"]:
        return {
            "available": False,
            "score": None,
            "data": social
        }

    sentiment = safe_float(
        social.get("sentiment")
    )

    social_volume = safe_float(
        social.get("social_volume")
    )

    interactions = safe_float(
        social.get("interactions")
    )

    galaxy = safe_float(
        social.get("galaxy_score")
    )

    score = 0

    score += clamp(
        sentiment,
        0,
        100
    ) * 0.35

    score += clamp(
        math.log10(max(social_volume, 1)) * 20,
        0,
        100
    ) * 0.20

    score += clamp(
        math.log10(max(interactions, 1)) * 20,
        0,
        100
    ) * 0.20

    score += clamp(
        galaxy,
        0,
        100
    ) * 0.25

    return {
        "available": True,
        "score": round(score, 2),
        "data": social
    }


# ------------------------------------------------------------
# ANALISI WHALE: ACCOUNT PIÙ GRANDI
# ------------------------------------------------------------

def analyze_whale_concentration(address):

    mint = get_token_mint_info(address)

    if not mint:
        return {
            "available": False,
            "whale_risk": None,
            "top_accounts": []
        }

    supply = safe_float(
        mint.get("supply")
    )

    if supply <= 0:
        return {
            "available": False,
            "whale_risk": None,
            "top_accounts": []
        }

    accounts = get_token_largest_accounts(
        address
    )

    if not accounts:
        return {
            "available": False,
            "whale_risk": None,
            "top_accounts": []
        }

    top_accounts = []

    for account in accounts[:10]:

        amount = safe_float(
            account.get("amount")
        )

        top_accounts.append({
            "address": account.get("address"),
            "amount": amount,
            "percentage": round(
                amount / supply * 100,
                4
            )
        })

    concentration = sum(
        item["percentage"]
        for item in top_accounts[:5]
    )

    if concentration >= 70:
        risk = "VERY_HIGH"

    elif concentration >= 50:
        risk = "HIGH"

    elif concentration >= 30:
        risk = "MEDIUM"

    else:
        risk = "LOW"

    return {
        "available": True,
        "whale_risk": risk,
        "top_accounts": top_accounts,
        "top5_concentration": round(
            concentration,
            2
        )
    }


# ------------------------------------------------------------
# MONITORAGGIO MOVIMENTI DEI GRANDI ACCOUNT
# ------------------------------------------------------------

def save_whale_snapshot(address, whale_data):

    if not whale_data.get("available"):
        return

    now = utc_now()

    with db_connection() as con:

        con.execute("""
            CREATE TABLE IF NOT EXISTS whale_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                token_address TEXT NOT NULL,
                wallet_address TEXT NOT NULL,
                amount REAL NOT NULL,
                percentage REAL NOT NULL,
                created TEXT NOT NULL
            )
        """)

        for wallet in whale_data["top_accounts"]:

            con.execute("""
                INSERT INTO whale_snapshots (
                    token_address,
                    wallet_address,
                    amount,
                    percentage,
                    created
                )
                VALUES (?, ?, ?, ?, ?)
            """, (
                address,
                wallet["address"],
                wallet["amount"],
                wallet["percentage"],
                now
            ))

        con.commit()


def detect_whale_changes(address):

    with db_connection() as con:

        rows = con.execute("""
            SELECT wallet_address, amount, percentage, created
            FROM whale_snapshots
            WHERE token_address = ?
            ORDER BY id DESC
        """, (
            address,
        )).fetchall()

    latest = {}
    previous = {}

    for row in rows:

        wallet = row["wallet_address"]

        if wallet not in latest:
            latest[wallet] = dict(row)

        elif wallet not in previous:
            previous[wallet] = dict(row)

    changes = []

    for wallet, current in latest.items():

        old = previous.get(wallet)

        if not old:
            continue

        old_amount = safe_float(
            old["amount"]
        )

        new_amount = safe_float(
            current["amount"]
        )

        if old_amount <= 0:
            continue

        change = percentage_change(
            old_amount,
            new_amount
        )

        if change <= -20:

            changes.append({
                "wallet": wallet,
                "change_percent": round(
                    change,
                    2
                ),
                "signal": "POSSIBLE_WHALE_EXIT"
            })

        elif change >= 20:

            changes.append({
                "wallet": wallet,
                "change_percent": round(
                    change,
                    2
                ),
                "signal": "POSSIBLE_WHALE_ACCUMULATION"
            })

    return changes


# ------------------------------------------------------------
# ANALISI COMPLETA COMMUNITY E WHALE
# ------------------------------------------------------------

def analyze_community_and_whales(token):

    address = token["address"]

    community = analyze_community(
        token["symbol"]
    )

    whales = analyze_whale_concentration(
        address
    )

    if whales["available"]:

        save_whale_snapshot(
            address,
            whales
        )

    whale_changes = detect_whale_changes(
        address
    )

    return {
        "community": community,
        "whales": whales,
        "whale_changes": whale_changes
    }


# ============================================================
# FINE PARTE 5/10
# ============================================================
# ============================================================
# PARTE 6/10 — PAPER TRADING E GESTIONE POSIZIONI
# ============================================================

# ------------------------------------------------------------
# CONFIGURAZIONE GESTIONE POSIZIONI
# ------------------------------------------------------------

MIN_POSITION_USD = float(
    os.getenv("MIN_POSITION_USD", "0.5")
)

MAX_POSITION_USD = float(
    os.getenv("MAX_POSITION_USD", "5")
)

EMERGENCY_DROP_PERCENT = float(
    os.getenv("EMERGENCY_DROP_PERCENT", "35")
)

MAX_POSITION_AGE_HOURS = float(
    os.getenv("MAX_POSITION_AGE_HOURS", "72")
)

# ------------------------------------------------------------
# LETTURA POSIZIONI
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
            address,
        )).fetchone()

        return dict(row) if row else None


def count_open_positions():

    with db_connection() as con:

        row = con.execute("""
            SELECT COUNT(*) AS total
            FROM positions
            WHERE status = 'OPEN'
        """).fetchone()

        return safe_int(row["total"])


# ------------------------------------------------------------
# CALCOLO DIMENSIONE POSIZIONE
# ------------------------------------------------------------

def calculate_position_size(score):

    balance = get_balance()

    if balance <= 0:
        return 0.0

    score = clamp(
        safe_float(score),
        0,
        100
    )

    # La dimensione aumenta gradualmente con la qualità
    # del segnale, senza superare i limiti configurati.

    confidence_factor = clamp(
        score / 100,
        0.25,
        1
    )

    percentage_amount = (
        balance * MAX_POSITION_PERCENT / 100
    )

    risk_amount = (
        balance * RISK_PER_TRADE_PERCENT / 100
    )

    amount = min(
        percentage_amount,
        risk_amount * confidence_factor,
        MAX_POSITION_USD,
        balance
    )

    if amount < MIN_POSITION_USD:
        return 0.0

    return round(amount, 8)


# ------------------------------------------------------------
# APERTURA POSIZIONE PAPER
# ------------------------------------------------------------

def paper_buy(token):

    if TRADING_MODE != "PAPER":
        return False

    if not token:
        return False

    address = token["address"]

    if get_position(address):
        return False

    if count_open_positions() >= MAX_OPEN_POSITIONS:
        logger.info("Limite posizioni raggiunto")
        return False

    score = safe_float(
        token.get("opportunity_score")
    )

    if score < MIN_OPPORTUNITY_SCORE:
        return False

    price = safe_float(
        token.get("price")
    )

    if price <= 0:
        return False

    amount = calculate_position_size(score)

    if amount <= 0:
        return False

    balance = get_balance()

    if amount > balance:
        return False

    execution_price = (
        price * (1 + PAPER_SLIPPAGE_RATE)
    )

    fee = amount * PAPER_FEE_RATE

    invested = amount

    quantity = (
        (amount - fee) / execution_price
    )

    if quantity <= 0:
        return False

    now = utc_now()

    try:

        with db_connection() as con:

            current = con.execute("""
                SELECT balance
                FROM account
                WHERE id = 1
            """).fetchone()

            if not current:
                return False

            current_balance = safe_float(
                current["balance"]
            )

            if current_balance < invested:
                return False

            con.execute("""
                UPDATE account
                SET balance = ?,
                    updated = ?
                WHERE id = 1
            """, (
                current_balance - invested,
                now
            ))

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
                token.get("symbol", "UNKNOWN"),
                token.get("name", "Unknown"),
                execution_price,
                quantity,
                invested,
                execution_price,
                now,
                100,
                execution_price,
                0
            ))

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
                VALUES (?, ?, 'BUY', ?, ?, ?, ?, ?, 0, ?, ?)
            """, (
                address,
                token.get("symbol", "UNKNOWN"),
                execution_price,
                quantity,
                invested,
                fee,
                PAPER_SLIPPAGE_RATE,
                "OPPORTUNITY_SCORE",
                now
            ))

            con.commit()

        logger.info(
            "PAPER BUY %s | Investiti: %.4f USD",
            token.get("symbol"),
            invested
        )

        return True

    except sqlite3.IntegrityError:

        logger.warning(
            "Posizione già esistente: %s",
            shorten_address(address)
        )

        return False

    except Exception:

        logger.exception("Errore paper_buy")

        return False


# ------------------------------------------------------------
# CALCOLO PROFITTO E PERDITA
# ------------------------------------------------------------

def calculate_position_pnl(position, price):

    quantity = safe_float(
        position.get("quantity")
    )

    invested = safe_float(
        position.get("invested")
    )

    price = safe_float(price)

    if quantity <= 0 or invested <= 0 or price <= 0:
        return {
            "pnl": 0,
            "pnl_percent": 0,
            "estimated_proceeds": 0
        }

    execution_price = (
        price * (1 - PAPER_SLIPPAGE_RATE)
    )

    gross_proceeds = (
        quantity * execution_price
    )

    fee = gross_proceeds * PAPER_FEE_RATE

    proceeds = gross_proceeds - fee

    pnl = proceeds - invested

    pnl_percent = (
        pnl / invested
    ) * 100

    return {
        "pnl": pnl,
        "pnl_percent": pnl_percent,
        "estimated_proceeds": proceeds
    }


# ------------------------------------------------------------
# VALUTAZIONE FORZA DELLA POSIZIONE
# ------------------------------------------------------------

def evaluate_position_strength(
    position,
    token,
    onchain=None,
    social=None
):

    price = safe_float(
        token.get("price")
    )

    entry = safe_float(
        position.get("entry")
    )

    highest = max(
        safe_float(position.get("highest")),
        price
    )

    if entry <= 0 or price <= 0:
        return {
            "score": 0,
            "signals": ["PREZZO NON VALIDO"],
            "exit": True,
            "reason": "INVALID_PRICE"
        }

    pnl = calculate_position_pnl(
        position,
        price
    )

    pnl_percent = pnl["pnl_percent"]

    signals = []

    weakness = 0

    # Momentum
    momentum = analyze_momentum(token)

    if momentum < 30:
        weakness += 25
        signals.append("MOMENTUM MOLTO DEBOLE")

    elif momentum < 45:
        weakness += 12
        signals.append("MOMENTUM IN CALO")

    # Attività acquisti/vendite
    buys = safe_float(
        token.get("buys_5m")
    )

    sells = safe_float(
        token.get("sells_5m")
    )

    if sells > buys * 2 and sells >= 5:
        weakness += 25
        signals.append("PRESSIONE DI VENDITA")

    elif sells > buys:
        weakness += 10
        signals.append("VENDITE SUPERIORI AGLI ACQUISTI")

    # Volume
    volume_score = analyze_volume(token)

    if volume_score < 20:
        weakness += 15
        signals.append("VOLUME INSUFFICIENTE")

    # Liquidità
    liquidity = safe_float(
        token.get("liquidity")
    )

    if liquidity < MIN_LIQUIDITY:
        weakness += 35
        signals.append("LIQUIDITÀ CRITICA")

    # Concentrazione whale
    if onchain:

        whales = onchain.get("whales") or {}

        if whales.get("available"):

            if whales.get("whale_risk") == "VERY_HIGH":
                weakness += 25
                signals.append(
                    "CONCENTRAZIONE WHALE MOLTO ELEVATA"
                )

            elif whales.get("whale_risk") == "HIGH":
                weakness += 15
                signals.append(
                    "CONCENTRAZIONE WHALE ELEVATA"
                )

        for change in onchain.get("whale_changes", []):

            if change.get("signal") == "POSSIBLE_WHALE_EXIT":

                weakness += 20

                signals.append(
                    "POSSIBILE USCITA DI UN GRANDE ACCOUNT"
                )

    # Community
    if social:

        community = social.get("community") or {}

        if community.get("available"):

            social_score = safe_float(
                community.get("score")
            )

            if social_score < 25:
                weakness += 10
                signals.append("SENTIMENT SOCIAL DEBOLE")

    # Perdita dal massimo
    drawdown = percentage_change(
        highest,
        price
    )

    if drawdown <= -20:
        weakness += 30
        signals.append("FORTE RITRACCIAMENTO")

    elif drawdown <= -10:
        weakness += 15
        signals.append("RITRACCIAMENTO DAL MASSIMO")

    # Protezione di emergenza
    if pnl_percent <= -EMERGENCY_DROP_PERCENT:

        return {
            "score": 0,
            "signals": signals + [
                "PROTEZIONE DI EMERGENZA ATTIVATA"
            ],
            "exit": True,
            "reason": "EMERGENCY_PROTECTION",
            "pnl": pnl
        }

    # Valutazione complessiva
    strength = clamp(
        100 - weakness,
        0,
        100
    )

    should_exit = (
        weakness >= 65
        or (
            weakness >= 45
            and pnl_percent > 0
        )
    )

    return {
        "score": strength,
        "signals": signals,
        "exit": should_exit,
        "reason": (
            "LOSS_OF_STRENGTH"
            if should_exit
            else "HOLD"
        ),
        "pnl": pnl
    }


# ------------------------------------------------------------
# VENDITA COMPLETA PAPER
# ------------------------------------------------------------

def paper_sell(position, price, reason):

    if TRADING_MODE != "PAPER":
        return False

    address = position["address"]

    current = get_position(address)

    if not current:
        return False

    quantity = safe_float(
        current["quantity"]
    )

    invested = safe_float(
        current["invested"]
    )

    price = safe_float(price)

    if quantity <= 0 or invested <= 0 or price <= 0:
        return False

    execution_price = (
        price * (1 - PAPER_SLIPPAGE_RATE)
    )

    gross_proceeds = (
        quantity * execution_price
    )

    fee = gross_proceeds * PAPER_FEE_RATE

    proceeds = gross_proceeds - fee

    pnl = proceeds - invested

    now = utc_now()

    try:

        with db_connection() as con:

            # Rilettura per evitare di chiudere due volte.
            row = con.execute("""
                SELECT *
                FROM positions
                WHERE address = ?
                AND status = 'OPEN'
            """, (
                address,
            )).fetchone()

            if not row:
                return False

            con.execute("""
                UPDATE account
                SET balance = balance + ?,
                    updated = ?
                WHERE id = 1
            """, (
                proceeds,
                now
            ))

            con.execute("""
                UPDATE positions
                SET quantity = 0,
                    invested = 0,
                    remaining_percent = 0,
                    last_price = ?,
                    status = 'CLOSED'
                WHERE address = ?
            """, (
                price,
                address
            ))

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
                VALUES (?, ?, 'SELL', ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                address,
                current["symbol"],
                execution_price,
                quantity,
                proceeds,
                fee,
                PAPER_SLIPPAGE_RATE,
                pnl,
                reason,
                now
            ))

            con.commit()

        logger.info(
            "PAPER SELL %s | PNL %.4f USD | %.2f%%",
            current["symbol"],
            pnl,
            pnl / invested * 100
        )

        return True

    except Exception:

        logger.exception("Errore paper_sell")

        return False


# ------------------------------------------------------------
# AGGIORNAMENTO MASSIMO E ULTIMO PREZZO
# ------------------------------------------------------------

def update_position_market_data(position, price):

    address = position["address"]

    highest = max(
        safe_float(position["highest"]),
        safe_float(price)
    )

    with db_connection() as con:

        con.execute("""
            UPDATE positions
            SET highest = ?,
                last_price = ?
            WHERE address = ?
            AND status = 'OPEN'
        """, (
            highest,
            price,
            address
        ))

        con.commit()


# ------------------------------------------------------------
# GESTIONE DINAMICA DI UNA POSIZIONE
# ------------------------------------------------------------

def manage_position(position):

    address = position["address"]

    token = fetch_token_data(address)

    if not token:
        logger.warning(
            "Prezzo non disponibile per %s",
            shorten_address(address)
        )
        return False

    update_position_market_data(
        position,
        token["price"]
    )

    onchain = None
    social = None

    # Ricalcolo on-chain periodico.
    saved = get_saved_onchain_analysis(address)

    if saved:
        onchain = saved

    # Il controllo social non viene simulato.
    # Se non è disponibile, non influenza la decisione.

    evaluation = evaluate_position_strength(
        position,
        token,
        onchain,
        social
    )

    if evaluation["exit"]:

        return paper_sell(
            position,
            token["price"],
            evaluation["reason"]
        )

    logger.info(
        "HOLD %s | Forza %.1f/100 | PNL %.2f%%",
        position["symbol"],
        evaluation["score"],
        evaluation["pnl"]["pnl_percent"]
    )

    return False


# ------------------------------------------------------------
# GESTIONE DI TUTTE LE POSIZIONI
# ------------------------------------------------------------

def manage_all_positions():

    positions = get_open_positions()

    for position in positions:

        try:
            manage_position(position)

        except Exception:

            logger.exception(
                "Errore gestione posizione %s",
                position["symbol"]
            )


# ============================================================
# FINE PARTE 6/10
# ============================================================
# ============================================================
# PARTE 7/10 — SELEZIONE INTELLIGENTE E APPRENDIMENTO
# ============================================================

# ------------------------------------------------------------
# CONFIGURAZIONE
# ------------------------------------------------------------

MAX_CANDIDATES_PER_CYCLE = int(
    os.getenv("MAX_CANDIDATES_PER_CYCLE", "15")
)

MIN_VOLUME_LIQUIDITY_RATIO = float(
    os.getenv("MIN_VOLUME_LIQUIDITY_RATIO", "0.05")
)

MAX_TOKEN_AGE_HOURS = float(
    os.getenv("MAX_TOKEN_AGE_HOURS", "168")
)

MIN_BUY_SELL_RATIO = float(
    os.getenv("MIN_BUY_SELL_RATIO", "0.65")
)

MODEL_MIN_SAMPLES = int(
    os.getenv("MODEL_MIN_SAMPLES", "30")
)

# ------------------------------------------------------------
# CONTROLLO ETÀ TOKEN
# ------------------------------------------------------------

def token_age_hours(token):

    created = safe_int(
        token.get("pair_created_at")
    )

    if created <= 0:
        return None

    age_seconds = time.time() - created / 1000

    if age_seconds < 0:
        return None

    return age_seconds / 3600


# ------------------------------------------------------------
# CONTROLLO QUALITÀ MERCATO
# ------------------------------------------------------------

def advanced_market_filter(token):

    if not basic_market_filter(token):
        return False

    liquidity = safe_float(
        token.get("liquidity")
    )

    volume = safe_float(
        token.get("volume_24h")
    )

    buys = safe_float(
        token.get("buys_5m")
    )

    sells = safe_float(
        token.get("sells_5m")
    )

    if liquidity < MIN_LIQUIDITY:
        return False

    if volume / max(liquidity, 1) < MIN_VOLUME_LIQUIDITY_RATIO:
        return False

    if buys + sells > 0:

        buy_ratio = buys / (buys + sells)

        if buy_ratio < MIN_BUY_SELL_RATIO:
            return False

    age = token_age_hours(token)

    if age is not None and age > MAX_TOKEN_AGE_HOURS:
        return False

    return True


# ------------------------------------------------------------
# CONTROLLO DUPLICATI E POSIZIONI
# ------------------------------------------------------------

def candidate_is_eligible(token):

    address = token["address"]

    if get_position(address):
        return False

    if count_open_positions() >= MAX_OPEN_POSITIONS:
        return False

    return True


# ------------------------------------------------------------
# ANALISI COMPLETA TOKEN
# ------------------------------------------------------------

def perform_full_analysis(token):

    if not token:
        return None

    if not advanced_market_filter(token):
        return None

    # Analisi mercato
    market_score = calculate_opportunity_score(
        token
    )

    # Analisi sicurezza on-chain
    onchain = analyze_onchain_security(
        token["address"]
    )

    if not onchain:
        return None

    # Analisi whale
    whales = analyze_whale_concentration(
        token["address"]
    )

    if whales.get("available"):
        save_whale_snapshot(
            token["address"],
            whales
        )

    whale_changes = detect_whale_changes(
        token["address"]
    )

    onchain["whales"] = whales
    onchain["whale_changes"] = whale_changes

    save_onchain_analysis(
        token["address"],
        onchain
    )

    # Analisi community
    community = analyze_community(
        token["symbol"]
    )

    # --------------------------------------------------------
    # SCORE FINALE
    # --------------------------------------------------------

    final_score = market_score

    # La sicurezza è un requisito di ammissione,
    # non un bonus che può compensare un rischio grave.
    if has_blocking_onchain_risk(onchain):
        return None

    safety_score = safe_float(
        onchain.get("score")
    )

    if safety_score < MIN_SAFETY_SCORE:
        return None

    # Il sentiment pesa soltanto se i dati sono disponibili.
    if community.get("available"):

        social_score = safe_float(
            community.get("score")
        )

        final_score = (
            market_score * 0.85
            + social_score * 0.15
        )

    # Penalizzazione whale
    whale_risk = whales.get("whale_risk")

    if whale_risk == "VERY_HIGH":
        final_score -= 20

    elif whale_risk == "HIGH":
        final_score -= 10

    # Penalizzazione possibile uscita whale
    for change in whale_changes:

        if change.get("signal") == "POSSIBLE_WHALE_EXIT":
            final_score -= 8

    final_score = clamp(
        final_score,
        0,
        100
    )

    token["opportunity_score"] = round(
        final_score,
        2
    )

    token["safety_score"] = safety_score

    token["onchain_analysis"] = onchain

    token["community_analysis"] = community

    token["whale_analysis"] = whales

    token["classification"] = classify_opportunity(
        final_score
    )

    save_candidate(token)

    save_snapshot(token)

    return token


# ------------------------------------------------------------
# REGISTRAZIONE SEGNALI
# ------------------------------------------------------------

def save_signal(token):

    with db_connection() as con:

        con.execute("""
            INSERT INTO signal_history (
                address,
                opportunity_score,
                safety_score,
                early_score,
                predicted_direction,
                actual_change,
                outcome,
                created
            )
            VALUES (?, ?, ?, ?, ?, NULL, 'PENDING', ?)
        """, (
            token["address"],
            safe_float(
                token.get("opportunity_score")
            ),
            safe_float(
                token.get("safety_score")
            ),
            analyze_early_stage(token),
            "BULLISH",
            utc_now()
        ))

        con.commit()


# ------------------------------------------------------------
# SELEZIONE CANDIDATI
# ------------------------------------------------------------

def select_best_candidates():

    logger.info(
        "Avvio selezione intelligente candidati"
    )

    raw_candidates = scan_market()

    analyzed = []

    for token in raw_candidates:

        try:

            if not candidate_is_eligible(token):
                continue

            result = perform_full_analysis(
                token
            )

            if not result:
                continue

            if (
                result["opportunity_score"]
                < MIN_OPPORTUNITY_SCORE
            ):
                continue

            save_signal(result)

            analyzed.append(result)

        except Exception:

            logger.exception(
                "Errore analisi candidato %s",
                token.get("symbol", "UNKNOWN")
            )

    analyzed.sort(
        key=lambda item: (
            item["opportunity_score"],
            item["safety_score"],
            item["volume_24h"]
        ),
        reverse=True
    )

    selected = analyzed[
        :MAX_CANDIDATES_PER_CYCLE
    ]

    logger.info(
        "Selezionati %s candidati su %s analizzati",
        len(selected),
        len(analyzed)
    )

    return selected


# ------------------------------------------------------------
# APERTURA MIGLIORI OPPORTUNITÀ
# ------------------------------------------------------------

def open_best_opportunities():

    if count_open_positions() >= MAX_OPEN_POSITIONS:
        return 0

    candidates = select_best_candidates()

    opened = 0

    for token in candidates:

        if opened >= MAX_BUYS_PER_SCAN:
            break

        if count_open_positions() >= MAX_OPEN_POSITIONS:
            break

        try:

            if paper_buy(token):
                opened += 1

        except Exception:

            logger.exception(
                "Errore apertura %s",
                token["symbol"]
            )

    return opened


# ------------------------------------------------------------
# VALUTAZIONE RISULTATI DEI SEGNALI
# ------------------------------------------------------------

def evaluate_pending_signals():

    with db_connection() as con:

        rows = con.execute("""
            SELECT *
            FROM signal_history
            WHERE outcome = 'PENDING'
            AND created <= ?
            ORDER BY id ASC
            LIMIT 200
        """, (
            (
                datetime.now(timezone.utc)
                - timedelta(hours=1)
            ).isoformat(),
        )).fetchall()

    evaluated = 0

    for row in rows:

        address = row["address"]

        token = fetch_token_data(address)

        if not token:
            continue

        original_price = None

        with db_connection() as con:

            snapshot = con.execute("""
                SELECT price
                FROM snapshots
                WHERE address = ?
                AND created >= ?
                ORDER BY id ASC
                LIMIT 1
            """, (
                address,
                row["created"]
            )).fetchone()

        if snapshot:
            original_price = safe_float(
                snapshot["price"]
            )

        if not original_price or original_price <= 0:
            continue

        change = percentage_change(
            original_price,
            token["price"]
        )

        if change >= 10:
            outcome = "POSITIVE"

        elif change <= -10:
            outcome = "NEGATIVE"

        else:
            outcome = "NEUTRAL"

        now = utc_now()

        with db_connection() as con:

            con.execute("""
                UPDATE signal_history
                SET actual_change = ?,
                    outcome = ?,
                    evaluated = ?
                WHERE id = ?
                AND outcome = 'PENDING'
            """, (
                change,
                outcome,
                now,
                row["id"]
            ))

            con.commit()

        evaluated += 1

    return evaluated


# ------------------------------------------------------------
# STATISTICHE DEI SEGNALI
# ------------------------------------------------------------

def get_signal_statistics():

    with db_connection() as con:

        rows = con.execute("""
            SELECT outcome, COUNT(*) AS total
            FROM signal_history
            WHERE outcome != 'PENDING'
            GROUP BY outcome
        """).fetchall()

    stats = {
        "POSITIVE": 0,
        "NEGATIVE": 0,
        "NEUTRAL": 0
    }

    for row in rows:

        stats[row["outcome"]] = safe_int(
            row["total"]
        )

    total = sum(stats.values())

    accuracy = 0

    if total > 0:

        accuracy = (
            stats["POSITIVE"] / total
        ) * 100

    return {
        "total": total,
        "positive": stats["POSITIVE"],
        "negative": stats["NEGATIVE"],
        "neutral": stats["NEUTRAL"],
        "accuracy": round(accuracy, 2)
    }


# ------------------------------------------------------------
# PREPARAZIONE DATI PER APPRENDIMENTO
# ------------------------------------------------------------

def save_model_example(token):

    features = {
        "momentum": analyze_momentum(token),
        "volume": analyze_volume(token),
        "liquidity": analyze_liquidity(token),
        "activity": analyze_activity(token),
        "narrative": analyze_narrative(token),
        "popularity": analyze_popularity(token),
        "early": analyze_early_stage(token)
    }

    with db_connection() as con:

        con.execute("""
            INSERT INTO model_labels (
                address,
                features,
                entry_price,
                future_price,
                target,
                created,
                evaluated
            )
            VALUES (?, ?, ?, NULL, NULL, ?, NULL)
        """, (
            token["address"],
            safe_json(features),
            token["price"],
            utc_now()
        ))

        con.commit()


# ------------------------------------------------------------
# APPRENDIMENTO STATISTICO
# ------------------------------------------------------------

def get_learning_summary():

    with db_connection() as con:

        rows = con.execute("""
            SELECT
                opportunity_score,
                actual_change,
                outcome
            FROM signal_history
            WHERE outcome != 'PENDING'
        """).fetchall()

    if not rows:
        return {
            "samples": 0,
            "average_change": 0,
            "positive_rate": 0
        }

    changes = [
        safe_float(row["actual_change"])
        for row in rows
        if row["actual_change"] is not None
    ]

    positive = sum(
        1
        for row in rows
        if row["outcome"] == "POSITIVE"
    )

    return {
        "samples": len(rows),
        "average_change": round(
            statistics.mean(changes), 2
        ) if changes else 0,
        "positive_rate": round(
            positive / len(rows) * 100, 2
        )
    }


# ============================================================
# FINE PARTE 7/10
# ============================================================

# ============================================================
# PARTE 8/10 — FEDE AI PROFITS
# PUBBLICAZIONE AUTOMATICA E SCREENSHOT AXIOM
# ============================================================

import tempfile

# ------------------------------------------------------------
# CONFIGURAZIONE
# ------------------------------------------------------------

PROFITS_CHANNEL = os.getenv(
    "PROFITS_CHANNEL",
    "@FedeAIProfits"
).strip()

MIN_CHANNEL_ROI = 100.0

AXIOM_CHART_URL_TEMPLATE = os.getenv(
    "AXIOM_CHART_URL_TEMPLATE",
    ""
).strip()

AXIOM_SCREENSHOT_TIMEOUT = 45000


# ------------------------------------------------------------
# DATABASE PUBBLICAZIONI
# ------------------------------------------------------------

def init_channel_db():

    with db_connection() as con:

        con.execute("""
            CREATE TABLE IF NOT EXISTS published_trades (
                trade_id INTEGER PRIMARY KEY,
                address TEXT NOT NULL,
                roi REAL NOT NULL,
                published_at TEXT NOT NULL,
                message_id INTEGER
            )
        """)

        con.commit()


def was_trade_published(trade_id):

    with db_connection() as con:

        row = con.execute("""
            SELECT trade_id
            FROM published_trades
            WHERE trade_id = ?
        """, (trade_id,)).fetchone()

        return row is not None


def mark_trade_published(
    trade_id,
    address,
    roi,
    message_id=None
):

    with db_connection() as con:

        con.execute("""
            INSERT OR IGNORE INTO published_trades (
                trade_id,
                address,
                roi,
                published_at,
                message_id
            )
            VALUES (?, ?, ?, ?, ?)
        """, (
            trade_id,
            address,
            roi,
            utc_now(),
            message_id
        ))

        con.commit()


# ------------------------------------------------------------
# URL AXIOM
# ------------------------------------------------------------

def get_axiom_chart_url(address):

    if not AXIOM_CHART_URL_TEMPLATE:
        return None

    if "{address}" not in AXIOM_CHART_URL_TEMPLATE:
        return None

    url = AXIOM_CHART_URL_TEMPLATE.replace(
        "{address}",
        address
    )

    if not url.startswith("https://axiom.trade/"):
        return None

    return url


# ------------------------------------------------------------
# SCREENSHOT AXIOM
# ------------------------------------------------------------

def create_axiom_screenshot_sync(address):

    url = get_axiom_chart_url(address)

    if not url:
        logger.warning(
            "URL Axiom non configurato correttamente"
        )
        return None

    try:

        from playwright.sync_api import sync_playwright

    except ImportError:

        logger.error(
            "Playwright non installato"
        )

        return None

    output_path = os.path.join(
        tempfile.gettempdir(),
        "fede_axiom_" + address + ".png"
    )

    try:

        with sync_playwright() as playwright:

            browser = playwright.chromium.launch(
                headless=True,
                args=[
                    "--no-sandbox",
                    "--disable-dev-shm-usage"
                ]
            )

            page = browser.new_page(
                viewport={
                    "width": 1440,
                    "height": 1000
                }
            )

            response = page.goto(
                url,
                wait_until="domcontentloaded",
                timeout=AXIOM_SCREENSHOT_TIMEOUT
            )

            if response and response.status >= 400:

                browser.close()
                return None

            page.wait_for_timeout(8000)

            page.screenshot(
                path=output_path,
                full_page=True
            )

            browser.close()

        if not os.path.exists(output_path):
            return None

        if os.path.getsize(output_path) < 10000:
            return None

        return output_path

    except Exception:

        logger.exception(
            "Errore screenshot Axiom"
        )

        return None


async def create_axiom_screenshot(address):

    return await asyncio.to_thread(
        create_axiom_screenshot_sync,
        address
    )


# ------------------------------------------------------------
# DURATA TRADE
# ------------------------------------------------------------

def calculate_trade_duration(opened, closed):

    try:

        start = datetime.fromisoformat(
            opened.replace("Z", "+00:00")
        )

        end = datetime.fromisoformat(
            closed.replace("Z", "+00:00")
        )

        seconds = max(
            0,
            int((end - start).total_seconds())
        )

        days, remainder = divmod(
            seconds,
            86400
        )

        hours, remainder = divmod(
            remainder,
            3600
        )

        minutes, _ = divmod(
            remainder,
            60
        )

        if days:
            return f"{days}g {hours}h"

        if hours:
            return f"{hours}h {minutes}m"

        return f"{minutes}m"

    except Exception:

        return "N/D"


# ------------------------------------------------------------
# RECUPERO OPERAZIONI CHIUSE
# ------------------------------------------------------------

def get_closed_trades_for_channel():

    with db_connection() as con:

        rows = con.execute("""
            SELECT
                t.id AS trade_id,
                t.address,
                t.symbol,
                t.price,
                t.value,
                t.pnl,
                t.created,
                p.entry,
                p.opened,
                p.status,
                p.invested
            FROM trades t

            INNER JOIN positions p
                ON p.address = t.address

            WHERE t.side = 'SELL'
              AND p.status = 'CLOSED'

            ORDER BY t.id ASC
        """).fetchall()

        return [
            dict(row)
            for row in rows
        ]


# ------------------------------------------------------------
# CALCOLO ROI NETTO
# ------------------------------------------------------------

def calculate_closed_trade_roi(trade):

    invested = safe_float(
        trade.get("invested")
    )

    pnl = safe_float(
        trade.get("pnl")
    )

    if invested <= 0:
        return None

    return (
        pnl / invested
    ) * 100


# ------------------------------------------------------------
# TESTO PUBBLICAZIONE
# ------------------------------------------------------------

def format_profit_post(
    trade,
    roi,
    duration
):

    symbol = html.escape(
        str(trade.get("symbol") or "UNKNOWN")
    )

    address = trade["address"]

    entry = safe_float(
        trade.get("entry")
    )

    exit_price = safe_float(
        trade.get("price")
    )

    pnl = safe_float(
        trade.get("pnl")
    )

    token_url = (
        "https://dexscreener.com/solana/"
        + address
    )

    return (
        "💎 <b>FEDE AI PROFITS</b>\n\n"

        "🚀 <b>OPERAZIONE CHIUSA IN PROFITTO</b>\n\n"

        f"🪙 Token: <b>{symbol}</b>\n"

        f"📈 ROI netto: <b>+{roi:.2f}%</b>\n"

        f"💰 PNL netto: <b>+${pnl:.4f}</b>\n\n"

        f"🟢 Entrata: <code>${entry:.10f}</code>\n"

        f"🔴 Uscita: <code>${exit_price:.10f}</code>\n"

        f"⏱ Durata: <b>{duration}</b>\n\n"

        f"🔗 <a href=\"{token_url}\">Apri token</a>\n\n"

        "🤖 <i>FEDE AI — Paper Trading</i>"
    )


# ------------------------------------------------------------
# PUBBLICAZIONE AUTOMATICA
# ------------------------------------------------------------

async def publish_eligible_closed_trades(bot):

    init_channel_db()

    trades = get_closed_trades_for_channel()

    published = 0

    for trade in trades:

        trade_id = safe_int(
            trade["trade_id"]
        )

        if was_trade_published(trade_id):
            continue

        roi = calculate_closed_trade_roi(
            trade
        )

        if roi is None:
            continue

        if roi < MIN_CHANNEL_ROI:
            continue

        if safe_float(trade.get("pnl")) <= 0:
            continue

        address = trade["address"]

        if not valid_solana_address(address):
            continue

        screenshot = await create_axiom_screenshot(
            address
        )

        if not screenshot:
            logger.warning(
                "Trade non pubblicato: screenshot Axiom assente"
            )
            continue

        duration = calculate_trade_duration(
            trade["opened"],
            trade["created"]
        )

        message = format_profit_post(
            trade,
            roi,
            duration
        )

        try:

            with open(screenshot, "rb") as photo:

                sent = await bot.send_photo(
                    chat_id=PROFITS_CHANNEL,
                    photo=photo,
                    caption=message,
                    parse_mode="HTML"
                )

            mark_trade_published(
                trade_id,
                address,
                roi,
                sent.message_id
            )

            published += 1

            logger.info(
                "Trade %s pubblicato su %s",
                trade_id,
                PROFITS_CHANNEL
            )

        except Exception:

            logger.exception(
                "Errore pubblicazione trade %s",
                trade_id
            )

        finally:

            try:

                if os.path.exists(screenshot):
                    os.remove(screenshot)

            except OSError:
                pass

    return published


# ============================================================
# FINE PARTE 8/10
# ============================================================

# ============================================================
# PARTE 9/10 — COMANDI TELEGRAM
# ============================================================

from telegram import (
    Update,
    InlineKeyboardMarkup,
    InlineKeyboardButton
)

from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes
)


# ------------------------------------------------------------
# CONTROLLO AMMINISTRATORE
# ------------------------------------------------------------

def is_admin(user_id):

    configured_admin = os.getenv(
        "ADMIN_USER_ID",
        ""
    ).strip()

    if not configured_admin:
        return False

    return str(user_id) == configured_admin


async def admin_required(update):

    user = update.effective_user

    if not user or not is_admin(user.id):

        await update.effective_message.reply_text(
            "⛔ Comando riservato all'amministratore."
        )

        return False

    return True


# ------------------------------------------------------------
# START
# ------------------------------------------------------------

async def start_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    keyboard = [
        [
            InlineKeyboardButton(
                "📊 Stato bot",
                callback_data="status"
            ),
            InlineKeyboardButton(
                "💰 Saldo",
                callback_data="balance"
            )
        ],
        [
            InlineKeyboardButton(
                "📈 Posizioni",
                callback_data="positions"
            ),
            InlineKeyboardButton(
                "📊 Statistiche",
                callback_data="stats"
            )
        ]
    ]

    await update.message.reply_text(
        "💎 <b>FEDE AI TRADING BOT</b>\n\n"
        "Benvenuto nel pannello di controllo.\n\n"
        "🤖 Sistema: Paper Trading\n"
        "🛡️ Controlli di sicurezza attivi\n"
        "📊 Analisi automatica del mercato\n\n"
        "Usa i comandi per controllare il bot.",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )


# ------------------------------------------------------------
# STATUS
# ------------------------------------------------------------

async def status_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    if not await admin_required(update):
        return

    balance = get_balance()

    positions = count_open_positions()

    message = (
        "🤖 <b>FEDE AI TRADING BOT</b>\n\n"
        "🟢 Stato: operativo\n"
        "🛡️ Modalità: PAPER TRADING\n"
        f"💰 Saldo: ${balance:.4f}\n"
        f"📊 Posizioni aperte: {positions}/{MAX_OPEN_POSITIONS}\n"
        f"🔎 Intervallo scansione: {SCAN_INTERVAL}s\n"
    )

    await update.message.reply_text(
        message,
        parse_mode="HTML"
    )


# ------------------------------------------------------------
# BALANCE
# ------------------------------------------------------------

async def balance_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    if not await admin_required(update):
        return

    balance = get_balance()

    await update.message.reply_text(
        "💰 <b>SALDO PAPER TRADING</b>\n\n"
        f"Disponibile: <b>${balance:.4f}</b>",
        parse_mode="HTML"
    )


# ------------------------------------------------------------
# POSITIONS
# ------------------------------------------------------------

async def positions_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    if not await admin_required(update):
        return

    positions = get_open_positions()

    if not positions:

        await update.message.reply_text(
            "📭 Nessuna posizione aperta."
        )

        return

    lines = [
        "📊 <b>POSIZIONI APERTE</b>\n"
    ]

    for position in positions:

        symbol = html.escape(
            str(position["symbol"] or "UNKNOWN")
        )

        entry = safe_float(
            position["entry"]
        )

        invested = safe_float(
            position["invested"]
        )

        address = position["address"]

        lines.append(
            f"🪙 <b>{symbol}</b>\n"
            f"💵 Entrata: ${entry:.10f}\n"
            f"💰 Investito: ${invested:.4f}\n"
            f"🔗 <code>{address}</code>\n"
        )

    await update.message.reply_text(
        "\n".join(lines),
        parse_mode="HTML"
    )


# ------------------------------------------------------------
# STATISTICS
# ------------------------------------------------------------

async def stats_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    if not await admin_required(update):
        return

    stats = get_signal_statistics()

    learning = get_learning_summary()

    message = (
        "📊 <b>STATISTICHE FEDE AI</b>\n\n"
        f"📡 Segnali analizzati: {stats}\n\n"
        "🧠 <b>APPRENDIMENTO</b>\n"
        f"{learning}\n"
    )

    await update.message.reply_text(
        message,
        parse_mode="HTML"
    )


# ------------------------------------------------------------
# SCAN MANUALE
# ------------------------------------------------------------

async def scan_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    if not await admin_required(update):
        return

    await update.message.reply_text(
        "🔎 Avvio scansione del mercato..."
    )

    try:

        result = await asyncio.to_thread(
            select_best_candidates
        )

        await update.message.reply_text(
            "✅ Scansione completata.\n\n"
            f"Risultato: {safe_int(result)}"
        )

    except Exception:

        logger.exception(
            "Errore scansione manuale"
        )

        await update.message.reply_text(
            "❌ Errore durante la scansione."
        )


# ------------------------------------------------------------
# HELP
# ------------------------------------------------------------

async def help_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    message = (
        "💎 <b>FEDE AI — COMANDI</b>\n\n"
        "/start — Pannello principale\n"
        "/status — Stato del bot\n"
        "/balance — Saldo disponibile\n"
        "/positions — Posizioni aperte\n"
        "/stats — Statistiche\n"
        "/scan — Scansione manuale\n"
        "/help — Aiuto\n"
    )

    await update.message.reply_text(
        message,
        parse_mode="HTML"
    )


# ------------------------------------------------------------
# PHANTOM
# ------------------------------------------------------------

async def phantom_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    if not await admin_required(update):
        return

    phantom_url = os.getenv(
        "PHANTOM_CONNECT_URL",
        ""
    ).strip()

    if not phantom_url:

        await update.message.reply_text(
            "👻 Connessione Phantom non ancora configurata.\n\n"
            "Il collegamento del wallet non è attivo."
        )

        return

    keyboard = [[
        InlineKeyboardButton(
            "👻 Collega Phantom",
            url=phantom_url
        )
    ]]

    await update.message.reply_text(
        "👻 <b>CONNESSIONE PHANTOM</b>\n\n"
        "Apri il collegamento per procedere.",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )


# ------------------------------------------------------------
# CALLBACK PULSANTI
# ------------------------------------------------------------

from telegram.ext import CallbackQueryHandler


async def button_callback(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    query = update.callback_query

    await query.answer()

    if not is_admin(query.from_user.id):

        await query.edit_message_text(
            "⛔ Accesso riservato."
        )

        return

    if query.data == "status":

        await query.edit_message_text(
            "🤖 FEDE AI\n\n"
            f"Saldo: ${get_balance():.4f}\n"
            f"Posizioni: {count_open_positions()}/{MAX_OPEN_POSITIONS}"
        )

    elif query.data == "balance":

        await query.edit_message_text(
            f"💰 Saldo: ${get_balance():.4f}"
        )

    elif query.data == "positions":

        positions = get_open_positions()

        await query.edit_message_text(
            f"📊 Posizioni aperte: {len(positions)}"
        )

    elif query.data == "stats":

        await query.edit_message_text(
            "📊 Statistiche disponibili con /stats"
        )


# ------------------------------------------------------------
# REGISTRAZIONE COMANDI
# ------------------------------------------------------------

def register_telegram_handlers(application):

    application.add_handler(
        CommandHandler("start", start_command)
    )

    application.add_handler(
        CommandHandler("status", status_command)
    )

    application.add_handler(
        CommandHandler("balance", balance_command)
    )

    application.add_handler(
        CommandHandler("positions", positions_command)
    )

    application.add_handler(
        CommandHandler("stats", stats_command)
    )

    application.add_handler(
        CommandHandler("scan", scan_command)
    )

    application.add_handler(
        CommandHandler("help", help_command)
    )

    application.add_handler(
        CommandHandler("phantom", phantom_command)
    )

    application.add_handler(
        CallbackQueryHandler(button_callback)
    )


# ============================================================
# FINE PARTE 9/10
# ============================================================

# ============================================================
# PARTE 10/10 — AVVIO E MOTORE PRINCIPALE
# ============================================================

# ------------------------------------------------------------
# CONFIGURAZIONE CICLO
# ------------------------------------------------------------

BOT_LOOP_INTERVAL = SCAN_INTERVAL

POSITION_CHECK_INTERVAL = 30

PUBLISH_CHECK_INTERVAL = 60


# ------------------------------------------------------------
# STATO CICLO
# ------------------------------------------------------------

bot_running = True

last_scan_time = 0

last_position_check = 0

last_publish_check = 0


# ------------------------------------------------------------
# CICLO PRINCIPALE
# ------------------------------------------------------------

async def trading_engine(application):

    global last_scan_time
    global last_position_check
    global last_publish_check

    logger.info(
        "FEDE AI TRADING ENGINE AVVIATO"
    )

    while bot_running:

        now = time.time()

        # --------------------------------------------
        # GESTIONE POSIZIONI
        # --------------------------------------------

        if (
            now - last_position_check
            >= POSITION_CHECK_INTERVAL
        ):

            try:

                await asyncio.to_thread(
                    manage_all_positions
                )

                last_position_check = now

            except Exception:

                logger.exception(
                    "Errore gestione posizioni"
                )

        # --------------------------------------------
        # SCANSIONE MERCATO
        # --------------------------------------------

        if (
            now - last_scan_time
            >= BOT_LOOP_INTERVAL
        ):

            try:

                logger.info(
                    "Avvio scansione mercato"
                )

                await asyncio.to_thread(
                    select_best_candidates
                )

                await asyncio.to_thread(
                    open_best_opportunities
                )

                await asyncio.to_thread(
                    evaluate_pending_signals
                )

                last_scan_time = now

            except Exception:

                logger.exception(
                    "Errore scansione mercato"
                )

        # --------------------------------------------
        # PUBBLICAZIONE PROFITTI
        # --------------------------------------------

        if (
            now - last_publish_check
            >= PUBLISH_CHECK_INTERVAL
        ):

            try:

                await publish_eligible_closed_trades(
                    application.bot
                )

                last_publish_check = now

            except Exception:

                logger.exception(
                    "Errore pubblicazione profitti"
                )

        await asyncio.sleep(5)


# ------------------------------------------------------------
# AVVIO POST-INIT
# ------------------------------------------------------------

async def post_init(application):

    logger.info(
        "Inizializzazione FEDE AI"
    )

    await asyncio.to_thread(
        ensure_directories
    )

    await asyncio.to_thread(
        init_db
    )

    await asyncio.to_thread(
        init_channel_db
    )

    logger.info(
        "Database inizializzato"
    )

    asyncio.create_task(
        trading_engine(application)
    )

    logger.info(
        "Motore automatico avviato"
    )


# ------------------------------------------------------------
# CHIUSURA
# ------------------------------------------------------------

async def post_shutdown(application):

    global bot_running

    bot_running = False

    logger.info(
        "FEDE AI TRADING BOT ARRESTATO"
    )


# ------------------------------------------------------------
# FUNZIONE MAIN
# ------------------------------------------------------------

def main():

    if not BOT_TOKEN:

        raise RuntimeError(
            "BOT_TOKEN non configurato"
        )

    if TRADING_MODE != "PAPER":

        raise RuntimeError(
            "Modalità non autorizzata: "
            "questo bot supporta soltanto PAPER"
        )

    ensure_directories()

    init_db()

    init_channel_db()

    application = (
        Application.builder()
        .token(BOT_TOKEN)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )

    register_telegram_handlers(
        application
    )

    logger.info(
        "FEDE AI TRADING BOT IN AVVIO"
    )

    application.run_polling(
        drop_pending_updates=True
    )


# ------------------------------------------------------------
# ENTRY POINT
# ------------------------------------------------------------

if __name__ == "__main__":

    try:

        main()

    except KeyboardInterrupt:

        logger.info(
            "Arresto manuale FEDE AI"
        )

    except Exception:

        logger.exception(
            "Errore fatale FEDE AI"
        )

        raise


# ============================================================
# FINE PARTE 10/10
# ============================================================
