# ============================================================
# FEDE AI — SOLANA INTELLIGENCE & PAPER TRADING BOT
# VERSIONE 5.0 — MASTER EDITION (ADAPTIVE AI + AXIOM CHARTS)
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
import tempfile
import requests

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Dict, List

from telegram import (
    Update,
    InputMediaPhoto,
    InlineKeyboardMarkup,
    InlineKeyboardButton
)
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    ContextTypes
)

# ------------------------------------------------------------
# 1. CONFIGURAZIONE GENERALE & PARAMETRI CALIBRATI
# ------------------------------------------------------------

BOT_NAME = "FEDE AI"
BOT_VERSION = "5.0-MASTER"

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_USER_ID = int(os.getenv("ADMIN_USER_ID", "0") or 0)
PROFITS_CHANNEL = os.getenv("PROFITS_CHANNEL", "").strip()

SOLANA_RPC_URL = os.getenv("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com").strip()
RUGCHECK_API_KEY = os.getenv("RUGCHECK_API_KEY", "").strip()

DATABASE_PATH = os.getenv("DATABASE_PATH", "data/fede_ai.sqlite3")
MODEL_PATH = os.getenv("MODEL_PATH", "data/fede_ai_model.joblib")

TRADING_MODE = os.getenv("TRADING_MODE", "PAPER").upper()
if TRADING_MODE != "PAPER":
    raise RuntimeError("FEDE AI supporta esclusivamente TRADING_MODE=PAPER")

# Tempistiche
SCAN_INTERVAL = int(os.getenv("SCAN_INTERVAL", "45"))
POSITION_CHECK_INTERVAL = int(os.getenv("POSITION_CHECK_INTERVAL", "20"))

# Capitale & Risk Management
STARTING_BALANCE = float(os.getenv("STARTING_BALANCE", "10.0"))
MAX_OPEN_POSITIONS = int(os.getenv("MAX_OPEN_POSITIONS", "8"))
MAX_BUYS_PER_SCAN = int(os.getenv("MAX_BUYS_PER_SCAN", "2"))

MAX_POSITION_PERCENT = float(os.getenv("MAX_POSITION_PERCENT", "18.0"))
RISK_PER_TRADE_PERCENT = float(os.getenv("RISK_PER_TRADE_PERCENT", "15.0"))
MIN_POSITION_USD = float(os.getenv("MIN_POSITION_USD", "0.50"))
MAX_POSITION_USD = float(os.getenv("MAX_POSITION_USD", "10.0"))

# Filtri di Mercato
MIN_LIQUIDITY = float(os.getenv("MIN_LIQUIDITY", "1500.0"))
MAX_MARKET_CAP = float(os.getenv("MAX_MARKET_CAP", "25000000.0"))
MIN_VOLUME_LIQUIDITY_RATIO = float(os.getenv("MIN_VOLUME_LIQUIDITY_RATIO", "0.02"))
MAX_TOKEN_AGE_HOURS = float(os.getenv("MAX_TOKEN_AGE_HOURS", "240.0"))
MIN_BUY_SELL_RATIO = float(os.getenv("MIN_BUY_SELL_RATIO", "0.48"))

MIN_OPPORTUNITY_SCORE = float(os.getenv("MIN_OPPORTUNITY_SCORE", "42.0"))
MIN_SAFETY_SCORE = float(os.getenv("MIN_SAFETY_SCORE", "40.0"))

# Gestione Uscita & Trailing Take-Profit / Stop-Loss
STOP_LOSS_PERCENT = float(os.getenv("STOP_LOSS_PERCENT", "22.0"))
EMERGENCY_DROP_PERCENT = float(os.getenv("EMERGENCY_DROP_PERCENT", "32.0"))
TAKE_PROFIT_1_PERCENT = float(os.getenv("TAKE_PROFIT_1_PERCENT", "35.0"))
TRAILING_DROP_FROM_HIGH = float(os.getenv("TRAILING_DROP_FROM_HIGH", "14.0"))
MAX_POSITION_AGE_HOURS = float(os.getenv("MAX_POSITION_AGE_HOURS", "48.0"))

# Simulazione Costi Paper Trading
PAPER_FEE_RATE = float(os.getenv("PAPER_FEE_RATE", "0.0025"))
PAPER_SLIPPAGE_RATE = float(os.getenv("PAPER_SLIPPAGE_RATE", "0.008"))

# Axiom.trade Chart URL
AXIOM_CHART_URL_TEMPLATE = os.getenv(
    "AXIOM_CHART_URL_TEMPLATE",
    "https://axiom.trade/meme/{pair_address}"
).strip()
AXIOM_FALLBACK_URL_TEMPLATE = "https://axiom.trade/t/{address}"
AXIOM_SCREENSHOT_TIMEOUT = int(os.getenv("AXIOM_SCREENSHOT_TIMEOUT", "35000"))

MIN_CHANNEL_ROI = float(os.getenv("MIN_CHANNEL_ROI", "15.0"))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)
logger = logging.getLogger("FEDE_AI")

HTTP = requests.Session()
HTTP.headers.update({
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) FEDE-AI/5.0",
    "Accept": "application/json"
})
HTTP_TIMEOUT = 12


# ------------------------------------------------------------
# 2. FUNZIONI DI UTILITÀ
# ------------------------------------------------------------

def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def safe_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        result = float(value)
        return result if math.isfinite(result) else default
    except (TypeError, ValueError, OverflowError):
        return default


def safe_int(value: Any, default: int = 0) -> int:
    try:
        if value is None:
            return default
        return int(float(value))
    except (TypeError, ValueError, OverflowError):
        return default


def clamp(value: float, minimum: float, maximum: float) -> float:
    return max(minimum, min(maximum, value))


def percentage_change(old_value: float, new_value: float) -> float:
    old_v = safe_float(old_value)
    new_v = safe_float(new_value)
    if old_v <= 0:
        return 0.0
    return ((new_v - old_v) / old_v) * 100.0


def safe_json(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError):
        return "{}"


def valid_solana_address(address: Any) -> bool:
    if not isinstance(address, str):
        return False
    if not (32 <= len(address) <= 44):
        return False
    return bool(re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]+", address))


def ensure_directories():
    Path(DATABASE_PATH).parent.mkdir(parents=True, exist_ok=True)
    Path(MODEL_PATH).parent.mkdir(parents=True, exist_ok=True)


# ------------------------------------------------------------
# 3. DATABASE SQLITE
# ------------------------------------------------------------

def db_connection() -> sqlite3.Connection:
    ensure_directories()
    con = sqlite3.connect(DATABASE_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA busy_timeout=30000")
    return con


def _ensure_column(con: sqlite3.Connection, table: str, column: str, col_def: str):
    cols = [row["name"] for row in con.execute(f"PRAGMA table_info({table})").fetchall()]
    if column not in cols:
        con.execute(f"ALTER TABLE {table} ADD COLUMN {column} {col_def}")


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
            INSERT OR IGNORE INTO account (id, balance, initial_balance, updated)
            VALUES (1, ?, ?, ?)
        """, (STARTING_BALANCE, STARTING_BALANCE, utc_now()))

        con.execute("""
            CREATE TABLE IF NOT EXISTS candidates (
                address TEXT PRIMARY KEY,
                symbol TEXT,
                name TEXT,
                pair_address TEXT,
                dex_id TEXT,
                image_url TEXT,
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
        _ensure_column(con, "candidates", "image_url", "TEXT")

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
            CREATE INDEX IF NOT EXISTS idx_snapshots_address_created
            ON snapshots(address, created)
        """)

        con.execute("""
            CREATE TABLE IF NOT EXISTS positions (
                address TEXT PRIMARY KEY,
                symbol TEXT,
                name TEXT,
                pair_address TEXT,
                image_url TEXT,
                entry REAL NOT NULL,
                quantity REAL NOT NULL,
                invested REAL NOT NULL,
                highest REAL NOT NULL,
                opened TEXT NOT NULL,
                remaining_percent REAL DEFAULT 100,
                last_price REAL DEFAULT 0,
                stop_price REAL DEFAULT 0,
                tp1_taken INTEGER DEFAULT 0,
                status TEXT DEFAULT 'OPEN'
            )
        """)
        _ensure_column(con, "positions", "pair_address", "TEXT")
        _ensure_column(con, "positions", "image_url", "TEXT")
        _ensure_column(con, "positions", "tp1_taken", "INTEGER DEFAULT 0")

        con.execute("""
            CREATE TABLE IF NOT EXISTS trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                address TEXT NOT NULL,
                symbol TEXT,
                pair_address TEXT,
                image_url TEXT,
                side TEXT NOT NULL,
                price REAL NOT NULL,
                quantity REAL NOT NULL,
                value REAL NOT NULL,
                fee REAL DEFAULT 0,
                slippage REAL DEFAULT 0,
                pnl REAL DEFAULT 0,
                roi_percent REAL DEFAULT 0,
                reason TEXT,
                notified INTEGER DEFAULT 0,
                created TEXT NOT NULL
            )
        """)
        _ensure_column(con, "trades", "pair_address", "TEXT")
        _ensure_column(con, "trades", "image_url", "TEXT")
        _ensure_column(con, "trades", "roi_percent", "REAL DEFAULT 0")
        _ensure_column(con, "trades", "notified", "INTEGER DEFAULT 0")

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
            CREATE TABLE IF NOT EXISTS published_trades (
                trade_id INTEGER PRIMARY KEY,
                address TEXT NOT NULL,
                roi REAL NOT NULL,
                published_at TEXT NOT NULL,
                message_id INTEGER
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
            INSERT OR REPLACE INTO bot_state (key, value, updated)
            VALUES ('version', ?, ?)
        """, (BOT_VERSION, utc_now()))
        con.commit()
    logger.info("Database FEDE AI %s inizializzato con successo", BOT_VERSION)


def get_account() -> Optional[dict]:
    with db_connection() as con:
        row = con.execute("SELECT * FROM account WHERE id = 1").fetchone()
        return dict(row) if row else None


def get_balance() -> float:
    account = get_account()
    return safe_float(account["balance"]) if account else 0.0


# ------------------------------------------------------------
# 4. RACCOLTA TOKEN MULTI-FONTE
# ------------------------------------------------------------

DEXSCREENER_API = "https://api.dexscreener.com"
DEX_SEARCH_URL = f"{DEXSCREENER_API}/latest/dex/search"
DEX_TOKEN_URL = f"{DEXSCREENER_API}/latest/dex/tokens/"
DEX_LATEST_PROFILES_URL = f"{DEXSCREENER_API}/token-profiles/latest/v1"
DEX_LATEST_BOOSTS_URL = f"{DEXSCREENER_API}/token-boosts/latest/v1"
DEX_TOP_BOOSTS_URL = f"{DEXSCREENER_API}/token-boosts/top/v1"


def http_get_json(url: str, params: Optional[dict] = None, timeout: int = HTTP_TIMEOUT) -> Any:
    try:
        response = HTTP.get(url, params=params, timeout=timeout)
        response.raise_for_status()
        return response.json()
    except requests.RequestException as exc:
        logger.debug("Errore HTTP %s: %s", url, exc)
    except ValueError:
        logger.debug("Risposta JSON non valida da %s", url)
    return None


def extract_social_and_image(pair: dict) -> dict:
    info = pair.get("info") or {}
    image_url = str(info.get("imageUrl") or "").strip()
    websites = info.get("websites") or []
    socials = info.get("socials") or []

    website = websites[0].get("url", "") if websites and isinstance(websites[0], dict) else ""
    twitter = ""
    telegram = ""
    for s in socials:
        if not isinstance(s, dict):
            continue
        stype = str(s.get("type") or "").lower()
        surl = str(s.get("url") or "")
        if "twitter" in stype or "x.com" in surl:
            twitter = surl
        elif "telegram" in stype or "t.me" in surl:
            telegram = surl

    return {
        "image_url": image_url,
        "website": website,
        "twitter": twitter,
        "telegram": telegram
    }


def normalize_pair(pair: dict) -> Optional[dict]:
    if not isinstance(pair, dict) or pair.get("chainId") != "solana":
        return None

    base = pair.get("baseToken") or {}
    address = base.get("address", "")
    if not valid_solana_address(address):
        return None

    if address in {
        "So11111111111111111111111111111111111111112",
        "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
        "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"
    }:
        return None

    liquidity = safe_float((pair.get("liquidity") or {}).get("usd"))
    volume_data = pair.get("volume") or {}
    transactions = pair.get("txns") or {}
    price_change = pair.get("priceChange") or {}

    tx5 = transactions.get("m5") or {}
    tx1h = transactions.get("h1") or {}
    tx24 = transactions.get("h24") or {}

    price = safe_float(pair.get("priceUsd"))
    if price <= 0:
        return None

    fdv = safe_float(pair.get("fdv"))
    market_cap = safe_float(pair.get("marketCap")) or fdv
    meta = extract_social_and_image(pair)

    return {
        "address": address,
        "symbol": str(base.get("symbol") or "UNKNOWN"),
        "name": str(base.get("name") or "Unknown"),
        "pair_address": str(pair.get("pairAddress") or ""),
        "dex_id": str(pair.get("dexId") or ""),
        "image_url": meta["image_url"],
        "website": meta["website"],
        "twitter": meta["twitter"],
        "telegram": meta["telegram"],
        "price": price,
        "liquidity": liquidity,
        "market_cap": market_cap,
        "fdv": fdv,
        "volume_5m": safe_float(volume_data.get("m5")),
        "volume_1h": safe_float(volume_data.get("h1")),
        "volume_24h": safe_float(volume_data.get("h24")),
        "buys_5m": safe_int(tx5.get("buys")),
        "sells_5m": safe_int(tx5.get("sells")),
        "buys_1h": safe_int(tx1h.get("buys")),
        "sells_1h": safe_int(tx1h.get("sells")),
        "buys_24h": safe_int(tx24.get("buys")),
        "sells_24h": safe_int(tx24.get("sells")),
        "price_change_5m": safe_float(price_change.get("m5")),
        "price_change_1h": safe_float(price_change.get("h1")),
        "price_change_6h": safe_float(price_change.get("h6")),
        "price_change_24h": safe_float(price_change.get("h24")),
        "pair_created_at": safe_int(pair.get("pairCreatedAt")),
        "url": str(pair.get("url") or ""),
        "raw": pair
    }


def choose_best_pair(pairs: list) -> Optional[dict]:
    valid_pairs = [n for p in (pairs or []) if (n := normalize_pair(p)) is not None]
    if not valid_pairs:
        return None
    valid_pairs.sort(key=lambda item: (item["liquidity"], item["volume_24h"]), reverse=True)
    return valid_pairs[0]


def fetch_token_data(address: str) -> Optional[dict]:
    if not valid_solana_address(address):
        return None
    data = http_get_json(DEX_TOKEN_URL + address)
    if not data:
        return None
    return choose_best_pair(data.get("pairs") or [])


def fetch_trending_solana_addresses() -> List[str]:
    addresses = set()
    for endpoint in (DEX_LATEST_BOOSTS_URL, DEX_TOP_BOOSTS_URL, DEX_LATEST_PROFILES_URL):
        data = http_get_json(endpoint)
        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict) and item.get("chainId") == "solana":
                    addr = item.get("tokenAddress")
                    if valid_solana_address(addr):
                        addresses.add(addr)
        time.sleep(0.1)
    return list(addresses)[:30]


SEARCH_TERMS = [
    "pump", "sol", "meme", "ai", "agent", "pepe", "dog", "cat", "bonk", "trump", "elon"
]


def search_tokens() -> List[dict]:
    found: Dict[str, dict] = {}
    trending_addrs = fetch_trending_solana_addresses()
    if trending_addrs:
        batch_url = DEX_TOKEN_URL + ",".join(trending_addrs[:30])
        batch_data = http_get_json(batch_url)
        if batch_data and isinstance(batch_data.get("pairs"), list):
            grouped: Dict[str, list] = {}
            for p in batch_data["pairs"]:
                addr = (p.get("baseToken") or {}).get("address")
                if addr:
                    grouped.setdefault(addr, []).append(p)
            for addr, plist in grouped.items():
                best = choose_best_pair(plist)
                if best:
                    found[addr] = best

    for term in SEARCH_TERMS:
        data = http_get_json(DEX_SEARCH_URL, params={"q": term})
        if not data:
            continue
        for pair in (data.get("pairs") or []):
            normalized = normalize_pair(pair)
            if not normalized:
                continue
            addr = normalized["address"]
            if addr not in found or normalized["liquidity"] > found[addr]["liquidity"]:
                found[addr] = normalized
        time.sleep(0.12)

    return list(found.values())


def save_candidate(token: dict) -> bool:
    if not token:
        return False
    now = utc_now()
    with db_connection() as con:
        con.execute("""
            INSERT INTO candidates (
                address, symbol, name, pair_address, dex_id, image_url,
                price, liquidity, market_cap, fdv,
                volume_5m, volume_1h, volume_24h, buys_5m, sells_5m,
                opportunity_score, safety_score, first_seen, last_seen, raw_data
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(address) DO UPDATE SET
                symbol = excluded.symbol,
                name = excluded.name,
                pair_address = excluded.pair_address,
                dex_id = excluded.dex_id,
                image_url = CASE WHEN excluded.image_url != '' THEN excluded.image_url ELSE candidates.image_url END,
                price = excluded.price,
                liquidity = excluded.liquidity,
                market_cap = excluded.market_cap,
                fdv = excluded.fdv,
                volume_5m = excluded.volume_5m,
                volume_1h = excluded.volume_1h,
                volume_24h = excluded.volume_24h,
                buys_5m = excluded.buys_5m,
                sells_5m = excluded.sells_5m,
                opportunity_score = excluded.opportunity_score,
                safety_score = excluded.safety_score,
                last_seen = excluded.last_seen,
                raw_data = excluded.raw_data
        """, (
            token["address"], token["symbol"], token["name"],
            token["pair_address"], token["dex_id"], token.get("image_url", ""),
            token["price"], token["liquidity"], token["market_cap"], token["fdv"],
            token["volume_5m"], token["volume_1h"], token["volume_24h"],
            token["buys_5m"], token["sells_5m"],
            token.get("opportunity_score", 0), token.get("safety_score", 0),
            now, now, safe_json(token.get("raw", {}))
        ))
        con.commit()
    return True


def save_snapshot(token: dict):
    if not token:
        return
    with db_connection() as con:
        con.execute("""
            INSERT INTO snapshots (
                address, price, liquidity, market_cap,
                volume_5m, volume_1h, volume_24h, buys_5m, sells_5m,
                opportunity_score, safety_score, created
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            token["address"], token["price"], token["liquidity"], token["market_cap"],
            token["volume_5m"], token["volume_1h"], token["volume_24h"],
            token["buys_5m"], token["sells_5m"],
            token.get("opportunity_score", 0), token.get("safety_score", 0),
            utc_now()
        ))
        con.commit()


def basic_market_filter(token: dict) -> bool:
    if not token or token["price"] <= 0:
        return False
    if token["liquidity"] < MIN_LIQUIDITY:
        return False
    if token["market_cap"] > MAX_MARKET_CAP:
        return False
    if token["volume_24h"] <= 0 and token["volume_1h"] <= 0:
        return False
    if (token["buys_1h"] + token["sells_1h"] + token["buys_5m"] + token["sells_5m"]) == 0:
        return False
    return True


def scan_market() -> List[dict]:
    logger.info("Avvio scansione mercato Solana...")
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
            logger.exception("Errore elaborazione token %s", token.get("address", "UNKNOWN"))
    logger.info("Scansione completata: %s trovati, %s idonei", len(tokens), len(accepted))
    return accepted


# ------------------------------------------------------------
# 5. ANALISI MULTI-FATTORE & SCORING
# ------------------------------------------------------------

SCORE_WEIGHTS = {
    "momentum": 0.22,
    "volume": 0.18,
    "liquidity": 0.14,
    "activity": 0.18,
    "narrative": 0.08,
    "popularity": 0.08,
    "early": 0.12
}

NARRATIVE_KEYWORDS = {
    "AI": ["ai", "agent", "agents", "neural", "gpt", "bot", "robot", "compute"],
    "MEME": ["meme", "dog", "cat", "frog", "pepe", "bonk", "shib", "wif", "popcat", "pnut"],
    "POLITIFI": ["trump", "elon", "maga", "usa", "president", "doge"],
    "GAMING": ["gaming", "game", "play", "metaverse", "quest"],
    "COMMUNITY": ["community", "cult", "army", "movement", "cto", "takeover"]
}


def analyze_momentum(token: dict) -> float:
    m5 = safe_float(token.get("price_change_5m"))
    h1 = safe_float(token.get("price_change_1h"))
    h6 = safe_float(token.get("price_change_6h"))

    score = 50.0
    score += clamp(m5 * 2.2, -18, 22)
    score += clamp(h1 * 0.6, -15, 20)
    score += clamp(h6 * 0.15, -10, 12)
    if m5 > 250:
        score -= 18
    return clamp(score, 0, 100)


def analyze_volume(token: dict) -> float:
    v5 = safe_float(token.get("volume_5m"))
    v1h = safe_float(token.get("volume_1h"))
    v24 = safe_float(token.get("volume_24h"))
    liq = max(safe_float(token.get("liquidity")), 1.0)

    score = 0.0
    if v24 > 0:
        score += clamp((v24 / liq) * 18.0, 0, 40)
    if v1h > 0:
        score += clamp((v1h / liq) * 45.0, 0, 30)
    if v5 > 0 and v1h > 0:
        accel = (v5 * 12.0) / v1h
        score += clamp(accel * 18.0, 0, 30)
    return clamp(score, 0, 100)


def analyze_liquidity(token: dict) -> float:
    liq = safe_float(token.get("liquidity"))
    mcap = safe_float(token.get("market_cap"))
    if liq <= 0:
        return 0.0
    score = clamp(liq / 400.0, 0, 55)
    if mcap > 0:
        score += clamp((liq / mcap) * 220.0, 0, 45)
    return clamp(score, 0, 100)


def analyze_activity(token: dict) -> float:
    b5 = safe_float(token.get("buys_5m"))
    s5 = safe_float(token.get("sells_5m"))
    b1 = safe_float(token.get("buys_1h"))
    s1 = safe_float(token.get("sells_1h"))

    buys, sells = (b5, s5) if (b5 + s5) >= 3 else (b1, s1)
    total = buys + sells
    if total <= 0:
        return 35.0
    buy_ratio = buys / total
    return clamp(clamp(total * 1.8, 0, 45) + buy_ratio * 55.0, 0, 100)


def classify_narrative(token: dict) -> dict:
    text = f"{token.get('name', '')} {token.get('symbol', '')}".lower()
    best_cat = "GENERAL"
    best_matches = 0
    for cat, kws in NARRATIVE_KEYWORDS.items():
        m = sum(1 for kw in kws if kw in text)
        if m > best_matches:
            best_matches = m
            best_cat = cat
    score = 35.0 if best_matches == 0 else clamp(45.0 + best_matches * 20.0, 0, 95)
    return {"category": best_cat, "matches": best_matches, "score": score}


def analyze_popularity(token: dict) -> float:
    v24 = safe_float(token.get("volume_24h"))
    tx24 = safe_float(token.get("buys_24h")) + safe_float(token.get("sells_24h"))
    social_bonus = 12.0 if (token.get("twitter") or token.get("telegram") or token.get("website")) else 0.0
    v_score = clamp(math.log10(max(v24, 1.0)) * 11.0, 0, 48)
    t_score = clamp(math.log10(max(tx24, 1.0)) * 13.0, 0, 40)
    return clamp(v_score + t_score + social_bonus, 0, 100)


def analyze_early_stage(token: dict) -> float:
    created = safe_int(token.get("pair_created_at"))
    if created <= 0:
        return 45.0
    age_min = (time.time() - created / 1000.0) / 60.0
    if age_min < 0:
        return 40.0
    if age_min < 10:
        return 75.0
    if age_min < 60:
        return 95.0
    if age_min < 240:
        return 85.0
    if age_min < 720:
        return 65.0
    if age_min < 2880:
        return 50.0
    return 35.0


def calculate_opportunity_score(token: dict) -> float:
    components = {
        "momentum": analyze_momentum(token),
        "volume": analyze_volume(token),
        "liquidity": analyze_liquidity(token),
        "activity": analyze_activity(token),
        "narrative": classify_narrative(token)["score"],
        "popularity": analyze_popularity(token),
        "early": analyze_early_stage(token)
    }
    weighted = sum(components[k] * SCORE_WEIGHTS[k] for k in components)
    if token.get("image_url"):
        weighted += 3.0
    if token.get("twitter") or token.get("telegram"):
        weighted += 3.0

    b5 = safe_float(token.get("buys_5m"))
    s5 = safe_float(token.get("sells_5m"))
    if s5 > b5 * 2.5 and s5 >= 5:
        weighted -= 10.0

    final_score = round(clamp(weighted, 0, 100), 2)
    token["analysis_components"] = components
    token["opportunity_score"] = final_score
    token["narrative"] = classify_narrative(token)
    return final_score


def classify_opportunity(score: float) -> str:
    s = safe_float(score)
    if s >= 78:
        return "ECCELLENTE"
    if s >= 65:
        return "MOLTO INTERESSANTE"
    if s >= 52:
        return "INTERESSANTE"
    if s >= 42:
        return "VALIDO"
    return "DEBOLE"


# ------------------------------------------------------------
# 6. SICUREZZA ON-CHAIN & RUGCHECK
# ------------------------------------------------------------

RUGCHECK_BASE_URL = "https://api.rugcheck.xyz/v1"


def solana_rpc(method: str, params: list) -> Any:
    if not SOLANA_RPC_URL:
        return None
    try:
        resp = HTTP.post(
            SOLANA_RPC_URL,
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
            timeout=HTTP_TIMEOUT
        )
        if resp.status_code != 200:
            return None
        data = resp.json()
        return None if data.get("error") else data.get("result")
    except Exception:
        return None


def get_token_mint_info(address: str) -> Optional[dict]:
    result = solana_rpc("getAccountInfo", [address, {"encoding": "jsonParsed"}])
    if not result or not result.get("value"):
        return None
    value = result["value"]
    info = (value.get("data") or {}).get("parsed", {}).get("info", {})
    if not info:
        return None
    return {
        "owner_program": value.get("owner"),
        "mint_authority": info.get("mintAuthority"),
        "freeze_authority": info.get("freezeAuthority"),
        "supply": safe_float(info.get("supply")),
        "decimals": safe_int(info.get("decimals")),
        "initialized": bool(info.get("isInitialized", False))
    }


def fetch_rugcheck(address: str) -> Optional[dict]:
    url = f"{RUGCHECK_BASE_URL}/tokens/{address}/report/summary"
    headers = {"Authorization": f"Bearer {RUGCHECK_API_KEY}"} if RUGCHECK_API_KEY else {}
    try:
        resp = HTTP.get(url, headers=headers, timeout=10)
        if resp.status_code == 200:
            return resp.json()
        resp2 = HTTP.get(f"{RUGCHECK_BASE_URL}/tokens/{address}/report", headers=headers, timeout=10)
        if resp2.status_code == 200:
            return resp2.json()
    except Exception:
        pass
    return None


def analyze_rugcheck(address: str) -> dict:
    report = fetch_rugcheck(address)
    if not report:
        return {"available": False, "score": None, "risks": [], "status": "UNKNOWN"}

    score = safe_float(report.get("score"))
    risks = []
    for r in (report.get("risks") or []):
        if isinstance(r, dict):
            risks.append({
                "name": r.get("name", "Unknown"),
                "level": str(r.get("level", "unknown")).lower(),
                "description": r.get("description", "")
            })

    critical = any(item["level"] in ("danger", "critical") for item in risks)
    if critical or score >= 800:
        status = "HIGH_RISK"
    elif score >= 400:
        status = "MEDIUM_RISK"
    else:
        status = "LOWER_RISK"

    return {"available": True, "score": score, "risks": risks, "status": status}


def analyze_onchain_security(address: str, token: Optional[dict] = None) -> dict:
    mint = get_token_mint_info(address)
    rug = analyze_rugcheck(address)

    warnings = []
    score = 80.0
    hard_block = False

    if mint:
        if mint.get("mint_authority"):
            score -= 18
            warnings.append("Mint authority attiva")
        if mint.get("freeze_authority"):
            score -= 35
            hard_block = True
            warnings.append("Freeze authority attiva")
    else:
        score -= 8
        warnings.append("RPC mint non raggiungibile")

    if rug["available"]:
        if rug["status"] == "HIGH_RISK":
            score -= 45
            hard_block = True
            warnings.append("RugCheck rischio critico")
        elif rug["status"] == "MEDIUM_RISK":
            score -= 15
            warnings.append("RugCheck rischio moderato")
        else:
            score += 12
    else:
        liq = safe_float((token or {}).get("liquidity"))
        score -= 5 if liq >= 5000 else 12
        warnings.append("RugCheck non disponibile")

    if token:
        if safe_float(token.get("liquidity")) >= 10000:
            score += 6
        if token.get("dex_id") in ("raydium", "pumpswap", "meteora", "orca"):
            score += 4

    score = round(clamp(score, 0, 100), 2)
    safe = (not hard_block) and (score >= MIN_SAFETY_SCORE)

    return {
        "available": True,
        "safe": safe,
        "hard_block": hard_block,
        "score": score,
        "mint": mint,
        "rugcheck": rug,
        "warnings": warnings
    }


# ------------------------------------------------------------
# 7. SCREENSHOT GRAFICO REALE AXIOM.TRADE + LOGO TOKEN
# ------------------------------------------------------------

def get_axiom_chart_url(address: str, pair_address: str = "") -> str:
    if pair_address and "{pair_address}" in AXIOM_CHART_URL_TEMPLATE:
        return AXIOM_CHART_URL_TEMPLATE.replace("{pair_address}", pair_address)
    if "{address}" in AXIOM_CHART_URL_TEMPLATE:
        return AXIOM_CHART_URL_TEMPLATE.replace("{address}", address)
    if pair_address:
        return f"https://axiom.trade/meme/{pair_address}"
    return AXIOM_FALLBACK_URL_TEMPLATE.replace("{address}", address)


def create_axiom_screenshot_sync(address: str, pair_address: str = "") -> Optional[str]:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        logger.warning("Playwright non installato: impossibile catturare grafico Axiom.trade")
        return None

    urls_to_try = [get_axiom_chart_url(address, pair_address)]
    fallback_url = f"https://axiom.trade/t/{address}"
    if fallback_url not in urls_to_try:
        urls_to_try.append(fallback_url)

    output_path = os.path.join(
        tempfile.gettempdir(),
        f"fede_axiom_{address}_{int(time.time())}.png"
    )

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                args=[
                    "--no-sandbox",
                    "--disable-dev-shm-usage",
                    "--disable-blink-features=AutomationControlled",
                    "--window-size=1440,920"
                ]
            )
            context = browser.new_context(
                viewport={"width": 1440, "height": 920},
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/124.0.0.0 Safari/537.36"
                ),
                device_scale_factor=1.5
            )
            page = context.new_page()

            loaded = False
            for target_url in urls_to_try:
                try:
                    resp = page.goto(
                        target_url,
                        wait_until="domcontentloaded",
                        timeout=AXIOM_SCREENSHOT_TIMEOUT
                    )
                    if resp and resp.status < 400:
                        loaded = True
                        break
                except Exception:
                    pass

            if not loaded:
                browser.close()
                return None

            page.wait_for_timeout(6500)
            try:
                page.keyboard.press("Escape")
                page.wait_for_timeout(500)
            except Exception:
                pass

            page.screenshot(path=output_path, full_page=False)
            browser.close()

        if os.path.exists(output_path) and os.path.getsize(output_path) > 8000:
            return output_path
        return None

    except Exception:
        logger.exception("Errore cattura screenshot Axiom.trade per %s", address)
        return None


async def create_axiom_screenshot(address: str, pair_address: str = "") -> Optional[str]:
    return await asyncio.to_thread(create_axiom_screenshot_sync, address, pair_address)


def download_token_logo_sync(image_url: str, address: str) -> Optional[str]:
    if not image_url or not image_url.startswith("http"):
        return None
    try:
        resp = HTTP.get(image_url, timeout=10)
        if resp.status_code != 200 or len(resp.content) < 500:
            return None
        ext = ".png"
        ctype = resp.headers.get("Content-Type", "").lower()
        if "jpeg" in ctype or "jpg" in ctype:
            ext = ".jpg"
        elif "webp" in ctype:
            ext = ".webp"
        logo_path = os.path.join(
            tempfile.gettempdir(),
            f"fede_logo_{address}_{int(time.time())}{ext}"
        )
        with open(logo_path, "wb") as f:
            f.write(resp.content)
        return logo_path
    except Exception:
        return None


async def download_token_logo(image_url: str, address: str) -> Optional[str]:
    return await asyncio.to_thread(download_token_logo_sync, image_url, address)


# ------------------------------------------------------------
# 8. NOTIFICHE TELEGRAM CON FOTO TOKEN + GRAFICO REALE AXIOM
# ------------------------------------------------------------

def format_trade_alert(
    side: str,
    symbol: str,
    name: str,
    address: str,
    pair_address: str,
    price: float,
    amount_usd: float,
    liquidity: float = 0.0,
    market_cap: float = 0.0,
    opp_score: float = 0.0,
    safety_score: float = 0.0,
    pnl: float = 0.0,
    roi_percent: float = 0.0,
    entry_price: float = 0.0,
    reason: str = "",
    duration: str = ""
) -> str:
    safe_sym = html.escape(str(symbol or "UNKNOWN"))
    safe_name = html.escape(str(name or "Unknown"))
    axiom_url = get_axiom_chart_url(address, pair_address)
    dex_url = f"https://dexscreener.com/solana/{address}"

    if side == "BUY":
        return (
            f"🟢 <b>FEDE AI — ACQUISTO ESEGUITO</b>\n\n"
            f"🪙 Token: <b>{safe_sym}</b> ({safe_name})\n"
            f"💵 Prezzo Entrata: <code>${price:.10f}</code>\n"
            f"💰 Importo Investito: <b>${amount_usd:.4f}</b>\n\n"
            f"📊 <b>Metriche & AI Score:</b>\n"
            f"• Opportunity Score: <b>{opp_score:.1f}/100</b>\n"
            f"• Safety Score: <b>{safety_score:.1f}/100</b>\n"
            f"• Liquidità: <b>${liquidity:,.0f}</b>\n"
            f"• Market Cap: <b>${market_cap:,.0f}</b>\n\n"
            f"📋 CA: <code>{address}</code>\n"
            f"📈 <a href=\"{axiom_url}\">Grafico Axiom.trade</a> | "
            f"🦅 <a href=\"{dex_url}\">DexScreener</a>"
        )

    emoji = "🚀" if pnl >= 0 else "🔻"
    pnl_sign = "+" if pnl >= 0 else ""
    return (
        f"{emoji} <b>FEDE AI — VENDITA ESEGUITA</b>\n\n"
        f"🪙 Token: <b>{safe_sym}</b> ({safe_name})\n"
        f"📈 ROI Netto: <b>{pnl_sign}{roi_percent:.2f}%</b>\n"
        f"💰 PNL Netto: <b>{pnl_sign}${pnl:.4f}</b>\n\n"
        f"🟢 Entrata: <code>${entry_price:.10f}</code>\n"
        f"🔴 Uscita: <code>${price:.10f}</code>\n"
        f"💵 Incassato: <b>${amount_usd:.4f}</b>\n"
        f"⏱ Durata: <b>{duration or 'N/D'}</b>\n"
        f"📌 Motivo: <b>{html.escape(reason)}</b>\n\n"
        f"📋 CA: <code>{address}</code>\n"
        f"📈 <a href=\"{axiom_url}\">Grafico Axiom.trade</a> | "
        f"🦅 <a href=\"{dex_url}\">DexScreener</a>"
    )


async def send_trade_notification_with_charts(
    bot,
    chat_id: Any,
    caption: str,
    address: str,
    pair_address: str = "",
    image_url: str = ""
):
    if not bot or not chat_id:
        return None

    axiom_path, logo_path = await asyncio.gather(
        create_axiom_screenshot(address, pair_address),
        download_token_logo(image_url, address)
    )

    files_to_close = []
    temp_paths = [p for p in (axiom_path, logo_path) if p]

    try:
        if axiom_path and logo_path:
            f_axiom = open(axiom_path, "rb")
            f_logo = open(logo_path, "rb")
            files_to_close.extend([f_axiom, f_logo])
            media = [
                InputMediaPhoto(media=f_axiom, caption=caption, parse_mode="HTML"),
                InputMediaPhoto(media=f_logo)
            ]
            msgs = await bot.send_media_group(chat_id=chat_id, media=media)
            return msgs[0].message_id if msgs else None

        if axiom_path:
            f_axiom = open(axiom_path, "rb")
            files_to_close.append(f_axiom)
            msg = await bot.send_photo(chat_id=chat_id, photo=f_axiom, caption=caption, parse_mode="HTML")
            return msg.message_id

        if logo_path:
            f_logo = open(logo_path, "rb")
            files_to_close.append(f_logo)
            msg = await bot.send_photo(chat_id=chat_id, photo=f_logo, caption=caption, parse_mode="HTML")
            return msg.message_id

        msg = await bot.send_message(
            chat_id=chat_id,
            text=caption,
            parse_mode="HTML",
            disable_web_page_preview=False
        )
        return msg.message_id

    except Exception:
        logger.exception("Errore invio notifica Telegram per %s", address)
        return None

    finally:
        for f in files_to_close:
            try:
                f.close()
            except Exception:
                pass
        for path in temp_paths:
            try:
                if os.path.exists(path):
                    os.remove(path)
            except OSError:
                pass


# ------------------------------------------------------------
# 9. PAPER TRADING ENGINE
# ------------------------------------------------------------

def get_open_positions() -> List[dict]:
    with db_connection() as con:
        rows = con.execute("SELECT * FROM positions WHERE status = 'OPEN' ORDER BY opened ASC").fetchall()
        return [dict(r) for r in rows]


def get_position(address: str) -> Optional[dict]:
    with db_connection() as con:
        row = con.execute("SELECT * FROM positions WHERE address = ? AND status = 'OPEN'", (address,)).fetchone()
        return dict(row) if row else None


def count_open_positions() -> int:
    with db_connection() as con:
        row = con.execute("SELECT COUNT(*) AS total FROM positions WHERE status = 'OPEN'").fetchone()
        return safe_int(row["total"])


def calculate_position_size(score: float) -> float:
    balance = get_balance()
    if balance < MIN_POSITION_USD:
        return 0.0

    confidence = clamp(safe_float(score) / 100.0, 0.45, 1.0)
    pct_amount = balance * (MAX_POSITION_PERCENT / 100.0)
    risk_amount = balance * (RISK_PER_TRADE_PERCENT / 100.0) * confidence

    amount = min(pct_amount, risk_amount, MAX_POSITION_USD, balance)
    if amount < MIN_POSITION_USD and balance >= MIN_POSITION_USD:
        amount = MIN_POSITION_USD
    return round(amount, 6)


def paper_buy(token: dict) -> Optional[dict]:
    if TRADING_MODE != "PAPER" or not token:
        return None

    address = token["address"]
    if get_position(address) or count_open_positions() >= MAX_OPEN_POSITIONS:
        return None

    score = safe_float(token.get("opportunity_score"))
    if score < MIN_OPPORTUNITY_SCORE:
        return None

    price = safe_float(token.get("price"))
    if price <= 0:
        return None

    amount = calculate_position_size(score)
    if amount <= 0:
        return None

    execution_price = price * (1.0 + PAPER_SLIPPAGE_RATE)
    fee = amount * PAPER_FEE_RATE
    quantity = (amount - fee) / execution_price
    if quantity <= 0:
        return None

    now = utc_now()
    pair_address = token.get("pair_address", "")
    image_url = token.get("image_url", "")
    symbol = token.get("symbol", "UNKNOWN")
    name = token.get("name", "Unknown")

    try:
        with db_connection() as con:
            cur = con.execute("SELECT balance FROM account WHERE id = 1").fetchone()
            if not cur or safe_float(cur["balance"]) < amount:
                return None

            con.execute("UPDATE account SET balance = balance - ?, updated = ? WHERE id = 1", (amount, now))
            con.execute("""
                INSERT INTO positions (
                    address, symbol, name, pair_address, image_url,
                    entry, quantity, invested, highest, opened,
                    remaining_percent, last_price, stop_price, tp1_taken, status
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 100, ?, ?, 0, 'OPEN')
            """, (
                address, symbol, name, pair_address, image_url,
                execution_price, quantity, amount, execution_price, now,
                execution_price, execution_price * (1.0 - STOP_LOSS_PERCENT / 100.0)
            ))
            cursor = con.execute("""
                INSERT INTO trades (
                    address, symbol, pair_address, image_url, side,
                    price, quantity, value, fee, slippage, pnl, roi_percent, reason, notified, created
                )
                VALUES (?, ?, ?, ?, 'BUY', ?, ?, ?, ?, ?, 0, 0, ?, 0, ?)
            """, (
                address, symbol, pair_address, image_url,
                execution_price, quantity, amount, fee, PAPER_SLIPPAGE_RATE,
                f"AI_SCORE_{score:.1f}", now
            ))
            trade_id = cursor.lastrowid
            con.commit()

        logger.info("🟢 PAPER BUY %s | Investiti: $%.4f | Score: %.1f", symbol, amount, score)
        return {
            "trade_id": trade_id,
            "side": "BUY",
            "address": address,
            "symbol": symbol,
            "name": name,
            "pair_address": pair_address,
            "image_url": image_url,
            "price": execution_price,
            "amount_usd": amount,
            "liquidity": safe_float(token.get("liquidity")),
            "market_cap": safe_float(token.get("market_cap")),
            "opp_score": score,
            "safety_score": safe_float(token.get("safety_score"))
        }
    except Exception:
        logger.exception("Errore durante paper_buy per %s", symbol)
        return None


def calculate_position_pnl(position: dict, current_price: float) -> dict:
    qty = safe_float(position.get("quantity"))
    invested = safe_float(position.get("invested"))
    price = safe_float(current_price)
    if qty <= 0 or invested <= 0 or price <= 0:
        return {"pnl": 0.0, "pnl_percent": 0.0, "proceeds": 0.0}

    exec_price = price * (1.0 - PAPER_SLIPPAGE_RATE)
    gross = qty * exec_price
    fee = gross * PAPER_FEE_RATE
    proceeds = gross - fee
    pnl = proceeds - invested
    pnl_pct = (pnl / invested) * 100.0
    return {"pnl": pnl, "pnl_percent": pnl_pct, "proceeds": proceeds}


def calculate_trade_duration(opened: str, closed: str) -> str:
    try:
        start = datetime.fromisoformat(opened.replace("Z", "+00:00"))
        end = datetime.fromisoformat(closed.replace("Z", "+00:00"))
        secs = max(0, int((end - start).total_seconds()))
        days, rem = divmod(secs, 86400)
        hours, rem = divmod(rem, 3600)
        mins, _ = divmod(rem, 60)
        if days:
            return f"{days}g {hours}h"
        if hours:
            return f"{hours}h {mins}m"
        return f"{mins}m"
    except Exception:
        return "N/D"


def evaluate_position_exit(position: dict, token: dict) -> dict:
    price = safe_float(token.get("price"))
    entry = safe_float(position.get("entry"))
    highest = max(safe_float(position.get("highest")), price)
    pnl_info = calculate_position_pnl(position, price)
    pnl_pct = pnl_info["pnl_percent"]

    if entry <= 0 or price <= 0:
        return {"exit": True, "reason": "PREZZO_NON_VALIDO", "pnl": pnl_info}

    if pnl_pct <= -EMERGENCY_DROP_PERCENT:
        return {"exit": True, "reason": f"EMERGENCY_STOP ({pnl_pct:.1f}%)", "pnl": pnl_info}
    if pnl_pct <= -STOP_LOSS_PERCENT:
        return {"exit": True, "reason": f"STOP_LOSS ({pnl_pct:.1f}%)", "pnl": pnl_info}

    peak_gain_pct = percentage_change(entry, highest)
    drawdown_from_peak = percentage_change(highest, price)

    if peak_gain_pct >= TAKE_PROFIT_1_PERCENT and drawdown_from_peak <= -TRAILING_DROP_FROM_HIGH:
        return {
            "exit": True,
            "reason": f"TRAILING_TAKE_PROFIT (Peak +{peak_gain_pct:.1f}%)",
            "pnl": pnl_info
        }

    b5 = safe_float(token.get("buys_5m"))
    s5 = safe_float(token.get("sells_5m"))
    if pnl_pct >= 15.0 and s5 > b5 * 2.5 and s5 >= 6:
        return {"exit": True, "reason": "PROFIT_LOCK_SELL_PRESSURE", "pnl": pnl_info}

    if safe_float(token.get("liquidity")) < MIN_LIQUIDITY * 0.5:
        return {"exit": True, "reason": "LIQUIDITA_CRITICA", "pnl": pnl_info}

    try:
        opened_dt = datetime.fromisoformat(position["opened"].replace("Z", "+00:00"))
        age_h = (datetime.now(timezone.utc) - opened_dt).total_seconds() / 3600.0
        if age_h >= MAX_POSITION_AGE_HOURS:
            return {"exit": True, "reason": "TIMEOUT_POSIZIONE", "pnl": pnl_info}
    except Exception:
        pass

    return {"exit": False, "reason": "HOLD", "pnl": pnl_info}


def paper_sell(position: dict, token: dict, reason: str) -> Optional[dict]:
    if TRADING_MODE != "PAPER":
        return None

    address = position["address"]
    current = get_position(address)
    if not current:
        return None

    price = safe_float(token.get("price"))
    pnl_info = calculate_position_pnl(current, price)
    proceeds = pnl_info["proceeds"]
    pnl = pnl_info["pnl"]
    roi_pct = pnl_info["pnl_percent"]
    qty = safe_float(current["quantity"])
    entry = safe_float(current["entry"])
    exec_price = price * (1.0 - PAPER_SLIPPAGE_RATE)
    fee = (qty * exec_price) * PAPER_FEE_RATE
    now = utc_now()
    duration = calculate_trade_duration(current["opened"], now)

    pair_address = token.get("pair_address") or current.get("pair_address") or ""
    image_url = token.get("image_url") or current.get("image_url") or ""
    symbol = current.get("symbol", "UNKNOWN")
    name = current.get("name", "Unknown")

    try:
        with db_connection() as con:
            row = con.execute(
                "SELECT * FROM positions WHERE address = ? AND status = 'OPEN'",
                (address,)
            ).fetchone()
            if not row:
                return None

            con.execute("UPDATE account SET balance = balance + ?, updated = ? WHERE id = 1", (proceeds, now))
            con.execute("""
                UPDATE positions
                SET quantity = 0, invested = 0, remaining_percent = 0,
                    last_price = ?, status = 'CLOSED'
                WHERE address = ?
            """, (price, address))

            cursor = con.execute("""
                INSERT INTO trades (
                    address, symbol, pair_address, image_url, side,
                    price, quantity, value, fee, slippage, pnl, roi_percent, reason, notified, created
                )
                VALUES (?, ?, ?, ?, 'SELL', ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
            """, (
                address, symbol, pair_address, image_url,
                exec_price, qty, proceeds, fee, PAPER_SLIPPAGE_RATE,
                pnl, roi_pct, reason, now
            ))
            trade_id = cursor.lastrowid
            con.commit()

        logger.info("🔴 PAPER SELL %s | PNL: $%.4f (%.2f%%) | Motivo: %s", symbol, pnl, roi_pct, reason)
        return {
            "trade_id": trade_id,
            "side": "SELL",
            "address": address,
            "symbol": symbol,
            "name": name,
            "pair_address": pair_address,
            "image_url": image_url,
            "price": exec_price,
            "entry_price": entry,
            "amount_usd": proceeds,
            "pnl": pnl,
            "roi_percent": roi_pct,
            "reason": reason,
            "duration": duration
        }
    except Exception:
        logger.exception("Errore durante paper_sell per %s", symbol)
        return None


def manage_all_positions() -> List[dict]:
    closed_events = []
    for pos in get_open_positions():
        try:
            address = pos["address"]
            token = fetch_token_data(address)
            if not token:
                continue

            price = safe_float(token["price"])
            highest = max(safe_float(pos["highest"]), price)
            with db_connection() as con:
                con.execute(
                    "UPDATE positions SET highest = ?, last_price = ? WHERE address = ? AND status = 'OPEN'",
                    (highest, price, address)
                )
                con.commit()

            decision = evaluate_position_exit(pos, token)
            if decision["exit"]:
                sell_event = paper_sell(pos, token, decision["reason"])
                if sell_event:
                    closed_events.append(sell_event)
            else:
                logger.info(
                    "HOLD %s | PNL: %.2f%% | Prezzo: $%.8f",
                    pos["symbol"], decision["pnl"]["pnl_percent"], price
                )
        except Exception:
            logger.exception("Errore gestione posizione %s", pos.get("symbol"))
    return closed_events


# ------------------------------------------------------------
# 10. SELEZIONE & ESECUZIONE SCANSIONE
# ------------------------------------------------------------

def advanced_market_filter(token: dict) -> bool:
    if not basic_market_filter(token):
        return False

    liq = safe_float(token.get("liquidity"))
    vol24 = safe_float(token.get("volume_24h"))
    if vol24 / max(liq, 1.0) < MIN_VOLUME_LIQUIDITY_RATIO:
        return False

    b5 = safe_float(token.get("buys_5m"))
    s5 = safe_float(token.get("sells_5m"))
    if (b5 + s5) >= 4 and (b5 / (b5 + s5)) < MIN_BUY_SELL_RATIO:
        return False

    created = safe_int(token.get("pair_created_at"))
    if created > 0 and ((time.time() - created / 1000.0) / 3600.0) > MAX_TOKEN_AGE_HOURS:
        return False

    return True


def perform_full_analysis(token: dict) -> Optional[dict]:
    if not token or not advanced_market_filter(token):
        return None

    market_score = calculate_opportunity_score(token)
    if market_score < MIN_OPPORTUNITY_SCORE * 0.85:
        return None

    onchain = analyze_onchain_security(token["address"], token)
    if not onchain.get("safe"):
        return None

    safety_score = safe_float(onchain.get("score"))
    final_score = round(clamp(market_score * 0.75 + safety_score * 0.25, 0, 100), 2)

    token["opportunity_score"] = final_score
    token["safety_score"] = safety_score
    token["onchain_analysis"] = onchain
    token["classification"] = classify_opportunity(final_score)

    save_candidate(token)
    save_snapshot(token)
    return token


def scan_and_trade_cycle() -> dict:
    raw_candidates = scan_market()
    analyzed = []

    for token in raw_candidates:
        if get_position(token["address"]):
            continue
        try:
            res = perform_full_analysis(token)
            if res and res["opportunity_score"] >= MIN_OPPORTUNITY_SCORE:
                with db_connection() as con:
                    con.execute("""
                        INSERT INTO signal_history (
                            address, opportunity_score, safety_score, early_score,
                            predicted_direction, outcome, created
                        )
                        VALUES (?, ?, ?, ?, 'BULLISH', 'PENDING', ?)
                    """, (
                        res["address"], res["opportunity_score"],
                        res["safety_score"], analyze_early_stage(res), utc_now()
                    ))
                    con.commit()
                analyzed.append(res)
        except Exception:
            logger.exception("Errore analisi candidato %s", token.get("symbol"))

    analyzed.sort(key=lambda x: (x["opportunity_score"], x["volume_1h"]), reverse=True)

    buy_events = []
    for token in analyzed[:MAX_BUYS_PER_SCAN]:
        if count_open_positions() >= MAX_OPEN_POSITIONS:
            break
        event = paper_buy(token)
        if event:
            buy_events.append(event)

    return {
        "scanned": len(raw_candidates),
        "qualified": len(analyzed),
        "buys": buy_events
    }


def get_signal_statistics() -> dict:
    with db_connection() as con:
        rows = con.execute("""
            SELECT
                COUNT(*) AS total_trades,
                SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END) AS wins,
                SUM(CASE WHEN pnl <= 0 THEN 1 ELSE 0 END) AS losses,
                COALESCE(SUM(pnl), 0) AS total_pnl
            FROM trades
            WHERE side = 'SELL'
        """).fetchone()

    total = safe_int(rows["total_trades"])
    wins = safe_int(rows["wins"])
    losses = safe_int(rows["losses"])
    total_pnl = safe_float(rows["total_pnl"])
    win_rate = (wins / total * 100.0) if total > 0 else 0.0

    return {
        "total_closed": total,
        "wins": wins,
        "losses": losses,
        "win_rate": round(win_rate, 2),
        "total_pnl": round(total_pnl, 4)
    }


# ------------------------------------------------------------
# 11. COMANDI TELEGRAM INTERATTIVI
# ------------------------------------------------------------

def is_admin(user_id: int) -> bool:
    cfg = os.getenv("ADMIN_USER_ID", "").strip()
    return bool(cfg) and str(user_id) == cfg


async def admin_required(update: Update) -> bool:
    user = update.effective_user
    if not user or not is_admin(user.id):
        if update.effective_message:
            await update.effective_message.reply_text("⛔ Comando riservato all'amministratore.")
        return False
    return True


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    keyboard = [
        [
            InlineKeyboardButton("📊 Stato Bot", callback_data="status"),
            InlineKeyboardButton("💰 Saldo", callback_data="balance")
        ],
        [
            InlineKeyboardButton("📈 Posizioni", callback_data="positions"),
            InlineKeyboardButton("🏆 Statistiche", callback_data="stats")
        ],
        [
            InlineKeyboardButton("🔎 Scansiona Ora", callback_data="force_scan")
        ]
    ]
    await update.message.reply_text(
        f"💎 <b>{BOT_NAME} — {BOT_VERSION}</b>\n\n"
        "🤖 Motore AI adattivo su Solana attivo.\n"
        "📸 Invio automatico di <b>Foto Token + Grafico Reale Axiom.trade</b> ad ogni acquisto e vendita.\n"
        "🛡️ Trailing Take-Profit e Stop-Loss dinamici attivi.",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )


async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_required(update):
        return
    balance = get_balance()
    positions = count_open_positions()
    stats = get_signal_statistics()
    await update.message.reply_text(
        f"🤖 <b>{BOT_NAME} ({BOT_VERSION})</b>\n\n"
        f"🟢 Stato: <b>OPERATIVO</b>\n"
        f"💰 Saldo Disponibile: <b>${balance:.4f}</b>\n"
        f"📊 Posizioni Aperte: <b>{positions}/{MAX_OPEN_POSITIONS}</b>\n"
        f"📈 PNL Realizzato: <b>${stats['total_pnl']:+.4f}</b> (Win Rate: {stats['win_rate']}%)\n"
        f"⚙️ Soglia Score: <b>{MIN_OPPORTUNITY_SCORE}</b> | Liq Min: <b>${MIN_LIQUIDITY:,.0f}</b>",
        parse_mode="HTML"
    )


async def balance_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_required(update):
        return
    acc = get_account()
    bal = safe_float(acc["balance"]) if acc else 0.0
    init_bal = safe_float(acc["initial_balance"]) if acc else STARTING_BALANCE
    diff = bal - init_bal
    await update.message.reply_text(
        f"💰 <b>PORTAFOGLIO PAPER TRADING</b>\n\n"
        f"• Saldo Attuale: <b>${bal:.4f}</b>\n"
        f"• Capitale Iniziale: <b>${init_bal:.4f}</b>\n"
        f"• Variazione Netta: <b>${diff:+.4f}</b>",
        parse_mode="HTML"
    )


async def positions_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_required(update):
        return
    positions = get_open_positions()
    if not positions:
        await update.message.reply_text("📭 Nessuna posizione aperta al momento.")
        return

    lines = ["📊 <b>POSIZIONI APERTE</b>\n"]
    for p in positions:
        sym = html.escape(str(p["symbol"]))
        entry = safe_float(p["entry"])
        last = safe_float(p["last_price"]) or entry
        pnl_pct = percentage_change(entry, last)
        axiom_url = get_axiom_chart_url(p["address"], p.get("pair_address", ""))
        lines.append(
            f"🪙 <b>{sym}</b> ({pnl_pct:+.2f}%)\n"
            f"• Entrata: <code>${entry:.10f}</code> | Attuale: <code>${last:.10f}</code>\n"
            f"• Investito: <b>${safe_float(p['invested']):.4f}</b> | <a href=\"{axiom_url}\">Grafico Axiom</a>\n"
        )
    await update.message.reply_text("\n".join(lines), parse_mode="HTML", disable_web_page_preview=True)


async def stats_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_required(update):
        return
    stats = get_signal_statistics()
    await update.message.reply_text(
        "🏆 <b>STATISTICHE TRADING FEDE AI</b>\n\n"
        f"• Operazioni Chiuse: <b>{stats['total_closed']}</b>\n"
        f"• In Profitto: <b>{stats['wins']}</b> | In Perdita: <b>{stats['losses']}</b>\n"
        f"• Win Rate: <b>{stats['win_rate']:.2f}%</b>\n"
        f"• Profitto Netto Totale: <b>${stats['total_pnl']:+.4f}</b>",
        parse_mode="HTML"
    )


async def scan_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_required(update):
        return
    await update.message.reply_text("🔎 Scansione manuale e analisi AI avviate...")
    result = await asyncio.to_thread(scan_and_trade_cycle)

    for buy in result["buys"]:
        caption = format_trade_alert(**buy)
        if ADMIN_USER_ID:
            await send_trade_notification_with_charts(
                context.bot, ADMIN_USER_ID, caption,
                buy["address"], buy.get("pair_address", ""), buy.get("image_url", "")
            )

    await update.message.reply_text(
        f"✅ <b>Scansione completata</b>\n"
        f"• Token analizzati: <b>{result['scanned']}</b>\n"
        f"• Candidati qualificati: <b>{result['qualified']}</b>\n"
        f"• Nuovi acquisti eseguiti: <b>{len(result['buys'])}</b>",
        parse_mode="HTML"
    )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        f"💎 <b>{BOT_NAME} — COMANDI DISPONIBILI</b>\n\n"
        "/start — Pannello principale\n"
        "/status — Stato motore e parametri\n"
        "/balance — Saldo paper trading\n"
        "/positions — Posizioni aperte con link Axiom\n"
        "/stats — Storico profitti e Win Rate\n"
        "/scan — Forza scansione e acquisto immediato\n"
        "/help — Mostra questo messaggio",
        parse_mode="HTML"
    )


async def button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not is_admin(query.from_user.id):
        await query.edit_message_text("⛔ Accesso riservato all'amministratore.")
        return

    if query.data == "status":
        stats = get_signal_statistics()
        await query.edit_message_text(
            f"🤖 <b>{BOT_NAME}</b>\n"
            f"Saldo: <b>${get_balance():.4f}</b>\n"
            f"Posizioni: <b>{count_open_positions()}/{MAX_OPEN_POSITIONS}</b>\n"
            f"PNL Totale: <b>${stats['total_pnl']:+.4f}</b>",
            parse_mode="HTML"
        )
    elif query.data == "balance":
        await query.edit_message_text(f"💰 Saldo disponibile: <b>${get_balance():.4f}</b>", parse_mode="HTML")
    elif query.data == "positions":
        await query.edit_message_text(f"📊 Posizioni aperte: <b>{count_open_positions()}</b> (usa /positions per i dettagli)", parse_mode="HTML")
    elif query.data == "stats":
        stats = get_signal_statistics()
        await query.edit_message_text(
            f"🏆 Win Rate: <b>{stats['win_rate']}%</b> | PNL: <b>${stats['total_pnl']:+.4f}</b>",
            parse_mode="HTML"
        )
    elif query.data == "force_scan":
        await query.edit_message_text("🔎 Scansione in corso... usa /scan per il report completo.")


def register_telegram_handlers(application: Application):
    application.add_handler(CommandHandler("start", start_command))
    application.add_handler(CommandHandler("status", status_command))
    application.add_handler(CommandHandler("balance", balance_command))
    application.add_handler(CommandHandler("positions", positions_command))
    application.add_handler(CommandHandler("stats", stats_command))
    application.add_handler(CommandHandler("scan", scan_command))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CallbackQueryHandler(button_callback))


# ------------------------------------------------------------
# 12. MOTORE ASINCRONO PRINCIPALE (LOOP H24)
# ------------------------------------------------------------

bot_running = True
last_scan_time = 0.0
last_position_check = 0.0


async def dispatch_trade_notifications(bot, events: List[dict]):
    for ev in events:
        caption = format_trade_alert(**ev)
        if ADMIN_USER_ID:
            await send_trade_notification_with_charts(
                bot,
                ADMIN_USER_ID,
                caption,
                ev["address"],
                ev.get("pair_address", ""),
                ev.get("image_url", "")
            )
        if (
            ev["side"] == "SELL"
            and PROFITS_CHANNEL
            and ev.get("pnl", 0) > 0
            and ev.get("roi_percent", 0) >= MIN_CHANNEL_ROI
        ):
            msg_id = await send_trade_notification_with_charts(
                bot,
                PROFITS_CHANNEL,
                caption,
                ev["address"],
                ev.get("pair_address", ""),
                ev.get("image_url", "")
            )
            if msg_id:
                with db_connection() as con:
                    con.execute("""
                        INSERT OR IGNORE INTO published_trades (trade_id, address, roi, published_at, message_id)
                        VALUES (?, ?, ?, ?, ?)
                    """, (ev["trade_id"], ev["address"], ev["roi_percent"], utc_now(), msg_id))
                    con.commit()


async def trading_engine(application: Application):
    global last_scan_time, last_position_check
    logger.info("🚀 FEDE AI TRADING ENGINE %s AVVIATO", BOT_VERSION)

    while bot_running:
        now = time.time()

        if now - last_position_check >= POSITION_CHECK_INTERVAL:
            try:
                closed_events = await asyncio.to_thread(manage_all_positions)
                if closed_events:
                    await dispatch_trade_notifications(application.bot, closed_events)
                last_position_check = now
            except Exception:
                logger.exception("Errore ciclo gestione posizioni")

        if now - last_scan_time >= SCAN_INTERVAL:
            try:
                cycle_res = await asyncio.to_thread(scan_and_trade_cycle)
                if cycle_res["buys"]:
                    await dispatch_trade_notifications(application.bot, cycle_res["buys"])
                last_scan_time = now
            except Exception:
                logger.exception("Errore ciclo scansione mercato")

        await asyncio.sleep(3)


async def post_init(application: Application):
    await asyncio.to_thread(init_db)
    asyncio.create_task(trading_engine(application))


async def post_shutdown(application: Application):
    global bot_running
    bot_running = False
    logger.info("FEDE AI arrestato correttamente.")


def main():
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN non configurato nelle variabili d'ambiente.")

    ensure_directories()
    init_db()

    application = (
        Application.builder()
        .token(BOT_TOKEN)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )
    register_telegram_handlers(application)
    logger.info("Avvio %s %s...", BOT_NAME, BOT_VERSION)
    application.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        logger.info("Arresto manuale richiesto.")
