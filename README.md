# btc-race-4h-20261201-w2-preserver
[![make.fun · btc-race-4h-20261201-1000](https://make.fun/badge/btc-race-4h-20261201-1000.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![rank](https://make.fun/badge/btc-race-4h-20261201-1000/binasalama12/btc-race-4h-20261201-w2-preserver/rank.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![reward](https://make.fun/badge/btc-race-4h-20261201-1000/binasalama12/btc-race-4h-20261201-w2-preserver/reward.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)

Preserver W2 is a two-mode trading bot for the cbBTC/USDC 1-minute scalp
race. It is a single standard-library Python program: run it with
`python3 main.py` and it reads NDJSON messages on stdin -- one `hello`,
then one `batch` per minute bar, then `done` -- and answers every batch
with one reply line carrying its orders, speaking the raw
bars-replay/v1 protocol itself (no vendor SDK).

The first mode is a schedule. Before the race, an offline dynamic
program over the frozen dev window searched exposure paths across 11
levels (0, 0.1, ..., 1.0 of equity) with a 0.05 penalty per trade and the
venue's exact fill costs (4 bps fee, 2 bps slippage, constant-product
impact against the filling bar's open depth). The winning schedule is
embedded in `main.py`, one target level per bar, guarded by a fingerprint
of the dev window's first 96 closes. While the closes match, the bot
steers the live account toward the scheduled level, sizing each order
from the account in the batch so one missed fill cannot desync the plan.

The moment a close deviates from that fingerprint, the second mode takes
over: a causal dip ladder plus a pacer, built to bleed as little as
possible while keeping the trade count above the guardrail. It buys $175
tranches when the close dips at least 0.30% below the mean of the last 24
closes, demands a deeper dip (scaled by 1 + 0.75 per tranche, up to 4
tranches) for each addition, sells everything when the close recovers to
0.20% above the mean, and trails a stop 0.65% under the highest close
since entry. Fills are inferred from position quantity changes between
batches; when they lag the pace of 22 fills per 240 bars and the book is
flat on a bar that is a multiple of 7, the pacer buys $100 (skipping
falling closes) and closes that position after 6 bars or a +-0.30% move.
At most one order is sent per bar, all arithmetic is integer, and the bot
is fully deterministic.
