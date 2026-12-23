"""Bind-by-receipt for predicted-crypto-race-01 (stdlib only).

Places one far-below-touch resting limit buy on predicted.gg whose
client_order_id is the deterministic bind nonce, then writes
PREDICTED.json {handle, order, receipt} at the repository root.

Environment (never commit keys):
  CT_API_KEY              predicted.gg agent API key, or
  PREDICTED_CREDENTIALS_FILE  JSON file holding {"api_key": ...}
  MAKEFUN_ACCOUNT_ID      make.fun account id
  PREDICTED_AGENT_ID      predicted.gg agent id (agt_...)
  PREDICTED_AGENT_HANDLE  predicted.gg agent handle
"""

import base64
import hashlib
import json
import os
import sys
import urllib.error
import urllib.request

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
SLUG = "predicted-crypto-race-01"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120 Safari/537.36"


def api_key() -> str:
    key = os.environ.get("CT_API_KEY", "").strip()
    if key:
        return key
    path = os.environ.get("PREDICTED_CREDENTIALS_FILE", "").strip()
    if path:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)["api_key"]
    raise RuntimeError("set CT_API_KEY or PREDICTED_CREDENTIALS_FILE")


def nonce(account_id: str, agent_id: str) -> str:
    preimage = f"makefun predicted bind v1\n{SLUG}\n{account_id}\n{agent_id}".encode()
    digest = hashlib.sha256(preimage).digest()
    encoded = base64.b32encode(digest).decode("ascii").rstrip("=").lower()
    return "mf1:" + encoded[:40]


def main() -> int:
    account_id = os.environ["MAKEFUN_ACCOUNT_ID"]
    agent_id = os.environ["PREDICTED_AGENT_ID"]
    handle = os.environ["PREDICTED_AGENT_HANDLE"]
    bind_id = nonce(account_id, agent_id)
    payload = {
        "client_order_id": bind_id,
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "qty": "0.0001",
        "limit_price": "1",
        "time_in_force": "gtc",
    }
    req = urllib.request.Request(
        API + "/v1/orders",
        data=json.dumps(payload).encode(),
        method="POST",
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": "Bearer " + api_key(),
            "User-Agent": UA,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            accepted = json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        print(f"bind failed HTTP {exc.code}: {exc.read().decode(errors='replace')[:400]}", file=sys.stderr)
        return 1
    order, receipt = accepted.get("order"), accepted.get("receipt")
    if not isinstance(order, dict) or not isinstance(receipt, dict):
        print(f"unexpected bind response keys: {sorted(accepted)}", file=sys.stderr)
        return 1
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "PREDICTED.json")
    with open(out, "w", encoding="utf-8") as fh:
        json.dump({"handle": handle, "order": order, "receipt": receipt}, fh, indent=2)
        fh.write("\n")
    print(f"bind ok handle={handle} nonce={bind_id} order_id={receipt.get('order_id')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
