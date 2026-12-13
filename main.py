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
from zoneinfo import ZoneInfo
from html.parser import HTMLParser
from urllib.parse import unquote, urlencode
from io import BytesIO

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    ContextTypes,
)

# ==========================================
# FEDE AI ULTIMATE — ADVANCED PAPER SYSTEM
# ==========================================

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
ADMIN_USER_ID = os.getenv("ADMIN_USER_ID", "")
TELEGRAM_CHANNEL_ID = os.getenv("TELEGRAM_CHANNEL_ID", "@FedeAIProfits").strip()

DB_FILE = "paper_trading.db"

CHANNEL_URL = "https://t.me/s/solearlytrending"
DEX_BASE = "https://api.dexscreener.com"

START_BALANCE = 10.00
TRADE_AMOUNT = 0.50
FEE_RATE = 0.01
PAPER_SLIPPAGE_RATE = 0.005
SOL_NETWORK_FEE = 0.000005
SOL_PRIORITY_FEE = 0.00005
SOL_PRICE_CACHE_SECONDS = 60
_sol_price_cache = {"price": 0.0, "updated": 0.0}

SCAN_INTERVAL = 60
TOP_TRADES_INTERVAL = 3600
PHANTOM_CONNECT_URL = os.getenv("PHANTOM_CONNECT_URL", "").strip()

MIN_MARKET_CAP = 15_000
MAX_MARKET_CAP = 5_000_000

MIN_LIQUIDITY = 5_000
MIN_VOLUME_5M = 500

MIN_SCORE = 75
MAX_OPEN_POSITIONS = 6
MAX_NEW_BUYS_PER_SCAN = 1
MAX_PORTFOLIO_EXPOSURE = 0.45
DAILY_DRAWDOWN_LIMIT = 0.12
MIN_EXPECTED_LIQUIDITY_USD = 5_000
ADAPTIVE_EXIT_THRESHOLD = 68
EMERGENCY_STOP_LOSS = 0.22
SNAPSHOT_LOOKBACK = 30

STOP_LOSS = EMERGENCY_STOP_LOSS
TRAILING_ACTIVATION = 0.0
TRAILING_DISTANCE = 0.0

TIME_STOP_HOURS = 8
TIME_STOP_MIN_PNL = -8.0

MIN_BUYS_5M = 3
MAX_BUY_RATIO = 0.95
MIN_LIQUIDITY_MC_RATIO = 0.03

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)

log = logging.getLogger("FEDE_AI")

session = requests.Session()
session.headers.update({"User-Agent": "FEDE-AI-ULTIMATE/4.0"})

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

        position_columns = {
            r[1] for r in con.execute("PRAGMA table_info(positions)")
        }
        if "session_id" not in position_columns:
            con.execute("ALTER TABLE positions ADD COLUMN session_id TEXT")

        trade_columns = {
            r[1] for r in con.execute("PRAGMA table_info(trades)")
        }
        if "session_id" not in trade_columns:
            con.execute("ALTER TABLE trades ADD COLUMN session_id TEXT")

        for address, symbol, opened, invested, session_id in con.execute(
            "SELECT address, symbol, opened, invested, session_id FROM positions"
        ).fetchall():

            if not session_id:
                session_id = str(uuid.uuid4())

                con.execute("""
                    INSERT OR IGNORE INTO trade_sessions
                    (session_id, address, symbol, opened, invested_total)
                    VALUES (?, ?, ?, ?, ?)
                """, (session_id, address, symbol, opened, invested))

                con.execute(
                    "UPDATE positions SET session_id=? WHERE address=?",
                    (session_id, address)
                )

        con.execute("""
            CREATE TABLE IF NOT EXISTS wallet_links (
                user_id INTEGER PRIMARY KEY,
                address TEXT NOT NULL,
                connected_at TEXT NOT NULL
            )
        """)

        con.execute("""
            CREATE TABLE IF NOT EXISTS wallet_connect_tokens (
                token TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                expires_at REAL NOT NULL,
                used INTEGER NOT NULL DEFAULT 0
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
                   quantity, invested, highest, opened, session_id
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


def get_price_history(address, limit=SNAPSHOT_LOOKBACK):

    with db() as con:
        rows = con.execute(
            "SELECT price FROM snapshots WHERE address=? ORDER BY id DESC LIMIT ?",
            (address, int(limit))
        ).fetchall()

    return [
        safe_float(r[0])
        for r in reversed(rows)
        if safe_float(r[0]) > 0
    ]


def adaptive_market_state(address, current_price, pair):

    history = get_price_history(address)

    if not history or history[-1] != current_price:
        history.append(current_price)

    returns = []

    for a, b in zip(history[-8:-1], history[-7:]):
        if a > 0:
            returns.append((b / a - 1) * 100)

    short_trend = (
        (history[-1] / history[-4] - 1) * 100
        if len(history) >= 4 else 0.0
    )

    medium_trend = (
        (history[-1] / history[-10] - 1) * 100
        if len(history) >= 10 else 0.0
    )

    peak = max(history[-SNAPSHOT_LOOKBACK:]) if history else current_price
    drawdown = (current_price / peak - 1) * 100 if peak > 0 else 0.0
    volatility = sum(abs(x) for x in returns) / len(returns) if returns else 0.0

    txns = pair.get("txns") or {}
    m5 = txns.get("m5") or {}

    buys = safe_float(m5.get("buys"))
    sells = safe_float(m5.get("sells"))
    pressure = buys / max(buys + sells, 1)

    pc = pair.get("priceChange") or {}

    change5 = safe_float(pc.get("m5"))
    change1h = safe_float(pc.get("h1"))
    liquidity = safe_float((pair.get("liquidity") or {}).get("usd"))

    return {
        "short_trend": short_trend,
        "medium_trend": medium_trend,
        "drawdown": drawdown,
        "volatility": volatility,
        "buy_pressure": pressure,
        "change5": change5,
        "change1h": change1h,
        "liquidity": liquidity,
        "history_points": len(history)
    }


# ==========================================
# GRAFICO TOKEN DA DATI REALI DEXSCREENER
# ==========================================

def make_token_chart(address, symbol, entry=None, current=None):

    history = get_price_history(address, 120)

    if current and current > 0:
        if not history or history[-1] != current:
            history.append(current)

    if not history:
        log.warning(
            "Grafico non disponibile per %s: nessuno snapshot salvato.",
            symbol
        )
        return None

    fig, ax = plt.subplots(figsize=(10, 5))

    ax.plot(
        range(len(history)),
        history,
        linewidth=2,
        marker="o",
        markersize=3,
        label="Prezzo reale registrato"
    )

    if entry and entry > 0:
        ax.axhline(
            entry,
            linestyle="--",
            linewidth=1.5,
            label="Prezzo di entrata"
        )

    if current and current > 0:
        ax.scatter(
            len(history) - 1,
            current,
            s=45,
            zorder=5,
            label="Prezzo di uscita"
        )

    ax.set_title(f"{symbol} — FEDE AI Trading")
    ax.set_xlabel("Snapshot registrati dal bot")
    ax.set_ylabel("Prezzo USD")
    ax.grid(True, alpha=0.25)
    ax.legend(loc="best")

    fig.tight_layout()

    buffer = BytesIO()
    fig.savefig(buffer, format="png", dpi=150)
    plt.close(fig)

    buffer.name = f"fede_ai_{address}.png"
    buffer.seek(0)

    return buffer


def axiom_token_url(address):
    return f"https://axiom.trade/t/{address}?chain=sol"


def daily_realized_pnl():

    today = datetime.now(timezone.utc).date().isoformat()

    with db() as con:
        row = con.execute(
            "SELECT COALESCE(SUM(pnl),0) FROM trades "
            "WHERE side='SELL' AND substr(timestamp,1,10)=?",
            (today,)
        ).fetchone()

    return safe_float(row[0] if row else 0)


def get_open_exposure():

    with db() as con:
        row = con.execute(
            "SELECT COALESCE(SUM(invested),0) FROM positions"
        ).fetchone()

    return safe_float(row[0] if row else 0)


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


# ==========================================
# RUGCHECK — CONTROLLO RISCHI TOKEN
# ==========================================

RUGCHECK_CACHE = {}
RUGCHECK_CACHE_SECONDS = 600
RUGCHECK_TIMEOUT = 12


def rugcheck_report(address, force_refresh=False):

    now = time.time()
    cached = RUGCHECK_CACHE.get(address)

    if (
        not force_refresh
        and cached
        and now - cached["updated"] < RUGCHECK_CACHE_SECONDS
    ):
        return cached["report"]

    try:
        response = session.get(
            f"https://api.rugcheck.xyz/v1/tokens/{address}/report",
            timeout=RUGCHECK_TIMEOUT
        )
        response.raise_for_status()

        report = response.json()

        if not isinstance(report, dict):
            return None

        RUGCHECK_CACHE[address] = {
            "updated": now,
            "report": report
        }

        return report

    except Exception as exc:
        log.warning("RugCheck non disponibile per %s: %s", address, exc)
        return None


def rugcheck_assessment(address):

    report = rugcheck_report(address)

    if not isinstance(report, dict):
        return {
            "available": False,
            "safe": False,
            "critical": False,
            "reasons": ["RugCheck non disponibile"]
        }

    reasons = []
    critical = False

    risks = report.get("risks") or []

    if isinstance(risks, list):

        for risk in risks:

            if not isinstance(risk, dict):
                continue

            level = str(risk.get("level", "")).lower()
            name = str(
                risk.get("name")
                or risk.get("description")
                or "Rischio segnalato"
            )

            if level in ("danger", "critical", "high"):
                critical = True
                reasons.append(name)

    token_data = report.get("token") or {}

    if not isinstance(token_data, dict):
        token_data = {}

    authorities = token_data.get("authorities", [])

    if isinstance(authorities, list):

        for authority in authorities:

            if not isinstance(authority, dict):
                continue

            authority_type = str(
                authority.get("type")
                or authority.get("name")
                or ""
            ).lower()

            authority_value = (
                authority.get("authority")
                or authority.get("address")
                or authority.get("value")
            )

            if authority_value and authority_type in (
                "mint",
                "freeze",
                "mintauthority",
                "freezeauthority"
            ):
                critical = True
                reasons.append(
                    f"Autorità {authority_type} ancora presente"
                )

    for field in ("mintAuthority", "freezeAuthority"):

        value = token_data.get(field)

        if value not in (None, "", False, "null", "None"):
            critical = True
            reasons.append(f"{field} ancora presente")

    if critical:
        return {
            "available": True,
            "safe": False,
            "critical": True,
            "reasons": reasons
        }

    return {
        "available": True,
        "safe": True,
        "critical": False,
        "reasons": []
    }


# ==========================================
# APPRENDIMENTO ADATTIVO DALLE OPERAZIONI
# ==========================================

def adaptive_learning_bias():

    with db() as con:
        rows = con.execute("""
            SELECT realized_pnl
            FROM trade_sessions
            WHERE is_closed=1
            ORDER BY closed DESC
            LIMIT 30
        """).fetchall()

    if len(rows) < 5:
        return 0.0

    results = [safe_float(row[0]) for row in rows]

    win_rate = sum(1 for pnl in results if pnl > 0) / len(results)

    # Se il bot sta attraversando una fase negativa,
    # diventa progressivamente più prudente nelle uscite.
    bias = (0.50 - win_rate) * 10

    return max(-5.0, min(5.0, bias))


# ==========================================
# FINE RUGCHECK E APPRENDIMENTO
# ==========================================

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
        response = session.get(CHANNEL_URL, timeout=20)
        response.raise_for_status()

        parser = TelegramParser()
        parser.feed(response.text)

        addresses = set(parser.addresses)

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
        log.warning("Errore scanner Telegram: %s", e)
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

    log.info("FEDE AI: %s token scoperti", len(addresses))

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

    market_cap = safe_float(pair.get("marketCap"))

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

    if buy_ratio > MAX_BUY_RATIO:
        return None

    liquidity_mc_ratio = liquidity / market_cap

    if liquidity_mc_ratio < MIN_LIQUIDITY_MC_RATIO:
        return None

    created = safe_float(pair.get("pairCreatedAt"))
    age_minutes = None

    if created > 0:
        age_minutes = max(
            0,
            (time.time() * 1000 - created) / 60000
        )

    # PUNTEGGIO DA 0 A 100

    score = 0

    if liquidity >= 50_000:
        score += 15
    elif liquidity >= 20_000:
        score += 13
    elif liquidity >= 10_000:
        score += 11
    else:
        score += 8

    if volume_5m >= 10_000:
        score += 15
    elif volume_5m >= 5_000:
        score += 12
    elif volume_5m >= 2_000:
        score += 9
    else:
        score += 6

    if 0.60 <= buy_ratio <= 0.85:
        score += 15
    elif 0.52 <= buy_ratio < 0.60:
        score += 11
    elif 0.85 < buy_ratio <= MAX_BUY_RATIO:
        score += 8
    else:
        score += 4

    if change_5m > 0 and change_1h > 0:
        score += 15
    elif change_5m > 0 or change_1h > 0:
        score += 8

    volume_ratio = volume_1h / max(liquidity, 1)

    if 1 <= volume_ratio <= 5:
        score += 10
    elif volume_ratio > 5:
        score += 6
    elif volume_ratio >= 0.5:
        score += 7

    if market_cap <= 50_000:
        score += 10
    elif market_cap <= 100_000:
        score += 8
    elif market_cap <= 300_000:
        score += 6
    elif market_cap <= 1_000_000:
        score += 3

    if liquidity_mc_ratio >= 0.15:
        score += 10
    elif liquidity_mc_ratio >= 0.08:
        score += 7
    else:
        score += 4

    if age_minutes is not None:

        if 10 <= age_minutes <= 360:
            score += 10
        elif age_minutes < 10:
            score += 4
        elif age_minutes <= 1440:
            score += 7
        else:
            score += 3

    if change_5m > 50:
        score -= 15

    if change_1h > 150:
        score -= 15

    info = pair.get("info") or {}
    socials = info.get("socials") or []
    websites = info.get("websites") or []

    social_count = len(socials) if isinstance(socials, list) else 0
    website_count = len(websites) if isinstance(websites, list) else 0

    base = pair.get("baseToken") or {}

    narrative_text = " ".join([
        str(base.get("name", "")),
        str(base.get("symbol", "")),
        str(info.get("description", ""))
    ]).lower()

    narrative_terms = (
        "ai", "agent", "meme", "gaming", "game",
        "infra", "defi", "community", "launch"
    )

    narrative_hits = sum(
        1 for term in narrative_terms
        if term in narrative_text
    )

    community_score = min(6, social_count * 2 + website_count)
    narrative_score = min(4, narrative_hits)

    score += community_score + narrative_score

    if address in telegram_candidates:
        score += 2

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
        "community_score": community_score,
        "narrative_score": narrative_score,
        "social_count": social_count,
        "website_count": website_count,
        "url": pair.get("url", ""),
        "image": (pair.get("info") or {}).get("imageUrl", ""),
        "axiom_url": axiom_token_url(address)
    }


# ==========================================
# FINE ANALISI TOKEN
# ==========================================
# ==========================================
# EVENTI PER NOTIFICHE TELEGRAM
# ==========================================

pending_events = []


# ==========================================
# COSTI DI RETE PAPER
# ==========================================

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

    log.warning("Prezzo SOL non disponibile: fee rete PAPER non aggiornata.")
    return _sol_price_cache["price"]


def paper_network_fee_usd():

    sol_price = get_sol_usd_price()

    if sol_price <= 0:
        return 0.0

    return (SOL_NETWORK_FEE + SOL_PRIORITY_FEE) * sol_price


# ==========================================
# ACQUISTO PAPER
# ==========================================

def paper_buy(token):

    address = token["address"]
    price = safe_float(token.get("price"))

    if price <= 0:
        return False

    network_fee = paper_network_fee_usd()
    total_debit = TRADE_AMOUNT + network_fee
    session_id = str(uuid.uuid4())

    with db() as con:

        balance_row = con.execute(
            "SELECT balance FROM account WHERE id=1"
        ).fetchone()

        if not balance_row or float(balance_row[0]) < total_debit:
            return False

        existing = con.execute(
            "SELECT address FROM positions WHERE address=?",
            (address,)
        ).fetchone()

        if existing:
            return False

        execution_price = price * (1 + PAPER_SLIPPAGE_RATE)
        quantity = (TRADE_AMOUNT * (1 - FEE_RATE)) / execution_price
        now = datetime.now(timezone.utc).isoformat()

        con.execute(
            "UPDATE account SET balance=balance-? WHERE id=1",
            (total_debit,)
        )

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
            (address, symbol, name, entry, quantity, invested,
             highest, opened, session_id)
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

        con.execute(
            "INSERT INTO snapshots(address, price, timestamp) VALUES (?, ?, ?)",
            (address, price, now)
        )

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
        "liquidity": token.get("liquidity", 0),
        "volume_5m": token.get("volume_5m", 0),
        "url": token.get("url", ""),
        "image": token.get("image", ""),
        "axiom_url": token.get("axiom_url") or axiom_token_url(address),
        "entry": execution_price,
        "buy_time": now,
        "sell_time": None
    })

    log.info(
        "PAPER BUY %s | Score %s | fee rete $%.6f | slippage %.2f%%",
        token["symbol"],
        token["score"],
        network_fee,
        PAPER_SLIPPAGE_RATE * 100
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

    address, symbol = position[0], position[1]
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

        con.execute(
            "UPDATE account SET balance=balance+? WHERE id=1",
            (proceeds,)
        )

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
                    closed=?, is_closed=1
                WHERE session_id=?
            """, (
                proceeds,
                pnl,
                now,
                session_id
            ))

    pending_events.append({
        "side": "SELL",
        "symbol": symbol,
        "name": position[2],
        "address": address,
        "price": execution_price,
        "market_price": price,
        "proceeds": proceeds,
        "pnl": pnl,
        "network_fee": network_fee,
        "reason": reason,
        "invested": invested,
        "axiom_url": axiom_token_url(address),
        "url": f"https://dexscreener.com/solana/{address}",
        "entry": safe_float(position[3]),
        "buy_time": position[7],
        "sell_time": now
    })

    log.info(
        "PAPER SELL %s | PNL %.4f | fee rete %.6f | slippage %.2f%% | %s",
        symbol,
        pnl,
        network_fee,
        PAPER_SLIPPAGE_RATE * 100,
        reason
    )

    return True


# ==========================================
# VENDITA PARZIALE PAPER
# ==========================================

def paper_sell_partial(position, price, percent, reason):

    address, symbol = position[0], position[1]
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

        con.execute(
            "UPDATE account SET balance=balance+? WHERE id=1",
            (proceeds,)
        )

        con.execute("""
            UPDATE positions SET quantity=?, invested=? WHERE address=?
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
            """, (
                proceeds,
                pnl,
                session_id
            ))

    pending_events.append({
        "side": "SELL",
        "symbol": symbol,
        "name": position[2],
        "address": address,
        "price": execution_price,
        "market_price": price,
        "proceeds": proceeds,
        "pnl": pnl,
        "network_fee": network_fee,
        "reason": reason,
        "invested": allocated_invested,
        "axiom_url": axiom_token_url(address),
        "url": f"https://dexscreener.com/solana/{address}",
        "entry": safe_float(position[3]),
        "buy_time": position[7],
        "sell_time": now
    })

    log.info(
        "PAPER PARTIAL SELL %s | %.1f%% | PNL %.4f | fee %.6f | slippage %.2f%% | %s",
        symbol,
        percent,
        pnl,
        network_fee,
        PAPER_SLIPPAGE_RATE * 100,
        reason
    )

    return True


# ==========================================
# FINE MOTORE PAPER
# ==========================================

# ==========================================
# MOTORE ADATTIVO DI USCITA
# ==========================================

def adaptive_exit_decision(position, pair, price):

    address = position[0]
    entry = safe_float(position[3])
    highest = safe_float(position[6])

    if entry <= 0 or price <= 0:
        return False, "Prezzo non valido", 0

    state = adaptive_market_state(address, price, pair)

    pnl_percent = (price / entry - 1) * 100
    drawdown_from_high = (
        (price / highest - 1) * 100
        if highest > 0 else 0.0
    )

    rug = rugcheck_assessment(address)

    # Un rischio critico verificato ha priorità su tutti gli altri segnali.
    if rug["available"] and rug["critical"]:
        return (
            True,
            "RUGCHECK: rischio critico verificato — "
            + ", ".join(rug["reasons"][:3]),
            100
        )

    liquidity = state["liquidity"]

    if liquidity > 0 and liquidity < MIN_EXPECTED_LIQUIDITY_USD * 0.30:
        return True, "LIQUIDITÀ IN ZONA CRITICA", 100

    exit_score = 0
    reasons = []

    # Trend di breve periodo.
    if state["short_trend"] < -2.0:
        exit_score += 17
        reasons.append("trend breve negativo")
    elif state["short_trend"] < -5.0:
        exit_score += 8
        reasons.append("accelerazione ribassista breve")

    # Trend medio.
    if state["medium_trend"] < -4.0:
        exit_score += 20
        reasons.append("trend medio negativo")

    # Pressione di acquisto/vendita.
    if state["buy_pressure"] < 0.38:
        exit_score += 18
        reasons.append("pressione vendite elevata")
    elif state["buy_pressure"] < 0.45:
        exit_score += 10
        reasons.append("pressione acquisti debole")

    # Momentum riportato da DexScreener.
    if state["change5"] < -4:
        exit_score += 13
        reasons.append("accelerazione ribassista")
    elif state["change5"] < -8:
        exit_score += 7
        reasons.append("crollo momentum breve")

    if state["change1h"] < -10:
        exit_score += 12
        reasons.append("momentum orario debole")

    # Perdita di valore dal massimo registrato.
    if drawdown_from_high < -8:
        exit_score += 8
        reasons.append("ritracciamento dal massimo")
    if drawdown_from_high < -15:
        exit_score += 10
        reasons.append("forte perdita dal massimo")
    if drawdown_from_high < -25:
        exit_score += 12
        reasons.append("cedimento profondo dal massimo")

    # Volatilità: diventa un segnale solo se accompagnata
    # da una perdita di forza del prezzo.
    if state["volatility"] > 8 and drawdown_from_high < -6:
        exit_score += 10
        reasons.append("volatilità elevata con drawdown")

    # Liquidità in deterioramento.
    if liquidity > 0 and liquidity < MIN_EXPECTED_LIQUIDITY_USD:
        exit_score += 8
        reasons.append("liquidità sotto la soglia preferita")

    # Se il token continua a mostrare forza, evita uscite premature.
    bullish_signals = 0

    if state["short_trend"] > 1:
        bullish_signals += 1

    if state["medium_trend"] > 2:
        bullish_signals += 1

    if state["buy_pressure"] > 0.60:
        bullish_signals += 1

    if state["change5"] > 2:
        bullish_signals += 1

    if bullish_signals >= 3 and drawdown_from_high > -8:
        exit_score -= 18

    elif bullish_signals >= 2 and drawdown_from_high > -5:
        exit_score -= 10

    # Protezione dinamica dei profitti:
    # quando il profitto è positivo, il motore diventa più
    # sensibile a un deterioramento simultaneo dei segnali.
    if pnl_percent >= 50 and drawdown_from_high < -8:
        exit_score += 12
        reasons.append("protezione profitto importante")

    elif pnl_percent >= 25 and drawdown_from_high < -12:
        exit_score += 10
        reasons.append("protezione profitto")

    elif pnl_percent > 0 and drawdown_from_high < -18:
        exit_score += 8
        reasons.append("profitto a rischio")

    # Apprendimento prudenziale basato sulle ultime operazioni chiuse.
    exit_score += adaptive_learning_bias()

    exit_score = max(0, min(100, exit_score))

    # Evita di reagire a una singola oscillazione:
    # due scansioni consecutive sono richieste per le uscite normali.
    state_key = f"exit_signal_{address}"

    try:
        previous_count = int(get_state(state_key, "0"))
    except (ValueError, TypeError):
        previous_count = 0

    if exit_score >= ADAPTIVE_EXIT_THRESHOLD:

        current_count = previous_count + 1
        set_state(state_key, current_count)

        if exit_score >= 90:
            set_state(state_key, 0)
            return (
                True,
                "USCITA ADATTIVA URGENTE: "
                + ", ".join(reasons[:5]),
                exit_score
            )

        if current_count >= 2:
            set_state(state_key, 0)
            return (
                True,
                "USCITA ADATTIVA: "
                + ", ".join(reasons[:5]),
                exit_score
            )

    else:
        set_state(state_key, 0)

    return False, "Posizione mantenuta", exit_score


# ==========================================
# GESTIONE AVANZATA DELLE POSIZIONI
# ==========================================

def manage_positions():

    for position in get_positions():

        address = position[0]
        entry = safe_float(position[3])
        opened = position[7]

        if entry <= 0:
            continue

        pair = get_token_pair(address)

        if not pair:
            continue

        price = safe_float(pair.get("priceUsd"))

        if price <= 0:
            continue

        save_snapshot(address, price)
        update_highest(address, price)

        pnl_percent = (price / entry - 1) * 100

        should_exit, reason, exit_score = adaptive_exit_decision(
            position,
            pair,
            price
        )

        if should_exit:
            paper_sell(position, price, reason)
            continue

        state = adaptive_market_state(address, price, pair)

        try:
            opened_at = datetime.fromisoformat(opened)

            if opened_at.tzinfo is None:
                opened_at = opened_at.replace(tzinfo=timezone.utc)

            age_hours = (
                datetime.now(timezone.utc) - opened_at
            ).total_seconds() / 3600

        except Exception:
            age_hours = 0

        # Il time exit non è un take profit o uno stop loss fisso.
        # Interviene soltanto dopo molto tempo e con segnali deboli.
        if (
            age_hours >= TIME_STOP_HOURS * 2
            and pnl_percent < TIME_STOP_MIN_PNL
            and state["short_trend"] < 0
            and state["medium_trend"] < 0
            and state["buy_pressure"] < 0.45
        ):
            paper_sell(
                position,
                price,
                "TIME EXIT: capitale bloccato e deterioramento del trend"
            )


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

            if token["liquidity"] < MIN_EXPECTED_LIQUIDITY_USD:
                continue

            if token["buy_ratio"] < 0.48:
                continue

            if token["change_5m"] > 35 or token["change_1h"] > 120:
                continue

            # Controllo RugCheck prima di consentire un acquisto.
            # Se il servizio non risponde, il token non viene acquistato.
            rug = rugcheck_assessment(address)

            if not rug["available"]:
                log.warning(
                    "Token %s escluso: RugCheck non disponibile.",
                    token["symbol"]
                )
                continue

            if not rug["safe"]:
                log.warning(
                    "Token %s escluso da RugCheck: %s",
                    token["symbol"],
                    ", ".join(rug["reasons"][:3])
                )
                continue

            token["rugcheck_safe"] = True

            candidates.append(token)

        except Exception as e:
            log.warning("Analisi fallita %s: %s", address, e)

    candidates.sort(
        key=lambda item: (
            item["score"]
            + item.get("community_score", 0)
            + item.get("narrative_score", 0),
            item["volume_5m"],
            item["liquidity"]
        ),
        reverse=True
    )

    return candidates


# ==========================================
# FINE GESTIONE POSIZIONI
# ==========================================


# ==========================================
# NOTIFICHE TELEGRAM FEDE AI
# ==========================================

async def send_event_notifications(context):

    global pending_events

    events = list(pending_events)
    pending_events.clear()

    for event in events:

        side = event["side"]
        address = event["address"]

        symbol = html.escape(str(event.get("symbol", "???")))
        name = html.escape(str(event.get("name", symbol)))

        dex_url = f"https://dexscreener.com/solana/{address}"
        dex = html.escape(dex_url, quote=True)
        safe_address = html.escape(str(address))

        event.setdefault("_dm_sent", False)
        event.setdefault("_channel_sent", False)

        pnl_pct = 0.0

        if side == "BUY":

            message = (
                "🟢 <b>FEDE AI — ACQUISTO PAPER</b>\n\n"
                f"🪙 Token: <b>{name} ({symbol})</b>\n"
                f"💧 Liquidità: <b>${safe_float(event.get('liquidity')):,.2f}</b>\n"
                f"📊 Volume 5m: <b>${safe_float(event.get('volume_5m')):,.2f}</b>\n"
                f"📈 Prezzo di entrata: <code>${safe_float(event.get('price')):.10f}</code>\n\n"
                f"📍 Indirizzo:\n<code>{safe_address}</code>\n\n"
                f"🔎 <a href=\"{dex}\">Apri DexScreener</a>"
            )

        else:

            pnl = safe_float(event.get("pnl"))
            invested = safe_float(event.get("invested"))
            pnl_pct = pnl / invested * 100 if invested > 0 else 0.0

            result = "🟢 PROFITTO" if pnl >= 0 else "🔴 PERDITA"

            message = (
                "🔔 <b>FEDE AI — VENDITA PAPER</b>\n\n"
                f"🪙 Token: <b>{name} ({symbol})</b>\n"
                f"{result}: <b>${pnl:+.4f} ({pnl_pct:+.2f}%)</b>\n"
                f"📤 Prezzo di vendita: <code>${safe_float(event.get('price')):.10f}</code>\n\n"
                f"📍 Indirizzo:\n<code>{safe_address}</code>\n\n"
                f"🔎 <a href=\"{dex}\">Apri DexScreener</a>"
            )

        # NOTIFICA PRIVATA:
        # BUY con foto token, se disponibile.
        # SELL soltanto testo.
        if ADMIN_USER_ID and not event["_dm_sent"]:

            try:

                if side == "BUY" and event.get("image"):

                    try:
                        await context.bot.send_photo(
                            chat_id=int(ADMIN_USER_ID),
                            photo=event["image"],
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

                event["_dm_sent"] = True

            except Exception as exc:
                log.error(
                    "Notifica privata %s non inviata: %s",
                    side,
                    exc
                )

        # CANALE: SOLO VENDITE CON PROFITTO NETTO >= +50%.
        channel_eligible = (
            side == "SELL"
            and pnl_pct >= 50.0
        )

        if (
            channel_eligible
            and TELEGRAM_CHANNEL_ID
            and not event["_channel_sent"]
        ):

            try:

                chart = await asyncio.to_thread(
                    make_token_chart,
                    address,
                    symbol,
                    safe_float(event.get("entry")),
                    safe_float(event.get("market_price"))
                )

                if chart is not None:

                    await context.bot.send_photo(
                        chat_id=TELEGRAM_CHANNEL_ID,
                        photo=chart,
                        caption=message,
                        parse_mode="HTML"
                    )

                else:

                    await context.bot.send_message(
                        chat_id=TELEGRAM_CHANNEL_ID,
                        text=message,
                        parse_mode="HTML",
                        disable_web_page_preview=False
                    )

                event["_channel_sent"] = True

            except Exception as exc:

                log.error(
                    "Notifica canale non inviata per %s: %s",
                    symbol,
                    exc
                )

        dm_pending = (
            bool(ADMIN_USER_ID)
            and not event["_dm_sent"]
        )

        channel_pending = (
            channel_eligible
            and bool(TELEGRAM_CHANNEL_ID)
            and not event["_channel_sent"]
        )

        if dm_pending or channel_pending:
            pending_events.append(event)


# ==========================================
# FINE NOTIFICHE
# ==========================================
# ==========================================
# EVENTI PER NOTIFICHE TELEGRAM
# ==========================================

pending_events = []


# ==========================================
# COSTI DI RETE PAPER
# ==========================================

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

    log.warning("Prezzo SOL non disponibile: fee rete PAPER non aggiornata.")
    return _sol_price_cache["price"]


def paper_network_fee_usd():

    sol_price = get_sol_usd_price()

    if sol_price <= 0:
        return 0.0

    return (SOL_NETWORK_FEE + SOL_PRIORITY_FEE) * sol_price


# ==========================================
# ACQUISTO PAPER
# ==========================================

def paper_buy(token):

    address = token["address"]
    price = safe_float(token.get("price"))

    if price <= 0:
        return False

    network_fee = paper_network_fee_usd()
    total_debit = TRADE_AMOUNT + network_fee
    session_id = str(uuid.uuid4())

    with db() as con:

        balance_row = con.execute(
            "SELECT balance FROM account WHERE id=1"
        ).fetchone()

        if not balance_row or float(balance_row[0]) < total_debit:
            return False

        existing = con.execute(
            "SELECT address FROM positions WHERE address=?",
            (address,)
        ).fetchone()

        if existing:
            return False

        execution_price = price * (1 + PAPER_SLIPPAGE_RATE)
        quantity = (TRADE_AMOUNT * (1 - FEE_RATE)) / execution_price
        now = datetime.now(timezone.utc).isoformat()

        con.execute(
            "UPDATE account SET balance=balance-? WHERE id=1",
            (total_debit,)
        )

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
            (address, symbol, name, entry, quantity, invested,
             highest, opened, session_id)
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

        con.execute(
            "INSERT INTO snapshots(address, price, timestamp) VALUES (?, ?, ?)",
            (address, price, now)
        )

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
        "liquidity": token.get("liquidity", 0),
        "volume_5m": token.get("volume_5m", 0),
        "url": token.get("url", ""),
        "image": token.get("image", ""),
        "axiom_url": token.get("axiom_url") or axiom_token_url(address),
        "entry": execution_price,
        "buy_time": now,
        "sell_time": None
    })

    log.info(
        "PAPER BUY %s | Score %s | fee rete $%.6f | slippage %.2f%%",
        token["symbol"],
        token["score"],
        network_fee,
        PAPER_SLIPPAGE_RATE * 100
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

    address, symbol = position[0], position[1]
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

        con.execute(
            "UPDATE account SET balance=balance+? WHERE id=1",
            (proceeds,)
        )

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
                    closed=?, is_closed=1
                WHERE session_id=?
            """, (
                proceeds,
                pnl,
                now,
                session_id
            ))

    pending_events.append({
        "side": "SELL",
        "symbol": symbol,
        "name": position[2],
        "address": address,
        "price": execution_price,
        "market_price": price,
        "proceeds": proceeds,
        "pnl": pnl,
        "network_fee": network_fee,
        "reason": reason,
        "invested": invested,
        "axiom_url": axiom_token_url(address),
        "url": f"https://dexscreener.com/solana/{address}",
        "entry": safe_float(position[3]),
        "buy_time": position[7],
        "sell_time": now
    })

    log.info(
        "PAPER SELL %s | PNL %.4f | fee rete %.6f | slippage %.2f%% | %s",
        symbol,
        pnl,
        network_fee,
        PAPER_SLIPPAGE_RATE * 100,
        reason
    )

    return True


# ==========================================
# VENDITA PARZIALE PAPER
# ==========================================

def paper_sell_partial(position, price, percent, reason):

    address, symbol = position[0], position[1]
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

        con.execute(
            "UPDATE account SET balance=balance+? WHERE id=1",
            (proceeds,)
        )

        con.execute("""
            UPDATE positions SET quantity=?, invested=? WHERE address=?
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
            """, (
                proceeds,
                pnl,
                session_id
            ))

    pending_events.append({
        "side": "SELL",
        "symbol": symbol,
        "name": position[2],
        "address": address,
        "price": execution_price,
        "market_price": price,
        "proceeds": proceeds,
        "pnl": pnl,
        "network_fee": network_fee,
        "reason": reason,
        "invested": allocated_invested,
        "axiom_url": axiom_token_url(address),
        "url": f"https://dexscreener.com/solana/{address}",
        "entry": safe_float(position[3]),
        "buy_time": position[7],
        "sell_time": now
    })

    log.info(
        "PAPER PARTIAL SELL %s | %.1f%% | PNL %.4f | fee %.6f | slippage %.2f%% | %s",
        symbol,
        percent,
        pnl,
        network_fee,
        PAPER_SLIPPAGE_RATE * 100,
        reason
    )

    return True


# ==========================================
# FINE MOTORE PAPER
# ==========================================

# ==========================================
# MOTORE ADATTIVO DI USCITA
# ==========================================

def adaptive_exit_decision(position, pair, price):

    address = position[0]
    entry = safe_float(position[3])
    highest = safe_float(position[6])

    if entry <= 0 or price <= 0:
        return False, "Prezzo non valido", 0

    state = adaptive_market_state(address, price, pair)

    pnl_percent = (price / entry - 1) * 100
    drawdown_from_high = (
        (price / highest - 1) * 100
        if highest > 0 else 0.0
    )

    rug = rugcheck_assessment(address)

    # Un rischio critico verificato ha priorità su tutti gli altri segnali.
    if rug["available"] and rug["critical"]:
        return (
            True,
            "RUGCHECK: rischio critico verificato — "
            + ", ".join(rug["reasons"][:3]),
            100
        )

    liquidity = state["liquidity"]

    if liquidity > 0 and liquidity < MIN_EXPECTED_LIQUIDITY_USD * 0.30:
        return True, "LIQUIDITÀ IN ZONA CRITICA", 100

    exit_score = 0
    reasons = []

    # Trend di breve periodo.
    if state["short_trend"] < -2.0:
        exit_score += 17
        reasons.append("trend breve negativo")
    elif state["short_trend"] < -5.0:
        exit_score += 8
        reasons.append("accelerazione ribassista breve")

    # Trend medio.
    if state["medium_trend"] < -4.0:
        exit_score += 20
        reasons.append("trend medio negativo")

    # Pressione di acquisto/vendita.
    if state["buy_pressure"] < 0.38:
        exit_score += 18
        reasons.append("pressione vendite elevata")
    elif state["buy_pressure"] < 0.45:
        exit_score += 10
        reasons.append("pressione acquisti debole")

    # Momentum riportato da DexScreener.
    if state["change5"] < -4:
        exit_score += 13
        reasons.append("accelerazione ribassista")
    elif state["change5"] < -8:
        exit_score += 7
        reasons.append("crollo momentum breve")

    if state["change1h"] < -10:
        exit_score += 12
        reasons.append("momentum orario debole")

    # Perdita di valore dal massimo registrato.
    if drawdown_from_high < -8:
        exit_score += 8
        reasons.append("ritracciamento dal massimo")
    if drawdown_from_high < -15:
        exit_score += 10
        reasons.append("forte perdita dal massimo")
    if drawdown_from_high < -25:
        exit_score += 12
        reasons.append("cedimento profondo dal massimo")

    # Volatilità: diventa un segnale solo se accompagnata
    # da una perdita di forza del prezzo.
    if state["volatility"] > 8 and drawdown_from_high < -6:
        exit_score += 10
        reasons.append("volatilità elevata con drawdown")

    # Liquidità in deterioramento.
    if liquidity > 0 and liquidity < MIN_EXPECTED_LIQUIDITY_USD:
        exit_score += 8
        reasons.append("liquidità sotto la soglia preferita")

    # Se il token continua a mostrare forza, evita uscite premature.
    bullish_signals = 0

    if state["short_trend"] > 1:
        bullish_signals += 1

    if state["medium_trend"] > 2:
        bullish_signals += 1

    if state["buy_pressure"] > 0.60:
        bullish_signals += 1

    if state["change5"] > 2:
        bullish_signals += 1

    if bullish_signals >= 3 and drawdown_from_high > -8:
        exit_score -= 18

    elif bullish_signals >= 2 and drawdown_from_high > -5:
        exit_score -= 10

    # Protezione dinamica dei profitti:
    # quando il profitto è positivo, il motore diventa più
    # sensibile a un deterioramento simultaneo dei segnali.
    if pnl_percent >= 50 and drawdown_from_high < -8:
        exit_score += 12
        reasons.append("protezione profitto importante")

    elif pnl_percent >= 25 and drawdown_from_high < -12:
        exit_score += 10
        reasons.append("protezione profitto")

    elif pnl_percent > 0 and drawdown_from_high < -18:
        exit_score += 8
        reasons.append("profitto a rischio")

    # Apprendimento prudenziale basato sulle ultime operazioni chiuse.
    exit_score += adaptive_learning_bias()

    exit_score = max(0, min(100, exit_score))

    # Evita di reagire a una singola oscillazione:
    # due scansioni consecutive sono richieste per le uscite normali.
    state_key = f"exit_signal_{address}"

    try:
        previous_count = int(get_state(state_key, "0"))
    except (ValueError, TypeError):
        previous_count = 0

    if exit_score >= ADAPTIVE_EXIT_THRESHOLD:

        current_count = previous_count + 1
        set_state(state_key, current_count)

        if exit_score >= 90:
            set_state(state_key, 0)
            return (
                True,
                "USCITA ADATTIVA URGENTE: "
                + ", ".join(reasons[:5]),
                exit_score
            )

        if current_count >= 2:
            set_state(state_key, 0)
            return (
                True,
                "USCITA ADATTIVA: "
                + ", ".join(reasons[:5]),
                exit_score
            )

    else:
        set_state(state_key, 0)

    return False, "Posizione mantenuta", exit_score


# ==========================================
# GESTIONE AVANZATA DELLE POSIZIONI
# ==========================================

def manage_positions():

    for position in get_positions():

        address = position[0]
        entry = safe_float(position[3])
        opened = position[7]

        if entry <= 0:
            continue

        pair = get_token_pair(address)

        if not pair:
            continue

        price = safe_float(pair.get("priceUsd"))

        if price <= 0:
            continue

        save_snapshot(address, price)
        update_highest(address, price)

        pnl_percent = (price / entry - 1) * 100

        should_exit, reason, exit_score = adaptive_exit_decision(
            position,
            pair,
            price
        )

        if should_exit:
            paper_sell(position, price, reason)
            continue

        state = adaptive_market_state(address, price, pair)

        try:
            opened_at = datetime.fromisoformat(opened)

            if opened_at.tzinfo is None:
                opened_at = opened_at.replace(tzinfo=timezone.utc)

            age_hours = (
                datetime.now(timezone.utc) - opened_at
            ).total_seconds() / 3600

        except Exception:
            age_hours = 0

        # Il time exit non è un take profit o uno stop loss fisso.
        # Interviene soltanto dopo molto tempo e con segnali deboli.
        if (
            age_hours >= TIME_STOP_HOURS * 2
            and pnl_percent < TIME_STOP_MIN_PNL
            and state["short_trend"] < 0
            and state["medium_trend"] < 0
            and state["buy_pressure"] < 0.45
        ):
            paper_sell(
                position,
                price,
                "TIME EXIT: capitale bloccato e deterioramento del trend"
            )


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

            if token["liquidity"] < MIN_EXPECTED_LIQUIDITY_USD:
                continue

            if token["buy_ratio"] < 0.48:
                continue

            if token["change_5m"] > 35 or token["change_1h"] > 120:
                continue

            # Controllo RugCheck prima di consentire un acquisto.
            # Se il servizio non risponde, il token non viene acquistato.
            rug = rugcheck_assessment(address)

            if not rug["available"]:
                log.warning(
                    "Token %s escluso: RugCheck non disponibile.",
                    token["symbol"]
                )
                continue

            if not rug["safe"]:
                log.warning(
                    "Token %s escluso da RugCheck: %s",
                    token["symbol"],
                    ", ".join(rug["reasons"][:3])
                )
                continue

            token["rugcheck_safe"] = True

            candidates.append(token)

        except Exception as e:
            log.warning("Analisi fallita %s: %s", address, e)

    candidates.sort(
        key=lambda item: (
            item["score"]
            + item.get("community_score", 0)
            + item.get("narrative_score", 0),
            item["volume_5m"],
            item["liquidity"]
        ),
        reverse=True
    )

    return candidates


# ==========================================
# FINE GESTIONE POSIZIONI
# ==========================================


# ==========================================
# NOTIFICHE TELEGRAM FEDE AI
# ==========================================

async def send_event_notifications(context):

    global pending_events

    events = list(pending_events)
    pending_events.clear()

    for event in events:

        side = event["side"]
        address = event["address"]

        symbol = html.escape(str(event.get("symbol", "???")))
        name = html.escape(str(event.get("name", symbol)))

        dex_url = f"https://dexscreener.com/solana/{address}"
        dex = html.escape(dex_url, quote=True)
        safe_address = html.escape(str(address))

        event.setdefault("_dm_sent", False)
        event.setdefault("_channel_sent", False)

        pnl_pct = 0.0

        if side == "BUY":

            message = (
                "🟢 <b>FEDE AI — ACQUISTO PAPER</b>\n\n"
                f"🪙 Token: <b>{name} ({symbol})</b>\n"
                f"💧 Liquidità: <b>${safe_float(event.get('liquidity')):,.2f}</b>\n"
                f"📊 Volume 5m: <b>${safe_float(event.get('volume_5m')):,.2f}</b>\n"
                f"📈 Prezzo di entrata: <code>${safe_float(event.get('price')):.10f}</code>\n\n"
                f"📍 Indirizzo:\n<code>{safe_address}</code>\n\n"
                f"🔎 <a href=\"{dex}\">Apri DexScreener</a>"
            )

        else:

            pnl = safe_float(event.get("pnl"))
            invested = safe_float(event.get("invested"))
            pnl_pct = pnl / invested * 100 if invested > 0 else 0.0

            result = "🟢 PROFITTO" if pnl >= 0 else "🔴 PERDITA"

            message = (
                "🔔 <b>FEDE AI — VENDITA PAPER</b>\n\n"
                f"🪙 Token: <b>{name} ({symbol})</b>\n"
                f"{result}: <b>${pnl:+.4f} ({pnl_pct:+.2f}%)</b>\n"
                f"📤 Prezzo di vendita: <code>${safe_float(event.get('price')):.10f}</code>\n\n"
                f"📍 Indirizzo:\n<code>{safe_address}</code>\n\n"
                f"🔎 <a href=\"{dex}\">Apri DexScreener</a>"
            )

        # NOTIFICA PRIVATA:
        # BUY con foto token, se disponibile.
        # SELL soltanto testo.
        if ADMIN_USER_ID and not event["_dm_sent"]:

            try:

                if side == "BUY" and event.get("image"):

                    try:
                        await context.bot.send_photo(
                            chat_id=int(ADMIN_USER_ID),
                            photo=event["image"],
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

                event["_dm_sent"] = True

            except Exception as exc:
                log.error(
                    "Notifica privata %s non inviata: %s",
                    side,
                    exc
                )

        # CANALE: SOLO VENDITE CON PROFITTO NETTO >= +50%.
        channel_eligible = (
            side == "SELL"
            and pnl_pct >= 50.0
        )

        if (
            channel_eligible
            and TELEGRAM_CHANNEL_ID
            and not event["_channel_sent"]
        ):

            try:

                chart = await asyncio.to_thread(
                    make_token_chart,
                    address,
                    symbol,
                    safe_float(event.get("entry")),
                    safe_float(event.get("market_price"))
                )

                if chart is not None:

                    await context.bot.send_photo(
                        chat_id=TELEGRAM_CHANNEL_ID,
                        photo=chart,
                        caption=message,
                        parse_mode="HTML"
                    )

                else:

                    await context.bot.send_message(
                        chat_id=TELEGRAM_CHANNEL_ID,
                        text=message,
                        parse_mode="HTML",
                        disable_web_page_preview=False
                    )

                event["_channel_sent"] = True

            except Exception as exc:

                log.error(
                    "Notifica canale non inviata per %s: %s",
                    symbol,
                    exc
                )

        dm_pending = (
            bool(ADMIN_USER_ID)
            and not event["_dm_sent"]
        )

        channel_pending = (
            channel_eligible
            and bool(TELEGRAM_CHANNEL_ID)
            and not event["_channel_sent"]
        )

        if dm_pending or channel_pending:
            pending_events.append(event)


# ==========================================
# FINE NOTIFICHE
# ==========================================
