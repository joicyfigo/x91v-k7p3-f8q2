import os
import re
import time
import math
import html
import sqlite3
import asyncio
import logging
import requests

from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
from html.parser import HTMLParser
from urllib.parse import unquote
from io import BytesIO

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes
)


# ==========================================
# FEDE AI — CONFIGURAZIONE
# ==========================================

BOT_TOKEN = os.getenv("BOT_TOKEN")
ADMIN_USER_ID = int(os.getenv("ADMIN_USER_ID", "0"))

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

# STOP LOSS MASSIMO IMPOSTATO AL 10%
STOP_LOSS = 0.10

# TAKE PROFIT
TAKE_PROFIT_PERCENT = 100

# TRAILING STOP
TRAILING_ACTIVATION = 0.15
TRAILING_DISTANCE = 0.12

# USCITA TEMPORALE
TIME_STOP_HOURS = 4
TIME_STOP_MIN_PNL = -5

# FILTRI ACQUISTO
MIN_BUYS_5M = 3
MAX_BUY_RATIO = 0.95

MIN_LIQUIDITY_MC_RATIO = 0.03


# ==========================================
# LOGGING
# ==========================================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)

logger = logging.getLogger("FEDE_AI")
# ==========================================
# DATABASE SQLITE
# ==========================================

@contextmanager
def db():

    conn = sqlite3.connect(
        DB_FILE,
        timeout=30
    )

    conn.row_factory = sqlite3.Row

    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=30000")

        yield conn

        conn.commit()

    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()


def init_db():

    with db() as conn:

        conn.execute("""
            CREATE TABLE IF NOT EXISTS account (
                id INTEGER PRIMARY KEY,
                balance REAL NOT NULL
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS positions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                address TEXT UNIQUE,
                symbol TEXT,
                entry_price REAL,
                amount REAL,
                invested REAL,
                highest_price REAL,
                opened_at TEXT
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                address TEXT,
                symbol TEXT,
                side TEXT,
                price REAL,
                amount REAL,
                pnl REAL,
                reason TEXT,
                timestamp TEXT
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                address TEXT,
                price REAL,
                timestamp TEXT
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS bot_state (
                key TEXT PRIMARY KEY,
                value TEXT
            )
        """)

        account = conn.execute(
            "SELECT id FROM account WHERE id=1"
        ).fetchone()

        if account is None:

            conn.execute(
                "INSERT INTO account (id, balance) VALUES (1, ?)",
                (START_BALANCE,)
            )


# ==========================================
# SALDO
# ==========================================

def get_balance():

    with db() as conn:

        result = conn.execute(
            "SELECT balance FROM account WHERE id=1"
        ).fetchone()

        return float(result["balance"]) if result else 0.0


def update_balance(amount):

    with db() as conn:

        conn.execute(
            "UPDATE account SET balance = balance + ? WHERE id=1",
            (float(amount),)
        )


# ==========================================
# POSIZIONI
# ==========================================

def get_positions():

    with db() as conn:

        rows = conn.execute(
            "SELECT * FROM positions ORDER BY id"
        ).fetchall()

        return [dict(row) for row in rows]


def get_position(address):

    with db() as conn:

        row = conn.execute(
            "SELECT * FROM positions WHERE address=?",
            (address,)
        ).fetchone()

        return dict(row) if row else None


def save_position(position):

    with db() as conn:

        conn.execute("""
            INSERT OR REPLACE INTO positions (
                address,
                symbol,
                entry_price,
                amount,
                invested,
                highest_price,
                opened_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            position["address"],
            position["symbol"],
            position["entry_price"],
            position["amount"],
            position["invested"],
            position["highest_price"],
            position["opened_at"]
        ))


def delete_position(address):

    with db() as conn:

        conn.execute(
            "DELETE FROM positions WHERE address=?",
            (address,)
        )


# ==========================================
# STORICO OPERAZIONI
# ==========================================

def save_trade(
    address,
    symbol,
    side,
    price,
    amount,
    pnl,
    reason
):

    with db() as conn:

        conn.execute("""
            INSERT INTO trades (
                address,
                symbol,
                side,
                price,
                amount,
                pnl,
                reason,
                timestamp
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            address,
            symbol,
            side,
            float(price),
            float(amount),
            float(pnl),
            reason,
            datetime.now(timezone.utc).isoformat()
        ))


# ==========================================
# SNAPSHOT PREZZI
# ==========================================

def save_snapshot(address, price):

    with db() as conn:

        conn.execute("""
            INSERT INTO snapshots (
                address,
                price,
                timestamp
            )
            VALUES (?, ?, ?)
        """, (
            address,
            float(price),
            datetime.now(timezone.utc).isoformat()
        ))


def get_snapshots(address, limit=100):

    with db() as conn:

        rows = conn.execute("""
            SELECT price, timestamp
            FROM snapshots
            WHERE address=?
            ORDER BY id DESC
            LIMIT ?
        """, (
            address,
            limit
        )).fetchall()

        return [dict(row) for row in rows]
        # ==========================================
# SCANNER CANALE TELEGRAM
# ==========================================

class ChannelParser(HTMLParser):

    def __init__(self):
        super().__init__()
        self.messages = []
        self.current_message = ""
        self.inside_message = False

    def handle_starttag(self, tag, attrs):

        attrs = dict(attrs)

        if (
            tag == "div"
            and "tgme_widget_message_text" in
            attrs.get("class", "")
        ):
            self.inside_message = True
            self.current_message = ""

    def handle_data(self, data):

        if self.inside_message:
            self.current_message += data

    def handle_endtag(self, tag):

        if tag == "div" and self.inside_message:

            if self.current_message.strip():
                self.messages.append(
                    self.current_message.strip()
                )

            self.inside_message = False


def scan_telegram_channel():

    try:

        response = requests.get(
            CHANNEL_URL,
            timeout=15,
            headers={
                "User-Agent": "Mozilla/5.0"
            }
        )

        response.raise_for_status()

        parser = ChannelParser()
        parser.feed(response.text)

        addresses = []

        pattern = r"\b[1-9A-HJ-NP-Za-km-z]{32,44}\b"

        for message in parser.messages:

            found = re.findall(pattern, message)

            for address in found:

                if address not in addresses:
                    addresses.append(address)

        return addresses

    except Exception as error:

        logger.warning(
            "Errore scanner Telegram: %s",
            error
        )

        return []


# ==========================================
# SCANSIONE TOKEN SOLANA
# ==========================================

def discover_tokens():

    addresses = set()

    endpoints = [
        f"{DEX_BASE}/token-profiles/latest/v1",
        f"{DEX_BASE}/token-boosts/latest/v1"
    ]

    for endpoint in endpoints:

        try:

            response = requests.get(
                endpoint,
                timeout=15
            )

            response.raise_for_status()

            data = response.json()

            if not isinstance(data, list):
                continue

            for token in data:

                if token.get("chainId") != "solana":
                    continue

                address = token.get("tokenAddress")

                if address:
                    addresses.add(address)

        except Exception as error:

            logger.warning(
                "Errore scoperta token: %s",
                error
            )

    return list(addresses)


# ==========================================
# DATI TOKEN DA DEXSCREENER
# ==========================================

def get_token_pairs(address):

    try:

        response = requests.get(
            f"{DEX_BASE}/latest/dex/tokens/{address}",
            timeout=15
        )

        response.raise_for_status()

        data = response.json()

        pairs = data.get("pairs", [])

        solana_pairs = [
            pair
            for pair in pairs
            if pair.get("chainId") == "solana"
        ]

        return solana_pairs

    except Exception as error:

        logger.warning(
            "Errore dati token %s: %s",
            address,
            error
        )

        return []


# ==========================================
# SELEZIONE MIGLIORE POOL
# ==========================================

def get_best_pair(address):

    pairs = get_token_pairs(address)

    if not pairs:
        return None

    pairs.sort(
        key=lambda pair: float(
            (pair.get("liquidity") or {}).get("usd") or 0
        ),
        reverse=True
    )

    return pairs[0]


# ==========================================
# ANALISI PREZZO
# ==========================================

def get_pair_price(pair):

    try:

        return float(
            pair.get("priceUsd") or 0
        )

    except (TypeError, ValueError):

        return 0.0


def get_market_cap(pair):

    try:

        return float(
            pair.get("marketCap")
            or pair.get("fdv")
            or 0
        )

    except (TypeError, ValueError):

        return 0.0


def get_liquidity(pair):

    try:

        return float(
            (pair.get("liquidity") or {}).get("usd") or 0
        )

    except (TypeError, ValueError):

        return 0.0


def get_volume_5m(pair):

    try:

        return float(
            (pair.get("volume") or {}).get("m5") or 0
        )

    except (TypeError, ValueError):

        return 0.0
        # ==========================================
# ANALISI INTELLIGENTE FEDE AI
# ==========================================

def analyze_pair(pair, channel_addresses=None):

    if channel_addresses is None:
        channel_addresses = []

    try:

        address = pair.get("baseToken", {}).get("address", "")
        symbol = pair.get("baseToken", {}).get("symbol", "UNKNOWN")

        price = get_pair_price(pair)
        market_cap = get_market_cap(pair)
        liquidity = get_liquidity(pair)
        volume_5m = get_volume_5m(pair)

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

        transactions = pair.get("txns", {}).get("m5", {})

        buys = int(transactions.get("buys", 0) or 0)
        sells = int(transactions.get("sells", 0) or 0)

        total_transactions = buys + sells

        if buys < MIN_BUYS_5M:
            return None

        if total_transactions <= 0:
            return None

        buy_ratio = buys / total_transactions

        if buy_ratio > MAX_BUY_RATIO:
            buy_ratio = MAX_BUY_RATIO

        if buy_ratio < 0.50:
            return None

        liquidity_mc_ratio = liquidity / market_cap

        if liquidity_mc_ratio < MIN_LIQUIDITY_MC_RATIO:
            return None

        changes = pair.get("priceChange", {})

        change_5m = float(changes.get("m5", 0) or 0)
        change_1h = float(changes.get("h1", 0) or 0)

        volume_liquidity_ratio = volume_5m / max(liquidity, 1)

        score = 0

        # LIQUIDITÀ
        if liquidity >= 20_000:
            score += 20
        elif liquidity >= 10_000:
            score += 15
        else:
            score += 10

        # VOLUME
        if volume_5m >= 10_000:
            score += 20
        elif volume_5m >= 3_000:
            score += 15
        else:
            score += 10

        # PRESSIONE ACQUISTI
        if buy_ratio >= 0.75:
            score += 20
        elif buy_ratio >= 0.65:
            score += 15
        else:
            score += 8

        # MOMENTUM
        if change_5m > 5:
            score += 10
        elif change_5m > 0:
            score += 7
        elif change_5m < -5:
            score -= 15

        if change_1h > 10:
            score += 10
        elif change_1h > 0:
            score += 5
        elif change_1h < -8:
            score -= 15

        # RAPPORTO VOLUME / LIQUIDITÀ
        if volume_liquidity_ratio >= 1:
            score += 10
        elif volume_liquidity_ratio >= 0.5:
            score += 5

        # CAPITALIZZAZIONE
        if market_cap <= 50_000:
            score += 10
        elif market_cap <= 150_000:
            score += 7
        elif market_cap <= 500_000:
            score += 4

        # PENALITÀ TOKEN TROPPO ESTESO
        if change_5m > 30:
            score -= 15

        if change_1h > 100:
            score -= 15

        # BONUS CANALE TELEGRAM
        if address in channel_addresses:
            score += 3

        if score < MIN_SCORE:
            return None

        return {
            "address": address,
            "symbol": symbol,
            "price": price,
            "market_cap": market_cap,
            "liquidity": liquidity,
            "volume_5m": volume_5m,
            "buys": buys,
            "sells": sells,
            "buy_ratio": buy_ratio,
            "change_5m": change_5m,
            "change_1h": change_1h,
            "score": score,
            "pair": pair
        }

    except Exception as error:

        logger.warning(
            "Errore analisi token: %s",
            error
        )

        return None


# ==========================================
# VALUTAZIONE RISCHIO TOKEN
# ==========================================

def token_risk_check(token):

    pair = token.get("pair", {})

    liquidity = get_liquidity(pair)
    market_cap = get_market_cap(pair)

    if liquidity < MIN_LIQUIDITY:
        return False

    if market_cap <= 0:
        return False

    if liquidity / market_cap < MIN_LIQUIDITY_MC_RATIO:
        return False

    transactions = pair.get("txns", {}).get("m5", {})

    buys = int(transactions.get("buys", 0) or 0)
    sells = int(transactions.get("sells", 0) or 0)

    total = buys + sells

    if total >= 8:

        sell_pressure = sells / total

        if sell_pressure >= 0.80:
            return False

    return True
    # ==========================================
# ACQUISTO PAPER
# ==========================================

def paper_buy(token):

    address = token["address"]

    if get_position(address):
        return False

    balance = get_balance()

    if balance < TRADE_AMOUNT:
        return False

    if not token_risk_check(token):
        return False

    price = float(token["price"])

    if price <= 0:
        return False

    fee = TRADE_AMOUNT * FEE_RATE

    invested = TRADE_AMOUNT

    amount = (invested - fee) / price

    position = {
        "address": address,
        "symbol": token["symbol"],
        "entry_price": price,
        "amount": amount,
        "invested": invested,
        "highest_price": price,
        "opened_at": datetime.now(timezone.utc).isoformat()
    }

    update_balance(-invested)

    save_position(position)

    save_trade(
        address,
        token["symbol"],
        "BUY",
        price,
        amount,
        0,
        "ACQUISTO PAPER"
    )

    save_snapshot(address, price)

    logger.info(
        "ACQUISTO PAPER: %s a %s",
        token["symbol"],
        price
    )

    return True


# ==========================================
# VENDITA PAPER
# ==========================================

def paper_sell(position, price, reason):

    address = position["address"]

    if price <= 0:
        return False

    amount = float(position["amount"])

    invested = float(position["invested"])

    gross_value = amount * price

    fee = gross_value * FEE_RATE

    net_value = gross_value - fee

    pnl = net_value - invested

    update_balance(net_value)

    save_trade(
        address,
        position["symbol"],
        "SELL",
        price,
        amount,
        pnl,
        reason
    )

    delete_position(address)

    logger.info(
        "VENDITA PAPER: %s | PNL: %.2f | MOTIVO: %s",
        position["symbol"],
        pnl,
        reason
    )

    return {
        "symbol": position["symbol"],
        "price": price,
        "pnl": pnl,
        "reason": reason
    }


# ==========================================
# AGGIORNAMENTO MASSIMO PREZZO
# ==========================================

def update_highest_price(position, price):

    highest = float(position["highest_price"])

    if price > highest:

        position["highest_price"] = price

        save_position(position)

    return float(position["highest_price"])


# ==========================================
# CALCOLO PROFITTO NETTO
# ==========================================

def calculate_pnl_percent(position, price):

    invested = float(position["invested"])

    if invested <= 0:
        return 0.0

    gross_value = float(position["amount"]) * price

    net_value = gross_value * (1 - FEE_RATE)

    return ((net_value - invested) / invested) * 100
    # ==========================================
# FEDE AI — GESTIONE INTELLIGENTE POSIZIONI
# ==========================================

def manage_positions():

    positions = get_positions()

    for position in positions:

        try:

            address = position["address"]

            pair = get_best_pair(address)

            if not pair:
                continue

            price = get_pair_price(pair)

            if price <= 0:
                continue

            save_snapshot(address, price)

            entry_price = float(position["entry_price"])

            if entry_price <= 0:
                continue

            invested = float(position["invested"])

            pnl_percent = calculate_pnl_percent(
                position,
                price
            )

            highest_price = update_highest_price(
                position,
                price
            )

            peak_percent = calculate_pnl_percent(
                position,
                highest_price
            )

            drawdown_from_peak = (
                (highest_price - price) / highest_price
            ) * 100 if highest_price > 0 else 0

            # ==================================
            # 1. STOP LOSS DURO -10%
            # ==================================

            if pnl_percent <= -STOP_LOSS * 100:

                paper_sell(
                    position,
                    price,
                    "STOP LOSS -10%"
                )

                continue

            # ==================================
            # 2. DATI DI MERCATO
            # ==================================

            changes = pair.get("priceChange", {})

            change_5m = float(
                changes.get("m5", 0) or 0
            )

            change_1h = float(
                changes.get("h1", 0) or 0
            )

            transactions = pair.get(
                "txns", {}
            ).get("m5", {})

            buys = int(
                transactions.get("buys", 0) or 0
            )

            sells = int(
                transactions.get("sells", 0) or 0
            )

            total_transactions = buys + sells

            sell_pressure = (
                sells / total_transactions
                if total_transactions > 0
                else 0
            )

            # ==================================
            # 3. SEGNALI DI RISCHIO INDIPENDENTI
            # ==================================

            risk_signals = 0

            reasons = []

            # MOMENTUM NEGATIVO
            if change_5m <= -4 and change_1h < 0:

                risk_signals += 1

                reasons.append(
                    "MOMENTUM NEGATIVO"
                )

            # PRESSIONE DI VENDITA
            if (
                total_transactions >= 8
                and sell_pressure >= 0.65
            ):

                risk_signals += 1

                reasons.append(
                    "PRESSIONE VENDITORI"
                )

            # PERDITA DI FORZA DAL MASSIMO
            if (
                drawdown_from_peak >= 6
                or (
                    peak_percent >= 15
                    and drawdown_from_peak >= 4
                )
            ):

                risk_signals += 1

                reasons.append(
                    "PERDITA DI FORZA"
                )

            # ==================================
            # 4. VENDITA ANTICIPATA INTELLIGENTE
            # ==================================

            if risk_signals >= 2:

                reason = (
                    "ALLERTA RIBASSISTA: "
                    + ", ".join(reasons)
                )

                paper_sell(
                    position,
                    price,
                    reason
                )

                continue

            # ==================================
            # 5. TAKE PROFIT
            # ==================================

            if pnl_percent >= TAKE_PROFIT_PERCENT:

                paper_sell(
                    position,
                    price,
                    "TAKE PROFIT"
                )

                continue

            # ==================================
            # 6. TRAILING STOP DINAMICO
            # ==================================

            if peak_percent >= TRAILING_ACTIVATION * 100:

                if peak_percent >= 100:
                    trailing_distance = 0.06

                elif peak_percent >= 50:
                    trailing_distance = 0.08

                else:
                    trailing_distance = TRAILING_DISTANCE

                if drawdown_from_peak >= trailing_distance * 100:

                    paper_sell(
                        position,
                        price,
                        "TRAILING STOP DINAMICO"
                    )

                    continue

            # ==================================
            # 7. TIME STOP
            # ==================================

            opened_at = datetime.fromisoformat(
                position["opened_at"]
            )

            if opened_at.tzinfo is None:
                opened_at = opened_at.replace(
                    tzinfo=timezone.utc
                )

            age = (
                datetime.now(timezone.utc) - opened_at
            )

            if (
                age.total_seconds() >= TIME_STOP_HOURS * 3600
                and pnl_percent <= TIME_STOP_MIN_PNL
            ):

                paper_sell(
                    position,
                    price,
                    "TIME STOP"
                )

                continue

        except Exception as error:

            logger.exception(
                "Errore gestione posizione %s: %s",
                position.get("symbol", "UNKNOWN"),
                error
            )
            # ==========================================
# FEDE AI — CICLO AUTOMATICO DI SCANSIONE
# ==========================================

def run_scan():

    logger.info("FEDE AI: avvio scansione")

    # Recupera indirizzi dal canale Telegram
    channel_addresses = scan_telegram_channel()

    # Cerca nuovi token su DexScreener
    discovered = discover_tokens()

    # Unisce le due fonti senza duplicati
    addresses = list(
        set(channel_addresses + discovered)
    )

    logger.info(
        "Token individuati: %s",
        len(addresses)
    )

    candidates = []

    for address in addresses:

        try:

            pair = get_best_pair(address)

            if not pair:
                continue

            token = analyze_pair(
                pair,
                channel_addresses
            )

            if not token:
                continue

            # Controllo sicurezza aggiuntivo
            if not token_risk_check(token):
                continue

            if token["score"] < MIN_SCORE:
                continue

            candidates.append(token)

        except Exception as error:

            logger.warning(
                "Analisi token %s fallita: %s",
                address,
                error
            )

    # Prima i token con punteggio più alto
    candidates.sort(
        key=lambda item: item["score"],
        reverse=True
    )

    # Numero massimo di nuove posizioni per scansione
    opened = 0

    max_new_positions = 2

    for token in candidates:

        if opened >= max_new_positions:
            break

        if len(get_positions()) >= 5:
            break

        result = paper_buy(token)

        if result:
            opened += 1

    logger.info(
        "Scansione completata: %s candidati, %s acquisti PAPER",
        len(candidates),
        opened
    )

    return candidates


# ==========================================
# CICLO CONTINUO DEL BOT
# ==========================================

async def trading_loop(application):

    logger.info("FEDE AI: sistema automatico avviato")

    while True:

        try:

            # Prima gestisce le posizioni aperte
            manage_positions()

            # Poi cerca nuove opportunità
            run_scan()

        except Exception:

            logger.exception(
                "Errore nel ciclo automatico"
            )

        await asyncio.sleep(
            SCAN_INTERVAL
        )


# ==========================================
# AVVIO AUTOMATICO DOPO TELEGRAM
# ==========================================

async def post_init(application):

    application.create_task(
        trading_loop(application)
    )

    logger.info(
        "FEDE AI: ciclo automatico attivo"
    )
    # ==========================================
# AUTORIZZAZIONE AMMINISTRATORE
# ==========================================

def authorized(update):

    user = update.effective_user

    return (
        user is not None
        and user.id == ADMIN_USER_ID
        and ADMIN_USER_ID != 0
    )


async def deny(update):

    if update.message:
        await update.message.reply_text(
            "⛔ Accesso non autorizzato."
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
        "Sistema PAPER attivo.\n"
        "Il bot analizza le memecoin Solana e gestisce "
        "automaticamente le posizioni.\n\n"
        "Usa /help per vedere tutti i comandi."
    )


# ==========================================
# COMANDO HELP
# ==========================================

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not authorized(update):
        await deny(update)
        return

    await update.message.reply_text(
        "🧠 FEDE AI — COMANDI\n\n"
        "/start - Avvia il bot\n"
        "/help - Mostra i comandi\n"
        "/balance - Saldo PAPER\n"
        "/portfolio - Posizioni aperte\n"
        "/stats - Statistiche trading\n"
        "/scan - Scansione manuale\n"
        "/market - Opportunità individuate\n"
        "/status - Stato del bot\n"
        "/grafico - Grafico del saldo"
    )


# ==========================================
# COMANDO BALANCE
# ==========================================

async def balance(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not authorized(update):
        await deny(update)
        return

    positions = get_positions()

    invested = sum(
        float(position["invested"])
        for position in positions
    )

    await update.message.reply_text(
        "💰 CONTO PAPER\n\n"
        f"Saldo disponibile: ${get_balance():.2f}\n"
        f"Capitale investito: ${invested:.2f}\n"
        f"Posizioni aperte: {len(positions)}\n"
        f"Capitale iniziale: ${START_BALANCE:.2f}"
    )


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
            "📭 Nessuna posizione aperta."
        )

        return

    lines = ["📊 PORTFOLIO FEDE AI\n"]

    for position in positions:

        try:

            pair = get_best_pair(
                position["address"]
            )

            if not pair:
                continue

            price = get_pair_price(pair)

            pnl = calculate_pnl_percent(
                position,
                price
            )

            lines.append(
                f"🪙 {position['symbol']}\n"
                f"Entrata: ${float(position['entry_price']):.8f}\n"
                f"Prezzo: ${price:.8f}\n"
                f"Investito: ${float(position['invested']):.2f}\n"
                f"Risultato: {pnl:+.2f}%\n"
            )

        except Exception as error:

            logger.warning(
                "Errore portfolio: %s",
                error
            )

    await update.message.reply_text(
        "\n".join(lines)
    )


# ==========================================
# COMANDO STATUS
# ==========================================

async def status(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not authorized(update):
        await deny(update)
        return

    positions = get_positions()

    await update.message.reply_text(
        "🤖 FEDE AI — STATUS\n\n"
        "Sistema: ATTIVO\n"
        "Modalità: PAPER TRADING\n"
        "Rete: Solana\n"
        f"Stop loss: -{STOP_LOSS * 100:.0f}%\n"
        f"Intervallo scansione: {SCAN_INTERVAL} secondi\n"
        f"Posizioni aperte: {len(positions)}\n"
        f"Saldo: ${get_balance():.2f}"
        )
    # ==========================================
# FEDE AI — STATISTICHE
# ==========================================

def get_trade_statistics():

    with db() as conn:

        trades = conn.execute(
            """
            SELECT pnl, reason
            FROM trades
            WHERE side = 'SELL'
            """
        ).fetchall()

    if not trades:

        return {
            "total": 0,
            "wins": 0,
            "losses": 0,
            "winrate": 0,
            "profit": 0,
            "average": 0
        }

    results = [
        float(trade["pnl"] or 0)
        for trade in trades
    ]

    wins = sum(
        1 for result in results
        if result > 0
    )

    losses = sum(
        1 for result in results
        if result <= 0
    )

    total = len(results)

    return {
        "total": total,
        "wins": wins,
        "losses": losses,
        "winrate": wins / total * 100,
        "profit": sum(results),
        "average": sum(results) / total
    }


# ==========================================
# COMANDO STATS
# ==========================================

async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not authorized(update):
        await deny(update)
        return

    data = get_trade_statistics()

    await update.message.reply_text(
        "📈 FEDE AI — STATISTICHE\n\n"
        f"Operazioni chiuse: {data['total']}\n"
        f"Operazioni positive: {data['wins']}\n"
        f"Operazioni negative: {data['losses']}\n"
        f"Win rate: {data['winrate']:.2f}%\n"
        f"Profitto netto PAPER: ${data['profit']:.4f}\n"
        f"Profitto medio: ${data['average']:.4f}"
    )


# ==========================================
# COMANDO SCAN
# ==========================================

async def scan_command(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not authorized(update):
        await deny(update)
        return

    await update.message.reply_text(
        "🔍 FEDE AI: scansione in corso..."
    )

    try:

        candidates = await asyncio.to_thread(
            run_scan
        )

        if not candidates:

            await update.message.reply_text(
                "Nessun token ha superato i controlli."
            )

            return

        lines = [
            "🧠 RISULTATI SCANSIONE\n"
        ]

        for token in candidates[:10]:

            lines.append(
                f"🪙 {token['symbol']}\n"
                f"Score: {token['score']}/100\n"
                f"Market cap: ${token['market_cap']:,.0f}\n"
                f"Liquidità: ${token['liquidity']:,.0f}\n"
                f"Volume 5m: ${token['volume_5m']:,.0f}\n"
            )

        await update.message.reply_text(
            "\n".join(lines)
        )

    except Exception as error:

        logger.exception(
            "Errore scansione manuale"
        )

        await update.message.reply_text(
            f"Errore durante la scansione: {error}"
        )


# ==========================================
# COMANDO MARKET
# ==========================================

async def market(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not authorized(update):
        await deny(update)
        return

    await update.message.reply_text(
        "🔎 Analizzo il mercato..."
    )

    try:

        candidates = await asyncio.to_thread(
            run_scan
        )

        if not candidates:

            await update.message.reply_text(
                "Nessuna opportunità interessante trovata."
            )

            return

        lines = [
            "🚀 MIGLIORI TOKEN INDIVIDUATI\n"
        ]

        for token in candidates[:10]:

            lines.append(
                f"{token['symbol']} — Score {token['score']}/100\n"
                f"Prezzo: ${token['price']:.10f}\n"
                f"Market cap: ${token['market_cap']:,.0f}\n"
                f"Variazione 5m: {token['change_5m']:+.2f}%\n"
            )

        await update.message.reply_text(
            "\n".join(lines)
        )

    except Exception as error:

        logger.exception(
            "Errore market"
        )

        await update.message.reply_text(
            f"Errore: {error}"
        )


# ==========================================
# COMANDO GRAFICO
# ==========================================

async def grafico(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not authorized(update):
        await deny(update)
        return

    with db() as conn:

        trades = conn.execute(
            """
            SELECT timestamp, pnl
            FROM trades
            WHERE side = 'SELL'
            ORDER BY id ASC
            """
        ).fetchall()

    if not trades:

        await update.message.reply_text(
            "Non ci sono ancora operazioni chiuse."
        )

        return

    cumulative = 0

    values = []

    for trade in trades:

        cumulative += float(
            trade["pnl"] or 0
        )

        values.append(
            START_BALANCE + cumulative
        )

    plt.figure(figsize=(9, 5))

    plt.plot(
        range(1, len(values) + 1),
        values,
        marker="o"
    )

    plt.axhline(
        START_BALANCE,
        linestyle="--"
    )

    plt.title(
        "FEDE AI — Evoluzione capitale PAPER"
    )

    plt.xlabel(
        "Operazioni chiuse"
    )

    plt.ylabel(
        "Capitale ($)"
    )

    plt.grid(True)

    buffer = BytesIO()

    plt.savefig(
        buffer,
        format="png",
        bbox_inches="tight"
    )

    plt.close()

    buffer.seek(0)

    await update.message.reply_photo(
        photo=buffer,
        caption="📊 Grafico andamento FEDE AI"
    )
    # ==========================================
# FEDE AI — REGISTRAZIONE COMANDI
# ==========================================

def main():

    if not BOT_TOKEN:
        raise ValueError(
            "BOT_TOKEN mancante nelle variabili GitHub."
        )

    if ADMIN_USER_ID == 0:
        raise ValueError(
            "ADMIN_USER_ID mancante nelle variabili GitHub."
        )

    # Inizializza database
    init_db()

    # Crea applicazione Telegram
    application = (
        Application.builder()
        .token(BOT_TOKEN)
        .post_init(post_init)
        .build()
    )

    # Registra comandi
    application.add_handler(
        CommandHandler("start", start)
    )

    application.add_handler(
        CommandHandler("help", help_command)
    )

    application.add_handler(
        CommandHandler("balance", balance)
    )

    application.add_handler(
        CommandHandler("portfolio", portfolio)
    )

    application.add_handler(
        CommandHandler("status", status)
    )

    application.add_handler(
        CommandHandler("stats", stats)
    )

    application.add_handler(
        CommandHandler("scan", scan_command)
    )

    application.add_handler(
        CommandHandler("market", market)
    )

    application.add_handler(
        CommandHandler("grafico", grafico)
    )

    logger.info(
        "===================================="
    )

    logger.info(
        "FEDE AI TRADING BOT AVVIATO"
    )

    logger.info(
        "Modalità: PAPER TRADING"
    )

    logger.info(
        "Stop loss: %.0f%%",
        STOP_LOSS * 100
    )

    logger.info(
        "===================================="
    )

    # Avvia Telegram
    application.run_polling(
        drop_pending_updates=True
    )


# ==========================================
# ESECUZIONE
# ==========================================

if __name__ == "__main__":
    main()
