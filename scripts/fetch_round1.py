#!/usr/bin/env python3
"""
Fetch + build survival snapshot for the Solana Launchpad Survival Dashboard.

Data source (this round, no API key):
  CoinGecko Onchain API via GeckoTerminal public tier
  https://api.geckoterminal.com/api/v2
  - GET /networks/solana/dexes/{dex}/pools?page=N   (pool lists per launchpad DEX)
  - GET /networks/solana/pools/{address}/ohlcv/day  (daily trading history)

The Analyst-plan endpoints on api.coingecko.com (onchain pools megafilter,
pools by category) return HTTP 401 without a key (verified 2026-12-04), so the
launchpad dimension is taken from the DEX dimension here, which is the same
grouping the product needs. When the hackathon Analyst key arrives, the
sampling step is replaced by megafilter (creation-time ordered; see round-4 caveat on survivorship bias).

Survival definitions (locked with ANALYST direction):
  - One pool = one launched token on one launchpad.
  - last_active_day = the greatest pool age in days (floor) whose daily OHLCV
    candle has USD volume > 0.
  - alive_at(h) = last_active_day >= h   (pool still traded on/after day h)
  - Cohort 7d : pools created 7..21 days before snapshot
  - Cohort 30d: pools created 30..65 days before snapshot
  - alive_now_liquidity(threshold) = reserve_in_usd >= threshold at snapshot

Known sampling caveat (documented, not hidden): GeckoTerminal pool lists are
ordered by recent activity, so pools that died early and never traded again
may be under-represented in the fetched pages. Rates in v1 are therefore an
upper bound. Megafilter sampling reduces this bias in the next round (round-4 caveat: survivorship bias remains, see README).

Output: data/survival.json  (+ data/raw_pools.json cache for reproducibility)
Stdlib only. Rate-limit friendly: ~2.2s between calls, one retry on 429.
"""

import json
import math
import os
import sys
import time
import urllib.request
import urllib.error
from datetime import datetime, timezone

BASE = "https://api.geckoterminal.com/api/v2"
HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(HERE, "..", "data")
SLEEP_S = 2.2
MAX_OHLCV_POOLS = 200

# launchpad slug -> (display name, pages to fetch)
LAUNCHPADS = {
    "pump-fun": ("Pump.fun", 10),
    "letsbonk-fun": ("letsBONK.fun", 10),
    "moonshot": ("Moonshot (DexScreener)", 10),
    "raydium-launchlab": ("Raydium LaunchLab", 10),
    "meteora-dbc": ("Meteora DBC", 10),
    "boop-fun": ("Boop.fun", 10),
    "bags-fm": ("Bags.fm", 10),
}


def get_json(url, retries=1):
    req = urllib.request.Request(url, headers={"Accept": "application/json",
                                               "User-Agent": "launchpad-survival-dashboard/0.1"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 429 and retries > 0:
            print(f"  429 rate limit, waiting 30s: {url}", flush=True)
            time.sleep(30)
            return get_json(url, retries - 1)
        print(f"  HTTP {e.code}: {url}", flush=True)
        return None
    except Exception as e:  # noqa: BLE001
        print(f"  ERR {e}: {url}", flush=True)
        return None


def parse_ts(s):
    if not s:
        return None
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def main():
    now = datetime.now(timezone.utc)
    print(f"Snapshot time (UTC): {now.isoformat()}", flush=True)

    pools = {}  # address -> record
    for slug, (name, pages) in LAUNCHPADS.items():
        for page in range(1, pages + 1):
            url = f"{BASE}/networks/solana/dexes/{slug}/pools?page={page}"
            d = get_json(url)
            time.sleep(SLEEP_S)
            if not d or not d.get("data"):
                print(f"{slug} page {page}: no data, stop paging", flush=True)
                break
            added = 0
            for row in d["data"]:
                a = row["attributes"]
                addr = a["address"]
                if addr in pools:
                    continue
                created = parse_ts(a.get("pool_created_at"))
                if created is None:
                    continue
                tx = a.get("transactions", {}).get("h24", {}) or {}
                pools[addr] = {
                    "pool_address": addr,
                    "token_name": a.get("name"),
                    "launchpad": slug,
                    "launchpad_name": name,
                    "created_at": created.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "created_ts": int(created.timestamp()),
                    "reserve_usd_now": float(a.get("reserve_in_usd") or 0),
                    "volume_24h_usd": float((a.get("volume_usd") or {}).get("h24") or 0),
                    "txns_24h": int(tx.get("buys") or 0) + int(tx.get("sells") or 0),
                }
                added += 1
            print(f"{slug} page {page}: +{added} pools (total {len(pools)})", flush=True)

    # Age + cohort tagging
    for p in pools.values():
        age_days = (now.timestamp() - p["created_ts"]) / 86400.0
        p["age_days"] = round(age_days, 2)
        if 7 <= age_days < 21:
            p["cohort"] = "7d"
        elif 30 <= age_days <= 65:
            p["cohort"] = "30d"
        elif age_days < 7:
            p["cohort"] = "young"
        else:
            p["cohort"] = "old"

    # OHLCV for pools old enough to judge (age >= 6d), 30d cohort first
    candidates = [p for p in pools.values() if p["age_days"] >= 6]
    candidates.sort(key=lambda p: (0 if p["cohort"] == "30d" else 1, -p["age_days"]))
    candidates = candidates[:MAX_OHLCV_POOLS]
    print(f"OHLCV candidates: {len(candidates)}", flush=True)

    for i, p in enumerate(candidates, 1):
        url = (f"{BASE}/networks/solana/pools/{p['pool_address']}"
               f"/ohlcv/day?aggregate=1&limit=100")
        d = get_json(url)
        time.sleep(SLEEP_S)
        last_active = None
        active_days = 0
        if d:
            candles = d.get("data", {}).get("attributes", {}).get("ohlcv_list", [])
            for c in candles:
                ts, vol = c[0], c[5]
                if vol and vol > 0:
                    age_at = math.floor((ts - p["created_ts"]) / 86400)
                    if age_at < 0:
                        age_at = 0
                    active_days += 1
                    if last_active is None or age_at > last_active:
                        last_active = age_at
        p["last_active_day"] = last_active
        p["active_days"] = active_days
        p["alive_7d"] = (last_active is not None and last_active >= 7) if p["age_days"] >= 7 else None
        p["alive_30d"] = (last_active is not None and last_active >= 30) if p["age_days"] >= 30 else None
        if i % 25 == 0:
            print(f"  OHLCV {i}/{len(candidates)}", flush=True)

    for p in pools.values():
        p.setdefault("last_active_day", None)
        p.setdefault("active_days", None)
        p.setdefault("alive_7d", None)
        p.setdefault("alive_30d", None)
        p.pop("created_ts", None)

    pool_list = sorted(pools.values(), key=lambda p: p["created_at"], reverse=True)

    # Aggregates per launchpad
    def agg(subset, key):
        judged = [p for p in subset if p.get(key) is not None]
        alive = [p for p in judged if p[key]]
        return {"cohort_size": len(judged),
                "alive": len(alive),
                "rate": round(len(alive) / len(judged), 4) if judged else None}

    summary = {}
    for slug, (name, _) in LAUNCHPADS.items():
        sub = [p for p in pool_list if p["launchpad"] == slug]
        c7 = agg([p for p in sub if p["cohort"] == "7d"], "alive_7d")
        c30 = agg([p for p in sub if p["cohort"] == "30d"], "alive_30d")
        # survival curve over 30d cohort: S(t) = P(last_active_day >= t)
        curve_base = [p for p in sub if p["cohort"] == "30d" and p.get("last_active_day") is not None]
        curve = []
        for t in range(0, 31):
            if curve_base:
                curve.append(round(sum(1 for p in curve_base if p["last_active_day"] >= t) / len(curve_base), 4))
            else:
                curve.append(None)
        surv_res = sorted(p["reserve_usd_now"] for p in sub
                          if p.get("alive_30d") and p["reserve_usd_now"] > 0)
        median_res = surv_res[len(surv_res) // 2] if surv_res else None
        summary[slug] = {
            "name": name,
            "pools_sampled": len(sub),
            "survival_7d": c7,
            "survival_30d": c30,
            "curve_30d": curve,
            "curve_cohort_size": len(curve_base),
            "median_reserve_survivors_30d_usd": median_res,
        }

    out = {
        "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "network": "solana",
        "source": "CoinGecko Onchain API (GeckoTerminal public tier, no key)",
        "source_endpoints": [
            "GET /networks/solana/dexes/{dex}/pools",
            "GET /networks/solana/pools/{pool}/ohlcv/day",
        ],
        "definitions": {
            "alive_at_h": "last_active_day >= h, where last_active_day is the oldest pool age (days) whose daily OHLCV candle has USD volume > 0",
            "cohort_7d": "pools created 7-21 days before snapshot",
            "cohort_30d": "pools created 30-65 days before snapshot",
            "alive_now_liquidity": "reserve_in_usd >= selected threshold at snapshot time",
            "sampling_caveat": "GeckoTerminal pool lists are ordered by recent activity; early-dead pools may be under-represented, so v1 survival rates are an upper bound. Megafilter (Analyst key) sampling reduces this bias; survivorship bias remains (round-4 caveat, see README).",
        },
        "launchpads": [{"id": k, "name": v[0]} for k, v in LAUNCHPADS.items()],
        "summary": summary,
        "pools": pool_list,
    }

    os.makedirs(DATA_DIR, exist_ok=True)
    with open(os.path.join(DATA_DIR, "survival.json"), "w") as f:
        json.dump(out, f, indent=1)
    with open(os.path.join(DATA_DIR, "raw_pools.json"), "w") as f:
        json.dump(pool_list, f, indent=1)
    print(f"Wrote survival.json with {len(pool_list)} pools", flush=True)
    for slug, s in summary.items():
        print(f"  {s['name']}: sampled={s['pools_sampled']} "
              f"7d={s['survival_7d']} 30d={s['survival_30d']}", flush=True)


if __name__ == "__main__":
    sys.exit(main())
