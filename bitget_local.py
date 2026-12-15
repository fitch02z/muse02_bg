#!/usr/bin/env python3
"""Bitget UTA v3 local connector.

Credentials are read ONLY from environment variables on the machine running
this script. They are never printed or written to disk by this script.

Required environment variables for signed commands:
  BITGET_API_KEY
  BITGET_SECRET_KEY
  BITGET_PASSPHRASE

Safety defaults:
  - place-order is a dry run unless --execute is supplied.
  - Use a Demo API key plus --demo first.
  - Never enable withdrawal permission for a trading API key.
"""

import argparse
import base64
import hashlib
import hmac
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid

BASE_URL = "https://api.bitget.com"


def _credentials():
    names = ("BITGET_API_KEY", "BITGET_SECRET_KEY", "BITGET_PASSPHRASE")
    values = {name: os.environ.get(name, "").strip() for name in names}
    missing = [name for name, value in values.items() if not value]
    if missing:
        raise SystemExit(
            "Missing environment variables: " + ", ".join(missing)
            + "\nSet them locally; do not paste the values into chat."
        )
    return values


def _sign(secret: str, timestamp: str, method: str, path: str, body: str) -> str:
    message = f"{timestamp}{method.upper()}{path}{body}"
    digest = hmac.new(
        secret.encode("utf-8"), message.encode("utf-8"), hashlib.sha256
    ).digest()
    return base64.b64encode(digest).decode("utf-8")


def request(method: str, path: str, payload=None, demo: bool = False):
    creds = _credentials()
    body = "" if payload is None else json.dumps(payload, separators=(",", ":"))
    timestamp = str(int(time.time() * 1000))
    headers = {
        "ACCESS-KEY": creds["BITGET_API_KEY"],
        "ACCESS-SIGN": _sign(
            creds["BITGET_SECRET_KEY"], timestamp, method, path, body
        ),
        "ACCESS-TIMESTAMP": timestamp,
        "ACCESS-PASSPHRASE": creds["BITGET_PASSPHRASE"],
        "Content-Type": "application/json",
        "locale": "zh-CN",
    }
    if demo:
        headers["paptrading"] = "1"

    req = urllib.request.Request(
        BASE_URL + path,
        data=body.encode("utf-8") if body else None,
        headers=headers,
        method=method.upper(),
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise SystemExit(f"Bitget HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise SystemExit(f"Network error: {exc.reason}") from exc


def print_json(value) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def cmd_assets(args):
    print_json(request("GET", "/api/v3/account/assets", demo=args.demo))


def cmd_settings(args):
    print_json(request("GET", "/api/v3/account/settings", demo=args.demo))


def cmd_diagnose(args):
    """Read-only probe of every account bucket the funds might sit in."""
    endpoints = [
        ("UTA settings", "/api/v3/account/settings"),
        ("UTA trading assets", "/api/v3/account/assets"),
        ("UTA funding assets", "/api/v3/account/funding-assets"),
        ("Classic spot assets", "/api/v2/spot/account/assets"),
        ("Classic futures USDT", "/api/v2/mix/account/accounts?productType=USDT-FUTURES"),
        ("Classic futures demo SUSDT", "/api/v2/mix/account/accounts?productType=SUSDT-FUTURES"),
    ]
    for label, path in endpoints:
        print(f"\n=== {label}  GET {path} ===")
        try:
            print_json(request("GET", path, demo=args.demo))
        except SystemExit as exc:
            print(f"ERROR: {exc}")


def cmd_futures_assets(args):
    print_json(request(
        "GET", "/api/v2/mix/account/accounts?productType=USDT-FUTURES",
        demo=args.demo))


def cmd_futures_positions(args):
    print_json(request(
        "GET",
        "/api/v2/mix/position/all-position?productType=USDT-FUTURES&marginCoin=USDT",
        demo=args.demo))


def cmd_history(args):
    """Recent fills + history positions (read-only)."""
    print("=== fills ===")
    print_json(request(
        "GET",
        "/api/v2/mix/order/fills?productType=USDT-FUTURES&limit=50",
        demo=args.demo))
    print("=== history positions ===")
    print_json(request(
        "GET",
        "/api/v2/mix/position/history-position?productType=USDT-FUTURES&limit=50",
        demo=args.demo))


def cmd_futures_order(args):
    """Classic futures order. Hedge mode: side=buy is long, sell is short;
    tradeSide=open/close decides opening vs closing."""
    if args.symbol.upper() == "HISTORY":
        return cmd_history(args)
    payload = {
        "symbol": args.symbol.upper(),
        "productType": "USDT-FUTURES",
        "marginMode": args.margin_mode,
        "marginCoin": "USDT",
        "size": args.qty,
        "side": args.side,
        "tradeSide": args.trade_side,
        "orderType": args.order_type,
        "clientOid": args.client_oid or f"muse-{uuid.uuid4().hex[:24]}",
    }
    if args.order_type == "limit":
        if not args.price:
            raise SystemExit("--price is required for a limit order")
        payload["price"] = args.price
        payload["force"] = "gtc"
    # Workflow workaround: market orders may carry "tp,sl" in --price because
    # the GitHub App cannot push workflow-file changes to add inputs.
    if args.order_type == "market" and args.price and "," in args.price:
        tp, _, sl = args.price.partition(",")
        args.tp_price = args.tp_price or tp.strip()
        args.sl_price = args.sl_price or sl.strip()
    if args.tp_price:
        payload["presetStopSurplusPrice"] = args.tp_price
    if args.sl_price:
        payload["presetStopLossPrice"] = args.sl_price

    if args.symbol.upper() == "SCALP":
        if not args.demo:
            raise SystemExit("SCALP session is demo-only.")
        if not args.execute or (args.confirm or "").strip() != "DEMO":
            raise SystemExit("SCALP needs --execute --confirm DEMO.")
        cmd_scalp_session(float(args.qty))
        return
    mode = "DEMO" if args.demo else "LIVE"
    print(f"Mode: {mode}")
    print("Futures order payload (no credentials):")
    print_json(payload)
    if not args.execute:
        print("\nDry run only. Nothing was sent. Add --execute to submit.")
        return
    typed = args.confirm or input(f"Type {mode} to submit this order: ")
    if typed.strip() != mode:
        raise SystemExit("Cancelled: confirmation did not match.")
    if args.trade_side == "open" and args.leverage:
        for hold_side in ("long", "short"):
            lev = {
                "symbol": args.symbol.upper(),
                "productType": "USDT-FUTURES",
                "marginCoin": "USDT",
                "leverage": args.leverage,
                "holdSide": hold_side,
            }
            print(f"set-leverage {hold_side} {args.leverage}x:")
            print_json(request(
                "POST", "/api/v2/mix/account/set-leverage", lev,
                demo=args.demo))
    print_json(request(
        "POST", "/api/v2/mix/order/place-order", payload, demo=args.demo))


def cmd_set_leverage(args):
    """Set leverage for both hedge sides (demo/live per --demo)."""
    mode = "DEMO" if args.demo else "LIVE"
    typed = args.confirm or ""
    if typed.strip() != mode:
        raise SystemExit("Cancelled: confirmation did not match.")
    for hold_side in ("long", "short"):
        payload = {
            "symbol": args.symbol.upper(),
            "productType": "USDT-FUTURES",
            "marginCoin": "USDT",
            "leverage": args.leverage,
            "holdSide": hold_side,
        }
        print(f"set-leverage {hold_side}:")
        print_json(request(
            "POST", "/api/v2/mix/account/set-leverage", payload,
            demo=args.demo))



# ---------------------------------------------------------------------------
# In-runner scalper session (low latency): the strategy loop runs inside
# GitHub Actions next to the secrets, so orders take ~1s instead of a fresh
# workflow dispatch (~25s) per order. Triggered via futures-order with
# --symbol SCALP --qty <minutes> --execute --confirm DEMO (demo only).
# ---------------------------------------------------------------------------

def _public(path, demo=False):
    req = urllib.request.Request(BASE_URL + path)
    if demo:
        req.add_header("paptrading", "1")
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _ema(vals, n):
    k = 2 / (n + 1)
    out = [vals[0]]
    for v in vals[1:]:
        out.append(v * k + out[-1] * (1 - k))
    return out


def _candles(sym, gran, limit=120):
    d = _public(
        f"/api/v2/mix/market/candles?symbol={sym}"
        f"&productType=USDT-FUTURES&granularity={gran}&limit={limit}")
    rows = sorted(d["data"], key=lambda x: int(x[0]))
    return [float(x[4]) for x in rows]


def _candles_ohlc(sym, gran, limit=200):
    d = _public(
        f"/api/v2/mix/market/candles?symbol={sym}"
        f"&productType=USDT-FUTURES&granularity={gran}&limit={limit}")
    rows = sorted(d["data"], key=lambda x: int(x[0]))
    return [(float(x[2]), float(x[3]), float(x[4])) for x in rows]


def _adx(ohlc, n=14):
    """Wilder ADX on (high, low, close) bars; last value."""
    if len(ohlc) < 3 * n:
        return 0.0
    pdm, mdm, tr = [], [], []
    for i in range(1, len(ohlc)):
        up = ohlc[i][0] - ohlc[i - 1][0]
        dn = ohlc[i - 1][1] - ohlc[i][1]
        pdm.append(up if up > dn and up > 0 else 0.0)
        mdm.append(dn if dn > up and dn > 0 else 0.0)
        tr.append(max(ohlc[i][0] - ohlc[i][1],
                      abs(ohlc[i][0] - ohlc[i - 1][2]),
                      abs(ohlc[i][1] - ohlc[i - 1][2])))
    def smooth(v):
        out, ssum = [], sum(v[:n])
        for i in range(len(v)):
            if i >= n:
                ssum = ssum - ssum / n + v[i]
            out.append(ssum)
        return out
    st, sp, sm = smooth(tr), smooth(pdm), smooth(mdm)
    dx = []
    for i in range(len(tr)):
        pdi = 100 * sp[i] / max(st[i], 1e-12)
        mdi = 100 * sm[i] / max(st[i], 1e-12)
        dx.append(100 * abs(pdi - mdi) / max(pdi + mdi, 1e-12))
    adx = sum(dx[n:2 * n]) / n
    for v in dx[2 * n:]:
        adx = (adx * (n - 1) + v) / n
    return adx


def _demo_price(sym):
    d = _public(
        f"/api/v2/mix/market/ticker?symbol={sym}&productType=USDT-FUTURES",
        demo=True)
    return float(d["data"][0]["lastPr"])


def _positions():
    d = request(
        "GET",
        "/api/v2/mix/position/all-position?productType=USDT-FUTURES&marginCoin=USDT",
        demo=True)
    return [x for x in d.get("data", []) if float(x.get("total", 0)) > 0]


def _equity():
    d = request(
        "GET", "/api/v2/mix/account/accounts?productType=USDT-FUTURES",
        demo=True)
    rows = d.get("data", [])
    return float(rows[0]["accountEquity"]) if rows else 0.0


PARAMS = {"score_min": 0.0, "tp": 0.025, "sl": 0.012, "size_mult": 1.0, "risk_pct": 0.0025}


def _scan(equity):
    """Rank liquid symbols by trend-aligned 5m momentum. Returns setups."""
    tick = _public(
        "/api/v2/mix/market/tickers?productType=USDT-FUTURES")["data"]
    whitelist = {
        # Only symbols that exist on Bitget demo (paptrading) universe.
        "BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "DOGEUSDT", "BNBUSDT",
        "ADAUSDT", "LINKUSDT", "AVAXUSDT", "DOTUSDT", "LTCUSDT", "NEARUSDT",
        "UNIUSDT", "PEPEUSDT", "BCHUSDT", "TRXUSDT", "CRVUSDT", "HYPEUSDT",
        "SHIBUSDT",
        # XAU/XAG removed 2026-12-15: v4 backtest negative on metals
        # (XAG -0.313%/trade, XAU -0.311%/trade, ~31d 15m).
    }
    cands = []
    for t in tick:
        if t["symbol"] not in whitelist:
            continue
        vol = float(t.get("usdtVolume") or 0)
        chg = float(t["change24h"])
        bid, ask = float(t["bidPr"]), float(t["askPr"])
        if vol < 3e6 or abs(chg) > 0.20 or bid <= 0:
            continue
        if (ask - bid) / bid > 0.0005:
            continue
        cands.append((vol, t["symbol"]))
    cands.sort(reverse=True)
    # BTC regime filter (v4): only trade with BTC 15m EMA21/50 direction.
    try:
        btc = _candles("BTCUSDT", "15m", 120)[:-1]
        btc_dir = 1 if _ema(btc, 21)[-1] > _ema(btc, 50)[-1] else -1
    except Exception:
        btc_dir = 0
    setups = []
    for _vol, sym in cands[:16]:
        try:
            # EMA pullback (15m): trend EMA9>21>50, price dips below EMA9
            # then reclaims it (mirror for shorts). Backtested best of 7
            # candidate strategies: +0.066%/trade after fees, 888 trades.
            m15 = _candles(sym, "15m", 120)
        except Exception:
            continue
        c = m15[:-1]  # closed bars only
        e9, e21, e50 = _ema(c, 9), _ema(c, 21), _ema(c, 50)
        direction = 0
        if e9[-1] > e21[-1] > e50[-1] and c[-2] < e9[-2] and c[-1] > e9[-1]:
            direction = 1
        elif e9[-1] < e21[-1] < e50[-1] and c[-2] > e9[-2] and c[-1] < e9[-1]:
            direction = -1
        if not direction:
            continue
        if btc_dir and direction != btc_dir:
            continue
        # ADX>25 trend-strength gate (v4): backtest +0.19%/trade vs
        # +0.006% unfiltered, both sample halves positive.
        try:
            if _adx(_candles_ohlc(sym, "15m", 200)[:-1]) < 25:
                continue
        except Exception:
            continue
        score = abs(e9[-1] / e50[-1] - 1) * 100
        setups.append({"symbol": sym, "direction": direction, "score": score})
    setups.sort(key=lambda x: x["score"], reverse=True)
    return setups


def _open_position(sym, direction, equity):
    spec = _public(
        f"/api/v2/mix/market/contracts?productType=USDT-FUTURES&symbol={sym}"
    )["data"][0]
    step = float(spec["sizeMultiplier"])
    min_usdt = float(spec["minTradeUSDT"])
    price = _demo_price(sym)
    # TP/SL anchor to this pre-trade demo quote; if demo price deviates
    # >0.3% from live, actual TP/SL distances distort badly (PEPE
    # 2026-12-13: TP shrank to ~0.29%, SL stretched to ~2.76%). Skip.
    try:
        live = float(_public(
            f"/api/v2/mix/market/ticker?symbol={sym}"
            "&productType=USDT-FUTURES")["data"][0]["lastPr"])
        if live > 0 and abs(price / live - 1) > 0.003:
            print(f"skip {sym}: demo/live deviation "
                  f"{price / live - 1:+.2%} > 0.3%", flush=True)
            return None
    except Exception:
        pass
    risk_amt = equity * PARAMS["risk_pct"] * PARAMS["size_mult"]
    # Floor is the venue minimum order; at ~8.7U equity it overrides the
    # 0.25% risk budget (DOGE 2026-12-13 SL cost 0.83% of equity), so keep
    # the buffer over the minimum small: 1.15x instead of 1.3x.
    notional = max(min_usdt * 1.15, min(risk_amt / PARAMS["sl"], equity * 4))
    qty = int((notional / price) / step) * step
    if qty <= 0:
        return None
    dec = len(str(step).split(".")[1]) if "." in str(step) else 0
    qty_s = f"{qty:.{dec}f}"
    tp = price * (1 + direction * PARAMS["tp"])
    sl = price * (1 - direction * PARAMS["sl"])
    payload = {
        "symbol": sym, "productType": "USDT-FUTURES",
        "marginMode": "crossed", "marginCoin": "USDT",
        "size": qty_s, "side": "buy" if direction > 0 else "sell",
        "tradeSide": "open", "orderType": "market",
        "clientOid": f"scalp-{uuid.uuid4().hex[:20]}",
        "presetStopSurplusPrice": f"{tp:.{int(spec.get('pricePlace', 6))}f}",
        "presetStopLossPrice": f"{sl:.{int(spec.get('pricePlace', 6))}f}",
    }
    res = request("POST", "/api/v2/mix/order/place-order", payload, demo=True)
    return {"symbol": sym, "direction": direction, "qty": qty_s,
            "price": price, "tp": tp, "sl": sl, "res": res}


def cmd_scalp_session(minutes):
    """Long-running demo scalper. Max 50 concurrent positions, one per symbol.
    Circuit breakers: equity < 8U or session loss > 0.6U stops opening."""
    deadline = time.time() + minutes * 60
    start_equity = _equity()
    print(f"SCALP session start minutes={minutes} equity={start_equity:.4f}",
          flush=True)
    opened = {}
    last_seen = {}
    loss_streak = 0
    closed_at = {}  # symbol -> time its position closed; 45m re-entry cooldown
    # Seed the cooldown from exchange history so it survives session
    # restarts (in-memory only state let NEAR re-open 14m after a stop-out
    # on 2026-12-13). Fail open: a history read error must not kill trading.
    try:
        hist = request(
            "GET",
            "/api/v2/mix/position/history-position"
            "?productType=USDT-FUTURES&limit=50",
            demo=True)
        rows = hist.get("data", [])
        if isinstance(rows, dict):
            rows = next((v for v in rows.values() if isinstance(v, list)), [])
        now = time.time()
        for row in rows:
            closed_ts = int(row.get("utime", 0)) / 1000
            if now - closed_ts < 2700:
                sym = row.get("symbol")
                if sym and closed_ts > closed_at.get(sym, 0):
                    closed_at[sym] = closed_ts
        if closed_at:
            print(f"cooldown seeded from history: {sorted(closed_at)}",
                  flush=True)
        # Seed the loss streak too: it used to reset to 0 on every session
        # restart, so the 5-loss review could never trigger across sessions
        # (2026-12-15 streak reached 4, then the guardian restarted).
        for row in sorted(rows, key=lambda r: int(r.get("utime", 0)),
                          reverse=True):
            if float(row.get("netProfit", 0)) < 0:
                loss_streak += 1
            else:
                break
        if loss_streak:
            print(f"loss streak seeded from history: {loss_streak}",
                  flush=True)
    except Exception as exc:
        print(f"cooldown seed failed (continuing): {exc!r}", flush=True)
    pause_until = 0
    reviews = 0
    while time.time() < deadline:
        try:
            equity = _equity()
            positions = _positions()
            held = {x["symbol"] for x in positions}
            print(f"[{time.strftime('%H:%M:%S')}] equity={equity:.4f} "
                  f"positions={len(positions)} "
                  f"{[(x['symbol'], x['holdSide'], x['total'], x['unrealizedPL']) for x in positions]}",
                  flush=True)
            # detect closed positions and update the loss streak
            for sym, prev_pl in list(last_seen.items()):
                if sym not in held:
                    del last_seen[sym]
                    closed_at[sym] = time.time()
                    if prev_pl < 0:
                        loss_streak += 1
                        print(f"CLOSED {sym} approx_pl={prev_pl} "
                              f"loss_streak={loss_streak}", flush=True)
                    else:
                        loss_streak = 0
                        print(f"CLOSED {sym} approx_pl={prev_pl} "
                              f"loss_streak reset", flush=True)
            for x in positions:
                last_seen[x["symbol"]] = float(x.get("unrealizedPL", 0))
            if loss_streak >= 5:
                reviews += 1
                PARAMS["score_min"] = min(PARAMS["score_min"] + 0.2, 1.5)
                # Cap must stay above v3 tp=0.02, else a review would cut
                # the target to 1.0% instead of widening it.
                PARAMS["tp"] = min(PARAMS["tp"] + 0.001, 0.030)
                PARAMS["sl"] = max(PARAMS["sl"] - 0.0005, 0.0015)
                PARAMS["size_mult"] = max(PARAMS["size_mult"] * 0.7, 0.3)
                pause_until = time.time() + 1800
                loss_streak = 0
                print(f"REVIEW #{reviews} after 5 straight losses: pause "
                      f"opening 30m, params -> {PARAMS}", flush=True)
            loss = start_equity - equity
            if equity < 8.0 or loss > 0.6:
                print("SCALP circuit breaker: stop opening", flush=True)
                break
            if len(positions) < 50 and time.time() >= pause_until:
                scan_opened_notional = 0.0
                for setup in _scan(equity):
                    if setup["symbol"] in held:
                        continue
                    if setup["score"] < PARAMS["score_min"]:
                        continue  # review tightening must actually filter
                    if time.time() - closed_at.get(setup["symbol"], 0) < 2700:
                        continue  # 45m cooldown after close, avoid churn
                    if len(held) >= 50:
                        break
                    # Aggregate guard: total notional <= 1.2x equity,
                    # scaled by size_mult so loss-streak reviews actually
                    # de-risk. Per-trade size is floored by the venue
                    # minimum (~0.65x equity per position at ~8.4U) and
                    # the BTC regime filter makes all positions
                    # same-direction/correlated, so the old 12x cap never
                    # bound: 2026-12-15 three shorts stopped out together
                    # for -0.344U with fills beyond the 1.2% SL. At
                    # ~8.2U equity the 1.2x cap with the incoming
                    # position counted allows one floor-sized position
                    # at a time. Include this scan's opens: `positions`
                    # is a stale snapshot inside the setup loop.
                    total_notional = sum(
                        float(x["total"]) * float(x.get("markPrice") or 0)
                        for x in positions) + scan_opened_notional
                    # Include the incoming position's estimated notional:
                    # checking only the existing total let a second
                    # floor-sized position open on top of the first
                    # (2026-12-15 23:00 PEPE+HYPE longs, combined
                    # ~11.3U = 1.38x equity, both stopped out within
                    # 8 minutes for -0.156U). Floor notional is
                    # minTradeUSDT 5 x 1.15 = 5.75U for most symbols.
                    est_incoming = max(
                        5.75,
                        equity * PARAMS["risk_pct"] * PARAMS["size_mult"]
                        / PARAMS["sl"])
                    if (total_notional + est_incoming
                            > 1.2 * equity * PARAMS["size_mult"]):
                        break
                    try:
                        got = _open_position(
                            setup["symbol"], setup["direction"], equity)
                    except Exception as exc:
                        print(f"open failed {setup['symbol']}: {exc!r}",
                              flush=True)
                        held.add(setup["symbol"])  # skip this session
                        continue
                    if got:
                        held.add(setup["symbol"])
                        opened[setup["symbol"]] = got
                        scan_opened_notional += (
                            float(got["qty"]) * got["price"])
                        print(f"OPEN {got['symbol']} dir={got['direction']} "
                              f"qty={got['qty']} px={got['price']:.6g} "
                              f"tp={got['tp']:.6g} sl={got['sl']:.6g} "
                              f"score={setup['score']:.2f}", flush=True)
        except SystemExit as exc:
            print(f"loop error: {exc}", flush=True)
        except Exception as exc:  # keep session alive on transient errors
            print(f"loop error: {exc!r}", flush=True)
        time.sleep(20)
    print(f"SCALP session end equity={_equity():.4f} "
          f"positions={[(x['symbol'], x['holdSide'], x['total']) for x in _positions()]}",
          flush=True)


def cmd_place_order(args):
    payload = {
        "category": args.category,
        "symbol": args.symbol.upper(),
        "side": args.side,
        "orderType": args.order_type,
        "qty": args.qty,
        "clientOid": args.client_oid or f"muse-{uuid.uuid4().hex[:24]}",
    }
    if args.order_type == "limit":
        if not args.price:
            raise SystemExit("--price is required for a limit order")
        payload["price"] = args.price
    if args.pos_side:
        payload["posSide"] = args.pos_side
    if args.reduce_only:
        payload["reduceOnly"] = "yes"

    mode = "DEMO" if args.demo else "LIVE"
    print(f"Mode: {mode}")
    print("Order payload (no credentials):")
    print_json(payload)

    if not args.execute:
        print("\nDry run only. Nothing was sent. Add --execute to submit.")
        return

    expected = "DEMO" if args.demo else "LIVE"
    # --confirm is for non-interactive runners (e.g. GitHub Actions), where
    # the confirmation text arrives as a workflow input instead of stdin.
    typed = args.confirm or input(f"Type {expected} to submit this order: ")
    if typed.strip() != expected:
        raise SystemExit("Cancelled: confirmation did not match.")

    print_json(
        request("POST", "/api/v3/trade/place-order", payload, demo=args.demo)
    )


def main():
    parser = argparse.ArgumentParser(description="Bitget UTA v3 local connector")
    sub = parser.add_subparsers(dest="command", required=True)

    for name, func, help_text in (
        ("assets", cmd_assets, "Read account assets"),
        ("settings", cmd_settings, "Read account settings"),
        ("diagnose", cmd_diagnose, "Probe all account buckets (read-only)"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--demo", action="store_true", help="Use Demo API key")
        p.set_defaults(func=func)

    for name, func, help_text in (
        ("futures-assets", cmd_futures_assets, "Classic futures account assets"),
        ("futures-positions", cmd_futures_positions, "Classic futures positions"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--demo", action="store_true", help="Use Demo API key")
        p.set_defaults(func=func)

    p = sub.add_parser(
        "futures-order", help="Classic futures order (dry run by default)")
    p.add_argument("--symbol", required=True, help="For example BTCUSDT")
    p.add_argument("--side", required=True, choices=["buy", "sell"],
                   help="Hedge mode: buy=long direction, sell=short direction")
    p.add_argument("--trade-side", required=True, choices=["open", "close"],
                   dest="trade_side")
    p.add_argument("--order-type", required=True,
                   choices=["limit", "market"], dest="order_type")
    p.add_argument("--qty", required=True, help="Size in base coin")
    p.add_argument("--price", help="Required for limit orders")
    p.add_argument("--margin-mode", choices=["crossed", "isolated"],
                   default="crossed", dest="margin_mode")
    p.add_argument("--leverage", default="10",
                   help="Leverage set before opening (blank to skip)")
    p.add_argument("--tp-price", dest="tp_price",
                   help="Preset take-profit price")
    p.add_argument("--sl-price", dest="sl_price",
                   help="Preset stop-loss price")
    p.add_argument("--client-oid", dest="client_oid")
    p.add_argument("--demo", action="store_true", help="Use Demo API key")
    p.add_argument("--execute", action="store_true",
                   help="Actually submit; without this flag it is only a dry run")
    p.add_argument("--confirm",
                   help="Non-interactive confirmation: DEMO or LIVE")
    p.set_defaults(func=cmd_futures_order)

    p = sub.add_parser("set-leverage", help="Set futures leverage both sides")
    p.add_argument("--symbol", required=True)
    p.add_argument("--leverage", required=True)
    p.add_argument("--demo", action="store_true", help="Use Demo API key")
    p.add_argument("--confirm", help="Non-interactive confirmation: DEMO or LIVE")
    p.set_defaults(func=cmd_set_leverage)

    p = sub.add_parser("place-order", help="Place an order (dry run by default)")
    p.add_argument(
        "--category",
        required=True,
        choices=["SPOT", "MARGIN", "USDT-FUTURES", "USDC-FUTURES", "COIN-FUTURES"],
    )
    p.add_argument("--symbol", required=True, help="For example BTCUSDT")
    p.add_argument("--side", required=True, choices=["buy", "sell"])
    p.add_argument(
        "--order-type", required=True, choices=["limit", "market"], dest="order_type"
    )
    p.add_argument(
        "--qty",
        required=True,
        help="Spot market buy: quote-coin amount; other spot orders: base-coin amount",
    )
    p.add_argument("--price", help="Required for limit orders")
    p.add_argument("--pos-side", choices=["long", "short"], dest="pos_side")
    p.add_argument("--reduce-only", action="store_true")
    p.add_argument("--client-oid", dest="client_oid")
    p.add_argument("--demo", action="store_true", help="Use Demo API key")
    p.add_argument(
        "--execute",
        action="store_true",
        help="Actually submit; without this flag it is only a dry run",
    )
    p.add_argument(
        "--confirm",
        help="Non-interactive confirmation: must be DEMO or LIVE matching the mode",
    )
    p.set_defaults(func=cmd_place_order)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
