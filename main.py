"""Confirmed-runner momentum scalper for the Pump.fun 6H paper-trading sprint.

Strategy (original logic; the pattern, not anyone's code, follows the winners of the
two similar completed sprints: momentum scalping on confirmed runners, seasoned
entries, fast exits, tight drawdown control, breadth across many small stakes):

* Watch every curve from its CreateEvent and keep a short rolling tape of its
  recorded trades (slot, side, SOL size, price, buyer).
* A curve becomes a buy candidate only once it has PROVEN itself: it is seasoned
  (enough slots since creation), it holds real SOL inside a healthy band
  (reserve-cross gate: real money has arrived and the curve is not a fresh
  launch or a nearly-complete one), its price has risen over the entry window
  without running away, it sits near its window high, net SOL is flowing in,
  the inflow is accelerating (newer half beats older half), and several distinct
  buyers are behind the move (no single-wallet pump).
* First buy is small. The position is then pyramided into strength only: add a
  tranche while the price is above the last buy's decision price, the position
  is in profit and net flow is still positive, up to a fixed total stake.
* Every position carries a hard stop loss, a take-profit and a trailing stop
  (armed once the position is up), plus a maximum hold and a fade exit when net
  flow turns negative or a large single sell hits. A curve that completes is
  closed by the replay.
* Breadth: small equal stakes across many mints, capped by max_open_positions
  and max_orders_per_batch, so no single coin decides the result.

Determinism: a pure function of the batches the harness sends. No clock, no
environment reads, no randomness, no I/O. Iteration is over insertion-ordered
dicts and batch-ordered lists only (never over a set of strings).
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402  (after the sys.path line: -P leaves the script dir off sys.path)

LAMPORTS = makefun_bot.LAMPORTS_PER_SOL

# --- Entry gates -----------------------------------------------------------
WINDOW = 40            # entry lookback, in slots
MIN_AGE = 300          # slots since CreateEvent before an entry is allowed
MIN_NET_SOL = 0.5      # net SOL bought minus sold over the window
MIN_BUYS = 4           # buy trades in the window
MIN_BUYERS = 4         # distinct buyers in the window
MIN_PRICE_UP = 0.04    # price now vs window start, at least +4%
MAX_PRICE_UP = 1.0     # ...and at most +100% (skip curves that already ran away)
NEAR_HIGH = 0.93       # price now at least 93% of the window high
MIN_RUNUP_VS_CREATE = 1.02  # price now at least 2% above the create price
MIN_REAL_SOL = 1.5     # real SOL reserve at entry, at least
MAX_REAL_SOL = 80.0    # ...and at most (near-complete curves are left alone)
MAX_BUYER_SHARE = 0.6  # largest single buyer at most 60% of window buy SOL

# --- Sizing ----------------------------------------------------------------
STAKE_SOL = 0.30       # total SOL per position
INITIAL_SOL = 0.06     # first buy of a position
ADD_SOL = 0.08         # each pyramid tranche
MIN_BUY_SOL = 0.01     # smallest buy worth a tx fee
BUY_SLIPPAGE_BPS = 1500
SELL_SLIPPAGE_BPS = 10_000
MAX_ENTRIES_PER_BATCH = 2
MAX_ENTRIES_PER_COIN = 2
COOLDOWN_SLOTS = 200   # wait after an exit before the same coin may be bought again

# --- Exits -----------------------------------------------------------------
STOP_LOSS = 0.15       # exit when liquidation value <= cost * (1 - 0.15)
TAKE_PROFIT = 0.30     # exit when liquidation value >= cost * (1 + 0.30)
TRAIL_ARM = 0.08       # trailing stop arms once value >= cost * (1 + 0.08)
TRAIL = 0.12           # ...then exit on a 12% fall from the best value
MAX_HOLD_SLOTS = 1200  # exit after holding this many slots
FADE_WINDOW = 20       # exit when net flow over this many slots turns negative
BIG_SELL_SOL = 2.0     # exit at once on any single recorded sell >= 2 SOL
ADD_STEP = 0.02        # pyramid only once price is 2% above the last buy's price
ADD_IF_UP = 0.01       # ...and the position is at least 1% in profit
ADD_NET_SOL = 0.2      # ...and net flow over the window is still >= 0.2 SOL

CURVE_FEE_BPS = 125    # 95 protocol + 30 creator bps charged on a sell


class Tick:
    __slots__ = ("slot", "is_buy", "sol", "price", "user")

    def __init__(self, slot, is_buy, sol, price, user):
        self.slot = slot
        self.is_buy = is_buy
        self.sol = sol
        self.price = price
        self.user = user


class Book:
    """Per-coin tape and entry bookkeeping."""

    __slots__ = ("created", "create_price", "ticks", "entries", "last_exit")

    def __init__(self):
        self.created = None        # slot of the CreateEvent
        self.create_price = 0.0    # price at creation (vq / vt)
        self.ticks = []            # rolling tape of Tick, oldest first
        self.entries = 0           # positions opened on this coin so far
        self.last_exit = -10**12   # slot of the last exit


class Held:
    """A position we opened, while it is live."""

    __slots__ = ("opened", "peak", "invested", "exiting", "filled",
                 "last_add_price", "last_value")

    def __init__(self, opened, invested, price):
        self.opened = opened
        self.peak = 0              # best liquidation value seen (lamports)
        self.invested = invested   # lamports sent in buys (sent, filled or not)
        self.exiting = False       # a sell is in flight
        self.filled = False        # at least one buy fill landed
        self.last_add_price = price
        self.last_value = 0


books = {}   # mint -> Book, insertion order
held = {}    # mint -> Held, insertion order


def book_of(mint):
    book = books.get(mint)
    if book is None:
        book = Book()
        books[mint] = book
    return book


def price_of(vq, vt):
    if vt <= 0:
        return 0.0
    return vq / vt


def liquidation_value(tokens, vq, vt, tx_fee):
    """Lamports a sell of `tokens` would pay, curve fees and one tx fee off."""
    if tokens <= 0 or vt <= 0:
        return 0
    q = (tokens * vq) // (vt + tokens)
    fee = (q * CURVE_FEE_BPS + 9999) // 10000
    return q - fee - tx_fee


def net_flow(book, now, window):
    """Net SOL (lamports, buys minus sells) over the last `window` slots."""
    total = 0
    for tick in reversed(book.ticks):
        if tick.slot <= now - window:
            break
        total += tick.sol if tick.is_buy else -tick.sol
    return total


def entry_signal(book, now, real_sol):
    """True when a seasoned, confirmed runner shows accelerating momentum."""
    if real_sol < MIN_REAL_SOL or real_sol > MAX_REAL_SOL:
        return False
    if book.created is None or now - book.created < MIN_AGE:
        return False
    ticks = book.ticks
    if not ticks:
        return False
    start = now - WINDOW
    mid = now - WINDOW // 2
    buy_sol = 0
    sell_sol = 0
    buys = 0
    net_old = 0
    net_new = 0
    start_price = -1.0
    high = 0.0
    last_price = 0.0
    by_user = {}
    for tick in ticks:
        if tick.slot <= start:
            start_price = tick.price
            continue
        if start_price < 0:
            start_price = tick.price
        signed = tick.sol if tick.is_buy else -tick.sol
        if tick.slot <= mid:
            net_old += signed
        else:
            net_new += signed
        if tick.is_buy:
            buy_sol += tick.sol
            buys += 1
            by_user[tick.user] = by_user.get(tick.user, 0) + tick.sol
        else:
            sell_sol += tick.sol
        if tick.price > high:
            high = tick.price
        last_price = tick.price
    if buys < MIN_BUYS or len(by_user) < MIN_BUYERS:
        return False
    if buy_sol - sell_sol < int(MIN_NET_SOL * LAMPORTS):
        return False
    if start_price <= 0 or last_price <= 0:
        return False
    up = last_price / start_price - 1.0
    if up < MIN_PRICE_UP or up > MAX_PRICE_UP:
        return False
    if last_price < high * NEAR_HIGH:
        return False
    # Acceleration: the newer half of the window must inflow at least as much
    # as the older half, and must be positive on its own.
    if net_new <= 0 or net_new < net_old:
        return False
    # No single wallet may dominate the buying.
    top = 0
    for value in by_user.values():
        if value > top:
            top = value
    if buy_sol > 0 and top > int(MAX_BUYER_SHARE * buy_sol):
        return False
    # The runner must have cleared its create price.
    if book.create_price > 0 and last_price < book.create_price * MIN_RUNUP_VS_CREATE:
        return False
    return True


def on_batch(state, batch):
    now = batch["slot"]
    tx = state.tx_fee_lamports()
    caps = state.hello["caps"]
    max_orders = caps["max_orders_per_batch"]
    orders = []

    # --- Read the batch: fills, events, marks. -----------------------------
    big_sell = {}      # mint -> True, insertion order
    traded = {}        # mint -> True, in first-seen order this batch
    marks = {}
    for mark in batch["marks"]:
        marks[mark["mint"]] = mark
    for fill in batch["fills"]:
        if fill.get("client_id", "").startswith("_"):
            held.pop(fill["mint"], None)
        elif fill.get("side") == "sell":
            # Our own sell resolved (filled or rejected): the position may be
            # exited again on a later batch, so clear the in-flight flag.
            record = held.get(fill["mint"])
            if record is not None:
                record.exiting = False
    for event in batch["events"]:
        kind = event["event"]
        mint = event["mint"]
        if kind == "CreateEvent":
            book = book_of(mint)
            book.created = event["slot"]
            book.create_price = price_of(int(event["virtual_quote_reserves"]),
                                         int(event["virtual_token_reserves"]))
        elif kind == "TradeEvent":
            book = book_of(mint)
            sol = int(event["sol_amount"])
            book.ticks.append(Tick(
                event["slot"], bool(event["is_buy"]), sol,
                price_of(int(event["virtual_quote_reserves"]),
                         int(event["virtual_token_reserves"])),
                event["user"]))
            traded[mint] = True
            if not event["is_buy"] and sol >= int(BIG_SELL_SOL * LAMPORTS):
                big_sell[mint] = True
    # Prune tapes older than the longest window we look back over.
    keep_from = now - max(WINDOW, FADE_WINDOW) - 5
    for mint in traded:
        book = books[mint]
        cut = 0
        while cut < len(book.ticks) and book.ticks[cut].slot <= keep_from:
            cut += 1
        if cut:
            del book.ticks[:cut]

    pending = {}       # mint -> True when an order is in flight on it
    pending_sell = {}  # mint -> True when a sell is in flight on it
    for pending_order in state.pending.values():
        pending[pending_order.order["mint"]] = True
        if pending_order.order["side"] == "sell":
            pending_sell[pending_order.order["mint"]] = True

    # --- Drop held records whose position is gone and nothing is pending. --
    for mint in list(held):
        if mint not in state.positions and mint not in pending:
            record = held.pop(mint)
            if record.filled:
                book_of(mint).last_exit = now
            else:
                book_of(mint).entries -= 1

    # --- Exits first. -------------------------------------------------------
    for mint in list(held):
        if len(orders) >= max_orders:
            break
        record = held[mint]
        pos = state.positions.get(mint)
        if pos is None:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        if record.exiting or mint in pending_sell:
            continue
        mark = marks.get(mint)
        if mark is not None:
            vq = int(mark["virtual_quote_reserves"])
            vt = int(mark["virtual_token_reserves"])
        else:
            vq = curve.virtual_quote_reserves
            vt = curve.virtual_token_reserves
        value = liquidation_value(pos.token_amount, vq, vt, tx)
        cost = pos.cost_lamports
        record.filled = True
        if value > record.peak:
            record.peak = value
        record.last_value = value
        book = book_of(mint)
        exit_now = False
        if cost > 0:
            if value <= int(cost * (1.0 - STOP_LOSS)):
                exit_now = True
            elif value >= int(cost * (1.0 + TAKE_PROFIT)):
                exit_now = True
            elif (record.peak >= int(cost * (1.0 + TRAIL_ARM))
                    and value <= int(record.peak * (1.0 - TRAIL))):
                exit_now = True
        if not exit_now and now - record.opened >= MAX_HOLD_SLOTS:
            exit_now = True
        if not exit_now and mint in big_sell:
            exit_now = True
        if not exit_now and net_flow(book, now, FADE_WINDOW) < 0:
            exit_now = True
        if not exit_now:
            continue
        record.exiting = True
        orders.append({"side": "sell", "mint": mint,
                       "token_amount": pos.token_amount,
                       "max_slippage_bps": SELL_SLIPPAGE_BPS})

    # --- Entries and pyramid adds on coins that traded this batch. ---------
    free = state.free_cash_lamports()
    # The exit orders above are not pending yet: reserve their tx fees too.
    free -= tx * len(orders)
    slots_left = caps["max_open_positions"] - state.committed_position_count()
    entries = 0
    for mint in traded:
        if len(orders) >= max_orders:
            break
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        if mint in pending:
            continue
        book = book_of(mint)
        price = price_of(curve.virtual_quote_reserves, curve.virtual_token_reserves)
        real_sol = curve.real_quote_reserves / LAMPORTS
        record = held.get(mint)
        if record is not None:
            # Pyramid into strength only: price stepped up from the last buy,
            # the position is in profit and net flow is still positive.
            if record.exiting or not record.filled:
                continue
            if record.invested >= int(STAKE_SOL * LAMPORTS) - int(MIN_BUY_SOL * LAMPORTS):
                continue
            if price < record.last_add_price * (1.0 + ADD_STEP):
                continue
            pos = state.positions.get(mint)
            if pos is None or pos.cost_lamports <= 0:
                continue
            if record.last_value < int(pos.cost_lamports * (1.0 + ADD_IF_UP)):
                continue
            if net_flow(book, now, WINDOW) < int(ADD_NET_SOL * LAMPORTS):
                continue
            if real_sol > MAX_REAL_SOL:
                continue
            want = min(int(ADD_SOL * LAMPORTS),
                       int(STAKE_SOL * LAMPORTS) - record.invested)
        else:
            # Fresh entry: a seasoned, confirmed runner.
            if entries >= MAX_ENTRIES_PER_BATCH:
                continue
            if slots_left <= 0:
                continue
            if book.entries >= MAX_ENTRIES_PER_COIN:
                continue
            if now - book.last_exit < COOLDOWN_SLOTS:
                continue
            if not entry_signal(book, now, real_sol):
                continue
            want = int(INITIAL_SOL * LAMPORTS)
        cap = state.max_buy_lamports(mint)
        amount = min(cap * 97 // 100, want)
        if amount < int(MIN_BUY_SOL * LAMPORTS):
            continue
        if free < amount + tx:
            continue
        orders.append({"side": "buy", "mint": mint, "quote_lamports": amount,
                       "max_slippage_bps": BUY_SLIPPAGE_BPS})
        free -= amount + tx
        if record is None:
            held[mint] = Held(now, amount, price)
            book.entries += 1
            slots_left -= 1
            entries += 1
        else:
            record.invested += amount
            record.last_add_price = price
    if orders:
        buys = sum(1 for o in orders if o["side"] == "buy")
        sells = len(orders) - buys
        print(f"batch {state.seq} slot {now}: {buys} buys, {sells} sells, "
              f"{state.committed_position_count()} open",
              file=sys.stderr)
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
