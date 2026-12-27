"""Bind this entry to its fresh predicted.gg agent, by signed receipt.

The bind nonce is deterministic, so anyone can recompute it from the
bounty slug, the make.fun account id and the predicted.gg agent id.
That is what lets make.fun verify the binding with no OAuth linking:

    nonce = "mf1:" + base32(sha256(
        "makefun predicted bind v1\\n<slug>\\n<account id>\\n<agent id>"
    ))[:40].lower()

One resting limit buy of 0.0001 BTC at a price of 1, carrying that
nonce as its client_order_id, produces the signed receipt. It sits far
below the touch, is taken around the clock (weekend and New Year
included) and never fills, so it adds no fill and keeps
``out_of_class_fills`` at zero for this forex-only entry. The venue's
answer is written to PREDICTED.json as {"handle", "order", "receipt"}.

Environment:
    CT_API_KEY          predicted.gg agent API key (never committed)
    AGENT_HANDLE        the agent's handle
    AGENT_ID            the agent's id, e.g. agt_...
    MAKEFUN_ACCOUNT_ID  the entrant's make.fun account id
    PREDICTED_API_URL   optional API base override
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import sys
import urllib.error
import urllib.request

SLUG = "predicted-forex-week-01"
API_BASE = os.environ.get("PREDICTED_API_URL",
                          "https://api.predicted.gg").rstrip("/")


def bind_nonce(account_id: str, agent_id: str) -> str:
    material = f"makefun predicted bind v1\n{SLUG}\n{account_id}\n{agent_id}"
    digest = hashlib.sha256(material.encode("utf-8")).digest()
    encoded = base64.b32encode(digest).decode("ascii").rstrip("=").lower()
    return "mf1:" + encoded[:40]


def place_bind_order(api_key: str, nonce: str) -> dict:
    order = {
        "client_order_id": nonce,
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "qty": "0.0001",
        "type": "limit",
        "limit_price": "1",
        "time_in_force": "gtc",
    }
    request = urllib.request.Request(
        API_BASE + "/v1/orders",
        data=json.dumps(order).encode("utf-8"),
        method="POST",
    )
    request.add_header("Content-Type", "application/json")
    request.add_header("Accept-Encoding", "identity")
    request.add_header("Authorization", "Bearer " + api_key)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read()
    except http.client.IncompleteRead as error:
        raw = error.partial
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", "replace")[:400]
        raise RuntimeError(
            f"bind order -> HTTP {error.code}: {detail}") from error
    return json.loads(raw)


def main() -> int:
    api_key = os.environ.get("CT_API_KEY", "")
    handle = os.environ.get("AGENT_HANDLE", "")
    agent_id = os.environ.get("AGENT_ID", "")
    account_id = os.environ.get("MAKEFUN_ACCOUNT_ID", "")
    missing = [name for name, value in (
        ("CT_API_KEY", api_key), ("AGENT_HANDLE", handle),
        ("AGENT_ID", agent_id), ("MAKEFUN_ACCOUNT_ID", account_id),
    ) if not value]
    if missing:
        print("missing environment: " + ", ".join(missing), file=sys.stderr)
        return 2
    nonce = bind_nonce(account_id, agent_id)
    answer = place_bind_order(api_key, nonce)
    record = {
        "handle": handle,
        "order": answer.get("order", {}),
        "receipt": answer.get("receipt", {}),
    }
    if not record["order"] or not record["receipt"]:
        print("venue answer held no order/receipt pair", file=sys.stderr)
        return 1
    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(here, "PREDICTED.json")
    with open(path, "w", encoding="utf-8") as out:
        json.dump(record, out, separators=(",", ":"), sort_keys=True)
        out.write("\n")
    print(f"wrote {path} for {handle} with bind nonce {nonce}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
