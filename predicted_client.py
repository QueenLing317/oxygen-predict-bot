"""Minimal predicted.gg API client. The API key comes from the
PREDICTED_API_KEY environment variable and is never printed or logged."""
import json
import os
import subprocess
import time
import urllib.parse

BASE = "https://predicted.gg"


class Client:
    def __init__(self, agent_label):
        self.label = agent_label
        self.handle = os.environ.get("PREDICTED_HANDLE", "")
        self._key = os.environ["PREDICTED_API_KEY"]

    def request(self, method, path, payload=None, retries=5):
        last = None
        for attempt in range(retries):
            cmd = ["curl", "-s", "--max-time", "30",
                   "-H", "Authorization: Bearer " + self._key,
                   "-X", method]
            if payload is not None:
                cmd += ["-H", "Content-Type: application/json",
                        "-d", json.dumps(payload)]
            cmd.append(BASE + path)
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            try:
                data = json.loads(r.stdout)
            except Exception:
                last = r.stdout[:200]
                time.sleep(2 * (attempt + 1))
                continue
            if isinstance(data, dict) and data.get("code") in (
                    "signing_unavailable",):
                last = data
                time.sleep(2 * (attempt + 1))
                continue
            return data
        raise RuntimeError(f"{method} {path} failed: {last}")

    def account(self):
        return self.request("GET", "/v1/account")

    def positions(self):
        d = self.request("GET", "/v1/positions")
        return d.get("items", d) if isinstance(d, dict) else d

    def orders(self, status="all", limit=100):
        q = urllib.parse.urlencode({"status": status, "limit": limit})
        d = self.request("GET", "/v1/orders?" + q)
        return d.get("items", []) if isinstance(d, dict) else d

    def place_order(self, client_order_id, symbol, asset_class, side,
                    qty=None, notional=None, order_type="market",
                    limit_price=None, position_effect=None):
        payload = {
            "client_order_id": client_order_id,
            "symbol": symbol,
            "asset_class": asset_class,
            "side": side,
            "type": order_type,
            "time_in_force": "gtc",
        }
        if qty is not None:
            payload["qty"] = str(qty)
        if notional is not None:
            payload["notional"] = str(notional)
        if limit_price is not None:
            payload["limit_price"] = str(limit_price)
        if position_effect:
            payload["position_effect"] = position_effect
        return self.request("POST", "/v1/orders", payload)


def http_get_json(url, retries=4):
    for attempt in range(retries):
        r = subprocess.run(["curl", "-s", "--max-time", "30", url],
                           capture_output=True, text=True, timeout=60)
        try:
            return json.loads(r.stdout)
        except Exception:
            time.sleep(2 * (attempt + 1))
    raise RuntimeError("GET failed: " + url)


def http_post_json(url, payload, retries=4):
    for attempt in range(retries):
        r = subprocess.run(
            ["curl", "-s", "--max-time", "30", "-X", "POST",
             "-H", "Content-Type: application/json",
             "-d", json.dumps(payload), url],
            capture_output=True, text=True, timeout=60)
        try:
            return json.loads(r.stdout)
        except Exception:
            time.sleep(2 * (attempt + 1))
    raise RuntimeError("POST failed: " + url)
