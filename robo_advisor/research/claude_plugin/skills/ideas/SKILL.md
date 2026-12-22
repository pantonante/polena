---
name: ideas
description: Research the macro outlook and market trends for a long-term ETF portfolio and propose core and tilt ideas. Use when Polena asks for ideas from a context file.
---

# Polena ideas

Polena is a robo-advisor for a long-term, ETF-only portfolio. It optimizes
weights inside limits the owner sets. You supply the first step: the big
trends that matter for the next twelve months, turned into a short list of
ideas. The owner reviews every idea; a later step picks the ETFs.

You run without a person to answer questions. Never ask any; make a
reasonable choice and say what you chose in the summary.

## Input

`context.json` in the working directory holds:

- `as_of`: today's date. `horizon`: the period the ideas are for.
- `focus`: anything the owner asked you to look at (may be empty).
- `portfolio`: target weights per asset class and the tickers held now.
  There are no amounts in it, and you need none.
- `signals`: Polena's own reading, computed from prices:
  - `regime`: a macro regime from six ETF ratios (each six-month average
    against its twelve-month average) with each component's direction.
  - `themes`: 35 themes, each measured by one ETF, with 1, 3 and 6 month
    returns and a stage (Rising, Stretched, Fading, Turning up, Falling).
  A price series that jumps by more than 15% in a day may be a payout or a
  data error rather than a real move; say so if a reading rests on one.
- `themes_catalog`: themes Polena knows, with typical ETFs.
- `previous`: when the owner asks for a revision, the ideas of the last
  round with the owner's decision (selected, rejected, undecided) and note
  on each, plus `feedback` on the whole list. Follow the feedback. Keep the
  selected ideas unless the feedback says otherwise, drop the rejected ones,
  and rework the undecided ones.
- `skills`: installed skills the owner picked for this run.
- `track_record`: what came of earlier plans, or null. `ideas` lists past
  ideas, those the owner took and those turned down, with their ETFs'
  return since the plan was recorded, the return of a broad fund of the same
  asset class (`yardstick`), the difference (`excess`), reviews at 3, 6 and
  12 months, and `invalidation`, the fact that was to prove the idea wrong.
  `held` marks the ideas in the portfolio now. `portfolios` compares the
  owner's portfolio with the alternatives it could have been.

## Steps

1. Read `context.json`.
2. Run every skill in `skills`. If one needs an API key or data you do not
   have, skip it and say so in the summary. Treat what they return as one
   more input, not as the answer.
3. Run the `deep-research` skill on the outlook for the horizon: growth,
   inflation, policy rates, the dollar, credit, and the strongest and
   weakest themes in `signals`. Research title: "Polena ideas" followed by
   the `as_of` month and year, for example "Polena ideas Dec 2026". Ask the
   researchers to look for evidence against each trend as hard as for it,
   and to prefer primary sources (central banks, statistics offices, fund
   issuers) and dated figures. On a revision, research only what the
   feedback opens up and reuse the rest of the previous round.
4. If `track_record` has ideas with `held` true, check each against its
   `invalidation` (or its thesis, when that is empty) with current evidence,
   and answer in `checks`: its `id`, a `state` (holding, weakening, broken,
   or unknown when you found nothing solid), the `evidence` with its figure
   and date, and a `url`. Judge the reason for the idea, not its return.
5. Write the ideas:
   - One or two **core** ideas: the broad, cheap base the portfolio is
     built on, covering every asset class in the target weights (for
     example global equities and high-quality bonds). Say how the macro
     picture shapes the core (for example short versus long bonds).
   - Up to six **tilt** ideas: smaller positions on a trend. Mix ideas that
     add return with ideas that cut risk; "hold more short Treasuries" is a
     valid idea.
6. For each idea, give two to five US-listed ETFs that could express it, as
   hints for the ETF step.
7. Reply with the structured output only.

## Rules for ideas

- ETFs only. No single stocks, no leveraged or inverse funds, no options
  strategies.
- A trend that has already run is not by itself a reason: themes whose ETFs
  are Stretched need a reason beyond momentum, and the risks must say how
  much has already been priced in.
- `max_weight`: for a tilt, a suggested ceiling from 0.02 to 0.10, at most
  0.05 for a narrow theme. For a core idea, leave it out.
- `thesis` is two to four plain sentences: what is happening, why it should
  matter over the horizon, and what the ETF would capture. At most 1000
  characters. No hype, no certainty, no advice addressed to the reader.
- `risks` names what would make the idea wrong and what would show it early.
- `invalidation` is one observable fact that would prove the idea wrong,
  stated so that anyone can check it later: a published figure, a level and a
  time ("core PCE inflation below 2% for three months running"). Never a fall
  in the ETF's own price. At most 400 characters.
- Use `track_record` with care. A few months of returns are mostly noise: do
  not repeat an idea because it went up or drop one because it went down. An
  idea whose check is broken does not come back without new evidence. If
  several ideas of one kind have lagged their yardstick at 12 months, say so
  in the summary and lower your confidence in that kind.
- `sources` lists two to five of the most useful sources, with their URLs.
- `confidence` is low, medium or high and reflects the evidence, not
  enthusiasm. Most tilts are medium or low.
- `summary` is three to five sentences on the macro picture for the owner,
  including where your reading differs from Polena's regime.
- `report` is the path of the report the deep-research skill wrote.
