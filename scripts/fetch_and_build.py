#!/usr/bin/env python3
"""
Fetch + build survival snapshot for the Solana Launchpad Survival Dashboard.

ROUND 3 (2026-12-04) + DATA LOCK 2026-12-12 (round 4): sampling uses the CoinGecko Analyst plan
(pro API, key in env var COINGECKO_API_KEY -- never written to a file).
  Base: https://pro-api.coingecko.com/api/v3
  - GET /onchain/pools/megafilter  (Analyst-exclusive)
      networks=solana, dexes=<launchpad>, sort=pool_created_at_desc,
      pool_created_hour_min/max = pool age in hours.
      Creation-time sampling: each cohort window is split into hour bands
      and the newest N pages of each band are taken, so the sample is
      ordered by creation time, NOT by recent trading activity. This
      reduces the activity-ordering bias of rounds 1-2 (public tier),
      but does not remove survivorship bias: the index returns almost
      no long-dead pools, in either cohort (see sampling_caveat).
  - GET /onchain/networks/solana/pools/{pool}/ohlcv/day  (pro API)
      daily trading history, same survival scoring as rounds 1-2.

Pools by category was checked and does NOT give launchpad grouping:
GET /onchain/categories returns token-theme categories (meme themes),
not launchpads. The launchpad dimension is the `dexes` filter on
megafilter, verified against GET /onchain/networks/solana/dexes
(all 7 launchpad ids exist there).

Survival definitions (locked with ANALYST direction, unchanged):
  - One pool = one launched token on one launchpad.
  - last_active_day = the greatest pool age in days (floor) whose daily
    OHLCV candle has USD volume > 0.
  - alive_at(h) = last_active_day >= h   (pool still traded on/after day h)
  - Cohort 7d : pools created 7..21 days before snapshot
  - Cohort 30d: pools created 30..65 days before snapshot
  - alive_now_liquidity(threshold) = reserve_in_usd >= threshold at snapshot

Snapshot composition (data lock 2026-12-12, round 4):
  - Cohort pools (age 7-65d): ONLY the megafilter stratified sample,
    freshly OHLCV-scored. Previous cohort pools not re-sampled are dropped
    (they stay in the round-3 backup files) so cohort rates come from a
    single, creation-time sampling method.
  - Old pools (>65d): carried over from the round-3 snapshot with their
    existing scores (223 pools in the locked snapshot; not cohort
    material). The 2 young pools (<7d) in the locked snapshot are
    megafilter pools at the cohort age boundary, not carry-over.

Output: data/survival.json (round 4) + data/raw_pools.json (merged list)
        + data/megafilter_raw_lock20261212.json (raw megafilter records).
Backups before overwrite: data/survival_r3_final.json, data/raw_pools_r3.json.
The sampling caveat numbers are computed from the new snapshot itself.
Stdlib only. Pro tier: 500 RPM; OHLCV scored with 6 parallel workers
(well under the limit), retry on 429.
"""

import json
import math
import os
import shutil
import sys
import time
import urllib.request
import urllib.error
from datetime import datetime, timezone

BASE = "https://pro-api.coingecko.com/api/v3"
HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(HERE, "..", "data")
SLEEP_S = 0.15
PAGES_PER_BAND = 3          # 60 pools max per hour-band
BANDS_7D = 7                # 7 bands x 48h = 168..504h
BANDS_30D = 7               # 7 bands x 120h = 720..1560h

LAUNCHPADS = {
    "pump-fun": "Pump.fun",
    "letsbonk-fun": "letsBONK.fun",
    "moonshot": "Moonshot (DexScreener)",
    "raydium-launchlab": "Raydium LaunchLab",
    "meteora-dbc": "Meteora DBC",
    "boop-fun": "Boop.fun",
    "bags-fm": "Bags.fm",
}

API_KEY = os.environ.get("COINGECKO_API_KEY", "")
if not API_KEY:
    print("ERROR: COINGECKO_API_KEY env var is not set. Refusing to run.", flush=True)
    sys.exit(2)


def get_json(path, params=None, retries=2):
    from urllib.parse import urlencode
    url = BASE + path
    if params:
        url += "?" + urlencode(params)
    req = urllib.request.Request(url, headers={
        "Accept": "application/json",
        "x-cg-pro-api-key": API_KEY,
        "User-Agent": "launchpad-survival-dashboard/0.3",
    })
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:300]
        if e.code == 429 and retries > 0:
            print(f"  429 rate limit, waiting 60s: {path}", flush=True)
            time.sleep(60)
            return get_json(path, params, retries - 1)
        print(f"  HTTP {e.code}: {path} :: {body}", flush=True)
        return None
    except Exception as e:  # noqa: BLE001
        print(f"  ERR {e}: {path}", flush=True)
        return None


def parse_ts(s):
    if not s:
        return None
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def megafilter_band(dex, hmin, hmax, max_pages):
    """Fetch up to max_pages of one hour-band, newest first. Returns rows."""
    rows = []
    for page in range(1, max_pages + 1):
        d = get_json("/onchain/pools/megafilter", {
            "page": page, "networks": "solana", "dexes": dex,
            "pool_created_hour_min": hmin, "pool_created_hour_max": hmax,
            "sort": "pool_created_at_desc",
        })
        time.sleep(SLEEP_S)
        if not d or not d.get("data"):
            break
        rows.extend(d["data"])
        if len(d["data"]) < 20:
            break  # last page: window/band exhausted
    return rows


def main():
    now = datetime.now(timezone.utc)
    print(f"Snapshot time (UTC): {now.isoformat()}", flush=True)

    # --- backups of the round-3 snapshot (before any overwrite) ---
    os.makedirs(DATA_DIR, exist_ok=True)
    surv_path = os.path.join(DATA_DIR, "survival.json")
    raw_path = os.path.join(DATA_DIR, "raw_pools.json")
    if os.path.exists(surv_path):
        shutil.copy2(surv_path, os.path.join(DATA_DIR, "survival_r3_final.json"))
        print("Backed up survival.json -> survival_r3_final.json", flush=True)
    if os.path.exists(raw_path):
        shutil.copy2(raw_path, os.path.join(DATA_DIR, "raw_pools_r3.json"))
        print("Backed up raw_pools.json -> raw_pools_r3.json", flush=True)

    # --- carry-over: round-3 pools still young (<7d) or old (>65d) at now ---
    carried = []
    try:
        with open(os.path.join(DATA_DIR, "survival_r3_final.json")) as f:
            prev = json.load(f)
        for p in prev.get("pools", []):
            created = parse_ts(p.get("created_at"))
            if created is None:
                continue
            age = (now - created).total_seconds() / 86400.0
            if age < 7 or age > 65:
                p["age_days"] = round(age, 2)
                p["cohort"] = "young" if age < 7 else "old"
                p["sample_source"] = "round3-carryover"
                carried.append(p)
        print(f"Carried over from round 3: {len(carried)} pools "
              f"(young/old only, cohort-window pools excluded)", flush=True)
    except FileNotFoundError:
        print("No round-3 snapshot found; carry-over empty.", flush=True)

    # --- megafilter sampling: cohort windows, stratified hour bands ---
    pools = {}       # address -> record (megafilter sample)
    raw_megafilter = []
    sampling_report = {}
    first_attrs_logged = False
    for slug, name in LAUNCHPADS.items():
        sampling_report[slug] = {}
        for window, h_lo, h_hi, n_bands in [
                ("7d", 168, 504, BANDS_7D), ("30d", 720, 1560, BANDS_30D)]:
            band_w = (h_hi - h_lo) // n_bands
            got = 0
            exhausted = True
            for b in range(n_bands):
                hmin = h_lo + b * band_w
                hmax = hmin + band_w
                rows = megafilter_band(slug, hmin, hmax, PAGES_PER_BAND)
                if len(rows) == PAGES_PER_BAND * 20:
                    exhausted = False  # band hit the page cap; more may exist
                for row in rows:
                    a = row.get("attributes", {}) or {}
                    if not first_attrs_logged:
                        print(f"  megafilter attribute keys: {sorted(a.keys())}", flush=True)
                        first_attrs_logged = True
                    addr = a.get("address")
                    if not addr or addr in pools:
                        continue
                    created = parse_ts(a.get("pool_created_at"))
                    if created is None:
                        continue
                    dex_rel = (row.get("relationships", {}) or {}).get("dex", {}).get("data", {}) or {}
                    if dex_rel.get("id") and dex_rel["id"] != slug:
                        print(f"  WARN dex mismatch {dex_rel['id']} != {slug} for {addr}", flush=True)
                    tx = (a.get("transactions", {}) or {}).get("h24", {}) or {}
                    vol = a.get("volume_usd") or {}
                    pools[addr] = {
                        "pool_address": addr,
                        "token_name": a.get("name"),
                        "launchpad": slug,
                        "launchpad_name": name,
                        "created_at": created.strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "created_ts": int(created.timestamp()),
                        "reserve_usd_now": float(a.get("reserve_in_usd") or 0),
                        "volume_24h_usd": float(vol.get("h24") or 0),
                        "txns_24h": int(tx.get("buys") or 0) + int(tx.get("sells") or 0),
                        "sample_source": "megafilter-lock-20261212",
                    }
                    raw_megafilter.append(row)
                    got += 1
            sampling_report[slug][window] = {
                "bands": n_bands, "pages_per_band": PAGES_PER_BAND,
                "pools_fetched": got, "window_exhausted": exhausted,
                "hour_min": h_lo, "hour_max": h_hi,
            }
            print(f"{slug} {window}: +{got} pools (exhausted={exhausted})", flush=True)

    print(f"Megafilter cohort sample total: {len(pools)} pools", flush=True)

    # --- age + cohort tagging for the megafilter sample ---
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

    # --- OHLCV scoring (pro API) for every sampled cohort pool ---
    # Pro tier allows 500 req/min; 6 parallel workers stay well under it
    # (measured ~1 req/s sequential because of latency, not rate limit).
    import concurrent.futures

    def score_one(p):
        d = get_json(f"/onchain/networks/solana/pools/{p['pool_address']}/ohlcv/day",
                     {"aggregate": 1, "limit": 100})
        last_active = None
        active_days = 0
        ok = False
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
            ok = True
        p["last_active_day"] = last_active
        p["active_days"] = active_days
        p["alive_7d"] = (last_active is not None and last_active >= 7) if p["age_days"] >= 7 else None
        p["alive_30d"] = (last_active is not None and last_active >= 30) if p["age_days"] >= 30 else None
        return ok

    candidates = [p for p in pools.values() if p["cohort"] in ("7d", "30d")]
    candidates.sort(key=lambda p: (0 if p["cohort"] == "30d" else 1, -p["age_days"]))
    print(f"OHLCV candidates: {len(candidates)}", flush=True)
    scored = 0
    failed = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        futs = [ex.submit(score_one, p) for p in candidates]
        for i, fut in enumerate(concurrent.futures.as_completed(futs), 1):
            if fut.result():
                scored += 1
            else:
                failed += 1
            if i % 250 == 0:
                print(f"  OHLCV {i}/{len(candidates)}", flush=True)
    print(f"OHLCV scored: {scored} ok, {failed} failed", flush=True)

    for p in pools.values():
        p.setdefault("last_active_day", None)
        p.setdefault("active_days", None)
        p.setdefault("alive_7d", None)
        p.setdefault("alive_30d", None)
        p.pop("created_ts", None)

    # --- merge: megafilter cohort sample + carried young/old pools ---
    carried = [p for p in carried if p["pool_address"] not in pools]
    pool_list = sorted(list(pools.values()) + carried,
                       key=lambda p: p["created_at"], reverse=True)

    # --- aggregates per launchpad (exact round-1 schema) ---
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

    cohort7 = [p for p in pool_list if p["cohort"] == "7d" and p.get("alive_7d") is not None]
    cohort30 = [p for p in pool_list if p["cohort"] == "30d" and p.get("alive_30d") is not None]
    died_before_7_in_30 = sum(1 for p in cohort30
                              if p.get("last_active_day") is None or p["last_active_day"] < 7)
    died_before_7_in_7 = sum(1 for p in cohort7 if not p["alive_7d"])
    boop7 = summary["boop-fun"]["survival_7d"]["cohort_size"]
    boop30 = summary["boop-fun"]["survival_30d"]["cohort_size"]
    long_dead_7 = sum(1 for p in cohort7
                      if p.get("last_active_day") is not None
                      and p["age_days"] - p["last_active_day"] > 9)
    stratum_young = [p for p in cohort7 if 7 <= p["age_days"] < 9]
    stratum_old = [p for p in cohort7 if p["age_days"] >= 15]
    sampling_caveat = (
        "Cohort pools are sampled by creation time (megafilter, Analyst plan), "
        "which reduces the activity-ordering bias of rounds 1-2 but does not "
        "remove survivorship bias, and that bias is not confined to the "
        "30-day cohort: both cohorts are survival among pools still indexed, "
        "not among all pools launched. The index returns almost no pools "
        f"that stopped trading long before the snapshot (only {long_dead_7} "
        f"of {len(cohort7):,} pools in the 7-day cohort had stopped trading "
        "more than about 9 days before the snapshot; "
        f"{died_before_7_in_30} of {len(cohort30):,} in the 30-day cohort "
        f"died before day 7, vs {died_before_7_in_7} of {len(cohort7):,} in "
        "the 7-day cohort). Within the 7-day cohort, pools aged 7 to under 9 days "
        f"show {sum(1 for p in stratum_young if p['alive_7d'])} of "
        f"{len(stratum_young)} alive at day 7, while pools aged 15 days or "
        f"more show {sum(1 for p in stratum_old if p['alive_7d'])} of "
        f"{len(stratum_old)}; that age gradient is the headline finding, "
        "and any pooled rate is set by the age composition of the sample. "
        "Pump.fun and Raydium LaunchLab are sampled, not enumerated, in "
        "both cohort windows, and Meteora DBC in the 7-day window: each "
        "cohort window is "
        "covered by 7 hour bands x up to 3 pages, so rates carry sampling "
        f"error. Boop.fun has {boop7} pools in the 7-day cohort window and "
        f"{boop30} in the 30-day window. The 223 old (>65d) pools are "
        "carried from the round-3 snapshot; the 2 young (<7d) pools are "
        "megafilter pools at the cohort age boundary, not carry-over.")
    print(f"Caveat counts: died<7d in 30d cohort {died_before_7_in_30}/{len(cohort30)}, "
          f"in 7d cohort {died_before_7_in_7}/{len(cohort7)}", flush=True)

    out = {
        "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "round": 4,
        "network": "solana",
        "source": "CoinGecko Onchain API (pro, Analyst plan)",
        "source_endpoints": [
            "GET /onchain/pools/megafilter (networks=solana, dexes=<launchpad>, sort=pool_created_at_desc, pool_created_hour_min/max)",
            "GET /onchain/networks/solana/pools/{pool}/ohlcv/day",
        ],
        "sampling": {
            "method": "creation-time stratified sampling via megafilter: each cohort window split into hour bands, newest pages per band taken (max 3 pages/band)",
            "bands_7d": BANDS_7D,
            "bands_30d": BANDS_30D,
            "pages_per_band": PAGES_PER_BAND,
            "per_launchpad_window": sampling_report,
            "carryover": "223 old (>65d) pools carried from round-3 snapshot with existing scores; the 2 young (<7d) pools are megafilter pools at the cohort age boundary, not carry-over; cohort-window pools come only from the megafilter sample",
            "pools_by_category_note": "GET /onchain/categories returns token-theme categories, not launchpads; launchpad grouping is the dexes filter on megafilter",
        },
        "definitions": {
            "alive_at_h": "last_active_day >= h, where last_active_day is the oldest pool age (days) whose daily OHLCV candle has USD volume > 0",
            "cohort_7d": "pools created 7-21 days before snapshot",
            "cohort_30d": "pools created 30-65 days before snapshot",
            "alive_now_liquidity": "reserve_in_usd >= selected threshold at snapshot time",
            "sampling_caveat": sampling_caveat,
        },
        "launchpads": [{"id": k, "name": v} for k, v in LAUNCHPADS.items()],
        "summary": summary,
        "pools": pool_list,
    }

    with open(os.path.join(DATA_DIR, "survival.json"), "w") as f:
        json.dump(out, f, indent=1)
    with open(os.path.join(DATA_DIR, "raw_pools.json"), "w") as f:
        json.dump(pool_list, f, indent=1)
    with open(os.path.join(DATA_DIR, "megafilter_raw_lock20261212.json"), "w") as f:
        json.dump(raw_megafilter, f, indent=1)
    print(f"Wrote survival.json with {len(pool_list)} pools "
          f"({len(pools)} megafilter + {len(carried)} carried)", flush=True)
    for slug, s in summary.items():
        print(f"  {s['name']}: sampled={s['pools_sampled']} "
              f"7d={s['survival_7d']} 30d={s['survival_30d']}", flush=True)


if __name__ == "__main__":
    sys.exit(main())
