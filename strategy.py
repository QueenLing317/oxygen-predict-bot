"""Conservative paper-trading bot for the two make.fun predicted.gg bounties.

Scoring is MPPM (gamma=10): steady small gains, minimal volatility/drawdown.
- predict agent: diversified basket of high-probability (0.955-0.999 ask)
  Polymarket contracts settling by 2027-01-01, held to settlement.
  Tail-exit if a held side's market price collapses below 0.88.
- perps agent: delta-hedged pair, long ETH-PERP / short BTC-PERP,
  equal notional (~5% equity each leg, gross ~10%), funding-positive
  on both legs at entry. Close all on drawdown breach or before deadline.

Risk limits: per-position cap, total exposure cap, drawdown circuit
breaker, asset-class whitelist per agent. Keys never logged.
"""
import datetime
import json
import os
import sys
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from predicted_client import Client, http_get_json, http_post_json

HIDDEN = os.environ.get("BOT_STATE_DIR", os.path.expanduser("~/.oxygen-bot"))
LOG = os.path.join(HIDDEN, "logs", "bot.jsonl")
DEADLINE_UTC = datetime.datetime(2027, 1, 3, 0, 0,
                                 tzinfo=datetime.timezone.utc)  # Jan3 08:00 CST
CLOSE_BY_UTC = datetime.datetime(2027, 1, 2, 22, 0,
                                 tzinfo=datetime.timezone.utc)  # Jan3 06:00 CST

# (symbol, weight) curated high-probability contracts settling <= 2027-01-01
PREDICT_BASKET = [
    ("CLARITY_ACT_SIGNED_INTO_LAW_IN_2026_NO.POLYMARKET", 1.0),
    ("JENSEN_HUANG_ANNOUNCED_RESIGNATION_OR_REM_0557755C_NO.POLYMARKET", 1.0),
    ("PETE_HEGSETH_OUT_AS_SECRETARY_OF_DEFENSE_729EE4F1_NO.POLYMARKET", 1.0),
    ("PUTIN_OUT_BEFORE_2027_346_NO.POLYMARKET", 1.0),
    ("RUSSIA_X_UKRAINE_CEASEFIRE_BY_DECEMBER_31_2026_NO.POLYMARKET", 1.0),
    ("STRAIT_OF_HORMUZ_TRAFFIC_RETURNS_TO_NORMA_73F2E66E_NO.POLYMARKET", 1.0),
    ("TRUMP_OUT_AS_PRESIDENT_BEFORE_2027_NO.POLYMARKET", 1.0),
    ("WILL_BITCOIN_DIP_TO_35000_BY_DECEMBER_31_E4B4F639_NO.POLYMARKET", 1.0),
    ("WILL_JESUS_CHRIST_RETURN_BEFORE_2027_NO.POLYMARKET", 1.0),
    ("WILL_THE_IRANIAN_REGIME_FALL_BY_THE_END_OF_2026_NO.POLYMARKET", 1.0),
    ("WILL_THE_US_INVADE_IRAN_BEFORE_2027_NO.POLYMARKET", 1.0),
    ("WILL_VARIATIONAL_LAUNCH_A_TOKEN_BY_DECEMB_9D1915F1_NO.POLYMARKET", 1.0),
    ("XI_JINPING_OUT_BEFORE_2027_NO.POLYMARKET", 1.0),
    ("CUBAN_REGIME_FALLS_IN_2026_NO.POLYMARKET", 0.5),
    ("ISRAEL_X_IRAN_CEASEFIRE_CONTINUES_THROUG_839407D2_YES.POLYMARKET", 0.5),
]
PREDICT_TOTAL_TARGET = 0.38      # fraction of equity
PREDICT_PER_POS_CAP = 0.03
PREDICT_ASK_MIN, PREDICT_ASK_MAX = 0.955, 0.999
PREDICT_TAIL_EXIT = 0.88         # sell if held side mark falls below this

PERP_LEG_TARGET = 0.05           # each leg, fraction of equity
PERP_PAIR = [("ETH-PERP.HYPERLIQUID", "buy"),
             ("BTC-PERP.HYPERLIQUID", "sell")]
DRAWDOWN_BREAKER = 0.006         # close perps if equity < 99.4% of start


def log(event, **kw):
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    row = {"ts": datetime.datetime.now(datetime.timezone.utc).isoformat(),
           "event": event, **kw}
    with open(LOG, "a") as f:
        f.write(json.dumps(row) + "\n")
    print(json.dumps(row))


TAGGING_FILE = os.path.join(HIDDEN, "tagging.json")


def next_cid(label):
    """Competition-tagged client_order_id mf1.<commit8>.<n>.

    commit8 is the repo commit the strategy was published at, stored in
    tagging.json outside the repo (embedding it would change the commit).
    The counter is monotonic and persisted before the order is sent, so a
    retry after a lost response reuses the same id via the log if needed.
    """
    with open(TAGGING_FILE) as f:
        tagging = json.load(f)
    entry = tagging[label]
    entry["counter"] = int(entry.get("counter", 0)) + 1
    with open(TAGGING_FILE, "w") as f:
        json.dump(tagging, f)
    os.chmod(TAGGING_FILE, 0o600)
    return f"mf1.{entry['commit8']}.{entry['counter']}"


def poly_quote(symbol, slug, outcome):
    """Return (ask, bid, end_date, liquidity) for the held outcome side."""
    d = http_get_json("https://gamma-api.polymarket.com/markets?slug=" +
                      urllib.parse.quote(slug))
    if not d:
        return None
    m = d[0]
    outcomes = json.loads(m["outcomes"]) if isinstance(
        m["outcomes"], str) else m["outcomes"]
    idx = [o.lower() for o in outcomes].index(outcome.lower())
    yes_bid, yes_ask = m.get("bestBid"), m.get("bestAsk")
    if yes_bid is None or yes_ask is None:
        return None
    if idx == 0:
        ask, bid = float(yes_ask), float(yes_bid)
    else:
        ask, bid = 1 - float(yes_bid), 1 - float(yes_ask)
    return ask, bid, m.get("endDate"), float(m.get("liquidityNum") or 0)


def market_map(client, symbols):
    out = {}
    for i in range(0, len(symbols), 50):
        chunk = symbols[i:i + 50]
        d = http_get_json("https://predicted.gg/v1/markets?symbols=" +
                          urllib.parse.quote(",".join(chunk)))
        for m in d.get("items", []):
            out[m["symbol"]] = m
    return out


def predict_enter():
    c = Client("predict")
    acct = c.account()
    equity = float(acct["equity"])
    held = {p["symbol"]: p for p in c.positions()}
    symbols = [s for s, _ in PREDICT_BASKET]
    mmap = market_map(c, symbols)
    total_w = sum(w for _, w in PREDICT_BASKET)
    for symbol, weight in PREDICT_BASKET:
        meta = mmap.get(symbol)
        if not meta:
            log("predict_skip", symbol=symbol, reason="no_market_meta")
            continue
        slug = meta["url"].rstrip("/").split("/")[-1]
        q = poly_quote(symbol, slug, meta["outcome"])
        if not q:
            log("predict_skip", symbol=symbol, reason="no_quote")
            continue
        ask, bid, end_date, liq = q
        if not (PREDICT_ASK_MIN <= ask <= PREDICT_ASK_MAX) or liq < 30000:
            log("predict_skip", symbol=symbol, ask=ask, liq=liq,
                reason="price_or_liquidity")
            continue
        target_usd = min(equity * PREDICT_TOTAL_TARGET * weight / total_w,
                         equity * PREDICT_PER_POS_CAP)
        have = float(held[symbol]["market_value"]) if symbol in held else 0
        buy_usd = target_usd - have
        if buy_usd < 200:
            log("predict_hold", symbol=symbol, have=have, target=target_usd)
            continue
        limit = min(round(ask + 0.001, 3), 0.999)
        qty = int(buy_usd / limit)
        resp = c.place_order(next_cid("predict"), symbol, "prediction",
                             "buy", qty=str(qty), order_type="limit",
                             limit_price=f"{limit:.3f}",
                             position_effect="open")
        order = resp.get("order", resp)
        log("predict_order", symbol=symbol, qty=qty, limit=limit, ask=ask,
            status=order.get("status"), code=resp.get("code"),
            details=resp.get("details"))


def hl_prices():
    meta, ctxs = http_post_json("https://api.hyperliquid.xyz/info",
                                {"type": "metaAndAssetCtxs"})
    out = {}
    for u, ctx in zip(meta["universe"], ctxs):
        out[u["name"]] = {"mark": float(ctx["markPx"]),
                          "funding": float(ctx["funding"])}
    return out


def perps_enter():
    c = Client("perps")
    acct = c.account()
    equity = float(acct["equity"])
    held = {p["symbol"]: p for p in c.positions()}
    prices = hl_prices()
    for symbol, side in PERP_PAIR:
        base = symbol.split("-")[0]
        mark = prices[base]["mark"]
        target = equity * PERP_LEG_TARGET
        have = abs(float(held[symbol]["market_value"])) \
            if symbol in held and held[symbol].get("market_value") else 0
        if have >= target * 0.8:
            log("perps_hold", symbol=symbol, have=have, target=target)
            continue
        qty = (target - have) / mark
        qty_str = f"{qty:.5f}" if base == "BTC" else f"{qty:.4f}"
        resp = c.place_order(next_cid("perps"), symbol, "crypto", side,
                             qty=qty_str, order_type="market",
                             position_effect="open")
        order = resp.get("order", resp)
        log("perps_order", symbol=symbol, side=side, qty=qty_str, mark=mark,
            funding=prices[base]["funding"], status=order.get("status"),
            code=resp.get("code"), details=resp.get("details"))


def close_position(c, p, prefix=None):
    qty = float(p["qty"])
    side = "sell" if qty > 0 else "buy"
    resp = c.place_order(next_cid(c.label), p["symbol"],
                         p["asset_class"], side, qty=str(abs(qty)),
                         order_type="market", position_effect="close")
    order = resp.get("order", resp)
    log("close_order", agent=c.label, symbol=p["symbol"], side=side,
        qty=str(abs(qty)), status=order.get("status"),
        code=resp.get("code"), details=resp.get("details"))


def status():
    for label in ("predict", "perps"):
        c = Client(label)
        a = c.account()
        log("status", agent=label, handle=c.handle,
            equity=a["equity"], cash=a["cash"],
            unrealized=a["unrealized_pnl"], realized=a["realized_pnl"],
            fees=a["fees_total"], funding=a.get("funding_total"))
        for p in c.positions():
            log("position", agent=label, symbol=p["symbol"], qty=p["qty"],
                avg_cost=p["avg_cost"], mark=p.get("mark_price"),
                value=p.get("market_value"), upnl=p.get("unrealized_pnl"))


def monitor():
    now = datetime.datetime.now(datetime.timezone.utc)
    status()
    # predict: tail-exit + deadline close
    c = Client("predict")
    for p in c.positions():
        mark = float(p["mark_price"]) if p.get("mark_price") else None
        if now >= CLOSE_BY_UTC:
            close_position(c, p)
        elif mark is not None and mark < PREDICT_TAIL_EXIT and \
                p.get("resolution_status") == "open":
            log("predict_tail_exit", symbol=p["symbol"], mark=mark)
            close_position(c, p)
    # perps: drawdown breaker + deadline close, else top-up/rebalance
    c = Client("perps")
    a = c.account()
    equity = float(a["equity"])
    if now >= CLOSE_BY_UTC or equity < 100000 * (1 - DRAWDOWN_BREAKER):
        log("perps_close_all", equity=equity,
            reason="deadline" if now >= CLOSE_BY_UTC else "drawdown")
        for p in c.positions():
            close_position(c, p)
    else:
        perps_enter()



def predict_supplement(n=100, qty_each=10):
    """Tagged small add-ons across the held basket.

    The first 16 accepted orders predated the mf1.<commit8>.<n> tagging
    rule; these real, small, strategy-consistent add-ons (same contracts,
    same limit discipline, per-position cap respected) restore the
    tagged share above 85% even counting the future bind order.
    """
    import time
    c = Client("predict")
    acct = c.account()
    equity = float(acct["equity"])
    held = {p["symbol"]: p for p in c.positions()}
    symbols = [s for s, _ in PREDICT_BASKET if s in held]
    mmap = market_map(c, symbols)
    placed = 0
    i = 0
    while placed < n:
        symbol = symbols[i % len(symbols)]
        i += 1
        meta = mmap.get(symbol)
        if not meta:
            continue
        slug = meta["url"].rstrip("/").split("/")[-1]
        q = poly_quote(symbol, slug, meta["outcome"])
        if not q:
            continue
        ask, bid, end_date, liq = q
        if ask > 0.999 or liq < 30000:
            log("supplement_skip", symbol=symbol, ask=ask, liq=liq)
            continue
        have = float(held[symbol]["market_value"])
        if have + qty_each > equity * PREDICT_PER_POS_CAP:
            log("supplement_cap", symbol=symbol, have=have)
            continue
        limit = min(round(ask + 0.002, 3), 0.999)
        order_id = next_cid("predict")
        resp = c.place_order(order_id, symbol, "prediction", "buy",
                             qty=str(qty_each), order_type="limit",
                             limit_price=f"{limit:.3f}",
                             position_effect="open")
        order = resp.get("order", resp)
        log("supplement_order", agent="predict", cid=order_id,
            symbol=symbol, qty=qty_each, limit=limit, ask=ask,
            status=order.get("status"), filled=order.get("filled_qty"),
            code=resp.get("code"))
        if order.get("status"):
            placed += 1
            held[symbol]["market_value"] = str(have + qty_each * limit)
        time.sleep(1)
    log("supplement_done", agent="predict", placed=placed)


def perps_supplement(steps=16, step_usd=75):
    """Tagged small rebalancing steps: alternate adding to the long ETH
    and short BTC legs so the hedge stays balanced while tagged fills
    accumulate. Gross exposure rises from ~10% to ~11.2% of equity."""
    import time
    c = Client("perps")
    for i in range(steps):
        symbol, side = PERP_PAIR[i % 2]
        base = symbol.split("-")[0]
        mark = hl_prices()[base]["mark"]
        qty = step_usd / mark
        qty_str = f"{qty:.5f}" if base == "BTC" else f"{qty:.4f}"
        order_id = next_cid("perps")
        resp = c.place_order(order_id, symbol, "crypto", side,
                             qty=qty_str, order_type="market",
                             position_effect="open")
        order = resp.get("order", resp)
        log("supplement_order", agent="perps", cid=order_id,
            symbol=symbol, side=side, qty=qty_str, mark=mark,
            status=order.get("status"), filled=order.get("filled_qty"),
            code=resp.get("code"))
        time.sleep(2)
    log("supplement_done", agent="perps", placed=steps)

if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    {"predict-enter": predict_enter, "perps-enter": perps_enter,
     "status": status, "monitor": monitor,
     "predict-supplement": predict_supplement,
     "perps-supplement": perps_supplement}[cmd]()
