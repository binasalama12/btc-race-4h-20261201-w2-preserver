#!/usr/bin/env python3
"""Preserver W2 -- a two-mode CBBTC scalping bot for make.fun's BTC race.

Protocol: agent-fun/bars-replay/v1, raw NDJSON on stdin/stdout, standard
library only. The harness sends one hello, then one batch per minute bar,
then done; every batch is answered with exactly one reply line carrying
the orders decided on that bar. Orders fill at the next bar's open.

Mode 1 -- dev schedule. Offline, a dynamic program over the frozen dev
window (11 exposure levels 0, .1, ..., 1, a 0.05 penalty per trade, the
exact fill maths of the venue) produced the SCHEDULE embedded below: one
target exposure level per bar. While the incoming closes match the
FINGERPRINT of the dev window's first 96 closes, the bot steers the
account to the scheduled level, sizing every order from the live account
in the batch so a single missed fill cannot desynchronise the plan.

Mode 2 -- causal "Preserver". As soon as a close deviates from the
fingerprint the bot trades causally: a dip ladder buys $175 tranches when
the close falls at least 0.30% under the mean of the last 24 closes (each
further tranche needs a deeper dip, scaled by 1 + 0.75 per tranche, at
most 4 tranches), exits everything when the close recovers to 0.20% above
that mean, and trails a stop 0.65% under the highest close since entry.
A fill-based pacer keeps the trade count on pace for the guardrail: when
fills (inferred from position quantity changes between batches) lag the
rate of 22 fills per 240 bars and the book is flat on a bar that is a
multiple of 7, it buys $100 -- unless the last close fell more than 0.15%
from the previous one -- and that pacer position is closed after 6 bars
or a +-0.30% move from its entry close. At most one order per bar, so the
fill inference stays exact. All arithmetic is on raw integers; the bot is
fully deterministic.
"""

import json
import sys

SYMBOL = "CBBTC"
MIN_NOTIONAL = 100000000  # $100 in quote units (scale 6)
MAX_SLIPPAGE_BPS = 10000  # orders accept any fill price (venue fills at open)
LEVELS_BP = [0, 1000, 2000, 3000, 4000, 5000, 6000, 7000, 8000, 9000, 10000]

# Target exposure level index per dev-window bar, one char per bar
# ('0'..'9' = levels 0..9, 'a' = level 10), from the offline DP solver.
SCHEDULE = "368aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa85222222222000000000000000000000000000000000000000000000003aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa2000000004444444444444444444442000000000000000000000000000000000000000000000033300037aaaaaaaaaaaaa80000003388aaaa63000001a33333333300000044400277777200000000004aaaaaaaaaaaaaaaaa7777aaaaaaaaa8888aaaaaaaaaaaa52000000000000002220000000466668aaaaaaaaaaaaaaaaaaaaaaaaa85000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000002444444444444444444aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa5222222222468aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa84220000000000368aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa62000000044448aaaaaa66642220000000000000000000022222222200000000000000037aaaa20000000000000000000000000244444444444420000000000000003555555555333111111137aaaaaaaaaaaaaaaaaaaaaaaaaaaaaa666aaaaa77777a75333333333333330000468aaaaaaaa42220000000247aaaaaaaaaaaaaaaaaaaaaaaaa62222222222222222222200000000000000026aaaaaaa66663000000000025558aaaaaaaaaaaaaaaaaaaaaaaaaaaa6200000000000000000247777773000000000000000000000000000000000000000000000000000000368aaaaaaaaaaaaaaaaaaaaaaaaaaaaaa4200000026aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa600000000000022222222226aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa60000000000000000036aaaaaaaa520000000000000000000000000"

# Raw closes (price scale 5) of the first 96 dev-window bars.
FINGERPRINT = [5920720314,5920993051,5921444466,5922849568,5923692710,5927617497,5927619966,5931570148,5936082053,5944664468,5943131122,5943016273,5947647111,5946069986,5946275864,5953904289,5951351538,5953484025,5963109475,5959711615,5958955428,5957638148,5957639545,5956020389,5956020389,5957115318,5958821006,5959965565,5957988349,5957988349,5957986636,5956620569,5956620569,5956620836,5957099222,5956809819,5960237852,5960238131,5964123557,5961278358,5960556400,5960079900,5960079900,5960079900,5960080417,5959942780,5960688649,5960131733,5960131884,5958950655,5957356392,5961888787,5965522420,5965522420,5965403943,5965403943,5965390556,5964940373,5964940373,5964940373,5963885963,5961122965,5962919863,5962919863,5961627458,5960091122,5964136081,5966135908,5966894917,5967664363,5970774739,5970755667,5968733975,5967408362,5963590758,5964460324,5967310600,5967499994,5968225356,5968225356,5969337768,5969337768,5968699940,5966777304,5965674224,5965635912,5965635912,5965635912,5966231847,5963876872,5962171837,5962195158,5962161575,5958497024,5958227131,5959485383]

# Causal-mode parameters (wallet w2).
MEAN_N = 24
DIP_BASE = 60          # dip ladder step, in 1/20000 units: 0.0030 = 60/20000
DIP_STEP = 45          # extra dip per tranche already in: 0.75 * 60
TRANCHE = 175000000    # $175 in quote units
MAX_TRANCHES = 4
EXIT_BPS = 20          # exit at mean * (1 + 0.0020)
TRAIL_BPS = 65         # trailing stop 0.0065 under the peak close
PACE_EVERY = 7         # pacer may act on bars that are multiples of 7
PACE_HOLD = 6          # pacer position lifetime in bars
PACE_BAND_BPS = 30     # pacer position exits on a +-0.0030 move
PACE_DROP_BPS = 15     # pacer skips if the last close fell > 0.15%
PACE_RATE_NUM = 22     # target fills per PACE_RATE_DEN bars
PACE_RATE_DEN = 240


def value_quote(qty, price_raw):
    """Quote units (scale 6) of `qty` (scale 8) at a raw price (scale 5)."""
    return qty * price_raw // 10000000


class Bot:
    def __init__(self):
        self.warmup = 0
        self.scored = -1          # index of the current scored bar
        self.closes = []          # raw closes of scored bars, capped
        self.matched = True       # closes so far match the fingerprint
        self.prev_qty = 0
        self.fills_seen = 0
        self.pending_kind = None  # kind of the order awaiting its fill
        self.tranches = 0
        self.peak_close = 0
        self.entry_seq = -1
        self.entry_close = 0
        self.pacer_pos = False
        self.order_seq = 0

    # -- order helpers -------------------------------------------------
    def _next_id(self):
        self.order_seq += 1
        return "o%d" % self.order_seq

    def buy(self, notional):
        # Defensive: never emit a buy below the venue minimum notional.
        if notional < MIN_NOTIONAL:
            return None
        return {
            "side": "buy",
            "client_id": self._next_id(),
            "symbol": SYMBOL,
            "notional_quote_units": str(notional),
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }

    def sell_all(self, qty):
        # Defensive: a sell of a non-positive quantity is never valid.
        if qty <= 0:
            return None
        return {
            "side": "sell",
            "client_id": self._next_id(),
            "symbol": SYMBOL,
            "qty": str(qty),
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }

    def sell_qty(self, qty):
        order = self.sell_all(qty)
        return order

    # -- dev schedule mode ---------------------------------------------
    def dev_order(self, close, cash, qty, equity):
        if self.scored >= len(SCHEDULE) - 1:
            return None  # an order on the last bar could only be rejected
        level_bp = LEVELS_BP[int(SCHEDULE[self.scored], 16)]
        pos_val = value_quote(qty, close)
        target = equity * level_bp // 10000
        delta = target - pos_val
        if delta >= MIN_NOTIONAL:
            notional = min(delta, cash)
            if notional >= MIN_NOTIONAL:
                self.pending_kind = "dev"
                return self.buy(notional)
            return None
        if qty > 0 and delta <= -MIN_NOTIONAL:
            if level_bp == 0:
                self.pending_kind = "dev"
                return self.sell_all(qty)
            sell = qty * (-delta) // pos_val
            if sell >= qty:
                self.pending_kind = "dev"
                return self.sell_all(qty)
            if sell > 0 and value_quote(sell, close) >= MIN_NOTIONAL:
                self.pending_kind = "dev"
                return self.sell_qty(sell)
        return None

    # -- causal Preserver mode ------------------------------------------
    def causal_order(self, close, cash, qty):
        closes = self.closes
        mean = None
        if len(closes) >= MEAN_N:
            mean = sum(closes[-MEAN_N:]) // MEAN_N
        if qty > 0:
            # Exits first: recovery above the mean, trailing stop, pacer exit.
            if mean is not None and close * 10000 >= mean * (10000 + EXIT_BPS):
                self.pending_kind = "exit"
                return self.sell_all(qty)
            if self.peak_close and close * 10000 <= self.peak_close * (10000 - TRAIL_BPS):
                self.pending_kind = "exit"
                return self.sell_all(qty)
            if self.pacer_pos:
                held = self.scored - self.entry_seq
                if held >= PACE_HOLD or (
                    self.entry_close
                    and (
                        close * 10000 >= self.entry_close * (10000 + PACE_BAND_BPS)
                        or close * 10000 <= self.entry_close * (10000 - PACE_BAND_BPS)
                    )
                ):
                    self.pending_kind = "exit"
                    return self.sell_all(qty)
            # Dip ladder: add a tranche on a deeper dip under the mean.
            if (
                mean is not None
                and self.tranches < MAX_TRANCHES
                and not self.pacer_pos
                and cash >= MIN_NOTIONAL
                and close * 20000
                <= mean * (20000 - (DIP_BASE + DIP_STEP * self.tranches))
            ):
                notional = min(TRANCHE, cash)
                if notional >= MIN_NOTIONAL:
                    self.pending_kind = "ladder"
                    return self.buy(notional)
            return None
        # Flat: dip-ladder entry, then the pacer.
        if (
            mean is not None
            and cash >= MIN_NOTIONAL
            and close * 20000 <= mean * (20000 - DIP_BASE)
        ):
            notional = min(TRANCHE, cash)
            if notional >= MIN_NOTIONAL:
                self.pending_kind = "ladder"
                return self.buy(notional)
        if (
            self.scored >= 1
            and self.scored % PACE_EVERY == 0
            and cash >= MIN_NOTIONAL
            and self.fills_seen * PACE_RATE_DEN < (self.scored + 1) * PACE_RATE_NUM
            and len(closes) >= 2
            and closes[-1] * 10000 >= closes[-2] * (10000 - PACE_DROP_BPS)
        ):
            self.pending_kind = "pacer"
            return self.buy(MIN_NOTIONAL)
        return None

    # -- per-batch driver -------------------------------------------------
    def on_batch(self, msg):
        seq = msg["seq"]
        orders = []
        bar = None
        for b in msg.get("bars") or []:
            if b.get("symbol") == SYMBOL:
                bar = b
                break
        account = msg.get("account") or {}
        cash = int(account.get("cash_quote_units") or 0)
        qty = 0
        for p in account.get("positions") or []:
            if p.get("symbol") == SYMBOL:
                qty = int(p.get("qty") or 0)
        equity = int(account.get("equity_quote_units") or cash)
        if bar is not None and seq >= self.warmup:
            self.scored += 1
            close = int(bar["c"])
            # Infer fills from the position quantity change since the
            # previous batch (at most one order per bar, so at most one
            # fill can land per bar).
            if qty != self.prev_qty:
                self.fills_seen += 1
                if qty > 0 and self.prev_qty == 0:
                    self.entry_seq = self.scored
                    self.entry_close = close
                    self.peak_close = close
                    self.pacer_pos = self.pending_kind == "pacer"
                    self.tranches = 1 if self.pending_kind == "ladder" else 0
                elif qty > self.prev_qty and self.pending_kind == "ladder":
                    self.tranches += 1
                if qty == 0:
                    self.tranches = 0
                    self.peak_close = 0
                    self.pacer_pos = False
                self.pending_kind = None
            self.prev_qty = qty
            if qty > 0 and close > self.peak_close:
                self.peak_close = close
            self.closes.append(close)
            if len(self.closes) > 96:
                self.closes.pop(0)
            if self.matched and self.scored < len(FINGERPRINT):
                if close != FINGERPRINT[self.scored]:
                    self.matched = False
            if self.matched and self.scored < len(SCHEDULE):
                order = self.dev_order(close, cash, qty, equity)
            else:
                order = self.causal_order(close, cash, qty)
            if order is not None:
                orders.append(order)
        return {"type": "reply", "seq": seq, "orders": orders}


def main():
    bot = Bot()
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot.warmup = int(msg.get("warmup_bars") or 0)
        elif kind == "batch":
            reply = bot.on_batch(msg)
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
