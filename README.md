# Solana Launchpad Survival Dashboard

The CoinGecko megafilter index almost forgets dead pools after about 9 days.
Among pools still indexed, the share still trading at day 7 rises from 0.5%
(1 of 205 pools aged 7 to under 9 days) to 99.1% (326 of 329 pools aged
15 days or more) — so no single survival rate can be read off still-indexed
data without stating the age condition. This dashboard shows that age
gradient from real on-chain pool data, with a launchpad ranking as a
secondary view (both cohorts cover only pools still indexed — see the
survivorship caveat below), survival curves, and a per-pool explorer.

Built for the **CoinGecko Long Tail Hackathon** (Superteam Earn) —
track: **Analytics, Data & Media with CoinGecko Data**. Built during the
hackathon window (1–15 Dec 2026); it is not a reskin of any template.

**What is new here, and what is reused.** Newly built for this hackathon:
the creation-time stratified sampling of launchpad cohorts through the
CoinGecko onchain megafilter, the survival schema (cohorts, age tiers,
alive-at-day-h scoring from daily OHLCV, sampling caveats computed from the
snapshot), and this dashboard (age-gradient KPIs, ranking with median cohort
age and Wilson intervals, survival curves, pool explorer). Reused: only the
generic static-site delivery pattern (plain HTML/CSS/JS served as files,
data cached in a versioned JSON snapshot, no backend) that we also use for
other small tools. No earlier product's data, analysis or interface is
carried over.

![Dashboard overview](docs/screenshot-overview.png)
![Survival curves](docs/screenshot-curves.png)

## Setup

No build step, no backend. Serving the static site needs no API key;
refreshing the data snapshot does (CoinGecko Analyst key, see below).

```bash
# 1. (optional) refresh the data snapshot — uses the CoinGecko Analyst
#    key from the COINGECKO_API_KEY environment variable
COINGECKO_API_KEY=your_key_here python3 scripts/fetch_and_build.py
#    (writes data/survival.json; never commit a real key)

# 2. serve the static site
python3 -m http.server 8000
# open http://localhost:8000
```

Refreshing the data requires a CoinGecko Analyst API key (creation-time
sampling via the onchain megafilter is Analyst-only): pass it as the
`COINGECKO_API_KEY` environment variable as above (`.env.example` documents
the variable name; the script reads the environment, not a `.env` file).
Never commit a real key.

## How CoinGecko API is used

CoinGecko onchain data is the core of this product — every number on the page
comes from it. The locked snapshot (12 Dec 2026, round 4) was produced by
exactly two endpoints, the two listed in `source_endpoints` inside
`data/survival.json` and called by `scripts/fetch_and_build.py`:

- **Onchain megafilter** (Analyst plan) — `GET /onchain/pools/megafilter`
  with `networks=solana`, `dexes=<launchpad>`, `sort=pool_created_at_desc`
  and `pool_created_hour_min/max` is how the locked snapshot
  (12 Dec 2026, round 4) samples cohort pools by creation time: each
  cohort window (7–21d, 30–65d) is split into 7 hour bands and the
  newest pages of each band are taken. The locked snapshot holds 1,947
  pools: a 7-day cohort of 912 pools and a 30-day cohort of 810 pools.
  Creation-time sampling reduces the activity-ordering bias of the
  public tier, but it does not remove survivorship bias, and that bias
  is not confined to the 30-day cohort. Both cohorts are survival among
  pools still indexed by the megafilter, not among all pools launched.
  The index returns almost no pools that stopped trading long before
  the snapshot: only 3 of the 912 pools in the 7-day cohort had stopped
  trading more than about 9 days before the snapshot (round 3: 182 of
  1,039), and 0 of 810 pools in the 30-day cohort died before day 7,
  versus 378 of 912 in the 7-day cohort. Within the 7-day cohort the
  age gradient is stark, and it is the headline finding: pools aged
  7 to under 9 days show 1 of 205 (0.5%) alive at day 7, then 34 of 165
  (20.6%) at 9 to under 11 days, 83 of 114 (72.8%) at 11 to under
  13 days, 90 of 99 (90.9%) at 13 to under 15 days, and 326 of 329
  (99.1%) at 15 days or more — the older a pool is, the more likely the
  index still returns it only because it survived. The pooled 58.6%
  (534 of 912) is therefore not a headline: it is set by the age
  composition of the sample and is survival among pools still indexed,
  not the share of all launches still trading at day 7. The 30-day
  figure is reported only with the same condition stated, and is the
  more inflated of the two; every 30-day survival curve sits flat at
  100% until about day 23, which is itself evidence that the index no
  longer holds pools that died early. Pump.fun and Raydium LaunchLab
  are sampled, not enumerated, in both cohort windows, and Meteora DBC
  in the 7-day window. `GET /onchain/categories` was checked and does
  not group by launchpad (its categories are token themes); the
  launchpad dimension is the `dexes` filter on megafilter.
- **Pool OHLCV** — `GET /onchain/networks/solana/pools/{pool}/ohlcv/day`
  gives the daily trading history used to decide whether a token was
  still trading on day 7 and day 30 of its life. For pools the index
  still returns, that history can include pools that have since stopped
  trading; it does not mean the index returns long-dead pools (see the
  caveat above).

Endpoints used only in earlier exploratory rounds (not by the locked
snapshot, and not called by `scripts/fetch_and_build.py`): pools by DEX
(`GET /networks/solana/dexes/{dex}/pools`, activity-ordered per-launchpad
lists) and new pools (`GET /networks/solana/new_pools`, the public tier's
only creation-time-ordered list, capped at 10 pages ≈ the last ~7 minutes
of network launches, so it cannot reach the 7–65 day cohorts). Those rounds
established that activity ordering inflates survival, which is why the
locked snapshot switched to megafilter creation-time sampling. The 223 old
(>65d) pools carried into the locked snapshot come from the round-3
snapshot; the 2 young (<7d) pools are megafilter pools at the cohort age
boundary, not carry-over.

Data is fetched once into a cached snapshot (`data/survival.json`) instead of
calling the API on every page view. Attribution: data by CoinGecko, shown
wherever the data appears.

## How Solana is used

The product is built entirely on Solana on-chain data served by the CoinGecko
API: Solana DEX pools, their creation timestamps, reserves and OHLCV history
(network id `solana`). No smart contract deployment is required for this
analytics product; the Solana integration is the on-chain data itself.

## Definitions

- **Alive at day h** — the pool still had daily OHLCV volume > 0 on or after
  day h of its life. The observation window grows with pool age (a
  20-day-old pool has had 13 days to record a trade after day 7; a pool
  aged 7 to under 9 days only a fraction of that), which is part of why
  rates must be read by age tier.
- **Cohorts** — 7-day cohort: pools created 7–21 days before the snapshot.
  30-day cohort: pools created 30–65 days before the snapshot. Six
  launchpads have a cohort in the locked snapshot; Boop.fun has 0 pools
  in either cohort window.
- **Ranking** — secondary view. Its order partly reflects each launchpad's
  sample age composition (median 7d-cohort age is shown) and Wilson 95%
  intervals overlap between neighbours. Rates and medians with cohort
  n < 10 are hidden as “n too small”.
- **Alive now (liquidity)** — current pool reserve ≥ the selected threshold,
  counted over the pools in this snapshot (still indexed, including older
  carry-over pools), shown as alive / sampled; it is not a share of all
  pools ever launched.

## License

MIT
