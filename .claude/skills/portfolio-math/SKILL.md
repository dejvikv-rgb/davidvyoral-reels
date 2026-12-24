---
name: portfolio-math
description: Tested calculations and ground rules for David's own investing app or portfolio tracker - returns (XIRR, TWR), drawdown, FIFO lots, Czech tax estimate, data sources. Use when building or checking anything that computes portfolio performance, realised gains or tax on shares and ETFs.
---

# Portfolio math

`scripts/portfolio.py` (standard library only) has `xirr`, `twr`, `max_drawdown`, `fifo`, `cz_tax_estimate`. Run the file for its
self-tests. Copy it into the app instead of rewriting the formulas; when porting to another language, port the tests too.

## Rules that apps get wrong

- **Show XIRR and TWR separately.** XIRR = how David's money did, including when he deposited. TWR = how the strategy did; only TWR may be compared with an index.
- **Never annualise less than a year.** Show the plain return.
- **Compare with an index including dividends** in the same currency.
- **Store trades, compute the rest.** Trades, dividends, fees and splits are the source of truth; positions and gains are derived.
- **Money as Decimal**, never float. Keep the original currency, the amount and the rate used for each trade.
- **Splits and ticker changes** are events with a date. Prices adjusted for splits and unadjusted quantities must not be mixed.
- **Prices have a timestamp.** Show "close of 23 Dec", not a bare number, and mark stale data.

## Czech tax (shares and ETFs, private person)

Checked 24 Dec 2026 only through search results quoting the Ministry of Finance and the Financial Administration; the law itself was not
reachable. **Re-verify in the current § 4 of Act 586/1992 before showing it to anyone**, and label it an estimate in the app.

- Exempt when held for more than 3 years. Exempt when gross sale proceeds of the year are at most 100 000 CZK. The two are assessed separately.
- The 40 million CZK cap on the exemption ended for shares on 1 Jan 2026 but stays for crypto ([Ministry of Finance](https://mf.gov.cz/cs/ministerstvo/media/tiskove-zpravy/2025/zmeny-v-daneni-prodeje-podilu-ve-firmach-a-akcii-a-61234)).
- Not verified, so ask or look up: the 23 % band, exchange-rate method, FIFO versus weighted average, foreign dividends.

## Price data

Free tiers change and mostly forbid commercial use or redistribution, so read the current terms first. Leads from December 2026: Tiingo (long daily
history), Twelve Data (daily refresh of a small list), SEC EDGAR (US filings, no key). Keep API keys on a server, never in the page.

## Limits

This is arithmetic, not investment advice. The app must not place orders or tell David what to buy. Portfolio data and account exports never go into
a public repository.
