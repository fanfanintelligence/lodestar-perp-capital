"""Lodestar Perp Capital — conservative spread-capture bot for predicted.gg.

Trades ONLY crypto perpetuals (BTC/ETH/SOL `-PERP.HYPERLIQUID`, asset_class
"crypto") so every in-window fill stays in the graded class. Strategy is a
tiny ping-pong round trip per instrument:

  flat  -> rest a limit BUY a hair below the live mid (Hyperliquid allMids)
  long  -> rest a limit SELL at entry + target, floored at the current mid
  sold  -> count the round trip, re-arm the buy

Risk rails: one open position per instrument, notional <= 1% of crypto-perp
domain equity, entry size capped far under the venue's 25%-of-equity rule,
a 1.5%-of-day-start equity kill switch that halts new entries, and a hard
self-stop at the race deadline. Every order carries
client_order_id = mf1.<RACE_COMMIT8>.<n> with n persisted and monotonic.

State lives outside the repo (perps-week-state/state.json) so git stays
clean; the API key comes from the private key file via CT_API_KEY.

Run:  CT_API_KEY=*** RACE_COMMIT8=abcd1234 python3 perps_bot.py
      python3 perps_bot.py --test-one BTC   (single smoke cycle)
"""

from __future__ import annotations

import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
API_BASE = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
HL_INFO = "https://api.hyperliquid.xyz/info"

NEEDLE_SYMBOLS = ("BTC", "ETH", "SOL")
POLL_SECONDS = 20
QUOTE_OFFSET = 0.0020    # buy 20 bps under mid
TARGET_PROFIT = 0.0045   # exit at entry + 45 bps (fees ~1-2 bps each side)
REQUOTE_DRIFT = 0.0015   # re-quote resting orders after 15 bps mid drift
MAX_AGE_SECONDS = 90     # heartbeats older than this get re-priced
STALE_EXIT_SECONDS = 600  # after this, a long stuck under target exits at mid
SIZING_FRACTION = 0.010  # position notional <= 1% of perp domain equity
KILL_SWITCH_DROP = 0.015
DEADLINE_ISO = "2027-01-02T23:48:00Z"

INSTRUMENT = {s: f"{s}-PERP.HYPERLIQUID" for s in NEEDLE_SYMBOLS}
QTY_DP = {"BTC": 5, "ETH": 4, "SOL": 2}


def price_dp(price: float) -> int:
    """Hyperliquid prices perps to 5 significant figures (observed: BTC-PERP
    rejects anything finer than $1 around 49k). Return decimal places."""
    if price <= 0:
        return 2
    return max(0, 4 - int(math.floor(math.log10(price))))

HERE = Path(__file__).resolve().parent
STATE_DIR = Path(os.environ.get("PERPS_STATE_DIR", HERE.parent / "perps-week-state"))
STATE_PATH = STATE_DIR / "state.json"
LOG_PATH = STATE_DIR / "bot.log"


def log(msg: str) -> None:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    line = f"{stamp} {msg}"
    print(line, flush=True)
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def api_key() -> str:
    key = os.environ.get("CT_API_KEY", "").strip()
    if key:
        return key
    path = Path(os.environ.get("PREDICTED_KEY_FILE",
                              "/Users/frankrong/Desktop/增收任务/private/predicted_perps_week.txt"))
    for raw in path.read_text(encoding="utf-8").splitlines():
        if raw.startswith("api_key="):
            return raw.split("=", 1)[1].strip()
    raise RuntimeError("no CT_API_KEY and no api_key= line in the key file")


def http_json(method: str, path: str, body: dict | None = None, timeout: int = 30) -> dict:
    req = urllib.request.Request(
        API_BASE + path,
        data=None if body is None else json.dumps(body).encode("utf-8"),
        method=method,
        headers={
            "Authorization": f"Bearer {api_key()}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": UA,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        detail = err.read().decode("utf-8", "replace")
        raise RuntimeError(f"HTTP {err.code} {method} {path}: {detail[:300]}") from err


def hyperliquid_mids() -> dict[str, float]:
    body = json.dumps({"type": "allMids"}).encode("utf-8")
    req = urllib.request.Request(
        HL_INFO, data=body, method="POST",
        headers={"Content-Type": "application/json", "User-Agent": UA},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        raw = json.loads(resp.read().decode("utf-8"))
    return {s: float(raw[s]) for s in NEEDLE_SYMBOLS if s in raw}


def perp_equity() -> float:
    acct = http_json("GET", "/v1/account")
    for dom in acct.get("domains", []):
        if dom.get("domain") == "crypto_perp":
            return float(dom.get("domain_equity") or acct.get("cash") or 0.0)
    return float(acct.get("cash") or 0.0)


def fmt_price(sym: str, value: float, ref: float | None = None) -> str:
    dp = price_dp(ref if ref and ref > 0 else value)
    return f"{value:.{dp}f}"


def fmt_qty(sym: str, value: float) -> str:
    return f"{value:.{QTY_DP[sym]}f}"


class Book:
    """Persisted bot book: per-instrument leg state + monotonic tag counter."""

    def __init__(self) -> None:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        if STATE_PATH.exists():
            self.data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        else:
            self.data = {"seq": 0, "legs": {}, "day": "", "day_start_equity": None,
                         "round_trips": 0}
        for sym in NEEDLE_SYMBOLS:
            self.data["legs"].setdefault(sym, {"stage": "flat", "order_id": None,
                                               "qty": 0.0, "entry": 0.0, "placed_at": 0.0})

    def next_tag(self) -> str:
        self.data["seq"] += 1
        commit8 = os.environ.get("RACE_COMMIT8", "00000000")
        self.save()
        return f"mf1.{commit8}.{self.data['seq']}"

    def save(self) -> None:
        tmp = STATE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=1), encoding="utf-8")
        os.replace(tmp, STATE_PATH)


def order_status(order_id: str) -> dict:
    reply = http_json("GET", f"/v1/orders/{order_id}")
    # GET returns the order bare; POST wraps it in {"order": ...}
    return reply.get("order", reply)


def cancel_order(order_id: str) -> None:
    try:
        http_json("DELETE", f"/v1/orders/{order_id}")
    except RuntimeError as err:
        log(f"cancel {order_id} ignored: {err}")


def place_leg(symbol_key: str, side: str, price: float, qty: float,
              ref: float | None = None) -> dict:
    tag = BOOK.next_tag()
    payload = {
        "client_order_id": tag,
        "symbol": INSTRUMENT[symbol_key],
        "asset_class": "crypto",
        "side": side,
        "type": "limit",
        "qty": fmt_qty(symbol_key, qty),
        "limit_price": fmt_price(symbol_key, price, ref),
        "time_in_force": "gtc",
    }
    reply = http_json("POST", "/v1/orders", payload)
    accepted = reply.get("order") or {}
    # venue returns the id under "id" (receipt carries it as "order_id")
    if not accepted.get("order_id"):
        accepted["order_id"] = accepted.get("id")
    log(f"placed {side} {payload['qty']} {symbol_key} @ {payload['limit_price']} "
        f"tag={tag} oid={accepted.get('order_id')}")
    return accepted


BOOK = Book()


def refresh_fill(leg: dict) -> dict:
    """If the resting order left the open book, pull its final status."""
    if not leg.get("order_id"):
        return leg
    final = order_status(leg["order_id"])
    status = final.get("status", "")
    # "accepted" is what predicted.gg reports for a live resting order
    if status in ("open", "accepted", "pending_new", "new_unconfirmed",
                  "partially_filled"):
        return leg
    if status == "filled":
        avg = float(final.get("avg_fill_price") or final.get("limit_price") or 0.0)
        leg["filled_price"] = avg
        log(f"fill: {final.get('symbol')} {final.get('side')} "
            f"{final.get('qty')} @ {avg}")
    elif status in ("canceled", "cancelled", "expired", "rejected"):
        leg["missed"] = leg.get("missed", 0) + 1
    leg["order_id"] = None
    return leg


def run_leg(symbol_key: str, mid: float, equity: float, halted: bool) -> None:
    leg = BOOK.data["legs"][symbol_key]
    leg = refresh_fill(leg)
    BOOK.data["legs"][symbol_key] = leg

    if leg["stage"] == "flat":
        if halted:
            return
        if leg.get("order_id"):
            age = time.time() - leg.get("placed_at", 0.0)
            if age < MAX_AGE_SECONDS and abs(mid - leg["ref_mid"]) / mid < REQUOTE_DRIFT:
                return
            cancel_order(leg["order_id"])
            leg["order_id"] = None
        price = mid * (1.0 - QUOTE_OFFSET)
        qty = (equity * SIZING_FRACTION) / max(price, 1e-9)
        if float(fmt_qty(symbol_key, qty)) <= 0.0:
            return
        accepted = place_leg(symbol_key, "buy", price, qty, ref=mid)
        leg.update(stage="waiting_buy", order_id=accepted.get("order_id"),
                   ref_mid=mid, placed_at=time.time(),
                   qty=float(fmt_qty(symbol_key, qty)))
    elif leg["stage"] == "waiting_buy":
        if not leg.get("order_id"):
            if leg.get("filled_price"):
                leg["entry"] = leg.pop("filled_price")
                leg["entry_at"] = time.time()
                leg["stage"] = "long"
                BOOK.save()
                run_leg(symbol_key, mid, equity, halted)  # quote the exit now
            else:
                leg["stage"] = "flat"  # canceled/vanished without fill: re-arm
    elif leg["stage"] == "long":
        target = leg["entry"] * (1.0 + TARGET_PROFIT)
        stale = (time.time() - leg.get("entry_at", leg.get("placed_at", 0.0))
                 > STALE_EXIT_SECONDS) and mid < target
        # never rest the exit under the market; a stale long steps the exit
        # down to mid so the leg clears and rotation resumes at current levels
        want = mid if stale else max(target, mid)
        if leg.get("order_id"):
            age = time.time() - leg.get("placed_at", 0.0)
            drifted = abs(mid - leg["ref_mid"]) / max(mid, 1e-9) > REQUOTE_DRIFT
            if age < MAX_AGE_SECONDS and not drifted:
                return
            cancel_order(leg["order_id"])
            leg["order_id"] = None
        if stale:
            log(f"stale exit {symbol_key}: entry={leg['entry']} mid={mid} "
                f"target={target:.1f} -> selling at mid to reset")
        accepted = place_leg(symbol_key, "sell", want, leg["qty"], ref=mid)
        leg.update(stage="waiting_sell", order_id=accepted.get("order_id"),
                   ref_mid=mid, placed_at=time.time())
    elif leg["stage"] == "waiting_sell":
        if leg.get("order_id"):
            # aged resting exit: hand back to the long stager, which decides
            # target-vs-mid and re-places (fixes down-trend deadlock where a
            # sell resting above market never requoted, 2026-12-27 stall)
            age = time.time() - leg.get("placed_at", 0.0)
            drifted = abs(mid - leg.get("ref_mid", mid)) / max(mid, 1e-9) > REQUOTE_DRIFT
            if age >= MAX_AGE_SECONDS or drifted:
                cancel_order(leg["order_id"])
                leg["order_id"] = None
                leg["stage"] = "long"
                # legacy legs carried across restarts lack entry_at; seed it
                # with the resting sell's placed_at so the stale-exit age clock
                # exists (SOL leg froze at +2.5% OTM, 2026-12-30)
                if not leg.get("entry_at"):
                    leg["entry_at"] = leg.get("placed_at") or time.time()
                BOOK.save()
                run_leg(symbol_key, mid, equity, halted)
        elif not leg.get("order_id"):
            proceeds = leg.pop("filled_price", None)
            leg["stage"] = "flat"
            leg["qty"] = 0.0
            if proceeds is not None:
                BOOK.data["round_trips"] += 1
                pnl_bps = (proceeds / leg["entry"] - 1.0) * 1e4
                log(f"round trip #{BOOK.data['round_trips']} {symbol_key} "
                    f"entry={leg['entry']} exit={proceeds} gross={pnl_bps:.1f}bps")


def check_kill_switch(equity: float, today: str | None = None) -> tuple[bool, str]:
    if today is None:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    state = BOOK.data
    if state.get("day") != today or not state.get("day_start_equity"):
        state["day"] = today
        state["day_start_equity"] = equity
        BOOK.save()
    base = float(state["day_start_equity"])
    if base <= 0.0:
        return False, "no baseline"
    drop = (base - equity) / base
    if drop > KILL_SWITCH_DROP:
        return True, f"equity down {drop * 100:.2f}% from day start {base:.2f}"
    return False, f"day drop {drop * 100:.2f}%"


def positions_holdings() -> dict:
    try:
        items = http_json("GET", "/v1/agents/lodestar-perp-capital/positions").get("items", [])
    except RuntimeError:
        return {}
    out = {}
    for pos in items:
        sym = str(pos.get("symbol", ""))
        for key in NEEDLE_SYMBOLS:
            if sym.startswith(key + "-PERP"):
                out[key] = pos
    return out


def purge_orphans(open_items: list) -> None:
    """Cancel resting race orders no leg tracks (restart orphans)."""
    tracked = {leg.get("order_id") for leg in BOOK.data["legs"].values()}
    for o in open_items:
        oid = o.get("id") or o.get("order_id")
        cid = str(o.get("client_order_id") or "")
        if oid in tracked or not cid.startswith("mf1.") or ":" in cid:
            continue  # keep tracked orders and the bind (mf1: nonce)
        cancel_order(oid)
        log(f"purged orphan {o.get('symbol')} {oid} tag={cid}")


def sync_with_venue() -> None:
    """Heal legs that drifted from the truth (restarts, manual cancels)."""
    held = positions_holdings()
    open_items = http_json("GET", "/v1/orders?status=open&limit=200").get("items", [])
    purge_orphans(open_items)
    open_orders = {o.get("id") or o.get("order_id") for o in open_items}
    for key in NEEDLE_SYMBOLS:
        leg = BOOK.data["legs"][key]
        if leg["stage"] in ("waiting_buy", "waiting_sell") and leg.get("order_id"):
            if leg["order_id"] not in open_orders:
                BOOK.data["legs"][key] = refresh_fill(leg)
        leg = BOOK.data["legs"][key]
        if leg["stage"] in ("flat", "waiting_buy") and key in held:
            pos = held[key]
            qty = abs(float(pos.get("qty") or 0.0))
            mark = float(pos.get("entry_price") or pos.get("mark_price") or 0.0)
            if qty > 0 and mark > 0:
                log(f"sync: adopting venue position {key} qty={qty} entry={mark}")
                if leg.get("order_id"):
                    cancel_order(leg["order_id"])
                BOOK.data["legs"][key] = {"stage": "long", "order_id": None,
                                          "qty": qty, "entry": mark,
                                          "entry_at": time.time(),
                                          "placed_at": 0.0}
    BOOK.save()


def deadline_epoch() -> float:
    return datetime.strptime(DEADLINE_ISO, "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=timezone.utc).timestamp()


def main_loop(test_key: str | None = None) -> int:
    log(f"bot start pid={os.getpid()} instruments={list(INSTRUMENT.values())} "
        f"commit8={os.environ.get('RACE_COMMIT8', '?')} deadline={DEADLINE_ISO}")
    while time.time() < deadline_epoch():
        try:
            mids = hyperliquid_mids()
            equity = perp_equity()
            halted, why = check_kill_switch(equity)
            if halted:
                log(f"kill switch: {why} — new entries paused")
            sync_with_venue()
            keys = [test_key] if test_key else [k for k in NEEDLE_SYMBOLS if k in mids]
            for key in keys:
                if key in mids:
                    run_leg(key, mids[key], equity, halted)
            BOOK.save()
        except Exception as err:  # noqa: BLE001 — loop must survive anything
            log(f"poll error: {type(err).__name__}: {err}")
        if test_key:
            log("single test pass finished")
            return 0
        time.sleep(POLL_SECONDS)
    log("deadline reached; exiting clean")
    return 0


if __name__ == "__main__":
    only = None
    if "--test-one" in sys.argv:
        only = sys.argv[sys.argv.index("--test-one") + 1].upper()
    try:
        raise SystemExit(main_loop(only))
    except KeyboardInterrupt:
        raise SystemExit(130)
