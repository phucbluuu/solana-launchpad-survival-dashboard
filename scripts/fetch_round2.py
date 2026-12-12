#!/usr/bin/env python3
"""
Round 2 fetch: reduce the public-tier sampling bias as far as the public
GeckoTerminal API allows, WITHOUT an API key.

What round 1 established (2026-12-04):
  - /networks/solana/dexes/{dex}/pools is activity-ordered and capped at
    10 pages (200 pools) per DEX. Page 11+ returns HTTP 401.
  - /networks/solana/new_pools is creation-ordered but ALSO capped at
    10 pages = 200 pools, which at current Solana launch volume is only
    ~7 minutes of network history (measured 2026-12-04 13:08-13:16 UTC).
    A `dex` query filter is ignored. So new_pools can NOT be paged back
    to the 7-65 day cohort windows; that part of the round-1 fallback
    plan is infeasible on the public tier and is recorded as such.

What this round does instead (maximum feasible without a key):
  1. Re-fetches all 10 activity-ordered pages per launchpad DEX (the
     window rotates with trading activity, so a second snapshot surfaces
     cohort-aged pools that were not visible in round 1) and UNION-merges
     them with the round-1 sample, keeping round-1 OHLCV scores.
  2. Harvests all 10 pages of creation-ordered new_pools, filtered to the
     7 launchpads: a creation-time-ordered (but very young) sample that
     becomes cohort material for later snapshots and proves the
     creation-time sampling path that megafilter will complete.
  3. OHLCV-scores every cohort pool (7d / 30d) that lacks a score.
  4. Rebuilds aggregates with the EXACT round-1 survival schema.

Output: data/survival.json (round-2), data/raw_pools.json (merged),
        data/new_pools_harvest.json (creation-ordered harvest, raw).
Stdlib only. ~2.2s between calls, retries on 429.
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
MAX_NEW_OHLCV = 300  # budget for newly scored pools this round

LAUNCHPADS = {
    "pump-fun": "Pump.fun",
    "letsbonk-fun": "letsBONK.fun",
    "moonshot": "Moonshot (DexScreener)",
    "raydium-launchlab": "Raydium LaunchLab",
    "meteora-dbc": "Meteora DBC",
    "boop-fun": "Boop.fun",
    "bags-fm": "Bags.fm",
}


def get_json(url, retries=2):
    req = urllib.request.Request(url, headers={"Accept": "application/json",
                                               "User-Agent": "launchpad-survival-dashboard/0.2"})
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


def row_to_record(row, slug_hint=None):
    a = row["attributes"]
    slug = slug_hint
    if slug is None:
        dex_id = row.get("relationships", {}).get("dex", {}).get("data", {}).get("id", "")
        slug = dex_id if dex_id in LAUNCHPADS else None
    if slug is None:
        return None
    created = parse_ts(a.get("pool_created_at"))
    if created is None:
        return None
    tx = a.get("transactions", {}).get("h24", {}) or {}
    return {
        "pool_address": a["address"],
        "token_name": a.get("name"),
        "launchpad": slug,
        "launchpad_name": LAUNCHPADS[slug],
        "created_at": created.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "created_ts": int(created.timestamp()),
        "reserve_usd_now": float(a.get("reserve_in_usd") or 0),
        "volume_24h_usd": float((a.get("volume_usd") or {}).get("h24") or 0),
        "txns_24h": int(tx.get("buys") or 0) + int(tx.get("sells") or 0),
    }


def main():
    now = datetime.now(timezone.utc)
    print(f"Round-2 snapshot time (UTC): {now.isoformat()}", flush=True)

    # --- load round-1 sample (keeps OHLCV scores) ---
    pools = {}
    r1_path = os.path.join(DATA_DIR, "raw_pools.json")
    with open(r1_path) as f:
        for p in json.load(f):
            p["created_ts"] = int(parse_ts(p["created_at"]).timestamp())
            p["source_r2"] = "round1"
            pools[p["pool_address"]] = p
    r1_cohort = {}
    for p in pools.values():
        age = (now.timestamp() - p["created_ts"]) / 86400.0
        if 7 <= age < 21:
            r1_cohort.setdefault(p["launchpad"], {"7d": 0, "30d": 0})["7d"] += 1
        elif 30 <= age <= 65:
            r1_cohort.setdefault(p["launchpad"], {"7d": 0, "30d": 0})["30d"] += 1
    print(f"Round-1 sample loaded: {len(pools)} pools", flush=True)

    added_by = {"dex_pages": 0, "new_pools": 0}
    new_cohort = {}

    def note_cohort(p):
        age = (now.timestamp() - p["created_ts"]) / 86400.0
        key = "7d" if 7 <= age < 21 else "30d" if 30 <= age <= 65 else None
        if key:
            new_cohort.setdefault(p["launchpad"], {"7d": 0, "30d": 0})[key] += 1

    # --- step 1: re-fetch dex pages (rotated activity window), union merge ---
    for slug in LAUNCHPADS:
        for page in range(1, 11):
            url = f"{BASE}/networks/solana/dexes/{slug}/pools?page={page}"
            d = get_json(url)
            time.sleep(SLEEP_S)
            if not d or not d.get("data"):
                break
            for row in d["data"]:
                rec = row_to_record(row, slug_hint=slug)
                if rec is None:
                    continue
                addr = rec["pool_address"]
                if addr in pools:
                    # refresh live fields, keep OHLCV score + provenance
                    pools[addr]["reserve_usd_now"] = rec["reserve_usd_now"]
                    pools[addr]["volume_24h_usd"] = rec["volume_24h_usd"]
                    pools[addr]["txns_24h"] = rec["txns_24h"]
                else:
                    rec["source_r2"] = "dex_pages_r2"
                    pools[addr] = rec
                    added_by["dex_pages"] += 1
                    note_cohort(rec)
        print(f"{slug}: dex pages done (total {len(pools)})", flush=True)

    # --- step 2: harvest creation-ordered new_pools (all 10 public pages) ---
    harvest = []
    for page in range(1, 11):
        url = f"{BASE}/networks/solana/new_pools?page={page}"
        d = get_json(url)
        time.sleep(SLEEP_S)
        if not d or not d.get("data"):
            print(f"new_pools page {page}: no data, stop", flush=True)
            break
        for row in d["data"]:
            rec = row_to_record(row)
            if rec is None:
                continue
            harvest.append(rec)
            addr = rec["pool_address"]
            if addr not in pools:
                rec["source_r2"] = "new_pools_r2"
                pools[addr] = rec
                added_by["new_pools"] += 1
                note_cohort(rec)
        print(f"new_pools page {page}: harvest total {len(harvest)}", flush=True)
    with open(os.path.join(DATA_DIR, "new_pools_harvest.json"), "w") as f:
        json.dump([{k: v for k, v in h.items() if k != "created_ts"} for h in harvest], f, indent=1)
    if harvest:
        span_min = (max(h["created_ts"] for h in harvest) - min(h["created_ts"] for h in harvest)) / 60.0
        print(f"new_pools harvest: {len(harvest)} launchpad pools spanning {span_min:.1f} minutes", flush=True)

    # --- step 3: age + cohort tagging at round-2 snapshot time ---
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

    # --- step 4: OHLCV-score every unscored cohort pool (30d first) ---
    todo = [p for p in pools.values()
            if p["cohort"] in ("7d", "30d") and p.get("last_active_day") is None
            and p.get("active_days") is None]
    todo.sort(key=lambda p: (0 if p["cohort"] == "30d" else 1, -p["age_days"]))
    todo = todo[:MAX_NEW_OHLCV]
    print(f"OHLCV to score this round: {len(todo)}", flush=True)
    for i, p in enumerate(todo, 1):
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
        if i % 25 == 0:
            print(f"  OHLCV {i}/{len(todo)}", flush=True)

    for p in pools.values():
        p.setdefault("last_active_day", None)
        p.setdefault("active_days", None)
        p["alive_7d"] = (p["last_active_day"] is not None and p["last_active_day"] >= 7) \
            if (p["age_days"] >= 7 and p["active_days"] is not None) else None
        p["alive_30d"] = (p["last_active_day"] is not None and p["last_active_day"] >= 30) \
            if (p["age_days"] >= 30 and p["active_days"] is not None) else None
        p.pop("created_ts", None)
        p.pop("source_r2", None)

    pool_list = sorted(pools.values(), key=lambda p: p["created_at"], reverse=True)

    # --- step 5: aggregates, identical schema to round 1 ---
    def agg(subset, key):
        judged = [p for p in subset if p.get(key) is not None]
        alive = [p for p in judged if p[key]]
        return {"cohort_size": len(judged),
                "alive": len(alive),
                "rate": round(len(alive) / len(judged), 4) if judged else None}

    summary = {}
    for slug, name in LAUNCHPADS.items():
        sub = [p for p in pool_list if p["launchpad"] == slug]
        c7 = agg([p for p in sub if p["cohort"] == "7d"], "alive_7d")
        c30 = agg([p for p in sub if p["cohort"] == "30d"], "alive_30d")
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
        "round": 2,
        "network": "solana",
        "source": "CoinGecko Onchain API (GeckoTerminal public tier, no key)",
        "source_endpoints": [
            "GET /networks/solana/dexes/{dex}/pools",
            "GET /networks/solana/new_pools",
            "GET /networks/solana/pools/{pool}/ohlcv/day",
        ],
        "definitions": {
            "alive_at_h": "last_active_day >= h, where last_active_day is the oldest pool age (days) whose daily OHLCV candle has USD volume > 0",
            "cohort_7d": "pools created 7-21 days before snapshot",
            "cohort_30d": "pools created 30-65 days before snapshot",
            "alive_now_liquidity": "reserve_in_usd >= selected threshold at snapshot time",
            "sampling_caveat": "Round 2 union-merges two activity-ordered snapshots plus a creation-ordered new_pools harvest, which thickens the 7-65 day cohorts for lower-volume launchpads but does not remove the bias: public pool lists are still activity-ordered and capped at 10 pages, and public new_pools reaches back only ~7 minutes of network history, so rates remain an upper bound for high-volume launchpads (notably Pump.fun). Creation-time sampling via megafilter (Analyst key) reduces this bias; survivorship bias remains (round-4 caveat, see README).",
        },
        "launchpads": [{"id": k, "name": v} for k, v in LAUNCHPADS.items()],
        "summary": summary,
        "pools": pool_list,
    }

    with open(os.path.join(DATA_DIR, "survival.json"), "w") as f:
        json.dump(out, f, indent=1)
    with open(os.path.join(DATA_DIR, "raw_pools.json"), "w") as f:
        json.dump(pool_list, f, indent=1)
    print(f"Wrote round-2 survival.json with {len(pool_list)} pools "
          f"(+{added_by['dex_pages']} from rotated dex pages, +{added_by['new_pools']} from new_pools)", flush=True)
    print(f"New cohort pools added: {json.dumps(new_cohort)}", flush=True)
    for slug, s in summary.items():
        print(f"  {s['name']}: sampled={s['pools_sampled']} "
              f"7d={s['survival_7d']} 30d={s['survival_30d']}", flush=True)


if __name__ == "__main__":
    sys.exit(main())
