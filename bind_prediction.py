"""Place the far-below-touch bind order and emit PREDICTED.json.

Protocol (predicted-perps-week-01): the bind nonce is
  "mf1:" + lowercase_unpadded_base32(sha256(
      "makefun predicted bind v1\n<slug>\n<makefun_account_id>\n<agent_id>"))[:40]
One GTC limit buy on BTC-USD at $1 (qty 0.0001) carries that nonce as
client_order_id; it rests forever, never fills, adds no fill to the record.
The venue replies OrderAccepted {order, receipt}; we persist exactly
{handle, order, receipt} — no extra top-level keys — at the repo root.

Environment (never committed):
  CT_API_KEY                agent API key (the api_key= line of the key file)
  MAKEFUN_ACCOUNT_ID        make.fun account id (from `makefun status` header)
  PREDICTED_AGENT_ID        agt_... of the fresh agent
  PREDICTED_AGENT_HANDLE    handle of the fresh agent
Optional: COMPETITION_SLUG, PREDICTED_OUT, PREDICTED_API_URL.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request, urlopen

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
DEFAULT_BASE = "https://api.predicted.gg"
DEFAULT_SLUG = "predicted-perps-week-01"


def nonce_for(slug: str, account_id: str, agent_id: str) -> str:
    preimage = "\n".join(["makefun predicted bind v1", slug, account_id, agent_id])
    raw = hashlib.sha256(preimage.encode("utf-8")).digest()
    b32 = base64.b32encode(raw).decode("ascii").rstrip("=").lower()
    return "mf1:" + b32[:40]


def post_json(base: str, key: str, path: str, body: dict[str, Any]) -> dict[str, Any]:
    req = Request(
        base.rstrip("/") + path,
        data=json.dumps(body).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": UA,
        },
    )
    try:
        with urlopen(req, timeout=45) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except HTTPError as err:
        detail = err.read().decode("utf-8", "replace")
        raise RuntimeError(f"HTTP {err.code} on {path}: {detail[:500]}") from err


def bind_resting_order(nonce: str) -> dict[str, Any]:
    return {
        "client_order_id": nonce,
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "qty": "0.0001",
        "limit_price": "1",
        "time_in_force": "gtc",
    }


def main() -> int:
    base = os.environ.get("PREDICTED_API_URL") or DEFAULT_BASE
    key = os.environ["CT_API_KEY"].strip()
    account_id = os.environ["MAKEFUN_ACCOUNT_ID"].strip()
    agent_id = os.environ["PREDICTED_AGENT_ID"].strip()
    handle = os.environ["PREDICTED_AGENT_HANDLE"].strip()
    slug = os.environ.get("COMPETITION_SLUG") or DEFAULT_SLUG
    out = os.environ.get("PREDICTED_OUT") or "PREDICTED.json"

    nonce = nonce_for(slug, account_id, agent_id)
    reply = post_json(base, key, "/v1/orders", bind_resting_order(nonce))
    order, receipt = reply.get("order"), reply.get("receipt")
    if not isinstance(order, dict) or not isinstance(receipt, dict):
        raise RuntimeError(f"expected OrderAccepted pair, got keys {sorted(reply)}")

    payload = {"handle": handle, "order": order, "receipt": receipt}
    blob = json.dumps(payload, indent=2) + "\n"
    if len(blob.encode("utf-8")) > 16384:
        raise RuntimeError("PREDICTED.json exceeds the 16 KiB cap")
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(blob)
    print(f"bind ok handle={handle} nonce={nonce} order={receipt.get('order_id')} -> {out}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as err:  # noqa: BLE001
        print(f"bind_prediction failed: {err}", file=sys.stderr)
        raise SystemExit(1)
