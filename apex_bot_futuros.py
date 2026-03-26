"""
APEX-BOT FUTUROS — Long & Short con apalancamiento 5x
Exchange: Binance USDT-M Futures
Estrategia: Multi-señal (RSI + MACD + Bollinger + Volumen)
Temporalidad: 3 minutos
Consenso entrada long:  3/4 BUY
Consenso entrada short: 3/4 SELL
Consenso cierre:        2/4 señales contrarias
Apalancamiento: 5x
Frecuencia esperada: 10-25 trades/hora (longs + shorts)

INSTALACIÓN:
    pip install python-binance numpy colorama

CONFIGURACIÓN:
    1. API keys de Binance con permiso "Futures"
    2. Completar API_KEY / API_SECRET o usar variables de entorno:
         export BINANCE_API_KEY="..."
         export BINANCE_API_SECRET="..."
    3. Testnet: crear cuenta en https://testnet.binancefuture.com
    4. Ejecutar: python apex_bot_futuros.py

IMPORTANTE — RIESGO CON APALANCAMIENTO:
    Con 5x, un movimiento del 20% en tu contra liquida la posición.
    El stop loss está en 1.5% del precio (= 7.5% del margen con 5x).
    Nunca arriesgar más del 1-2% del capital por trade.
    Empezar SIEMPRE en testnet antes de usar dinero real.
"""

import os
import time
import logging
from datetime import datetime

import numpy as np
from binance.client import Client
from binance.exceptions import BinanceAPIException
from colorama import Fore, Style, init

init(autoreset=True)

# ─────────────────────────────────────────────
#  CONFIGURACIÓN
# ─────────────────────────────────────────────

API_KEY    = os.getenv("BINANCE_API_KEY",    "cDqfYlJe4V1fI8EY19EhVvi5kil3iP9EmZcPRfauGlEK4Tp9TLBtZUjsKuuvs0hP")
API_SECRET = os.getenv("BINANCE_API_SECRET", "zeY8xZLDDcYvmafwgRbaWsVitJmt5lJz372wFh85oklZX2kxRpowGvXQa8xCjdXu")

USE_TESTNET     = True                           # True = testnet sin riesgo
SYMBOL          = "BTCUSDT"                      # Par de futuros
INTERVAL        = Client.KLINE_INTERVAL_3MINUTE

LEVERAGE        = 5       # Apalancamiento 5x
MARGIN_TYPE     = "ISOLATED"  # ISOLATED = riesgo limitado a la posición

# Gestión de riesgo (sobre el capital, no el nocional)
RISK_PCT        = 0.02    # 2% del capital por trade
STOP_LOSS_PCT   = 0.0025   # 1.5% del precio de entrada
TAKE_PROFIT_PCT = 0.005    # 3% del precio de entrada
COOLDOWN_BARS   = 1

# Señales
MIN_BUY_CONS    = 3       # votos BUY para abrir LONG
MIN_SELL_CONS   = 3       # votos SELL para abrir SHORT
MIN_CLOSE_CONS  = 3       # votos contrarios para cerrar posición

# Indicadores (ajustados para 3min scalping)
RSI_PERIOD      = 9
RSI_OVERSOLD    = 38
RSI_OVERBOUGHT  = 62
BB_PERIOD       = 15
BB_STD          = 1.8
MACD_FAST       = 8
MACD_SLOW       = 17
MACD_SIGNAL     = 6
VOL_MA_PERIOD   = 15
VOL_THRESHOLD   = 1.2

LOOKBACK_BARS   = 80
POLL_SECONDS    = 3

# ─────────────────────────────────────────────
#  LOGGING
# ─────────────────────────────────────────────

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler("apex_futuros.log"),
        logging.StreamHandler()
    ]
)
log = logging.getLogger("APEX-FUTUROS")


# ─────────────────────────────────────────────
#  INDICADORES
# ─────────────────────────────────────────────

def calc_rsi(closes, period=9):
    if len(closes) < period + 1:
        return None
    deltas = np.diff(closes[-(period + 1):])
    gains  = deltas[deltas > 0].sum() / period
    losses = -deltas[deltas < 0].sum() / period
    if losses == 0:
        return 100.0
    return round(100 - (100 / (1 + gains / losses)), 2)


def calc_macd(closes):
    if len(closes) < MACD_SLOW:
        return {"macd": None, "signal": None}

    def ema(arr, n):
        k = 2 / (n + 1)
        e = float(arr[0])
        for v in arr[1:]:
            e = float(v) * k + e * (1 - k)
        return e

    sl  = closes[-MACD_SLOW:]
    m   = ema(sl, MACD_FAST) - ema(sl, MACD_SLOW)
    sig = m * (2 / (MACD_SIGNAL + 1))
    return {"macd": round(m, 4), "signal": round(sig, 4)}


def calc_bollinger(closes):
    if len(closes) < BB_PERIOD:
        return None
    w    = closes[-BB_PERIOD:]
    mean = w.mean()
    std  = w.std()
    up   = mean + BB_STD * std
    lo   = mean - BB_STD * std
    pct  = round((closes[-1] - lo) / (up - lo) * 100, 1) if up != lo else 50.0
    return {"upper": round(up, 2), "lower": round(lo, 2), "pct": pct}


def calc_vol_signal(volumes):
    if len(volumes) < VOL_MA_PERIOD + 1:
        return False
    avg = volumes[-VOL_MA_PERIOD - 1:-1].mean()
    return float(volumes[-1]) > avg * VOL_THRESHOLD


# ─────────────────────────────────────────────
#  SEÑALES
# ─────────────────────────────────────────────

def get_signals(closes, volumes, price):
    rsi_val = calc_rsi(closes, RSI_PERIOD)
    macd    = calc_macd(closes)
    bb      = calc_bollinger(closes)
    vol_ok  = calc_vol_signal(volumes)

    sigs = {}

    # RSI
    if rsi_val is None:
        sigs["rsi"] = ("NEUTRAL", "—")
    elif rsi_val < RSI_OVERSOLD:
        sigs["rsi"] = ("BUY",  f"{rsi_val}")
    elif rsi_val > RSI_OVERBOUGHT:
        sigs["rsi"] = ("SELL", f"{rsi_val}")
    else:
        sigs["rsi"] = ("NEUTRAL", f"{rsi_val}")

    # MACD
    if macd["macd"] is None:
        sigs["macd"] = ("NEUTRAL", "—")
    elif macd["macd"] > macd["signal"]:
        sigs["macd"] = ("BUY",  f"{macd['macd']}")
    else:
        sigs["macd"] = ("SELL", f"{macd['macd']}")

    # Bollinger
    if bb is None:
        sigs["bb"] = ("NEUTRAL", "—")
    elif price < bb["lower"]:
        sigs["bb"] = ("BUY",  f"{bb['pct']}%")
    elif price > bb["upper"]:
        sigs["bb"] = ("SELL", f"{bb['pct']}%")
    else:
        sigs["bb"] = ("NEUTRAL", f"{bb['pct']}%")

    # Volumen — favorece la dirección del MACD
    if vol_ok:
        vol_dir = sigs["macd"][0] if sigs["macd"][0] != "NEUTRAL" else "BUY"
        sigs["vol"] = (vol_dir, "Alto")
    else:
        sigs["vol"] = ("NEUTRAL", "Normal")

    buy_v  = sum(1 for s, _ in sigs.values() if s == "BUY")
    sell_v = sum(1 for s, _ in sigs.values() if s == "SELL")

    return {
        "signals":    sigs,
        "buy_votes":  buy_v,
        "sell_votes": sell_v,
    }


# ─────────────────────────────────────────────
#  DISPLAY
# ─────────────────────────────────────────────

def csig(s):
    if s == "BUY":  return Fore.GREEN  + "BUY"  + Style.RESET_ALL
    if s == "SELL": return Fore.RED    + "SELL" + Style.RESET_ALL
    return Fore.YELLOW + "—" + Style.RESET_ALL


def print_status(price, capital, position, entry_p, entry_c,
                 trades, wins, result, cooldown, session_trades):
    pnl     = capital - 10000
    pnl_pct = pnl / 10000 * 100
    now     = datetime.now().strftime("%H:%M:%S")
    wr      = f"{round(wins/trades*100)}%" if trades else "—"
    bv      = result["buy_votes"]
    sv      = result["sell_votes"]

    print("\n" + "═" * 60)
    print(f"  APEX-FUTUROS {now}   {SYMBOL} {LEVERAGE}x   "
          f"{Fore.CYAN}${price:,.2f}{Style.RESET_ALL}")
    print(f"  Capital: ${capital:,.2f}   "
          f"P&L: {Fore.GREEN if pnl>=0 else Fore.RED}{pnl:+.2f}$ ({pnl_pct:+.2f}%){Style.RESET_ALL}")
    print(f"  Trades: {trades}   Win rate: {wr}   "
          f"Esta hora: {session_trades}   Cooldown: {cooldown}")
    print("─" * 60)

    for name, (sig, val) in result["signals"].items():
        print(f"  {name.upper():<8} {val:>8}   {csig(sig)}")

    print("─" * 60)
    print(f"  BUY votos: {bv}/4   SELL votos: {sv}/4")

    if bv >= MIN_BUY_CONS:
        cons_str = Fore.GREEN + f"LONG  ({bv}/4)" + Style.RESET_ALL
    elif sv >= MIN_SELL_CONS:
        cons_str = Fore.RED + f"SHORT ({sv}/4)" + Style.RESET_ALL
    else:
        cons_str = Fore.YELLOW + "ESPERAR" + Style.RESET_ALL
    print(f"  Señal: {cons_str}")
    print("─" * 60)

    if position != "NONE":
        chg      = (price - entry_p) / entry_p
        if position == "SHORT":
            chg = -chg
        lev_chg  = chg * LEVERAGE
        live_pnl = entry_c * lev_chg
        col      = Fore.GREEN if live_pnl >= 0 else Fore.RED
        sl_p     = entry_p * (1 - STOP_LOSS_PCT) if position == "LONG" else entry_p * (1 + STOP_LOSS_PCT)
        tp_p     = entry_p * (1 + TAKE_PROFIT_PCT) if position == "LONG" else entry_p * (1 - TAKE_PROFIT_PCT)
        pos_col  = Fore.GREEN if position == "LONG" else Fore.RED
        print(f"  {pos_col}{position} ACTIVO{Style.RESET_ALL}  entrada ${entry_p:,.2f}  margen ${entry_c:.2f}")
        print(f"  P&L vivo ({LEVERAGE}x): {col}{live_pnl:+.2f}$ ({lev_chg*100:+.2f}%){Style.RESET_ALL}")
        print(f"  SL ${sl_p:,.2f}   TP ${tp_p:,.2f}")
        print("─" * 60)


# ─────────────────────────────────────────────
#  ÓRDENES FUTUROS
# ─────────────────────────────────────────────

def setup_futures(client, symbol, leverage, margin_type):
    """Configura apalancamiento y tipo de margen en Binance Futures."""
    try:
        client.futures_change_leverage(symbol=symbol, leverage=leverage)
        log.info(f"Apalancamiento configurado: {leverage}x")
    except BinanceAPIException as e:
        log.warning(f"No se pudo cambiar apalancamiento: {e}")
    try:
        client.futures_change_margin_type(symbol=symbol, marginType=margin_type)
        log.info(f"Tipo de margen: {margin_type}")
    except BinanceAPIException as e:
        log.warning(f"Margen ya configurado o error: {e}")


def get_futures_quantity(client, symbol, usdt_margin, price, leverage):
    """Calcula cantidad para futuros respetando filtros de Binance."""
    info        = client.futures_get_symbol_info(symbol)
    lot_filter  = next(f for f in info["filters"] if f["filterType"] == "LOT_SIZE")
    step_size   = float(lot_filter["stepSize"])
    min_qty     = float(lot_filter["minQty"])
    nocional    = usdt_margin * leverage
    qty         = nocional / price
    qty         = max(min_qty, qty - (qty % step_size))
    decimals    = len(str(step_size).rstrip("0").split(".")[-1])
    return round(qty, decimals)


def open_long(client, symbol, usdt_margin, price, leverage):
    qty = get_futures_quantity(client, symbol, usdt_margin, price, leverage)
    order = client.futures_create_order(
        symbol=symbol,
        side="BUY",
        type="MARKET",
        quantity=qty
    )
    log.info(f"LONG abierto | qty: {qty} | precio: ${price:,.2f} | nocional: ${qty*price:,.2f}")
    return order, qty


def close_long(client, symbol, qty):
    order = client.futures_create_order(
        symbol=symbol,
        side="SELL",
        type="MARKET",
        quantity=qty,
        reduceOnly=True
    )
    log.info(f"LONG cerrado | qty: {qty}")
    return order


def open_short(client, symbol, usdt_margin, price, leverage):
    qty = get_futures_quantity(client, symbol, usdt_margin, price, leverage)
    order = client.futures_create_order(
        symbol=symbol,
        side="SELL",
        type="MARKET",
        quantity=qty
    )
    log.info(f"SHORT abierto | qty: {qty} | precio: ${price:,.2f} | nocional: ${qty*price:,.2f}")
    return order, qty


def close_short(client, symbol, qty):
    order = client.futures_create_order(
        symbol=symbol,
        side="BUY",
        type="MARKET",
        quantity=qty,
        reduceOnly=True
    )
    log.info(f"SHORT cerrado | qty: {qty}")
    return order


# ─────────────────────────────────────────────
#  LOOP PRINCIPAL
# ─────────────────────────────────────────────

def fetch_klines(client, symbol, interval, limit):
    klines  = client.futures_klines(symbol=symbol, interval=interval, limit=limit)
    closes  = np.array([float(k[4]) for k in klines[:-1]])
    volumes = np.array([float(k[5]) for k in klines[:-1]])
    return closes, volumes


def calc_pnl_leveraged(position, entry_p, exit_p, entry_c, leverage):
    """P&L real con apalancamiento."""
    if position == "LONG":
        chg = (exit_p - entry_p) / entry_p
    else:
        chg = (entry_p - exit_p) / entry_p
    return entry_c * chg * leverage


def run_bot():
    log.info("=" * 60)
    log.info("  APEX-BOT FUTUROS — Long & Short 5x")
    log.info(f"  Par: {SYMBOL}  |  Intervalo: 3min  |  Leverage: {LEVERAGE}x")
    log.info(f"  Long  >= {MIN_BUY_CONS}/4 BUY  |  Short >= {MIN_SELL_CONS}/4 SELL")
    log.info(f"  SL: {STOP_LOSS_PCT*100:.1f}%  |  TP: {TAKE_PROFIT_PCT*100:.1f}%  |  Margen/trade: {RISK_PCT*100:.0f}%")
    log.info(f"  Testnet: {USE_TESTNET}")
    log.info("=" * 60)

    # Usar cliente de futuros
    client = Client(API_KEY, API_SECRET, testnet=USE_TESTNET)
    try:
        client.futures_ping()
        log.info("Conexion con Binance Futures OK")
    except BinanceAPIException as e:
        log.error(f"Error conectando a Futuros: {e}")
        return

    # Configurar leverage y margen
    setup_futures(client, SYMBOL, LEVERAGE, MARGIN_TYPE)

    # Estado
    capital        = 10000.0
    position       = "NONE"   # "NONE" | "LONG" | "SHORT"
    entry_price    = 0.0
    entry_capital  = 0.0
    qty_held       = 0.0
    trades         = 0
    wins           = 0
    cooldown       = 0
    session_trades = 0
    hour_mark      = datetime.now().hour

    closes, volumes = fetch_klines(client, SYMBOL, INTERVAL, LOOKBACK_BARS)
    log.info(f"Datos historicos cargados: {len(closes)} velas\n")

    while True:
        try:
            # Reset contador por hora
            now_hour = datetime.now().hour
            if now_hour != hour_mark:
                log.info(f"Nueva hora — trades ultima hora: {session_trades}")
                session_trades = 0
                hour_mark = now_hour

            # Precio actual
            ticker        = client.futures_symbol_ticker(symbol=SYMBOL)
            current_price = float(ticker["price"])

            closes_live = np.append(closes, current_price)
            result      = get_signals(closes_live, volumes, current_price)
            bv          = result["buy_votes"]
            sv          = result["sell_votes"]

            print_status(
                current_price, capital, position,
                entry_price, entry_capital,
                trades, wins, result, cooldown, session_trades
            )

            # ── Gestión de posición abierta ──
            if position == "LONG":
                chg = (current_price - entry_price) / entry_price

                if chg <= -STOP_LOSS_PCT:
                    pnl     = calc_pnl_leveraged("LONG", entry_price, current_price, entry_capital, LEVERAGE)
                    capital += entry_capital + pnl
                    log.warning(f"STOP LOSS LONG | {chg*100:.2f}% | {pnl:.2f}$")
                    # LIVE: close_long(client, SYMBOL, qty_held)
                    position = "NONE"; trades += 1; session_trades += 1; cooldown = COOLDOWN_BARS

                elif chg >= TAKE_PROFIT_PCT:
                    pnl     = calc_pnl_leveraged("LONG", entry_price, current_price, entry_capital, LEVERAGE)
                    capital += entry_capital + pnl
                    log.info(f"TAKE PROFIT LONG | +{chg*100:.2f}% | +{pnl:.2f}$")
                    # LIVE: close_long(client, SYMBOL, qty_held)
                    position = "NONE"; trades += 1; wins += 1; session_trades += 1; cooldown = 1

                elif sv >= MIN_CLOSE_CONS:
                    pnl     = calc_pnl_leveraged("LONG", entry_price, current_price, entry_capital, LEVERAGE)
                    capital += entry_capital + pnl
                    log.info(f"CIERRE LONG por senal SELL | {pnl:+.2f}$")
                    # LIVE: close_long(client, SYMBOL, qty_held)
                    if pnl > 0: wins += 1
                    position = "NONE"; trades += 1; session_trades += 1; cooldown = 1

            elif position == "SHORT":
                chg = (entry_price - current_price) / entry_price  # positivo si precio baja

                if chg <= -STOP_LOSS_PCT:
                    pnl     = calc_pnl_leveraged("SHORT", entry_price, current_price, entry_capital, LEVERAGE)
                    capital += entry_capital + pnl
                    log.warning(f"STOP LOSS SHORT | {chg*100:.2f}% | {pnl:.2f}$")
                    # LIVE: close_short(client, SYMBOL, qty_held)
                    position = "NONE"; trades += 1; session_trades += 1; cooldown = COOLDOWN_BARS

                elif chg >= TAKE_PROFIT_PCT:
                    pnl     = calc_pnl_leveraged("SHORT", entry_price, current_price, entry_capital, LEVERAGE)
                    capital += entry_capital + pnl
                    log.info(f"TAKE PROFIT SHORT | +{chg*100:.2f}% | +{pnl:.2f}$")
                    # LIVE: close_short(client, SYMBOL, qty_held)
                    position = "NONE"; trades += 1; wins += 1; session_trades += 1; cooldown = 1

                elif bv >= MIN_CLOSE_CONS:
                    pnl     = calc_pnl_leveraged("SHORT", entry_price, current_price, entry_capital, LEVERAGE)
                    capital += entry_capital + pnl
                    log.info(f"CIERRE SHORT por senal BUY | {pnl:+.2f}$")
                    # LIVE: close_short(client, SYMBOL, qty_held)
                    if pnl > 0: wins += 1
                    position = "NONE"; trades += 1; session_trades += 1; cooldown = 1

            # ── Abrir nueva posición ──
            elif position == "NONE" and cooldown == 0:
                invest = capital * RISK_PCT

                if bv >= MIN_BUY_CONS:
                    entry_capital = invest
                    entry_price   = current_price
                    capital      -= invest
                    position      = "LONG"
                    # LIVE: _, qty_held = open_long(client, SYMBOL, invest, current_price, LEVERAGE)
                    log.info(f"LONG abierto | ${current_price:,.2f} | margen ${invest:.2f} | nocional ${invest*LEVERAGE:.2f}")
                    session_trades += 1

                elif sv >= MIN_SELL_CONS:
                    entry_capital = invest
                    entry_price   = current_price
                    capital      -= invest
                    position      = "SHORT"
                    # LIVE: _, qty_held = open_short(client, SYMBOL, invest, current_price, LEVERAGE)
                    log.info(f"SHORT abierto | ${current_price:,.2f} | margen ${invest:.2f} | nocional ${invest*LEVERAGE:.2f}")
                    session_trades += 1

            if cooldown > 0:
                cooldown -= 1

            closes, volumes = fetch_klines(client, SYMBOL, INTERVAL, LOOKBACK_BARS)
            time.sleep(POLL_SECONDS)

        except BinanceAPIException as e:
            log.error(f"Error Binance API: {e}")
            time.sleep(30)

        except KeyboardInterrupt:
            pnl_final = capital - 10000
            log.info("\n" + "=" * 60)
            log.info("  Bot detenido")
            log.info(f"  Trades : {trades}   Wins: {wins}   Win rate: {round(wins/trades*100) if trades else 0}%")
            log.info(f"  P&L final: {pnl_final:+.2f}$")
            if position != "NONE":
                log.warning(f"  ATENCION: posicion {position} abierta — cerrar manualmente en Binance Futures")
            log.info("=" * 60)
            break

        except Exception as e:
            log.error(f"Error inesperado: {e}", exc_info=True)
            time.sleep(15)


if __name__ == "__main__":
    run_bot()
