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
# FEDE AI EVOLVED — INTELLIGENT PAPER ENGINE
# ==========================================

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
ADMIN_USER_ID = os.getenv("ADMIN_USER_ID", "")
TELEGRAM_CHANNEL_ID = os.getenv("TELEGRAM_CHANNEL_ID", "@FedeAIProfits").strip()

DB_FILE = "paper_trading.db"

CHANNEL_URL = "https://t.me/s/solearlytrending"
DEX_BASE = "https://api.dexscreener.com"

START_BALANCE = 10.00
TRADE_AMOUNT = 0.50
# Commissione swap già simulata: 1% in acquisto e 1% in vendita.
FEE_RATE = 0.01
# Slippage PAPER stimato per lato (0,5% in acquisto e in vendita).
PAPER_SLIPPAGE_RATE = 0.005
# Stime configurabili per ogni transazione Solana PAPER.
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

# Parametri storici mantenuti solo per compatibilità; non bloccano più gli acquisti.
MIN_SCORE = 0
MAX_OPEN_POSITIONS = 0
MAX_NEW_BUYS_PER_SCAN = 0
MAX_PORTFOLIO_EXPOSURE = 0.0
DAILY_DRAWDOWN_LIMIT = 0.0
MIN_EXPECTED_LIQUIDITY_USD = 5_000
ADAPTIVE_EXIT_THRESHOLD = 68
EMERGENCY_STOP_LOSS = 0.22   # protezione estrema, non take-profit
SNAPSHOT_LOOKBACK = 30

# Gestione rischio
STOP_LOSS = EMERGENCY_STOP_LOSS
TRAILING_ACTIVATION = 0.0
TRAILING_DISTANCE = 0.0

TIME_STOP_HOURS = 8
TIME_STOP_MIN_PNL = -8.0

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
    "User-Agent": "FEDE-AI-EVOLVED/5.0"
})

latest_candidates = {}

scan_lock = asyncio.Lock()

# Intelligence caches: reduce RPC/API load without inventing missing data.
WHALE_CACHE_SECONDS = 900
WHALE_CACHE = {}
SOLANA_RPC_URL = os.getenv("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com")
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

        position_columns = {r[1] for r in con.execute("PRAGMA table_info(positions)")}
        if "session_id" not in position_columns:
            con.execute("ALTER TABLE positions ADD COLUMN session_id TEXT")

        trade_columns = {r[1] for r in con.execute("PRAGMA table_info(trades)")}
        if "session_id" not in trade_columns:
            con.execute("ALTER TABLE trades ADD COLUMN session_id TEXT")

        
        # Migrazione delle posizioni aperte già presenti.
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

        # Dati di ingresso salvati per apprendere dalle caratteristiche dei trade.
        session_columns = {r[1] for r in con.execute("PRAGMA table_info(trade_sessions)")}
        if "entry_metrics" not in session_columns:
            con.execute("ALTER TABLE trade_sessions ADD COLUMN entry_metrics TEXT")

        con.execute("""
            CREATE TABLE IF NOT EXISTS trade_learning (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT UNIQUE,
                address TEXT,
                symbol TEXT,
                entry_metrics TEXT,
                realized_pnl REAL NOT NULL,
                closed TEXT NOT NULL
            )
        """)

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
    return [safe_float(r[0]) for r in reversed(rows) if safe_float(r[0]) > 0]



def adaptive_market_state(address, current_price, pair):
    """Analisi di trend, volatilità, pressione e accelerazione dei volumi."""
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

    volatility = (
        sum(abs(x) for x in returns) / len(returns)
        if returns else 0.0
    )

    txns = pair.get("txns") or {}
    m5 = txns.get("m5") or {}

    buys = safe_float(m5.get("buys"))
    sells = safe_float(m5.get("sells"))
    total = buys + sells

    buy_pressure = buys / max(total, 1)
    sell_pressure = sells / max(total, 1)

    volume = pair.get("volume") or {}
    volume_5m = safe_float(volume.get("m5"))
    volume_1h = safe_float(volume.get("h1"))

    expected_5m = max(volume_1h / 12, 1)
    volume_acceleration = volume_5m / expected_5m

    pc = pair.get("priceChange") or {}
    change5 = safe_float(pc.get("m5"))
    change1h = safe_float(pc.get("h1"))

    liquidity = safe_float((pair.get("liquidity") or {}).get("usd"))

    return {
        "short_trend": short_trend,
        "medium_trend": medium_trend,
        "drawdown": drawdown,
        "volatility": volatility,
        "buy_pressure": buy_pressure,
        "sell_pressure": sell_pressure,
        "change5": change5,
        "change1h": change1h,
        "liquidity": liquidity,
        "volume_acceleration": volume_acceleration,
        "volume_5m": volume_5m,
        "volume_1h": volume_1h,
        "transactions_5m": total,
        "history_points": len(history)
    }



def make_token_chart(address, symbol, entry=None, current=None):
    """Grafico locale dei prezzi registrati dal bot; Axiom resta link esterno."""
    history = get_price_history(address, 120)
    if current and (not history or history[-1] != current):
        history.append(current)
    if not history:
        return None
    fig, ax = plt.subplots(figsize=(8, 4.2))
    ax.plot(range(len(history)), history, linewidth=1.8, marker="o", markersize=3, label="Prezzo USD")
    if entry and entry > 0:
        ax.axhline(entry, linestyle="--", linewidth=1, label="Entrata")
    ax.set_title(f"{symbol} — FEDE AI price history")
    ax.set_xlabel("Snapshot (intervallo scansione)")
    ax.set_ylabel("Prezzo USD")
    ax.grid(True, alpha=.25)
    ax.legend(loc="best")
    fig.tight_layout()
    buffer = BytesIO()
    fig.savefig(buffer, format="png", dpi=130)
    plt.close(fig)
    buffer.seek(0)
    return buffer


def axiom_token_url(address):
    # Deep link alla pagina del token Axiom (Solana), identificato dal mint.
    return f"https://axiom.trade/t/{address}?chain=sol"


async def capture_axiom_chart(address, dex_url=None):
    """Cattura il grafico reale da Axiom, con fallback su DexScreener.

    Non richiede che il grafico sia un canvas diretto: controlla anche iframe
    e SVG, poi valida l'immagine per evitare screenshot completamente bianchi.
    """
    try:
        from playwright.async_api import async_playwright
        from PIL import Image, ImageStat
        import io
    except ImportError as exc:
        log.error("Dipendenza screenshot mancante: %s", exc)
        return None

    urls = [axiom_token_url(address), dex_url or f"https://dexscreener.com/solana/{address}"]

    def image_is_useful(png):
        try:
            with Image.open(io.BytesIO(png)).convert("RGB") as shot:
                sample = shot.resize((100, 70))
                stats = ImageStat.Stat(sample)
                variance = sum(stats.var) / 3
                pixels = list(sample.getdata())
                non_blank = sum(1 for r, g, b in pixels if not (r > 247 and g > 247 and b > 247))
                return variance >= 8 and non_blank / max(1, len(pixels)) >= 0.025
        except Exception:
            return False

    try:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(
                headless=True,
                args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu",
                      "--disable-blink-features=AutomationControlled"]
            )
            browser_context = await browser.new_context(
                viewport={"width": 1600, "height": 1100},
                device_scale_factor=1,
                color_scheme="dark",
                locale="en-US",
                ignore_https_errors=True
            )
            page = await browser_context.new_page()
            page.set_default_timeout(30000)
            result = None

            for index, url in enumerate(urls):
                try:
                    await page.goto(url, wait_until="domcontentloaded", timeout=60000)
                    # Lascia tempo alle app React e al widget del grafico di inizializzarsi.
                    await page.wait_for_timeout(18000)
                    chart_selector = "canvas:visible, iframe:visible, svg:visible"
                    try:
                        await page.locator(chart_selector).first.wait_for(state="visible", timeout=20000)
                    except Exception:
                        log.warning("Widget grafico non individuato su %s", url)
                        continue
                    await page.wait_for_timeout(3500)
                    png = await page.screenshot(type="png", full_page=False, animations="disabled")
                    if not png or len(png) < 10000 or not image_is_useful(png):
                        log.warning("Screenshot vuoto/non valido, provo il sito successivo: %s", url)
                        continue
                    result = BytesIO(png)
                    result.name = f"token_chart_{address}.png"
                    result.seek(0)
                    log.info("Grafico reale acquisito da %s per %s", "Axiom" if index == 0 else "DexScreener", address)
                    break
                except Exception as exc:
                    log.warning("Impossibile acquisire il grafico da %s: %s", url, exc)

            await browser.close()
            return result
    except Exception as exc:
        log.warning("Screenshot grafico non disponibile per %s: %s", address, exc)
        return None


def daily_realized_pnl():
    today = datetime.now(timezone.utc).date().isoformat()
    with db() as con:
        row = con.execute(
            "SELECT COALESCE(SUM(pnl),0) FROM trades WHERE side='SELL' AND substr(timestamp,1,10)=?",
            (today,)
        ).fetchone()
    return safe_float(row[0] if row else 0)


def get_open_exposure():
    with db() as con:
        row = con.execute("SELECT COALESCE(SUM(invested),0) FROM positions").fetchone()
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


# RugCheck: cache di 10 minuti; un errore API blocca nuovi acquisti,
# ma non provoca mai da solo la vendita di posizioni già aperte.
RUGCHECK_CACHE_SECONDS = 600
RUGCHECK_TIMEOUT_SECONDS = 12
RUGCHECK_CACHE = {}


def rugcheck_assessment(address):
    now = time.time()
    cached = RUGCHECK_CACHE.get(address)
    if cached and now - cached[0] < RUGCHECK_CACHE_SECONDS:
        return cached[1], cached[2]
    try:
        response = session.get(
            f"https://api.rugcheck.xyz/v1/tokens/{address}/report",
            timeout=RUGCHECK_TIMEOUT_SECONDS
        )
        response.raise_for_status()
        report = response.json()
        if not isinstance(report, dict) or not any(
            key in report for key in ("risks", "token", "score", "markets")
        ):
            raise ValueError("Report RugCheck non riconosciuto")
        risks = report.get("risks") or []
        if not isinstance(risks, list):
            raise ValueError("Formato rischi RugCheck non valido")
        reasons = []
        severe_words = ("danger", "critical", "high", "rug", "malicious", "honeypot", "scam")
        for risk in risks:
            if not isinstance(risk, dict):
                continue
            level = str(risk.get("level", "")).lower()
            name = str(risk.get("name", risk.get("description", "")))
            if any(word in f"{level} {name}".lower() for word in severe_words):
                reasons.append(name or level or "rischio grave")
        token_data = report.get("token") or {}
        if isinstance(token_data, dict):
            for authority in ("mintAuthority", "freezeAuthority"):
                value = token_data.get(authority)
                if value not in (None, "", False, "null", "None"):
                    reasons.append(f"{authority} attiva")
        status = "unsafe" if reasons else "safe"
        detail = ", ".join(dict.fromkeys(reasons)) if reasons else "nessun rischio critico rilevato"
        RUGCHECK_CACHE[address] = (now, status, detail)
        return status, detail
    except Exception as exc:
        log.warning("RugCheck non disponibile per %s: %s", address, exc)
        RUGCHECK_CACHE[address] = (now, "unavailable", str(exc))
        return "unavailable", str(exc)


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

def get_whale_metrics(token_address):
    """Stima concentrazione dei maggiori account token via Solana RPC.

    Non identifica i proprietari né deduce acquisti/vendite: misura solo la
    concentrazione dei primi 10 token account. Dati non disponibili = None.
    """
    now = time.time()
    cached = WHALE_CACHE.get(token_address)
    if cached and now - cached[0] < WHALE_CACHE_SECONDS:
        return cached[1]
    result = {"top10_concentration_pct": None, "largest_holder_pct": None,
              "whale_data_available": False}
    try:
        def rpc(method, params):
            response = session.post(SOLANA_RPC_URL, json={
                "jsonrpc": "2.0", "id": 1, "method": method, "params": params
            }, timeout=12)
            response.raise_for_status()
            payload = response.json()
            if payload.get("error") or "result" not in payload:
                return None
            return payload["result"]
        largest = rpc("getTokenLargestAccounts", [token_address, {"commitment": "confirmed"}])
        supply = rpc("getTokenSupply", [token_address, {"commitment": "confirmed"}])
        values = (largest or {}).get("value") or []
        supply_value = (supply or {}).get("value") or {}
        total_supply = safe_float(supply_value.get("uiAmount"),
                                  safe_float(supply_value.get("uiAmountString")))
        amounts = [safe_float(item.get("uiAmount"),
                              safe_float(item.get("uiAmountString"))) for item in values[:10]]
        if total_supply > 0 and amounts:
            result = {
                "top10_concentration_pct": min(100.0, sum(amounts) / total_supply * 100),
                "largest_holder_pct": min(100.0, max(amounts) / total_supply * 100),
                "whale_data_available": True
            }
    except Exception as exc:
        log.debug("Whale concentration non disponibile per %s: %s", token_address, exc)
    WHALE_CACHE[token_address] = (now, result)
    return result


def classify_market_regime(tokens):
    """Classifica il contesto osservato nell'universo token scansionato."""
    if not tokens:
        return {"regime": "unknown", "breadth": 0.0, "avg_change_5m": 0.0}
    breadth = sum(1 for t in tokens if safe_float(t.get("change_5m")) > 0
                  and safe_float(t.get("change_1h")) > 0) / len(tokens)
    avg5 = sum(safe_float(t.get("change_5m")) for t in tokens) / len(tokens)
    avg1h = sum(safe_float(t.get("change_1h")) for t in tokens) / len(tokens)
    if breadth >= 0.65 and avg5 > 0 and avg1h > 0:
        regime = "risk_on_expansion"
    elif breadth <= 0.30 and avg5 < 0 and avg1h < 0:
        regime = "risk_off_contraction"
    elif avg5 > 0 and avg1h < 0:
        regime = "short_rebound"
    elif avg5 < 0 and avg1h > 0:
        regime = "cooling_pullback"
    else:
        regime = "sideways_mixed"
    return {"regime": regime, "breadth": breadth, "avg_change_5m": avg5,
            "avg_change_1h": avg1h}



def pump_intelligence(
    volume_5m, volume_1h, buys, sells, change_5m,
    change_1h, liquidity, market_cap, age_minutes
):
    """Valuta accelerazione, domanda, momentum e qualità del mercato."""

    score = 0.0

    expected_5m = max(volume_1h / 12.0, 1.0)
    acceleration = volume_5m / expected_5m

    total = buys + sells
    buy_pressure = buys / max(total, 1.0)

    # Accelerazione dei volumi.
    if acceleration >= 3.0:
        score += 24
    elif acceleration >= 2.0:
        score += 19
    elif acceleration >= 1.4:
        score += 14
    elif acceleration >= 1.0:
        score += 8

    # Attività reale osservata.
    if total >= 50:
        score += 14
    elif total >= 25:
        score += 11
    elif total >= 10:
        score += 7
    elif total >= 5:
        score += 3

    # Pressione degli acquisti.
    if 0.58 <= buy_pressure <= 0.80:
        score += 18
    elif 0.52 <= buy_pressure < 0.58:
        score += 12
    elif 0.80 < buy_pressure <= 0.90:
        score += 9
    elif buy_pressure > 0.90:
        score -= 5

    # Movimento iniziale, senza inseguire pump già verticali.
    if 2 <= change_5m <= 12:
        score += 12
    elif 0 < change_5m < 2:
        score += 7
    elif change_5m > 25:
        score -= 8
    elif change_5m < -5:
        score -= 10

    if 3 <= change_1h <= 40:
        score += 10
    elif 0 < change_1h < 3:
        score += 5
    elif change_1h > 80:
        score -= 8
    elif change_1h < -10:
        score -= 10

    # Liquidità relativa.
    if liquidity > 0 and market_cap > 0:
        ratio = liquidity / market_cap

        if ratio >= 0.12:
            score += 10
        elif ratio >= 0.06:
            score += 7
        elif ratio >= 0.03:
            score += 3
        else:
            score -= 8

    # Età della coppia.
    if age_minutes is not None:
        if 10 <= age_minutes <= 240:
            score += 8
        elif 5 <= age_minutes < 10:
            score += 4
        elif age_minutes > 1440:
            score -= 3

    return (
        round(max(0.0, min(100.0, score))),
        round(acceleration, 2),
        round(buy_pressure, 4)
    )



def optimize_entry_score(token):
    """Premia accelerazione sana e penalizza gli ingressi tardivi."""

    pump = safe_float(token.get("pump_score"))
    acceleration = safe_float(token.get("volume_acceleration"))
    change5 = safe_float(token.get("change_5m"))
    change1h = safe_float(token.get("change_1h"))
    buy_ratio = safe_float(token.get("buy_ratio"))
    liquidity_ratio = safe_float(token.get("liquidity_mc_ratio"))

    score = pump * 0.60

    if 1.2 <= acceleration <= 3.5:
        score += 14
    elif 3.5 < acceleration <= 5:
        score += 7
    elif acceleration > 5:
        score -= 5
    elif acceleration < 0.7:
        score -= 8

    if 1 <= change5 <= 10:
        score += 10
    elif 10 < change5 <= 18:
        score += 5
    elif change5 > 25:
        score -= 12
    elif change5 < -3:
        score -= 10

    if 3 <= change1h <= 40:
        score += 8
    elif change1h > 70:
        score -= 10
    elif change1h < -10:
        score -= 10

    if 0.55 <= buy_ratio <= 0.82:
        score += 8
    elif buy_ratio > 0.90:
        score -= 6

    if liquidity_ratio >= 0.10:
        score += 6
    elif liquidity_ratio < 0.04:
        score -= 8

    if token.get("market_regime") == "risk_on_expansion":
        score += 6
    elif token.get("market_regime") == "risk_off_contraction":
        score -= 8

    whale = token.get("whale_top10_concentration_pct")

    if whale is not None:
        whale = safe_float(whale)

        if whale >= 80:
            score -= 15
        elif whale >= 65:
            score -= 9
        elif whale >= 50:
            score -= 4

    return round(max(0.0, min(100.0, score)), 2)



def learning_feature_adjustment(token):
    """Confronta il nuovo token con le caratteristiche dei trade passati."""

    import json

    try:
        with db() as con:
            rows = con.execute("""
                SELECT entry_metrics, realized_pnl
                FROM trade_learning
                WHERE entry_metrics IS NOT NULL
                ORDER BY id DESC
                LIMIT 200
            """).fetchall()

        samples = []

        for raw, pnl in rows:
            try:
                metrics = json.loads(raw or "{}")

                if not metrics:
                    continue

                samples.append((metrics, safe_float(pnl)))

            except Exception:
                continue

        if len(samples) < 15:
            return 0.0

        def features(data):
            return [
                safe_float(data.get("pump_score")) / 100,
                min(5, safe_float(data.get("volume_acceleration"))) / 5,
                safe_float(data.get("buy_ratio")),
                max(-1, min(1, safe_float(data.get("change_5m")) / 30)),
                max(-1, min(1, safe_float(data.get("change_1h")) / 100)),
            ]

        target = features(token)
        comparisons = []

        for metrics, pnl in samples:
            old = features(metrics)

            distance = math.sqrt(sum(
                (a - b) ** 2 for a, b in zip(target, old)
            ) / len(target))

            similarity = 1 / (0.10 + distance)

            comparisons.append((similarity, pnl))

        comparisons.sort(reverse=True)
        nearest = comparisons[:12]

        if len(nearest) < 5:
            return 0.0

        total_weight = sum(weight for weight, _ in nearest)

        if total_weight <= 0:
            return 0.0

        expected_pnl = sum(
            weight * pnl for weight, pnl in nearest
        ) / total_weight

        normalized = expected_pnl / max(TRADE_AMOUNT, 0.01)

        return round(max(-6.0, min(6.0, normalized * 5)), 2)

    except Exception as exc:
        log.warning("Apprendimento non disponibile: %s", exc)
        return 0.0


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

    # Community e narrativa: segnali pubblici disponibili nei metadati DexScreener.
    info = pair.get("info") or {}
    socials = info.get("socials") or []
    websites = info.get("websites") or []
    social_count = len(socials) if isinstance(socials, list) else 0
    website_count = len(websites) if isinstance(websites, list) else 0
    base = pair.get("baseToken") or {}
    narrative_text = " ".join([
        str(base.get("name", "")), str(base.get("symbol", "")),
        str(info.get("description", ""))
    ]).lower()
    narrative_terms = ("ai", "agent", "meme", "gaming", "game", "infra", "defi", "community", "launch")
    narrative_hits = sum(1 for term in narrative_terms if term in narrative_text)
    community_score = min(6, social_count * 2 + website_count)
    narrative_score = min(4, narrative_hits)
    score += community_score + narrative_score

    # Bonus provenienza dal canale Telegram, non decisivo da solo.
    if address in telegram_candidates:
        score += 2

    score = max(0, min(100, score))

    pump_score, volume_acceleration, pump_buy_pressure = pump_intelligence(
        volume_5m, volume_1h, buys, sells, change_5m, change_1h,
        liquidity, market_cap, age_minutes
    )
    whale = get_whale_metrics(address)
    whale_penalty = 0
    top10 = whale.get("top10_concentration_pct")
    largest_holder = whale.get("largest_holder_pct")
    if top10 is not None:
        if top10 >= 80: whale_penalty = 12
        elif top10 >= 65: whale_penalty = 7
        elif top10 >= 50: whale_penalty = 3
        score = max(0, score - whale_penalty)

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
        "pump_score": pump_score,
        "volume_acceleration": volume_acceleration,
        "pump_buy_pressure": pump_buy_pressure,
        "whale_top10_concentration_pct": top10,
        "whale_largest_holder_pct": largest_holder,
        "whale_data_available": whale.get("whale_data_available", False),
        "whale_concentration_penalty": whale_penalty,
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
    price = safe_float((data or {}).get("solana", {}).get("usd"))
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

    import json

    address = str(token.get("address") or "").strip()
    symbol = str(token.get("symbol") or "UNKNOWN")
    name = str(token.get("name") or symbol)

    price = safe_float(token.get("price"))

    # Controlli fondamentali sui dati.
    if not address or price <= 0:
        log.warning("Acquisto rifiutato: indirizzo o prezzo non valido.")
        return False

    liquidity = safe_float(token.get("liquidity"))

    if liquidity <= 0:
        log.warning("Acquisto rifiutato %s: liquidità non valida.", symbol)
        return False

    score = safe_float(token.get("score"))
    pump_score = safe_float(token.get("pump_score"))
    entry_score = safe_float(token.get("entry_score"))

    network_fee = paper_network_fee_usd()
    total_debit = TRADE_AMOUNT + network_fee

    if total_debit <= 0:
        return False

    execution_price = price * (1 + PAPER_SLIPPAGE_RATE)

    if execution_price <= 0:
        return False

    quantity = (
        TRADE_AMOUNT * (1 - FEE_RATE)
    ) / execution_price

    if quantity <= 0:
        return False

    session_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).isoformat()

    entry_metrics = {
        "score": score,
        "pump_score": pump_score,
        "entry_score": entry_score,
        "volume_acceleration": safe_float(
            token.get("volume_acceleration")
        ),
        "buy_ratio": safe_float(token.get("buy_ratio")),
        "change_5m": safe_float(token.get("change_5m")),
        "change_1h": safe_float(token.get("change_1h")),
        "liquidity": liquidity,
        "market_cap": safe_float(token.get("market_cap")),
        "volume_5m": safe_float(token.get("volume_5m")),
        "volume_1h": safe_float(token.get("volume_1h")),
        "whale_top10_concentration_pct": token.get(
            "whale_top10_concentration_pct"
        ),
        "market_regime": token.get("market_regime", "unknown"),
        "entry_price": execution_price,
        "market_price": price,
        "entry_timestamp": now
    }

    try:
        with db() as con:

            balance_row = con.execute(
                "SELECT balance FROM account WHERE id=1"
            ).fetchone()

            if not balance_row:
                log.error("Account PAPER non trovato.")
                return False

            balance = safe_float(balance_row[0])

            if balance < total_debit:
                log.info(
                    "Saldo insufficiente per %s: $%.4f",
                    symbol,
                    balance
                )
                return False

            existing = con.execute(
                "SELECT address FROM positions WHERE address=?",
                (address,)
            ).fetchone()

            if existing:
                log.info("Posizione già aperta su %s.", symbol)
                return False

            con.execute(
                "UPDATE account SET balance=balance-? WHERE id=1",
                (total_debit,)
            )

            con.execute("""
                INSERT INTO trade_sessions
                (session_id, address, symbol, opened,
                 invested_total, entry_metrics)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (
                session_id,
                address,
                symbol,
                now,
                total_debit,
                json.dumps(entry_metrics, separators=(",", ":"))
            ))

            con.execute("""
                INSERT INTO positions
                (address, symbol, name, entry, quantity, invested,
                 highest, opened, session_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                address,
                symbol,
                name,
                execution_price,
                quantity,
                total_debit,
                execution_price,
                now,
                session_id
            ))

            con.execute("""
                INSERT INTO trades
                (address, symbol, side, price, quantity,
                 pnl, timestamp, session_id)
                VALUES (?, ?, 'BUY', ?, ?, 0, ?, ?)
            """, (
                address,
                symbol,
                execution_price,
                quantity,
                now,
                session_id
            ))

            con.execute("""
                INSERT INTO snapshots(address, price, timestamp)
                VALUES (?, ?, ?)
            """, (address, price, now))

        pending_events.append({
            "side": "BUY",
            "symbol": symbol,
            "name": name,
            "address": address,
            "price": execution_price,
            "market_price": price,
            "amount": TRADE_AMOUNT,
            "network_fee": network_fee,
            "score": score,
            "pump_score": pump_score,
            "entry_score": entry_score,
            "url": token.get("url", ""),
            "image": token.get("image", ""),
            "liquidity": liquidity,
            "volume_5m": safe_float(token.get("volume_5m")),
            "axiom_url": token.get("axiom_url") or axiom_token_url(address),
            "entry": execution_price
        })

        log.info(
            "PAPER BUY %s | Score %.1f | Pump %.1f | Entry %.1f | "
            "Investimento $%.4f | Quantità %.8f",
            symbol,
            score,
            pump_score,
            entry_score,
            total_debit,
            quantity
        )

        return True

    except Exception:
        log.exception("Errore PAPER BUY %s (%s)", symbol, address)
        return False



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
    proceeds = max(0.0, quantity * execution_price * (1 - FEE_RATE) - network_fee)
    pnl = proceeds - invested
    now = datetime.now(timezone.utc).isoformat()

    with db() as con:
        current = con.execute(
            "SELECT address FROM positions WHERE address=?", (address,)
        ).fetchone()
        if not current:
            return False

        con.execute(
            "UPDATE account SET balance=balance+? WHERE id=1", (proceeds,)
        )
        con.execute("DELETE FROM positions WHERE address=?", (address,))
        con.execute("""
            INSERT INTO trades
            (address, symbol, side, price, quantity, pnl, timestamp, session_id)
            VALUES (?, ?, 'SELL', ?, ?, ?, ?, ?)
        """, (address, symbol, execution_price, quantity, pnl, now, session_id))

        if session_id:
            con.execute("""
                UPDATE trade_sessions
                SET realized_proceeds=realized_proceeds+?,
                    realized_pnl=realized_pnl+?,
                    closed=?, is_closed=1
                WHERE session_id=?
            """, (proceeds, pnl, now, session_id))
            session_row = con.execute(
                "SELECT address, symbol, entry_metrics, realized_pnl FROM trade_sessions WHERE session_id=?",
                (session_id,)
            ).fetchone()
            if session_row:
                con.execute("""
                    INSERT OR REPLACE INTO trade_learning
                    (session_id, address, symbol, entry_metrics, realized_pnl, closed)
                    VALUES (?, ?, ?, ?, ?, ?)
                """, (session_id, session_row[0], session_row[1], session_row[2],
                      safe_float(session_row[3]), now))

    pending_events.append({
        "side": "SELL", "symbol": symbol, "name": position[2], "address": address,
        "price": execution_price, "market_price": price, "proceeds": proceeds, "pnl": pnl,
        "network_fee": network_fee, "reason": reason, "invested": invested,
        "url": f"https://dexscreener.com/solana/{address}",
        "axiom_url": axiom_token_url(address), "entry": safe_float(position[3])
    })
    log.info("PAPER SELL %s | PNL %.4f | fee rete %.6f | slippage %.2f%% | %s",
             symbol, pnl, network_fee, PAPER_SLIPPAGE_RATE * 100, reason)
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
        0.0, sell_quantity * execution_price * (1 - FEE_RATE) - network_fee
    )
    pnl = proceeds - allocated_invested
    now = datetime.now(timezone.utc).isoformat()

    with db() as con:
        current = con.execute(
            "SELECT quantity FROM positions WHERE address=?", (address,)
        ).fetchone()
        if not current:
            return False

        con.execute(
            "UPDATE account SET balance=balance+? WHERE id=1", (proceeds,)
        )
        con.execute("""
            UPDATE positions SET quantity=?, invested=? WHERE address=?
        """, (remaining_quantity, remaining_invested, address))
        con.execute("""
            INSERT INTO trades
            (address, symbol, side, price, quantity, pnl, timestamp, session_id)
            VALUES (?, ?, 'SELL', ?, ?, ?, ?, ?)
        """, (address, symbol, execution_price, sell_quantity, pnl, now, session_id))

        if session_id:
            con.execute("""
                UPDATE trade_sessions
                SET realized_proceeds=realized_proceeds+?,
                    realized_pnl=realized_pnl+?
                WHERE session_id=?
            """, (proceeds, pnl, session_id))

    pending_events.append({
        "side": "SELL", "symbol": symbol, "name": position[2], "address": address,
        "price": execution_price, "market_price": price, "proceeds": proceeds, "pnl": pnl,
        "network_fee": network_fee, "reason": reason, "invested": allocated_invested,
        "url": f"https://dexscreener.com/solana/{address}",
        "axiom_url": axiom_token_url(address), "entry": safe_float(position[3])
    })
    log.info("PAPER PARTIAL SELL %s | %.1f%% | PNL %.4f | fee %.6f | slippage %.2f%% | %s",
             symbol, percent, pnl, network_fee, PAPER_SLIPPAGE_RATE * 100, reason)
    return True


# ==========================================
# FINE MOTORE PAPER
# ==========================================
# ==========================================
# GESTIONE AVANZATA DELLE POSIZIONI
# ==========================================

def adaptive_learning_bias():
    """Apprendimento prudente dai trade chiusi: varia la soglia al massimo di 5 punti."""
    with db() as con:
        rows = con.execute("""
            SELECT realized_pnl FROM trade_sessions
            WHERE is_closed=1 ORDER BY closed DESC LIMIT 30
        """).fetchall()
    values = [safe_float(row[0]) for row in rows]
    if len(values) < 5:
        return 0.0
    win_rate = sum(1 for value in values if value > 0) / len(values)
    return max(-5.0, min(5.0, (0.50 - win_rate) * 10.0))



def adaptive_exit_decision(address, state, pnl_percent):
    """Uscita adattiva: nessun Take Profit fisso e nessun limite giornaliero."""

    score = 0
    reasons = []

    if state["short_trend"] < -3:
        score += 18
        reasons.append("trend breve negativo")

    if state["medium_trend"] < -6:
        score += 18
        reasons.append("trend medio negativo")

    if state["sell_pressure"] > 0.65:
        score += 18
        reasons.append("pressione vendite elevata")
    elif state["buy_pressure"] < 0.35:
        score += 12
        reasons.append("domanda debole")

    if state["change5"] < -8:
        score += 20
        reasons.append("crollo momentum breve")
    elif state["change5"] < -4:
        score += 10
        reasons.append("momentum in deterioramento")

    if state["change1h"] < -15:
        score += 15
        reasons.append("momentum orario molto negativo")

    if state["drawdown"] < -15:
        score += 18
        reasons.append("forte perdita dal massimo")
    elif state["drawdown"] < -9:
        score += 9
        reasons.append("ritracciamento dal massimo")

    if state["volume_acceleration"] < 0.45:
        if state["change5"] < 0:
            score += 10
            reasons.append("volumi in forte calo")

    if state["liquidity"] < MIN_EXPECTED_LIQUIDITY_USD * 0.60:
        score += 25
        reasons.append("liquidità molto ridotta")

    if state["volatility"] > 12 and state["drawdown"] < -8:
        score += 8
        reasons.append("volatilità elevata e perdita di forza")

    if pnl_percent > 0 and state["drawdown"] < -8 and score >= 35:
        score += 8
        reasons.append("protezione del profitto")

    volatility = safe_float(state.get("volatility"))

    threshold = max(
        58.0,
        min(
            82.0,
            ADAPTIVE_EXIT_THRESHOLD
            + adaptive_learning_bias()
            + min(7.0, max(0.0, volatility * 0.25))
        )
    )

    signal_key = f"adaptive_exit_signal_{address}"

    if score >= 90:
        set_state(signal_key, 0)
        return True, score, reasons, "segnale critico immediato"

    if score >= threshold:
        consecutive = int(safe_float(get_state(signal_key, "0"))) + 1
        set_state(signal_key, consecutive)

        if consecutive >= 2:
            set_state(signal_key, 0)
            return True, score, reasons, "conferma su due scansioni"

    else:
        set_state(signal_key, 0)

    return False, score, reasons, ""



def manage_positions():
    """Gestione evoluta delle posizioni PAPER con uscite adattive."""

    for position in get_positions():

        try:
            address = position[0]
            entry = safe_float(position[3])
            highest = safe_float(position[6])
            opened = position[7]

            if entry <= 0:
                continue

            pair = get_token_pair(address)

            if not pair:
                log.warning("Prezzo non disponibile per %s", address)
                continue

            price = safe_float(pair.get("priceUsd"))

            if price <= 0:
                continue

            save_snapshot(address, price)
            update_highest(address, price)

            highest = max(highest, price)

            pnl_percent = (price / entry - 1) * 100
            peak_gain_pct = (highest / entry - 1) * 100
            peak_drawdown_pct = (
                (price / highest - 1) * 100
                if highest > 0 else 0
            )

            state = adaptive_market_state(
                address,
                price,
                pair
            )

            # 1. CONTROLLO RUGCHECK
            try:
                rug_status, rug_detail = rugcheck_assessment(address)

                if rug_status == "unsafe":
                    paper_sell(
                        position,
                        price,
                        f"RUGCHECK: {rug_detail}"
                    )
                    continue

            except Exception:
                log.exception("Errore RugCheck %s", address)

            # 2. CONTROLLO LIQUIDITÀ
            liquidity = safe_float(state.get("liquidity"))

            if (
                liquidity > 0
                and liquidity < MIN_EXPECTED_LIQUIDITY_USD * 0.45
            ):
                paper_sell(
                    position,
                    price,
                    "EMERGENZA: liquidità collassata"
                )
                continue

            # 3. PROTEZIONE ADATTIVA DEI PROFITTI
            if peak_gain_pct >= 12:

                volatility = safe_float(
                    state.get("volatility")
                )

                trail_distance = min(
                    30.0,
                    max(
                        7.0,
                        9.0 + volatility * 0.8
                    )
                )

                # Più profitto accumulato = maggiore attenzione
                # alla perdita di momentum.
                if peak_gain_pct >= 50:
                    trail_distance = min(
                        trail_distance,
                        18.0
                    )

                if peak_gain_pct >= 100:
                    trail_distance = min(
                        trail_distance,
                        14.0
                    )

                if (
                    peak_drawdown_pct <= -trail_distance
                    and pnl_percent > 0
                ):
                    paper_sell(
                        position,
                        price,
                        (
                            "ADAPTIVE PROFIT PROTECTION: "
                            f"ritracciamento {peak_drawdown_pct:.1f}% "
                            f"dal massimo, profitto attuale "
                            f"{pnl_percent:.1f}%"
                        )
                    )
                    continue

            # 4. RILEVAMENTO DISTRIBUZIONE
            sell_pressure = safe_float(
                state.get("sell_pressure")
            )

            buy_pressure = safe_float(
                state.get("buy_pressure")
            )

            change5 = safe_float(
                state.get("change5")
            )

            change1h = safe_float(
                state.get("change1h")
            )

            distribution_score = 0

            if sell_pressure >= 0.70:
                distribution_score += 25

            if buy_pressure <= 0.30:
                distribution_score += 20

            if change5 <= -5:
                distribution_score += 20

            if change1h <= -12:
                distribution_score += 15

            if peak_drawdown_pct <= -10:
                distribution_score += 15

            if (
                distribution_score >= 65
                and pnl_percent > 0
            ):
                paper_sell(
                    position,
                    price,
                    (
                        "DISTRIBUTION DETECTED: "
                        f"score {distribution_score}/100"
                    )
                )
                continue

            # 5. USCITA AI ADATTIVA
            should_exit, exit_score, reasons, confirmation = (
                adaptive_exit_decision(
                    address,
                    state,
                    pnl_percent
                )
            )

            if should_exit:
                detail = ", ".join(reasons)

                paper_sell(
                    position,
                    price,
                    (
                        f"AI ADAPTIVE EXIT ({exit_score:.0f}): "
                        f"{detail}; {confirmation}"
                    )
                )
                continue

            # 6. TIME EXIT INTELLIGENTE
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
                age_hours >= TIME_STOP_HOURS * 2
                and state["short_trend"] < 0
                and state["medium_trend"] < 0
                and buy_pressure < 0.45
            ):
                paper_sell(
                    position,
                    price,
                    "TIME EXIT: momentum debole persistente"
                )
                continue

            log.info(
                "POSITION %s | PNL %.2f%% | PEAK %.2f%% | "
                "DRAWDOWN %.2f%% | DISTRIBUTION %s",
                position[1],
                pnl_percent,
                peak_gain_pct,
                peak_drawdown_pct,
                distribution_score
            )

        except Exception:
            log.exception(
                "Errore gestione posizione %s",
                position[0] if position else "UNKNOWN"
            )
            continue


# ==========================================
# CLASSIFICA DEI MIGLIORI TOKEN
# ==========================================


def rank_candidates(addresses):

    candidates = []
    analyzed = 0
    excluded = 0

    seen = set()

    for address in addresses:

        try:
            address = str(address).strip()

            if not address or address in seen:
                continue

            seen.add(address)
            analyzed += 1

            token = analyze_pair(address)

            if not token:
                excluded += 1
                continue

            # Verifica dei dati fondamentali.
            liquidity = safe_float(token.get("liquidity"))
            price = safe_float(token.get("price"))
            market_cap = safe_float(token.get("market_cap"))

            if price <= 0 or liquidity < MIN_EXPECTED_LIQUIDITY_USD:
                excluded += 1
                continue

            if market_cap <= 0:
                excluded += 1
                continue

            # Rapporto liquidità / market cap.
            liquidity_ratio = liquidity / market_cap

            token["liquidity_mc_ratio"] = liquidity_ratio

            if liquidity_ratio < 0.02:
                excluded += 1
                continue

            # Controllo RugCheck.
            rug_status, rug_detail = rugcheck_assessment(address)

            if rug_status != "safe":
                log.warning(
                    "Token escluso RugCheck (%s): %s | %s",
                    rug_status,
                    address,
                    rug_detail
                )
                excluded += 1
                continue

            # Metriche di mercato.
            volume5 = safe_float(token.get("volume_5m"))
            volume1h = safe_float(token.get("volume_1h"))

            acceleration = volume5 / max(volume1h / 12, 1)

            token["volume_acceleration"] = acceleration

            buys = safe_float(token.get("buys_5m"))
            sells = safe_float(token.get("sells_5m"))

            buy_ratio = buys / max(buys + sells, 1)

            token["buy_ratio"] = buy_ratio

            change5 = safe_float(token.get("change_5m"))
            change1h = safe_float(token.get("change_1h"))

            token["change_5m"] = change5
            token["change_1h"] = change1h

            # Valutazione anticipata del pump.
            pump_score, acceleration, buy_pressure = pump_intelligence(
                volume5,
                volume1h,
                buys,
                sells,
                change5,
                change1h,
                liquidity,
                market_cap,
                token.get("age_minutes")
            )

            token["pump_score"] = pump_score
            token["volume_acceleration"] = acceleration
            token["buy_ratio"] = buy_pressure

            # Penalità per eccesso di concentrazione.
            whale_concentration = token.get(
                "whale_top10_concentration_pct"
            )

            if whale_concentration is not None:
                whale_concentration = safe_float(
                    whale_concentration
                )

                if whale_concentration >= 85:
                    log.warning(
                        "Concentrazione elevata: %s %.1f%%",
                        address,
                        whale_concentration
                    )

            # Registra candidato.
            candidates.append(token)

        except Exception as e:
            excluded += 1

            log.warning(
                "Analisi fallita %s: %s",
                address,
                e
            )

    # Analisi generale del mercato.
    regime = classify_market_regime(candidates)

    for item in candidates:

        item["market_regime"] = regime["regime"]
        item["market_breadth"] = regime["breadth"]

        # Punteggio di ingresso.
        entry_score = optimize_entry_score(item)

        # Apprendimento storico.
        learning_adjustment = learning_feature_adjustment(item)

        item["learning_adjustment"] = learning_adjustment

        item["entry_score"] = round(
            max(
                0,
                min(
                    100,
                    entry_score + learning_adjustment
                )
            ),
            2
        )

        # Punteggio complessivo.
        item["final_score"] = round(
            (
                safe_float(item.get("score")) * 0.35
                + safe_float(item.get("pump_score")) * 0.25
                + safe_float(item.get("entry_score")) * 0.40
            ),
            2
        )

    # Ranking finale.
    candidates.sort(
        key=lambda item: (
            safe_float(item.get("final_score")),
            safe_float(item.get("entry_score")),
            safe_float(item.get("pump_score")),
            safe_float(item.get("volume_5m")),
            safe_float(item.get("liquidity"))
        ),
        reverse=True
    )

    log.info(
        "RANKING COMPLETATO | analizzati=%s | validi=%s | esclusi=%s | regime=%s",
        analyzed,
        len(candidates),
        excluded,
        regime.get("regime", "unknown")
    )

    return candidates



# ==========================================
# FINE GESTIONE POSIZIONI
# ==========================================
# ==========================================
# NOTIFICHE TELEGRAM FEDE AI
# ==========================================

async def send_event_notifications(context):
    """DM essenziali; il canale riceve solo vendite con PnL netto >= +50%."""
    global pending_events
    events = list(pending_events)
    pending_events.clear()
    admin_target = int(ADMIN_USER_ID) if ADMIN_USER_ID else None
    channel_target = TELEGRAM_CHANNEL_ID if TELEGRAM_CHANNEL_ID else None

    for event in events:
        side = event["side"]
        address = event["address"]
        symbol = html.escape(str(event.get("symbol") or "???"))
        name = html.escape(str(event.get("name") or event.get("symbol") or "Token"))
        dex_url = html.escape(event.get("url") or f"https://dexscreener.com/solana/{address}", quote=True)
        if side == "BUY":
            message = (
                "🟢 <b>ACQUISTO PAPER</b>\n\n"
                f"🪙 {name} (<b>{symbol}</b>)\n"
                f"💧 Liquidità: ${safe_float(event.get('liquidity')):,.0f}\n"
                f"📊 Volume 5m: ${safe_float(event.get('volume_5m')):,.0f}\n"
                f"💵 Prezzo entrata: ${safe_float(event.get('entry')):.10f}\n"
                f"📍 <code>{address}</code>\n"
                f"🔎 <a href=\"{dex_url}\">DexScreener</a>"
            )
            pnl_pct = None
        else:
            pnl = safe_float(event.get("pnl"))
            invested = safe_float(event.get("invested"))
            pnl_pct = (pnl / invested * 100) if invested > 0 else 0.0
            message = (
                "🔔 <b>VENDITA PAPER</b>\n\n"
                f"🪙 {name} (<b>{symbol}</b>)\n"
                f"💰 PnL netto: <b>${pnl:+.4f} ({pnl_pct:+.2f}%)</b>\n"
                f"💵 Prezzo vendita: ${safe_float(event.get('price')):.10f}\n"
                f"📍 <code>{address}</code>\n"
                f"🔎 <a href=\"{dex_url}\">DexScreener</a>"
            )

        publish_to_channel = (channel_target is not None and side == "SELL"
                              and pnl_pct is not None and pnl_pct >= 50.0)
        delivery_failed = False
        # DM personale: niente grafici; foto token solo per BUY se disponibile.
        if admin_target is not None:
            try:
                if side == "BUY" and event.get("image"):
                    try:
                        await context.bot.send_photo(chat_id=admin_target, photo=event["image"],
                                                     caption=message, parse_mode="HTML")
                    except Exception as photo_exc:
                        log.warning("Foto token non inviata per %s: %s", symbol, photo_exc)
                        await context.bot.send_message(chat_id=admin_target, text=message, parse_mode="HTML")
                else:
                    await context.bot.send_message(chat_id=admin_target, text=message, parse_mode="HTML")
            except Exception as exc:
                delivery_failed = True
                log.error("Notifica privata %s non inviata: %s", side, exc)

        if publish_to_channel:
            channel_message = ("🏆 <b>FEDE AI PROFITS — PROFITTO REALIZZATO</b>\n"
                               f"🟢 <b>{pnl_pct:+.2f}% NETTO</b>\n\n" + message)
            try:
                chart = await capture_axiom_chart(address, event.get("url"))
                if chart is not None:
                    chart.seek(0)
                    await context.bot.send_photo(chat_id=channel_target, photo=chart,
                                                 caption=channel_message, parse_mode="HTML")
                else:
                    await context.bot.send_message(chat_id=channel_target, text=channel_message,
                                                   parse_mode="HTML", disable_web_page_preview=False)
                log.info("Pubblicata vendita +%.2f%% nel canale %s", pnl_pct, channel_target)
            except Exception as exc:
                delivery_failed = True
                log.error("Pubblicazione nel canale non riuscita: %s", exc)
        if delivery_failed:
            pending_events.append(event)


# ==========================================
# FINE NOTIFICHE
# ==========================================
# ==========================================
# SCANSIONE INTELLIGENTE FEDE AI
# ==========================================


async def run_scan(context=None):

    global latest_candidates

    if scan_lock.locked():
        log.info("Scansione già in corso.")
        return

    async with scan_lock:
        try:
            log.info("Avvio scansione FEDE AI EVOLVED")

            addresses = await asyncio.to_thread(discover_tokens)

            latest_candidates = {}

            candidates = await asyncio.to_thread(
                rank_candidates,
                addresses
            )

            # Ordina i candidati privilegiando qualità e punteggio.
            candidates = sorted(
                candidates,
                key=lambda token: (
                    safe_float(token.get("score")),
                    safe_float(token.get("pump_score")),
                    safe_float(token.get("entry_score"))
                ),
                reverse=True
            )

            # Elimina indirizzi duplicati e candidati incompleti.
            unique_candidates = []
            seen_addresses = set()

            for token in candidates:
                address = str(token.get("address") or "").strip()

                if not address or address in seen_addresses:
                    continue

                seen_addresses.add(address)

                if safe_float(token.get("price")) <= 0:
                    continue

                if safe_float(token.get("liquidity")) < MIN_LIQUIDITY_USD:
                    continue

                unique_candidates.append(token)
                latest_candidates[address] = token

            # Prima gestisce le posizioni già aperte.
            await asyncio.to_thread(manage_positions)

            bought = 0
            rejected = 0
            errors = 0

            for token in unique_candidates:

                # Non tenta di acquistare se il saldo non basta.
                balance = await asyncio.to_thread(get_balance)

                if balance < TRADE_AMOUNT:
                    log.info("Saldo PAPER insufficiente: fine acquisti.")
                    break

                address = token["address"]

                try:
                    # Controllo di sicurezza dei dati.
                    if (
                        safe_float(token.get("price")) <= 0
                        or safe_float(token.get("liquidity")) < MIN_LIQUIDITY_USD
                    ):
                        rejected += 1
                        continue

                    # Non modifica la strategia di paper_buy.
                    success = await asyncio.to_thread(
                        paper_buy,
                        token
                    )

                    if success:
                        bought += 1
                        log.info(
                            "Acquisto PAPER: %s | score=%s | pump=%s",
                            token.get("symbol", address[:8]),
                            token.get("score"),
                            token.get("pump_score")
                        )
                    else:
                        rejected += 1

                except Exception:
                    errors += 1
                    log.exception(
                        "Errore candidato %s",
                        address
                    )
                    continue

            if context is not None:
                await send_event_notifications(context)

            log.info(
                "Scansione completata | token=%s | candidati=%s | acquisti=%s | rifiutati=%s | errori=%s | regime=%s",
                len(addresses),
                len(unique_candidates),
                bought,
                rejected,
                errors,
                (
                    unique_candidates[0].get("market_regime")
                    if unique_candidates else "unknown"
                )
            )

        except Exception as e:
            log.exception("Errore durante la scansione: %s", e)

            if context is not None:
                try:
                    await context.bot.send_message(
                        chat_id=int(ADMIN_USER_ID),
                        text=(
                            "⚠️ FEDE AI: errore durante la scansione. "
                            "Controlla i log GitHub Actions."
                        )
                    )
                except Exception:
                    pass



# ==========================================
# FINE SCANSIONE
# ==========================================
# ==========================================
# REPORT ORARIO: TOP 5 POSIZIONI CHIUSE
# ==========================================

async def send_top_trades_report(context):
    """TOP 5 dei trade chiusi nell'ora italiana appena conclusa, solo in DM."""
    if not ADMIN_USER_ID:
        return

    rome_now = datetime.now(ZoneInfo("Europe/Rome"))
    current_hour = rome_now.replace(minute=0, second=0, microsecond=0)
    previous_hour = current_hour - timedelta(hours=1)

    start_utc = previous_hour.astimezone(timezone.utc).isoformat()
    end_utc = current_hour.astimezone(timezone.utc).isoformat()

    with db() as con:
        rows = con.execute(
            """
            SELECT symbol, invested_total, realized_proceeds, realized_pnl
            FROM trade_sessions
            WHERE is_closed=1 AND closed >= ? AND closed < ?
            ORDER BY realized_pnl DESC
            LIMIT 5
            """,
            (start_utc, end_utc)
        ).fetchall()

    lines = [
        "🏆 <b>FEDE AI — TOP 5 TRADE CHIUSI</b>",
        f"<i>{previous_hour.strftime('%d/%m/%Y %H:%M')}–{current_hour.strftime('%H:%M')} (Italia)</i>",
        ""
    ]

    if not rows:
        lines.append("Nessun trade chiuso nell'ora precedente.")
    else:
        for index, (symbol, invested, proceeds, pnl) in enumerate(rows, 1):
            invested = safe_float(invested)
            proceeds = safe_float(proceeds)
            pnl = safe_float(pnl)

            pnl_pct = pnl / invested * 100 if invested > 0 else 0.0
            icon = "🟢" if pnl >= 0 else "🔴"

            lines.append(
                f"<b>{index}. {html.escape(str(symbol or '???'))}</b> {icon}\n"
                f"PnL netto: <b>${pnl:+.4f} ({pnl_pct:+.2f}%)</b>\n"
                f"Investito: ${invested:.4f} | Incassato: ${proceeds:.4f}\n"
            )

    lines.append("<i>Simulazione PAPER con fee configurate.</i>")

    try:
        await context.bot.send_message(
            chat_id=int(ADMIN_USER_ID),
            text="\n".join(lines),
            parse_mode="HTML",
            disable_web_page_preview=True
        )
    except Exception as exc:
        log.error("Errore invio report TOP 5 privato: %s", exc)


# ==========================================
# COMANDI TELEGRAM
# ==========================================

def wallet_menu_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔗 Collega Phantom", callback_data="wallet_connect")],
        [InlineKeyboardButton("🔌 Scollega dal bot", callback_data="wallet_disconnect")],
    ])


# ==========================================
# FINE SCANSIONE
# ==========================================
# ==========================================
# REPORT ORARIO: TOP 5 POSIZIONI CHIUSE
# ==========================================

async def send_top_trades_report(context):
    """TOP 5 dei trade chiusi nell'ora italiana appena conclusa, solo in DM."""
    if not ADMIN_USER_ID:
        return

    rome_now = datetime.now(ZoneInfo("Europe/Rome"))
    current_hour = rome_now.replace(minute=0, second=0, microsecond=0)
    previous_hour = current_hour - timedelta(hours=1)

    start_utc = previous_hour.astimezone(timezone.utc).isoformat()
    end_utc = current_hour.astimezone(timezone.utc).isoformat()

    with db() as con:
        rows = con.execute("""
            SELECT symbol, invested_total, realized_proceeds, realized_pnl
            FROM trade_sessions
            WHERE is_closed=1 AND closed >= ? AND closed < ?
            ORDER BY realized_pnl DESC LIMIT 5
        """, (start_utc, end_utc)).fetchall()

    lines = [
        "🏆 <b>FEDE AI — TOP 5 TRADE CHIUSI</b>",
        f"<i>{previous_hour.strftime('%d/%m/%Y %H:%M')}–{current_hour.strftime('%H:%M')} (Italia)</i>",
        ""
    ]

    if not rows:
        lines.append("Nessun trade chiuso nell'ora precedente.")
    else:
        for index, (symbol, invested, proceeds, pnl) in enumerate(rows, 1):
            invested = safe_float(invested)
            proceeds = safe_float(proceeds)
            pnl = safe_float(pnl)

            pnl_pct = pnl / invested * 100 if invested > 0 else 0.0
            icon = "🟢" if pnl >= 0 else "🔴"

            lines.append(
                f"<b>{index}. {html.escape(str(symbol or '???'))}</b> {icon}\n"
                f"PnL netto: <b>${pnl:+.4f} ({pnl_pct:+.2f}%)</b>\n"
                f"Investito: ${invested:.4f} | Incassato: ${proceeds:.4f}\n"
            )

    lines.append("<i>Simulazione PAPER con fee configurate.</i>")

    try:
        await context.bot.send_message(
            chat_id=int(ADMIN_USER_ID),
            text="\n".join(lines),
            parse_mode="HTML",
            disable_web_page_preview=True
        )
    except Exception as exc:
        log.error("Errore invio report TOP 5 privato: %s", exc)


# ==========================================
# COMANDI TELEGRAM
# ==========================================

def wallet_menu_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔗 Collega Phantom", callback_data="wallet_connect")],
        [InlineKeyboardButton("🔌 Scollega dal bot", callback_data="wallet_disconnect")],
    ])



def get_linked_wallet(user_id):
    with db() as con:
        row = con.execute(
            "SELECT address FROM wallet_links WHERE user_id=?", (int(user_id),)
        ).fetchone()
    return row[0] if row else None


async def wallet_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not authorized(update):
        await deny(update)
        return
    address = get_linked_wallet(update.effective_user.id)
    if address:
        message = f"👛 Phantom collegato\n\nWallet: <code>{html.escape(address)}</code>\n\nPuoi scollegarlo dal bot con il pulsante qui sotto."
    else:
        message = "👛 Nessun wallet Phantom collegato.\n\nPremi il pulsante per avviare il collegamento."
    await update.message.reply_text(
        message, parse_mode="HTML", reply_markup=wallet_menu_keyboard()
    )


async def wallet_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not query:
        return
    if not authorized(update):
        await query.answer("Accesso non autorizzato.", show_alert=True)
        return
    await query.answer()

    if query.data == "wallet_disconnect":
        with db() as con:
            con.execute("DELETE FROM wallet_links WHERE user_id=?", (int(update.effective_user.id),))
            con.execute("DELETE FROM wallet_connect_tokens WHERE user_id=?", (int(update.effective_user.id),))
        await query.edit_message_text(
            "🔌 Wallet scollegato da FEDE AI.\n\nIl bot non conserverà più l'indirizzo. Questo rimuove il collegamento nel bot, ma non revoca l'autorizzazione del sito nelle Connected Apps di Phantom.",
            reply_markup=wallet_menu_keyboard()
        )
        return

    if query.data == "wallet_connect":
        if not PHANTOM_CONNECT_URL:
            await query.edit_message_text(
                "⚠️ Pagina Phantom non configurata. Pubblica prima index.html su GitHub Pages e imposta il secret PHANTOM_CONNECT_URL nelle Actions.",
                reply_markup=wallet_menu_keyboard()
            )
            return
        token = uuid.uuid4().hex[:10]
        expires_at = time.time() + 600
        with db() as con:
            con.execute("DELETE FROM wallet_connect_tokens WHERE expires_at < ?", (time.time(),))
            con.execute(
                "INSERT INTO wallet_connect_tokens(token, user_id, expires_at, used) VALUES (?, ?, ?, 0)",
                (token, int(update.effective_user.id), expires_at)
            )
        bot_user = await context.bot.get_me()
        query_string = urlencode({"token": token, "bot": bot_user.username or ""})
        separator = "&" if "?" in PHANTOM_CONNECT_URL else "?"
        connect_url = PHANTOM_CONNECT_URL + separator + query_string
        await query.edit_message_text(
            "🔗 Premi qui per aprire la pagina di collegamento Phantom.\n\n1. Premi Collega Phantom nella pagina.\n2. Approva in Phantom la sola connessione del wallet.\n3. Torna alla pagina e premi il link per rientrare in Telegram.\n\nNon verrà richiesta alcuna transazione e non servono seed phrase o chiavi private.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("Apri collegamento Phantom", url=connect_url)],
                [InlineKeyboardButton("Annulla", callback_data="wallet_cancel")],
            ])
        )
        return

    if query.data == "wallet_cancel":
        with db() as con:
            con.execute("DELETE FROM wallet_connect_tokens WHERE user_id=?", (int(update.effective_user.id),))
        await query.edit_message_text("Collegamento Phantom annullato.", reply_markup=wallet_menu_keyboard())


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not authorized(update):
        await deny(update)
        return

    # Rientro dal sito Phantom tramite deep link Telegram.
    if context.args and context.args[0].startswith("w_"):
        parts = context.args[0].split("_", 2)
        if len(parts) == 3:
            _, token, address = parts
            if re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]{32,44}", address or ""):
                with db() as con:
                    row = con.execute(
                        "SELECT user_id, expires_at, used FROM wallet_connect_tokens WHERE token=?",
                        (token,)
                    ).fetchone()
                    if row and int(row[0]) == int(update.effective_user.id) and float(row[1]) >= time.time() and int(row[2]) == 0:
                        con.execute(
                            "INSERT INTO wallet_links(user_id, address, connected_at) VALUES (?, ?, ?) "
                            "ON CONFLICT(user_id) DO UPDATE SET address=excluded.address, connected_at=excluded.connected_at",
                            (int(update.effective_user.id), address, datetime.now(timezone.utc).isoformat())
                        )
                        con.execute("UPDATE wallet_connect_tokens SET used=1 WHERE token=?", (token,))
                        con.execute("DELETE FROM wallet_connect_tokens WHERE token=?", (token,))
                        await update.message.reply_text(
                            "✅ Phantom collegato a FEDE AI!\n\nWallet: <code>" + html.escape(address) + "</code>\n\nIl bot può leggere e mostrare l'indirizzo pubblico. Non può firmare o inviare transazioni.",
                            parse_mode="HTML", reply_markup=wallet_menu_keyboard()
                        )
                        return
        await update.message.reply_text("⚠️ Link di collegamento non valido, scaduto o già utilizzato. Riprova con /wallet.")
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
        "/wallet - Collega o scollega Phantom\n"
        "/help - Aiuto",
        reply_markup=wallet_menu_keyboard()
    )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):

    await start(update, context)


async def status(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not authorized(update):
        await deny(update)
        return

    positions = get_positions()
    balance = get_balance()

    await update.message.reply_text(
        "🤖 FEDE AI — STATUS\n\n"
        "🟢 Bot operativo\n"
        "🧪 Modalità PAPER\n"
        f"💰 Saldo: ${balance:.2f}\n"
        f"📊 Posizioni aperte: {len(positions)}\n"
        f"🔎 Candidate selezionate: {len(latest_candidates)}"
    )


async def balance(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not authorized(update):
        await deny(update)
        return

    positions = get_positions()
    invested = sum(float(p[5]) for p in positions)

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

        price = safe_float(
            pair.get("priceUsd")
        ) if pair else 0

        if entry > 0 and price > 0:
            pnl = ((price - entry) / entry) * 100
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

        row = con.execute(
            """
            SELECT
                COUNT(*),
                SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END),
                SUM(CASE WHEN pnl <= 0 THEN 1 ELSE 0 END),
                COALESCE(SUM(pnl), 0)
            FROM trades
            WHERE side = 'SELL'
            """
        ).fetchone()

    total = row[0] or 0
    wins = row[1] or 0
    losses = row[2] or 0
    pnl = row[3] or 0

    win_rate = (
        wins / total * 100
        if total > 0 else 0
    )

    await update.message.reply_text(
        "📈 FEDE AI — STATISTICHE\n\n"
        f"Vendite completate: {total}\n"
        f"Trade positivi: {wins}\n"
        f"Trade negativi: {losses}\n"
        f"Win rate: {win_rate:.1f}%\n"
        f"Profitto/perdita realizzata: ${pnl:+.4f}\n"
        f"Saldo disponibile: ${get_balance():.2f}\n\n"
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
            "🔎 Nessuna candidata disponibile.\n"
            "Prova /scan."
        )
        return

    lines = ["🧠 FEDE AI — MIGLIORI CANDIDATE\n"]

    for token in candidates:

        symbol = html.escape(str(token["symbol"]))

        lines.append(
            f"🪙 <b>{symbol}</b>\n"
            f"Score: {token['score']}/100\n"
            f"Market cap: ${token['market_cap']:,.0f}\n"
            f"Liquidità: ${token['liquidity']:,.0f}\n"
            f"Volume 5m: ${token['volume_5m']:,.0f}\n"
            f"Acquisti: {token['buy_ratio'] * 100:.1f}%\n"
            f"Community: {token.get('community_score', 0)}/6 | Narrativa: {token.get('narrative_score', 0)}/4\n"
            f"<a href=\"{html.escape(token['url'])}\">DexScreener</a> | "
            f"<a href=\"{html.escape(token.get('axiom_url') or axiom_token_url(token['address']))}\">Axiom</a>\n"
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


# ==========================================
# GRAFICO RISULTATI
# ==========================================

async def grafico(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not authorized(update):
        await deny(update)
        return

    with db() as con:

        rows = con.execute(
            """
            SELECT timestamp, pnl
            FROM trades
            WHERE side = 'SELL'
            ORDER BY id ASC
            """
        ).fetchall()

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


# ==========================================
# AVVIO BOT
# ==========================================

def main():

    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN mancante.")

    if not ADMIN_USER_ID:
        raise RuntimeError("ADMIN_USER_ID mancante.")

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
    app.add_handler(CommandHandler("wallet", wallet_command))
    app.add_handler(CallbackQueryHandler(wallet_callback, pattern=r"^wallet_(connect|disconnect|cancel)$"))

    app.job_queue.run_repeating(
        run_scan,
        interval=SCAN_INTERVAL,
        first=10
    )

    rome_now = datetime.now(ZoneInfo("Europe/Rome"))
    next_hour = rome_now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    seconds_to_next_hour = max(1.0, (next_hour - rome_now).total_seconds())
    app.job_queue.run_repeating(
        send_top_trades_report,
        interval=TOP_TRADES_INTERVAL,
        first=seconds_to_next_hour
    )

    log.info("FEDE AI avviato in modalità PAPER. Canale report: %s", TELEGRAM_CHANNEL_ID or "disattivato")

    app.run_polling()


if __name__ == "__main__":
    main()
    
