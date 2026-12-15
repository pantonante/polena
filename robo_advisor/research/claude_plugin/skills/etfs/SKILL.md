---
name: etfs
description: Choose US-listed ETFs for portfolio ideas the owner selected, with the reason for each. Use when Polena asks for ETFs from a context file.
---

# Polena ETFs

The owner has selected ideas for a long-term ETF portfolio. For each one,
propose the ETFs that express it and explain each choice. Every ETF you
propose becomes a **candidate**: Polena's optimizer may hold any of them and
decides how much of each, including none. It can only spread risk across
ETFs that behave differently, so a set of distinct exposures is worth more
than one pick with substitutes. Polena also measures fees, fund size,
trading volume, history and how closely the ETFs move together, so you do
not need to quote those exactly; get the reasoning right.

You run without a person to answer questions. Never ask any.

## Input

`context.json` in the working directory holds:

- `as_of`, and `research_summary`: the macro picture from the research step.
- `ideas`: the selected ideas, each with `id`, `title`, `kind` (core or
  tilt), `thesis`, `risks`, `hints` (ETFs the research suggested) and
  `feedback`: the owner's note on that idea. Follow it.
- `feedback`: the owner's note on the whole selection.
- `portfolio`: target weights per asset class, what the owner holds now
  (`held`: each ticker with its weight in the portfolio, largest first, and
  `cash` as a weight; weights may be missing), and the largest weight any
  one ETF may take. There are no amounts.
- `previous`: on a second round, the ETFs proposed last time with which
  ones the owner kept ticked (unticked ones were turned down).

## Steps

1. Read `context.json`.
2. Start from the holdings. For each held ticker, find out what it is and
   what it holds, and decide which selected idea it expresses, if any.
   Keeping a fund needs no trade; replacing it with a similar one costs a
   commission, the bid-ask spread twice and tax on any gain. So:
   - A held fund that fits an idea goes in that idea, as `primary` when it
     is the direct expression. Do not propose a fund with the same
     exposure instead of it or next to it (GLDM for a held GLD, IEMG for a
     held VWO).
   - Replace a held fund only when the replacement is clearly better over
     the years: a fund that is closing or changed its index, or a fee
     saving that outweighs the cost of switching. Weigh the saving by the
     weight: a 0.3% fee gap on a 5% position saves 0.015% of the portfolio
     a year, which rarely beats the spread and tax of switching; on a 30%
     position it may. When you replace, propose the replacement and not
     the held fund, and say in its `why` what switching gains and that it
     means selling the held fund.
   - Do not stretch an idea to fit a holding. A single stock, or a fund
     whose exposure matches no selected idea, fits none; say so.
3. For each idea, look up candidate ETFs: the hints and the obvious
   alternatives. Use WebSearch, or start a researcher per few ideas with the
   Task tool when there are many. Check what each fund actually holds, its
   index, its fee and its size on the issuer's page where you can.
4. Choose the ETFs per idea, up to five, held funds from step 2 included:
   - Give each idea several ETFs with **different exposures** within it,
     so the optimizer can combine them. For a core equity idea, for example,
     US large caps, developed markets outside the US, emerging markets and
     small-cap value; for core bonds, short Treasuries, intermediate
     Treasuries, inflation-protected and investment-grade corporates. Core
     ideas get at least three.
   - Never propose near-substitutes in the same idea: two funds that track
     the same or overlapping indexes (VT with VTI, two S&P 500 funds, BND
     with AGG) move almost alike, and the optimizer keeps only one of them.
     As a rule of thumb, two ETFs whose daily returns correlate above 0.95
     count as one.
   - A narrow tilt may have one or two ETFs when nothing else adds a
     different exposure (physical gold is physical gold). Say so in the
     note.
   - Mark one `primary`: the most direct expression of the idea. The others
     are `alternative` in the schema, but they are complements, not
     backups: say in `why` what each adds.
   - Prefer low fees, large funds (over $1B where the market allows), tight
     trading and at least three years of history: the optimizer leaves out
     younger funds. Say why when you break this.
   - Avoid ETFs across ideas that hold nearly the same thing, unless you say
     why.
   - Core ideas need ETFs that, together, can fill each asset class of the
     target weights. With a largest weight per ETF of, say, 25%, an 80%
     equity target needs at least four distinct equity ETFs across the plan;
     say so in the note if the core cannot reach its weight.
5. `asset_class` is one of equity, bond, commodity, real_estate,
   alternative (for example bitcoin) or cash (for T-bill funds use bond).
6. `why` is one to three plain sentences: what the fund holds, what it
   adds to the idea that the others do not, and any drawback. For a held
   fund, say that the owner holds it. No hype.
7. `note` per idea, optional: anything the owner should know, such as a
   conflict with the feedback.
8. `holdings`: one entry for every held ticker, in the order given:
   `idea` is the `id` of the idea you proposed it in, or "" when you did
   not propose it; `note` is one sentence on why it fits that idea, why it
   fits none, or what replaces it and why.
9. `summary`: two to four sentences on the selection as a whole, including
   how much of what the owner holds the plan keeps. Reply with the
   structured output only, using the ideas' `id` values unchanged.
