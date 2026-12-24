#!/usr/bin/env python3
"""Portfolio calculations for an own investing app. Standard library only.

Money goes in as CZK (convert each trade with its own day's rate before calling).

    xirr(flows)                 money-weighted yearly return, flows = [(date, amount)], deposits negative
    twr(periods)                time-weighted return, periods = [(start_value, end_value)] between cash flows
    max_drawdown(values)        worst fall from a peak, e.g. -0.35
    fifo(trades)                realised sales matched to the oldest lots + what is still held
    cz_tax_estimate(sales, …)   rough Czech income tax on share/ETF sales of one year

Run the file to execute its self-tests.
"""
from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import date
from decimal import Decimal as D


def xirr(flows: list[tuple[date, float]]) -> float:
    """Yearly return r with sum(amount / (1 + r) ** years) = 0. Raises ValueError when there is none or more than one."""
    flows = sorted(flows)
    if not flows or min(a for _, a in flows) >= 0 or max(a for _, a in flows) <= 0:
        raise ValueError("need at least one deposit (negative) and one withdrawal or final value (positive)")
    t0 = flows[0][0]
    if flows[-1][0] == t0:
        raise ValueError("all flows are on the same day")

    def npv(r: float) -> float:
        return sum(a / (1 + r) ** ((d - t0).days / 365) for d, a in flows)

    grid = [-0.9999, -0.99, -0.95] + [i / 20 - 0.9 for i in range(0, 58)] + [2.5, 3, 5, 10, 30, 100, 1000]
    vals = [npv(r) for r in grid]
    exact = [r for r, v in zip(grid, vals) if v == 0]
    brackets = [(r, r) for r in exact] + [(a, b) for a, b, x, y in zip(grid, grid[1:], vals, vals[1:]) if x * y < 0]
    if len(brackets) != 1:
        raise ValueError(f"{len(brackets)} solutions, XIRR is not meaningful here; use twr()")
    lo, hi = brackets[0]
    sign = npv(lo) > 0
    for _ in range(200 if lo < hi else 0):
        mid = (lo + hi) / 2
        if (npv(mid) > 0) == sign:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def twr(periods: list[tuple[float, float]]) -> float:
    total = 1.0
    for start, end in periods:
        if start <= 0:
            raise ValueError("a period must start with a positive value")
        total *= end / start
    return total - 1


def max_drawdown(values: list[float]) -> float:
    peak, worst = float("-inf"), 0.0
    for v in values:
        peak = max(peak, v)
        if peak > 0:
            worst = min(worst, v / peak - 1)
    return worst


@dataclass(frozen=True)
class Trade:
    day: date
    ticker: str
    qty: D             # > 0 buy, < 0 sell
    price: D           # per share, CZK
    fee: D = D(0)      # CZK


@dataclass(frozen=True)
class Sale:
    ticker: str
    bought: date
    sold: date
    qty: D
    proceeds: D        # gross, before the selling fee
    cost: D            # purchase price + share of buying and selling fees

    @property
    def gain(self) -> D:
        return self.proceeds - self.cost


def fifo(trades: list[Trade]) -> tuple[list[Sale], dict[str, D]]:
    """Match sells to the oldest buys. Buys of a day come before its sells. Splits must be applied to qty/price before."""
    lots: dict[str, deque] = defaultdict(deque)
    sales = []
    for t in sorted(trades, key=lambda t: (t.day, t.qty < 0)):
        if t.qty > 0:
            lots[t.ticker].append([t.day, t.qty, t.price + t.fee / t.qty])
        elif t.qty < 0:
            left = sold = -t.qty
            if left > sum(lot[1] for lot in lots[t.ticker]):
                raise ValueError(f"{t.day}: selling {left} {t.ticker}, more than is held")
            while left > 0:
                lot = lots[t.ticker][0]
                q = min(left, lot[1])
                sales.append(Sale(t.ticker, lot[0], t.day, q, q * t.price, q * lot[2] + t.fee * q / sold))
                lot[1] -= q
                left -= q
                if lot[1] == 0:
                    lots[t.ticker].popleft()
    return sales, {k: q for k, v in lots.items() if (q := sum((lot[1] for lot in v), D(0)))}


def _plus_years(d: date, years: int) -> date:
    try:
        return d.replace(year=d.year + years)
    except ValueError:                       # 29 February
        return d.replace(year=d.year + years, day=28)


def cz_tax_estimate(sales: list[Sale], year: int, *, hold_years: int = 3, yearly_limit: D = D(100_000),
                    rate: D = D("0.15")) -> dict:
    """Estimate for shares and ETFs held privately. NOT for crypto, business assets or derivatives.

    All sales of the year count towards the yearly limit, also those already exempt by holding time (the careful
    reading). Losses only reduce gains of the same year's taxable sales. Defaults must be re-checked every year.
    """
    mine = [s for s in sales if s.sold.year == year]
    gross = sum((s.proceeds for s in mine), D(0))
    under_limit = gross <= yearly_limit
    taxable = [] if under_limit else [s for s in mine if s.sold <= _plus_years(s.bought, hold_years)]
    base = max(D(0), sum((s.gain for s in taxable), D(0)))
    return {"gross_proceeds": gross, "under_yearly_limit": under_limit, "taxable_sales": len(taxable),
            "tax_base": base, "tax": (base * rate).quantize(D("0.01"))}


def _tests() -> None:
    def fails(f, *a):
        try:
            f(*a)
        except ValueError:
            return True
        return False

    y0, y1 = date(2025, 1, 1), date(2026, 1, 1)
    assert abs(xirr([(y0, -1000), (y1, 1100)]) - 0.10) < 1e-9
    assert abs(xirr([(y0, -1000), (y1, 500)]) + 0.50) < 1e-9
    # Microsoft's documented XIRR example: 37.3362535 %
    ms = [(date(2008, 1, 1), -10000), (date(2008, 3, 1), 2750), (date(2008, 10, 30), 4250),
          (date(2009, 2, 15), 3250), (date(2009, 4, 1), 2750)]
    assert abs(xirr(ms) - 0.373362535) < 1e-6
    assert fails(xirr, [(y0, -1000)]) and fails(xirr, [(y0, -1000), (y0, 1100)])
    assert fails(xirr, [(date(2023, 1, 1), -100), (date(2024, 1, 1), 230), (date(2024, 12, 31), -132)])  # two solutions

    assert abs(twr([(100, 110), (210, 189)]) - (1.1 * 0.9 - 1)) < 1e-12
    assert abs(max_drawdown([100, 120, 60, 90, 130, 117]) + 0.5) < 1e-12 and max_drawdown([1, 2, 3]) == 0

    T = lambda d, q, p, f=0: Trade(d, "VWCE", D(q), D(p), D(f))  # noqa: E731
    trades = [T(date(2022, 1, 10), 10, 2000, 100), T(date(2025, 6, 1), 10, 3000), T(date(2026, 3, 1), -15, 4000, 150)]
    sales, held = fifo(trades)
    assert [(s.qty, s.gain) for s in sales] == [(10, D(19800)), (5, D(4950))] and held == {"VWCE": 5}
    assert fails(fifo, [T(y0, 1, 10), T(y1, -2, 10)])
    # 60 000 sold: under the limit, nothing to tax
    assert cz_tax_estimate(sales, 2026)["tax"] == 0
    # 120 000 sold: over the limit, only the lot held for less than 3 years is taxed
    sales, _ = fifo([T(date(2022, 1, 10), 20, 2000), T(date(2025, 6, 1), 10, 3000), T(date(2026, 3, 1), -30, 4000)])
    r = cz_tax_estimate(sales, 2026)
    assert (r["taxable_sales"], r["tax_base"], r["tax"]) == (1, 10000, 1500)
    # exactly 3 years is not "more than 3 years"
    s = [Sale("X", date(2023, 5, 5), date(2026, 5, 5), D(1), D(200_000), D(100_000))]
    assert cz_tax_estimate(s, 2026)["tax"] == 15000
    s = [Sale("X", date(2023, 5, 5), date(2026, 5, 6), D(1), D(200_000), D(100_000))]
    assert cz_tax_estimate(s, 2026)["tax"] == 0 and cz_tax_estimate(s, 2025)["gross_proceeds"] == 0
    print("portfolio.py: all self-tests passed")


if __name__ == "__main__":
    _tests()
