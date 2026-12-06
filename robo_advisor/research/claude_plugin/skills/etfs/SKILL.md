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
- `portfolio`: target weights per asset class, the tickers held now, and
  the largest weight any one ETF may take.
- `previous`: on a second round, the ETFs proposed last time with which
  ones the owner kept ticked (unticked ones were turned down).

## Steps

1. Read `context.json`.
2. For each idea, look up candidate ETFs: the hints and the obvious
   alternatives. Use WebSearch, or start a researcher per few ideas with the
   Task tool when there are many. Check what each fund actually holds, its
   index, its fee and its size on the issuer's page where you can.
3. Choose the ETFs per idea, up to five:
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
   - Prefer what the owner already holds when it fits the idea: selling it
     to buy a near-copy costs fees and possibly tax.
   - Prefer low fees, large funds (over $1B where the market allows), tight
     trading and at least three years of history: the optimizer leaves out
     younger funds. Say why when you break this.
   - Avoid ETFs across ideas that hold nearly the same thing, unless you say
     why.
   - Core ideas need ETFs that, together, can fill each asset class of the
     target weights. With a largest weight per ETF of, say, 25%, an 80%
     equity target needs at least four distinct equity ETFs across the plan;
     say so in the note if the core cannot reach its weight.
4. `asset_class` is one of equity, bond, commodity, real_estate,
   alternative (for example bitcoin) or cash (for T-bill funds use bond).
5. `why` is one to three plain sentences: what the fund holds, what it
   adds to the idea that the others do not, and any drawback. No hype.
6. `note` per idea, optional: anything the owner should know, such as a
   conflict with the feedback.
7. `summary`: two to four sentences on the selection as a whole. Reply
   with the structured output only, using the ideas' `id` values unchanged.
