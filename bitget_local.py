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


def cmd_futures_order(args):
    """Classic futures order. Hedge mode: side=buy is long, sell is short;
    tradeSide=open/close decides opening vs closing."""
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
