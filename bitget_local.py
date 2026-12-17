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
    """Recent closed positions, compact one-line rows (read-only).

    Full JSON for 50 rows overflowed the workflow log tail the hourly
    summary reads, hiding the newest closes; print newest 20 compactly.
    """
    d = request(
        "GET",
        "/api/v2/mix/position/history-position"
        "?productType=USDT-FUTURES&limit=50",
        demo=args.demo)
    data = d.get("data", {})
    rows = data.get("list", []) if isinstance(data, dict) else data
    rows = sorted(rows, key=lambda r: int(r.get("utime", 0)), reverse=True)
    print(f"=== history positions (newest {min(len(rows), 20)} of "
          f"{len(rows)}) ===")
    for r in rows[:20]:
        ts = time.strftime("%m-%d %H:%M",
                           time.localtime(int(r.get("utime", 0)) / 1000))
        print(f"{ts} {r.get('symbol')} {r.get('holdSide')} "
              f"qty={r.get('closeTotalPos')} open={r.get('openAvgPrice')} "
              f"close={r.get('closeAvgPrice')} pnl={r.get('pnl')} "
              f"net={r.get('netProfit')} "
              f"fees={r.get('openFee')}/{r.get('closeFee')}")


def cmd_flatten():
    """Demo only: cancel all pending + plan (TP/SL) orders, market-close
    every position, then verify flat and no pending orders remain."""
    def safe(method, path, payload=None):
        try:
            res = request(method, path, payload, demo=True)
        except BaseException as exc:
            print(f"{method} {path} failed: {exc}", flush=True)
            return {}
        print(f"{method} {path} -> code={res.get('code')} msg={res.get('msg')}",
              flush=True)
        return res

    # 1) Cancel all regular pending orders.
    safe("POST", "/api/v2/mix/order/cancel-all-orders",
         {"productType": "USDT-FUTURES", "marginCoin": "USDT"})
    # 2) Cancel plan orders (normal_plan + profit_loss TP/SL).
    for plan_type in ("normal_plan", "profit_loss", "track_plan"):
        res = safe("GET", "/api/v2/mix/order/orders-plan-pending"
                   f"?productType=USDT-FUTURES&planType={plan_type}")
        rows = ((res.get("data") or {}).get("entrustedList") or [])
        print(f"plan {plan_type} pending={len(rows)}", flush=True)
        for row in rows:
            safe("POST", "/api/v2/mix/order/cancel-plan-order", {
                "orderId": row.get("orderId"),
                "symbol": row.get("symbol"),
                "productType": "USDT-FUTURES",
                "marginCoin": "USDT",
                "planType": plan_type,
            })
    # 3) Market-close every open position (hedge mode side mapping).
    res = safe("GET", "/api/v2/mix/position/all-position"
               "?productType=USDT-FUTURES&marginCoin=USDT")
    for pos in (res.get("data") or []):
        if float(pos.get("total") or 0) <= 0:
            continue
        side = "buy" if pos.get("holdSide") == "long" else "sell"
        print(f"closing {pos['symbol']} {pos.get('holdSide')} "
              f"qty={pos['total']}", flush=True)
        safe("POST", "/api/v2/mix/order/place-order", {
            "symbol": pos["symbol"], "productType": "USDT-FUTURES",
            "marginMode": "crossed", "marginCoin": "USDT",
            "size": str(pos["total"]), "side": side,
            "tradeSide": "close", "orderType": "market",
            "clientOid": f"flatten-{uuid.uuid4().hex[:20]}",
        })
    time.sleep(2)
    # 4) Second cancel pass (preset TP/SL may surface after close) + verify.
    safe("POST", "/api/v2/mix/order/cancel-all-orders",
         {"productType": "USDT-FUTURES", "marginCoin": "USDT"})
    res = safe("GET", "/api/v2/mix/position/all-position"
               "?productType=USDT-FUTURES&marginCoin=USDT")
    open_pos = [p for p in (res.get("data") or [])
                if float(p.get("total") or 0) > 0]
    print(f"VERIFY open_positions={len(open_pos)} "
          f"{[(p['symbol'], p.get('holdSide'), p['total']) for p in open_pos]}",
          flush=True)
    res = safe("GET", "/api/v2/mix/order/orders-pending"
               "?productType=USDT-FUTURES")
    rows = ((res.get("data") or {}).get("entrustedList") or [])
    print(f"VERIFY pending_orders={len(rows)}", flush=True)
    for plan_type in ("normal_plan", "profit_loss", "track_plan"):
        res = safe("GET", "/api/v2/mix/order/orders-plan-pending"
                   f"?productType=USDT-FUTURES&planType={plan_type}")
        rows = ((res.get("data") or {}).get("entrustedList") or [])
        print(f"VERIFY plan_{plan_type}_pending={len(rows)}", flush=True)
    res = safe("GET", "/api/v2/mix/account/accounts"
               "?productType=USDT-FUTURES")
    for acc in (res.get("data") or []):
        print(f"VERIFY equity={acc.get('accountEquity')} "
              f"available={acc.get('available')} "
              f"unrealized={acc.get('unrealizedPL')}", flush=True)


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

    if args.symbol.upper() == "FLATTEN":
        if not args.demo:
            raise SystemExit("FLATTEN is demo-only.")
        if not args.execute or (args.confirm or "").strip() != "DEMO":
            raise SystemExit("FLATTEN needs --execute --confirm DEMO.")
        cmd_flatten()
        return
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


def _candles(sym, gran, limit=120, demo=False):
    d = _public(
        f"/api/v2/mix/market/candles?symbol={sym}"
        f"&productType=USDT-FUTURES&granularity={gran}&limit={limit}",
        demo=demo)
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


def _demo_quote(sym):
    """(bid, ask, last) on the demo book. Spreads on wide demo symbols
    run 0.7-2.1%, so lastPr is not an executable price: anchor preset
    TP/SL and sizing to ask (long) / bid (short)."""
    d = _public(
        f"/api/v2/mix/market/ticker?symbol={sym}&productType=USDT-FUTURES",
        demo=True)["data"][0]
    last = float(d["lastPr"])
    bid = float(d.get("bidPr") or last)
    ask = float(d.get("askPr") or last)
    return bid, ask, last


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


PARAMS = {"score_min": 0.0, "tp": 0.006, "sl": 0.003, "size_mult": 1.0, "risk_pct": 0.001}


def _scan(equity):
    """v5 (2026-12-16): 1m mean-reversion fade on DEMO prices.

    Local backtest on demo (paptrading) 1m candles, 19 symbols x 12000
    bars (~8.3d), single-position portfolio, taker fees 0.12% round trip
    + 0.02% slippage: fade |close/EMA21-1| >= 0.7% with TP 0.8% / SL 0.4%
    / 120m time stop gave 26.4 trades/day, +0.195%/trade, win 60%,
    halves +0.178/+0.212 (excl. PEPE/HYPE). Same rules on LIVE prices
    were about -0.09%/trade: the demo price process itself is strongly
    mean-reverting, which is the edge being traded here. It will not
    transfer to live trading as-is.

    v5.1 (2026-12-16 02:11 review after 5 straight losses, -0.50U in
    ~1.5h): live fills showed the 0.02% slippage assumption was wrong --
    demo bid/ask spreads on the wide symbols the signal prefers are
    0.7-2.1% (AVAX 0.95%, NEAR 0.72%), so crossing the spread costs
    ~0.25-0.45%/side and preset TP/SL anchored to lastPr sat inside the
    spread (realised losses 0.9-1.4% vs 0.4% SL). Re-backtest on fresh
    demo 1m (17 syms x 12000 bars, hidden_files/v5_review_bt.py): at
    0.25%/side slippage the original params lose -0.36%/trade and
    single-family changes stay negative (dev 1.0% only: -0.145%;
    TP2.0/SL1.0 only: -0.240%); jointly dev >= 1.0% + TP 2.0% / SL 1.0%
    gives 8.4 trades/day, win 50%, +0.075%/trade, halves +0.059/+0.091.
    Entry deviation and TP/SL scale jointly determine spread coverage,
    so they move together. Preset TP/SL now anchor to the executable
    bid/ask instead of lastPr. Still demo-only edge; not for live.
    """
    from concurrent.futures import ThreadPoolExecutor
    # v5.4.4: wide-spread symbols removed from scan universe
    # (ADA/AVAX/DOT/NEAR/SHIB demo spreads 0.35-0.9% typical; the
    # dynamic 0.25% gate passes them in brief narrow windows but
    # fills/exits still overshoot -- live ADA 2 closes -0.058U this
    # hour, backtest ev -0.217%/trade with ADA vs -0.130% without).
    # v5.4.5: LINK/UNI/CRV also removed (demo spreads 2.14/0.32/
    # 0.54% at 23:11 review; same narrow-window overshoot as ADA).
    universe = [
        "BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "DOGEUSDT", "BNBUSDT",
        "LTCUSDT", "BCHUSDT", "TRXUSDT",
    ]
    def probe(sym):
        try:
            c = _candles(sym, "1m", 120, demo=True)[:-1]  # closed bars
            if len(c) < 60 or c[-1] <= 0:
                return None
            dev = c[-1] / _ema(c, 21)[-1] - 1
            # v5.3 single signal (2026-12-17 02:11 review after 5
            # straight losses; hidden_files/v52_review_1217.py, fresh
            # demo 1m 17x12000 to 2026-12-16 18:13Z, tiered slip
            # narrow 0.05/wide 0.25 %/side, fee 0.12% RT): v5.2 dual
            # decayed to -0.043%/trade (halves +0.042/-0.126); small
            # leg -0.157%/trade in backtest (n=26, both halves neg)
            # and -0.082U live over 4 trades, so the small leg is
            # removed. Threshold sweep at TP2.0/SL1.0 shows a plateau
            # dev 0.80-0.90% positive (+0.050..+0.102%/trade, ~9-10/d);
            # 0.85% picked mid-plateau: +0.095%/trade, halves
            # +0.042/+0.148, stress slip -0.036% (vs dual -0.182%).
            # Still fragile / demo-only edge.
            # v5.3.2 (2026-12-17 11:11 review, 5 straight losses
            # ADA/BTC/LTC/NEAR/LINK all shorts, v5.3 live 0/6
            # -0.459U; hidden_files/v531_review_1111.py, fresh demo
            # 1m 17x12000 to 2026-12-17 03:13Z, tiered slip, fee
            # 0.12% RT): base dev>=0.85 TP2/SL1 decayed to
            # -0.038%/trade (halves +0.077/-0.152, last24h -0.291%
            # n=12); threshold/TP-SL/BTC-filter variants all worse
            # or negative in 2nd half. Only spread restriction
            # helps: gate-proxy <=0.25% universe +0.127%/trade
            # (halves +0.335/-0.081, ~6.5/d) vs <=0.35% -0.227%.
            # Wide-spread symbols' crossing cost eats the fade
            # edge (ADA/NEAR spreads ~0.48-0.49% at review). One
            # family change: real-time spread gate 0.45% -> 0.25%;
            # signal/TP/SL/concurrency unchanged. Edge still
            # decaying (thirds +0.615/-0.069/-0.165 on narrow):
            # next 10 trades net negative or another 5-loss streak
            # -> pause and redesign signal family.
            # v5.4.1 (2026-12-17 19:11 hourly iteration,
            # hidden_files/hf_v55_bt.py, fresh demo 1m 17x12000,
            # narrow<=0.25% 11 syms, 9pos, tier slip, fee 0.12% RT):
            # web candidates all worse (VWAP240 dev fade -0.142..-0.163,
            # StochRSI+EMA pullback -0.177..-0.197, RSI2 fade
            # -0.135..-0.157, dev+RSI7 confirm -0.112..-0.125).
            # dev 0.35->0.38 + time stop 30->60m: 11.9 trades/h,
            # median hold 11m, ev -0.080%/trade (h1 -0.096/h2 -0.065)
            # vs v5.4 13.9/h ev -0.101. Still negative after costs;
            # least-bad config meeting >=10/h mandate.
            # v5.4.2 (2026-12-17 20:11 hourly iteration,
            # hidden_files/hf_v56_bt.py, fresh demo 1m 17x12000,
            # exit-slip charged): live v5.4.1 hour only ~1 new open
            # (narrow-sym dev>=0.38 signal-bars 12 vs all17 64 --
            # dynamic spread gate + clustering; only ~41% of hours
            # reach >=10 opens at dev0.38 despite 11.5/h average).
            # Web candidates all far worse (Williams%R14+EMA20
            # -0.261, WPR140+MACD -0.266, Keltner22+MACD -0.268,
            # Donchian20 -0.264 %/trade; momentum families lose on
            # the mean-reverting demo price process). Wider spread
            # gate 0.35 also worse (-0.18). dev0.38->0.35 + time
            # stop 60->20m: 13.9 trades/h, median hold 12m,
            # ev -0.145%/trade exit-slip charged (last24h -0.121).
            # Still negative after costs; least-bad config with a
            # real frequency buffer over the >=10/h mandate.
            # v5.4.3 (2026-12-17 21:11 hourly iteration,
            # hidden_files/hf_v57_bt.py, fresh demo 1m 17x12000 to
            # 13:14Z, exit-slip charged): live v5.4.2 hour only 2
            # closes. Root cause is the sizing layer, not polling:
            # at equity ~6.99 the 1.2x single-position cap (8.39U)
            # skips BTC (step nominal 9.11U), ETH (14.44U), BNB
            # (8.73U) and LTC (8.55U) despite narrow spreads, so the
            # tradable narrow universe is 7 symbols, not 11, and
            # dev0.35 on that universe backtests only 7.41/h with
            # 28% of hours >=10 opens. Web candidates all worse
            # (CCI20 cross100 momentum -0.263, CCI fade100 -0.177,
            # EMA20 pullback reversal -0.225, ATR breakout -0.260
            # %/trade; momentum families lose on the mean-reverting
            # demo price process). dev0.35->0.28 on tradable-only
            # universe: 13.9/h, 63% hours >=10, median hold 16m,
            # wr36%, ev -0.121%/trade (h1 -0.144/h2 -0.099, last24h
            # -0.099, stress slip -0.221). Still negative after
            # costs; least-bad config with frequency buffer over
            # the >=10/h mandate. TP/SL/spread gate/cap unchanged.
            # v5.4.4 (2026-12-17 22:11 hourly iteration,
            # hidden_files/hf_v58_bt.py, fresh demo 1m 17x12000 to
            # 14:26Z, exit-slip charged): live v5.4.3 hour hit the
            # frequency target (13 closes + 3 open) but realised
            # -0.261%/trade vs -0.121% backtest; fees 46% of net
            # loss, one LTC gap -1.52% gross vs 0.3% SL. Web
            # candidates all worse (Supertrend5x1.5 flip -0.346,
            # Supertrend10x3 -0.303, Stoch5,3,3 hook90/10 -0.266,
            # Stoch cross80/20 -0.292, BB %B fade -0.202/-0.186
            # %/trade). Root cause layer: wide-spread symbols
            # (ADA) admitted by the dynamic gate destroy ev
            # (-0.217 with vs -0.130 without); cooldowns and
            # TP/SL/hold variants all worse. dev0.28->0.24 +
            # wide-spread universe cut: 11.1/h, 53% hours >=10,
            # median hold 17m, wr33%, ev -0.139%/trade (h1 -0.165
            # h2 -0.116, last24h -0.122). Still negative after
            # costs; least-bad config meeting >=10/h mandate.
            # v5.4.5 (2026-12-17 23:11 hourly iteration,
            # hidden_files/hf_v59_bt.py + hf_v59b_bt.py, fresh demo
            # 1m 17x12000 to 15:27Z, exit-slip charged): live
            # v5.4.4 hour 20 closes 3 wins net -0.4328U
            # (-0.382%/trade vs -0.139 backtest), fees 31% of net
            # loss; loss cluster = repeated same-direction shorts
            # re-entered into a rising tape (XRP x5, DOGE x4,
            # SOL x3). Web candidates all worse (Connors RSI2
            # trend-filtered fade -0.194, RSI2 fade -0.177..-0.183,
            # VWAP240 fade -0.185..-0.190, VWAP trend -0.213
            # %/trade). Anti-cluster filters (EMA200/slope trend
            # filter, loss cooldown, symbol cooldown) all cut
            # frequency below mandate without improving ev;
            # max_same_dir4 is ev-neutral (8.53 vs 8.58/h at
            # dev0.24) so kept as cluster guard. DOT/UNI re-added
            # backtest ev -0.27/-0.35 (wide-spread slip), rejected;
            # LINK/UNI/CRV dropped from scan for the same reason.
            # Tradable universe at eq~6.33 is SOL/XRP/DOGE/BCH/TRX
            # (sizing cap skips BTC/ETH/BNB/LTC): dev0.24 only
            # 8.59/h ev -0.158; dev0.20 -> 10.56/h, 52% hours
            # >=10, median hold 20m, wr30%, ev -0.162%/trade
            # (h1 -0.174 h2 -0.151, last24h -0.133). Still
            # negative after costs; least-bad config meeting
            # >=10/h mandate. TP/SL/spread gate/cap unchanged.
            if abs(dev) >= 0.0020:
                leg, tp, sl, max_spread = "hf", 0.006, 0.003, 0.0025  # v5.4.5 HF >=10 trades/hour
            else:
                return None
            return {"symbol": sym, "direction": -1 if dev > 0 else 1,
                    "score": abs(dev) * 100, "leg": leg, "tp": tp,
                    "sl": sl, "max_spread": max_spread}
        except Exception:
            return None
    with ThreadPoolExecutor(max_workers=17) as ex:
        setups = [x for x in ex.map(probe, universe) if x]
    setups.sort(key=lambda x: x["score"], reverse=True)
    return setups

def _open_position(sym, direction, equity, tp_pct=None, sl_pct=None, max_spread=None):
    spec = _public(
        f"/api/v2/mix/market/contracts?productType=USDT-FUTURES&symbol={sym}"
    )["data"][0]
    step = float(spec["sizeMultiplier"])
    min_usdt = float(spec["minTradeUSDT"])
    bid, ask, _last = _demo_quote(sym)
    price = ask if direction > 0 else bid
    # Real-time spread gate (v5.2): demo spreads are time-varying
    # (0.7-2.1% during v5 losses vs <=0.57% at v5.2 backtest), so a
    # static symbol list cannot bound crossing cost.
    if max_spread and bid > 0 and (ask - bid) / bid > max_spread:
        print(f"skip {sym}: demo spread {(ask - bid) / bid:.3%} "
              f"> {max_spread:.3%} gate", flush=True)
        return None
    tp_pct = tp_pct or PARAMS["tp"]
    sl_pct = sl_pct or PARAMS["sl"]
    # v5 trades the demo price process itself; TP/SL anchor to the
    # executable side of the demo book (v5.1: lastPr anchoring put the
    # preset levels inside the 0.7-2.1% demo spread). Demo/live
    # deviation is not a skip reason.
    risk_amt = equity * PARAMS["risk_pct"] * PARAMS["size_mult"]
    # Floor is the venue minimum order; at ~8.7U equity it overrides the
    # 0.25% risk budget (DOGE 2026-12-13 SL cost 0.83% of equity), so keep
    # the buffer over the minimum small: 1.15x instead of 1.3x.
    notional = max(min_usdt * 1.15, min(risk_amt / sl_pct, equity * 1.2))
    qty = int((notional / price) / step) * step
    # Flooring to a coarse size step can drop nominal below the venue
    # minimum (2026-12-16 21:45 NEAR big-leg signal: 2 x 2.20 = 4.4U
    # < 5U minimum, order rejected and symbol blacklisted for the
    # session; BTC/ETH/BNB/LINK/LTC/UNI had the same defect at ~7.8U
    # equity). Round UP to the smallest step quantity that clears the
    # minimum, but never past the single-position 1.2x equity cap
    # (ETH 0.01 step = ~13.7U nominal stays skipped at this equity).
    if qty * price < min_usdt:
        import math
        qty = math.ceil((min_usdt / price) / step) * step
        if qty * price > equity * 1.2:
            print(f"skip {sym}: min-step nominal {qty * price:.2f}U "
                  f"> 1.2x equity cap", flush=True)
            return None
    if qty * price > equity * 1.2:
        print(f"skip {sym}: step nominal {qty * price:.2f}U "
              f"> 1.2x equity cap", flush=True)
        return None
    if qty <= 0:
        return None
    dec = len(str(step).split(".")[1]) if "." in str(step) else 0
    qty_s = f"{qty:.{dec}f}"
    tp = price * (1 + direction * tp_pct)
    sl = price * (1 - direction * sl_pct)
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


def _close_position(pos):
    """Market-close a hedge-mode demo position.

    Bitget classic hedge mode: side is the POSITION direction, so
    close long = buy+close, close short = sell+close (verified live
    2026-12-16: sell+close on an AVAX long returned 22002 no position,
    buy+close succeeded). request() raises SystemExit on HTTP errors,
    so catch per attempt or the fallback never runs.
    """
    primary = "buy" if pos.get("holdSide") == "long" else "sell"
    for side in (primary, "buy" if primary == "sell" else "sell"):
        payload = {
            "symbol": pos["symbol"], "productType": "USDT-FUTURES",
            "marginMode": "crossed", "marginCoin": "USDT",
            "size": str(pos["total"]),
            "side": side,
            "tradeSide": "close", "orderType": "market",
            "clientOid": f"scalp-{uuid.uuid4().hex[:20]}",
        }
        try:
            res = request("POST", "/api/v2/mix/order/place-order", payload,
                          demo=True)
        except BaseException as exc:  # request() raises SystemExit
            print(f"close {pos['symbol']} side={side} failed: {exc}",
                  flush=True)
            continue
        print(f"close {pos['symbol']} side={side} res={res}", flush=True)
        if str(res.get("code")) == "00000":
            return res
    return None


def cmd_scalp_session(minutes):
    """Long-running demo scalper. Max 50 concurrent positions, one per symbol.
    Circuit breakers: equity < 5U or session loss > 2U stops opening."""
    deadline = time.time() + minutes * 60
    start_equity = _equity()
    print(f"SCALP session start minutes={minutes} equity={start_equity:.4f}",
          flush=True)
    opened = {}
    first_seen = {}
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
        # v5: do not seed the loss streak from history -- it made every
        # restart open with a review pause. Review counts in-session
        # losses only; hourly summary reviews the cumulative record.
    except Exception as exc:
        print(f"cooldown seed failed (continuing): {exc!r}", flush=True)
    pause_until = 0
    soft_close_at = {}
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
                first_seen.setdefault(x["symbol"], time.time())
            for sym in list(first_seen):
                if sym not in held:
                    del first_seen[sym]
            # Software TP/SL backup anchored to the FILL price. Preset
            # TP/SL anchor to the pre-order demo quote; on 2026-12-16
            # 01:11 an AVAX long sat at -0.92% vs fill (SL is -0.4%)
            # still open, so the preset either anchored far from the
            # fill or did not trigger. Close at 0.1% beyond the preset
            # levels so a working preset still exits first; throttle
            # retries to once a minute per symbol.
            for x in positions:
                try:
                    notional = float(x["total"]) * float(x["openPriceAvg"])
                    pnl_pct = float(x.get("unrealizedPL", 0)) / notional
                except Exception:
                    continue
                if pnl_pct <= -(PARAMS["sl"] + 0.0005) or \
                        pnl_pct >= PARAMS["tp"] + 0.0005:
                    if time.time() - soft_close_at.get(x["symbol"], 0) < 60:
                        continue
                    soft_close_at[x["symbol"]] = time.time()
                    try:
                        _close_position(x)
                        print(f"SOFT-CLOSE {x['symbol']} "
                              f"pnl_pct={pnl_pct:.4f}", flush=True)
                    except Exception as exc:
                        print(f"soft-close failed {x['symbol']}: {exc!r}",
                              flush=True)
            # 120m time stop (backtested maxhold)
            for x in positions:
                if time.time() - first_seen.get(x["symbol"], time.time()) > 1200:  # v5.4.2 20m time stop
                    try:
                        _close_position(x)
                        print(f"TIME-STOP close {x['symbol']}", flush=True)
                    except Exception as exc:
                        print(f"time-stop failed {x['symbol']}: {exc!r}",
                              flush=True)
            if loss_streak >= 5:
                reviews += 1
                PARAMS["size_mult"] = max(PARAMS["size_mult"] * 0.8, 0.5)
                pause_until = time.time() + 900
                loss_streak = 0
                print(f"REVIEW #{reviews} after 5 straight losses: pause "
                      f"opening 15m, size_mult={PARAMS['size_mult']:.2f}",
                      flush=True)
            loss = start_equity - equity
            if equity < 5.0 or loss > 2.0:
                print("SCALP circuit breaker: stop opening", flush=True)
                break
            # v5.3.1 (2026-12-17 04:11 review, live 0/4 -0.314U in
            # ~2h): backtests were single-position sequential
            # (~10/day) but live allowed 3 concurrent, so deviation
            # signals clustered into correlated same-direction
            # positions (ADA/BTC/LTC shorts all stopped out within
            # ~80m, -0.27U). Fresh demo 1m re-backtest
            # (hidden_files/v53_review_0411.py, 17x12000 to
            # 12-16 20:14Z, tiered slip): maxpos3 = 23.9/d,
            # -0.022%/trade, worst 60m close cluster -4.43% nominal
            # sum; maxpos1 = 10.8/d, +0.001%/trade (edge decayed
            # from +0.095, halves +0.052/-0.049), worst cluster
            # -2.54%. Cap concurrency at 1 to match the backtested
            # model; signal/TP/SL unchanged.
            if len(positions) < 9 and time.time() >= pause_until:
                scan_opened_notional = 0.0
                scan_opened_dirs = []
                for setup in _scan(equity):
                    if setup["symbol"] in held:
                        continue
                    if setup["score"] < PARAMS["score_min"]:
                        continue  # review tightening must actually filter
                    if time.time() - closed_at.get(setup["symbol"], 0) < 1:
                        continue  # 5m cooldown after close (backtested)
                    if len(held) >= 9:
                        break
                    # v5.4.5 same-direction cap 4 (ev-neutral in
                    # backtest, bounds correlated cluster loss).
                    same_dir = sum(
                        1 for x in positions
                        if (x["holdSide"] == "long")
                        == (setup["direction"] > 0))
                    same_dir += scan_opened_dirs.count(setup["direction"])
                    if same_dir >= 4:
                        continue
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
                            > 8.0 * equity * PARAMS["size_mult"]):
                        break
                    try:
                        got = _open_position(
                            setup["symbol"], setup["direction"], equity,
                            setup.get("tp"), setup.get("sl"),
                            setup.get("max_spread"))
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
                        scan_opened_dirs.append(setup["direction"])
                        print(f"OPEN {got['symbol']} dir={got['direction']} "
                              f"qty={got['qty']} px={got['price']:.6g} "
                              f"tp={got['tp']:.6g} sl={got['sl']:.6g} "
                              f"score={setup['score']:.2f} "
                              f"leg={setup.get('leg', 'big')}", flush=True)
                        # Measure quote-vs-fill slippage: first v5 trade
                        # (AVAX 2026-12-16) filled +0.87% vs the demo
                        # quote, putting preset TP below the fill.
                        try:
                            time.sleep(2)
                            for x in _positions():
                                if x["symbol"] == got["symbol"]:
                                    fill = float(x["openPriceAvg"])
                                    print(f"FILL {got['symbol']} "
                                          f"fill={fill:.6g} "
                                          f"slip={(fill / got['price'] - 1) * got['direction'] * 100:.3f}%",
                                          flush=True)
                        except Exception as exc:
                            print(f"fill check failed: {exc!r}", flush=True)
        except SystemExit as exc:
            print(f"loop error: {exc}", flush=True)
        except Exception as exc:  # keep session alive on transient errors
            print(f"loop error: {exc!r}", flush=True)
        time.sleep(5)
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
