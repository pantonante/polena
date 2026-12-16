---
name: Polena
description: A local rebalancing tool drawn as a metro line, where every session is a stop.
colors:
  band: "#cf2e2e"
  band-press: "#a82222"
  band-ink: "#ffffff"
  ground: "#e9eae6"
  surface: "#ffffff"
  ink: "#1c1b19"
  ink-soft: "#55564f"
  rule: "#c7c9c2"
  rule-soft: "#dedfda"
  line-equity: "#1d5fa8"
  line-bond: "#23764a"
  line-commodity: "#e3b21a"
  line-real-estate: "#8b6bb1"
  line-alternative: "#1e8c93"
  line-cash: "#a3a59f"
  line-other: "#5b5d59"
typography:
  display:
    fontFamily: "Archivo, 'Helvetica Neue', Helvetica, Arial, sans-serif"
    fontSize: "4.5rem"
    fontWeight: 800
    lineHeight: 0.85
    letterSpacing: "-0.03em"
    fontVariation: "'wdth' 78"
  headline:
    fontFamily: "Archivo, 'Helvetica Neue', Helvetica, Arial, sans-serif"
    fontSize: "1.5rem"
    fontWeight: 700
    lineHeight: 1.15
    letterSpacing: "normal"
    fontVariation: "'wdth' 88"
  title:
    fontFamily: "Archivo, 'Helvetica Neue', Helvetica, Arial, sans-serif"
    fontSize: "1.125rem"
    fontWeight: 700
    lineHeight: 1.15
    letterSpacing: "normal"
    fontVariation: "'wdth' 88"
  body:
    fontFamily: "Archivo, 'Helvetica Neue', Helvetica, Arial, sans-serif"
    fontSize: "0.9375rem"
    fontWeight: 400
    lineHeight: 1.45
    letterSpacing: "normal"
    fontFeature: "'tnum'"
    fontVariation: "'wdth' 100"
  label:
    fontFamily: "Archivo, 'Helvetica Neue', Helvetica, Arial, sans-serif"
    fontSize: "0.8125rem"
    fontWeight: 600
    lineHeight: 1.25
    letterSpacing: "normal"
  control:
    fontFamily: "Archivo, 'Helvetica Neue', Helvetica, Arial, sans-serif"
    fontSize: "0.9375rem"
    fontWeight: 700
    lineHeight: 1.2
    letterSpacing: "normal"
    fontVariation: "'wdth' 92"
  wordmark:
    fontFamily: "Archivo, 'Helvetica Neue', Helvetica, Arial, sans-serif"
    fontSize: "1.375rem"
    fontWeight: 800
    letterSpacing: "-0.01em"
    fontVariation: "'wdth' 84"
rounded:
  plate: "3px"
  stop: "50%"
spacing:
  gap-1: "0.25rem"
  gap-2: "0.5rem"
  gap-3: "0.75rem"
  gap-4: "1rem"
  gap-6: "1.5rem"
  gap-8: "2rem"
  gap-12: "3rem"
  gutter: "clamp(1rem, 4vw, 2.5rem)"
  page: "76rem"
  shoulder: "17.5rem"
components:
  band:
    backgroundColor: "{colors.band}"
    textColor: "{colors.band-ink}"
    height: "3.5rem"
  nav-link:
    textColor: "{colors.band-ink}"
    padding: "0 0.75rem"
  nav-link-hover:
    backgroundColor: "{colors.band-press}"
  button-primary:
    backgroundColor: "{colors.band}"
    textColor: "{colors.band-ink}"
    typography: "{typography.control}"
    rounded: "{rounded.plate}"
    padding: "0.6875rem 1.125rem"
  button-primary-hover:
    backgroundColor: "{colors.band-press}"
  button-default:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    typography: "{typography.control}"
    rounded: "{rounded.plate}"
    padding: "0.6875rem 1.125rem"
  button-default-hover:
    backgroundColor: "{colors.ground}"
  button-default-active:
    backgroundColor: "{colors.rule}"
  button-quiet:
    textColor: "{colors.ink}"
    typography: "{typography.control}"
    padding: "0.6875rem 0.5rem"
  button-small:
    typography: "{typography.label}"
    padding: "0.375rem 0.75rem"
  button-disabled:
    backgroundColor: "{colors.rule-soft}"
    textColor: "{colors.ink-soft}"
  input:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    typography: "{typography.body}"
    rounded: "{rounded.plate}"
    padding: "0.4375rem 0.5625rem"
  input-disabled:
    backgroundColor: "{colors.ground}"
    textColor: "{colors.ink-soft}"
  sheet:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    rounded: "{rounded.plate}"
    padding: "2rem"
  notice:
    backgroundColor: "{colors.ground}"
    textColor: "{colors.ink}"
    rounded: "{rounded.plate}"
    padding: "0.75rem 1rem"
  tally:
    backgroundColor: "{colors.ground}"
    textColor: "{colors.ink}"
    rounded: "{rounded.plate}"
    padding: "1rem"
  allocation-strip:
    backgroundColor: "{colors.rule-soft}"
    height: "1.75rem"
  size-bar:
    backgroundColor: "{colors.ink}"
    height: "0.875rem"
  toast:
    backgroundColor: "{colors.ink}"
    textColor: "{colors.surface}"
    rounded: "{rounded.plate}"
    padding: "0.75rem 1rem"
---

# Design System: Polena

## Overview

**Creative North Star: "The Line and Its Stops"**

Polena is drawn as metro signage after Bob Noorda's work for the Milan Metro. A continuous red band runs across the top of every screen and carries the name, three destinations and the schedule status in white. Directly under it a route line runs the full width on a white strip: every recorded rebalancing session is a station placed to a time scale, a black pin marks today, and a dashed stretch leads to the next stop and its date. Everything below is work surface: white sheets on enamel-panel grey, set in one signage grotesque with tabular figures.

The system is quiet by construction. There is one typeface, one radius, one accent and no surface shadows. Hierarchy comes from the width and weight axes of the typeface, from ink rules of two weights, and from a single oversized figure that states the answer the screen exists to give: days to the next stop, days overdue, or the number of orders. Colour beyond red, ink and grey is reserved for asset classes, which are treated as lines on a network and keep the same colour wherever they appear.

The build refuses the investing dashboard: no metric tiles, no allocation donut, no green and red deltas. Buying and selling are told apart by the word and by a solid versus hollow bar, and every caveat about the numbers sits in a narrow shoulder column beside the work, not inside it.

**Key Characteristics:**
- A full-width red band as the shell, with the route line beneath it on every view.
- White sheets on a grey ground, separated by hairlines, never by shadow.
- One variable grotesque (Archivo); hierarchy by width and weight, sentence case throughout.
- One large figure per screen at most.
- Asset classes as seven fixed line colours.
- Red reserved for the band, the route, the primary action and what must be fixed.
- Caveats and provenance in the shoulder column.

## Colors

A signage palette: one enamel red, a warm near-black, a greenish panel grey, white, and a set of line colours that mean asset classes and nothing else.

### Primary
- **Band Red** (`band`, #cf2e2e): the band across the top, the route line (solid for the stretch travelled, dashed for the stretch ahead), the ring of the next stop, the primary button, the text caret, error text and the border of an invalid input. White on it measures 5.1:1.
- **Band Red, pressed** (`band-press`, #a82222): hover on the primary button and on navigation links inside the band.
- **Band White** (`band-ink`, #ffffff): all text and the current-page bar inside the band, and the label of the primary button.

### Secondary
The line colours. Each asset class owns one and keeps it in allocation strips, table swatches and the allocation rows of the Limits step.
- **Equity Blue** (`line-equity`, #1d5fa8)
- **Bond Green** (`line-bond`, #23764a)
- **Commodity Yellow** (`line-commodity`, #e3b21a)
- **Real Estate Lilac** (`line-real-estate`, #8b6bb1)
- **Alternative Teal** (`line-alternative`, #1e8c93)
- **Cash Grey** (`line-cash`, #a3a59f)
- **Other Graphite** (`line-other`, #5b5d59): the fallback for any class outside the six above.

### Neutral
- **Panel Grey** (`ground`, #e9eae6): the page ground; also the ground plate of notices and the order tally, the tint of a placed order row, and hover on a default button.
- **Sheet White** (`surface`, #ffffff): work sheets, the route strip, inputs, the fill of station dots, the 2px separators between strip segments.
- **Floor Black** (`ink`, #1c1b19): body text, station rings, the today pin, size bars, the heavy rules (1.5px) on table heads, totals, notices and shoulder notes, focus outlines, checkboxes, the toast.
- **Soft Ink** (`ink-soft`, #55564f): secondary text, table column heads, help text, hints, resting input borders. 7.4:1 on white, 6.1:1 on the ground.
- **Rule** (`rule`, #c7c9c2): sheet borders, the line under the route strip, disclosure dividers, the pressed state of a default button.
- **Soft Rule** (`rule-soft`, #dedfda): row dividers in tables, the empty track of an allocation strip, disabled buttons, the loading skeleton.

### Named Rules
**The Signal Red Rule.** Red appears on the band, on the route line, on the single primary action of a view, and on what must be fixed (error text, an invalid field). It is never used for decoration, for emphasis in running text, or to mean a loss or a sale.

**The Line Colour Rule.** An asset class has one colour and keeps it everywhere. Line colours are fills for strips and swatches only; they never colour text, and a swatch or strip never appears without the class name in words beside it or in the table directly below.

**The Label and Bar Rule.** Buy and sell are told apart by the word "Buy" or "Sell" and by the size bar: solid ink for a buy, a hollow 2px ink outline for a sell. Never green and red.

## Typography

**Display Font:** Archivo variable, self-hosted (weights 400 to 800, widths 75% to 110%), with Helvetica Neue, Helvetica, Arial, sans-serif as fallback.
**Body Font:** the same family at normal width.

**Character:** One signage grotesque does everything. Headings and figures are set narrower and heavier than the text around them, the way a station name sits on a sign; body text stays at normal width for reading. Figures are tabular everywhere so columns of money, shares and percentages align.

### Hierarchy
- **Display** (800, 4.5rem, line-height 0.85, width 78%, tracking -0.03em): the one large figure of a view. Its unit ("days", "orders") follows at 1.5rem, weight 700. Drops to 3.5rem below 40rem.
- **Headline** (700, 1.5rem, line-height 1.15, width 88%): the statement beside the figure and the page titles of Plans, History and each plan step. Capped at 24ch beside a figure.
- **Title** (700, 1.125rem, line-height 1.15, width 88%): section headings inside a sheet, fieldset legends, the stage line while an analysis runs (at weight 600).
- **Body** (400, 0.9375rem, line-height 1.45, width 100%, tabular figures): running text and table cells. Measures are capped between 56ch and 72ch depending on the block.
- **Label** (600, 0.8125rem, line-height 1.25): table column heads, strip row labels, station sublabels, help text and hints (at weight 400), and all text in the shoulder column.
- **Control** (700, 0.9375rem, line-height 1.2, width 92%): button labels. Field labels are body size at weight 600.
- **Wordmark** (800, 1.375rem, width 84%, tracking -0.01em): the product name in the band, set in type; there is no logo.

### Named Rules
**The One Figure Rule.** A view shows at most one display-size figure, and only when a single number is the answer. Views whose answer is a sentence (a rebalance due today, a hold, a run that failed) lead with the headline alone. Plans, History and the plan steps before Allocation have none.

**The Width, Not Case Rule.** Emphasis comes from a narrower width (78% to 92%) and a heavier weight. Nothing is set in capitals and nothing is letterspaced; table heads and labels are sentence case in soft ink.

## Layout

Every view shares the same three horizontal layers: the band (3.5rem minimum height), the route strip (7.25rem route map on white, closed by a 1px rule), and the work area on the grey ground. All three align to one page column (76rem maximum) with a fluid gutter (clamp(1rem, 4vw, 2.5rem)).

There is no sidebar. The work area is two columns: a sheet that takes the remaining width and a fixed shoulder column (17.5rem) separated by 2rem. Plans and every plan step use both columns; History uses a single sheet. A plan's sheet is preceded by a breadcrumb at label size ("Plans / Plan of 6 Dec 2026, 11:00"). Inside a sheet, blocks sit 1.5rem apart, a section heading takes 3rem above and 0.75rem below, and the sheet is padded 2rem. The Limits form lays its fields on an auto-fill grid of 15rem minimum columns; its selects and the allocation rows stop at 30rem. Every step ends with a *Next* row: a 1.5px ink rule across the sheet, 3rem above, holding the primary button.

Spacing uses a seven-step scale (0.25, 0.5, 0.75, 1, 1.5, 2, 3rem). Tables are full width with numeric columns right-aligned and never wrapped; a table that cannot fit scrolls horizontally inside its own wrapper.

Below 60rem the shoulder drops under the sheet and its notes flow into an auto-fit grid (15rem minimum). Below 40rem the navigation wraps to a second row of the band with 2.75rem targets, the sheet goes full-bleed (no side borders, no radius), the order table drops its size column and narrows its inputs, and buttons take a 2.75rem minimum height.

### Named Rules
**The Shoulder Rule.** Caveats, provenance and method notes (the strategy and its estimates, the history window, excluded ETFs, backtest result, price time, file locations, run warnings) live in the shoulder column as short notes, each opened by a 1.5px ink rule. The main sheet carries the decision, the allocation and the orders.

**The One Chart Rule.** The route line is the only chart: the only graphic with a scale and marks placed on it. Allocation is shown as stacked strips paired with a table of the same numbers; order size is a bar inside the order's own row. No donuts, sparklines, axes or gridlines.

## Elevation & Depth

Flat. Depth is two tones: white sheets on the grey ground, held by a 1px hairline border. Inside a sheet, grouping is done with rules (1px soft rule between rows, 1.5px ink under table heads and above totals) and with grey ground plates for the order tally and notices.

### Shadow Vocabulary
- **Toast lift** (`box-shadow: 0 6px 18px rgb(28 27 25 / 0.28)`): the transient confirmation toast, the only element that floats over the page.

Box-shadow is otherwise used as drawn geometry, not depth: the double ring around a due stop, the 2px white separators between strip segments, the hollow outline of a sell bar, and the focus ring of an input.

### Named Rules
**The Enamel Rule.** Surfaces do not cast shadows. A sheet, a notice or a button is a flat plate with an edge; only the toast, which sits over the page for a few seconds, is lifted.

## Shapes

Plates with barely eased corners (3px) for sheets, buttons, inputs, notices, the tally and the toast. Everything that carries data is square: allocation strips, swatches (0.875rem squares), size bars, the route track (0.5rem thick), the skeleton. The only circles are station dots (1.375rem, white fill, 0.3125rem ring) and the only other form is the today pin, a small downward ink triangle.

Edges come in two weights. Hairlines (1px, rule or soft rule) separate; ink strokes (1.5px) state: under table heads, above totals, around default buttons and notices, above each shoulder note. Focus is a 3px ink outline offset 2px (white and inset inside the band).

## Components

### Band and navigation
A full-width red bar holding the wordmark, three links and, at the right edge, the schedule status in weight 600 ("Next stop" and a date, or the state of an open session). Links are weight 600, white, without underline, and stretch the full height of the band. Hover fills the link with the pressed red (160ms). The current page carries a 4px white bar along the bottom edge of the band.

### Route line (signature)
A time-scaled line on the white strip under the band, present on every view.
- **Track:** 0.5rem thick, red. Solid from the first session to today; dashed (0.75rem dash, 0.5rem gap) from today to the next stop. A short solid lead-in runs off the left edge.
- **Stops:** 1.375rem circles, white fill, ink ring. Under each, the date (weight 700, width 88%) and a soft-ink subline with the outcome. The next stop has a red ring and a red date. When a rebalance is due the next stop fills red and gains a white and red outer ring.
- **Today:** an ink triangle pin above the track with a small bold label.
- **Crowding:** labels of stops that would collide are hidden; the first and last labels align inward so they never leave the strip.
- **Motion:** stops and the pin move to new positions over 700ms on the house ease (cubic-bezier(0.16, 1, 0.3, 1)); the track extends by clip over the same time. Recording a session draws the new station in (scale from 0, 700ms after a 250ms delay). This is the one authored moment in the product.

### Buttons
- **Shape:** a plate with a 3px radius, 1.5px border, padding 0.6875rem 1.125rem, label at weight 700 and width 92%.
- **Primary:** red fill and border, white label. One per view at most. Hover darkens to the pressed red.
- **Default:** white fill, ink border and label. Hover fills with the ground grey, pressed with the rule grey.
- **Quiet:** no border or fill, underlined label; for the lesser of two choices (Discard, Remove, Keep it).
- **Small:** padding 0.375rem 0.75rem at label size, for actions inside a row.
- **Disabled:** soft-rule fill and border, soft-ink label.
- **Transitions:** background, border and text colour over 160ms.

### Inputs / Fields
- **Style:** white fill, 1.5px soft-ink border, 3px radius, padding 0.4375rem 0.5625rem, tabular figures. Units sit outside the box as plain text ("$" before, "%" after).
- **Hover / Focus:** border goes to ink on hover; focus adds a 3px white gap and a 2px ink ring.
- **Invalid:** red border, with the reason in red weight-600 text nearby.
- **Disabled:** ground fill, rule border, soft-ink text.
- **Labels:** weight 600 above the field; help text below at label size in soft ink.
- **Checkboxes:** 1.25rem, ink accent.
- **In the order table:** number inputs are right-aligned, 5.25rem wide, without spin buttons.

### Sheets
- **Corner Style:** 3px.
- **Background:** white on the grey ground.
- **Shadow Strategy:** none; see Elevation & Depth.
- **Border:** 1px rule.
- **Internal Padding:** 2rem (1.5rem by 1rem below 40rem).

### Allocation strips
Stacked horizontal strips, 1.75rem tall, one segment per asset class in its line colour, segments separated by 2px of white. Two strips labelled "Now" and "Target" sit one above the other so the shift reads as a change in segment lengths; a single strip is used when only the target is shown. The strips are hidden from assistive technology and always followed by a table with a 0.875rem square swatch, the class name and the same percentages. Segment widths animate over 500ms.

### Tables
Column heads at label size in soft ink over a 1.5px ink rule; rows divided by 1px soft rules; row headers at weight 700; numbers right-aligned and unwrapped; totals above a 1.5px ink rule at weight 700. Secondary figures (ranges, changes) are soft ink. Signed changes use a plus or a true minus sign, never colour.

### Order table and tally
Each order is a row: a checkbox, the side as a word (weight 700, width 88%), the ticker, editable shares and price, the value, and a size bar scaled to the largest order (solid ink for a buy, hollow for a sell). Ticking a row tints it with the ground grey and softens its ticker and value. Below the table a grey tally plate states how many orders are placed and what happens to the rest, with a quiet Discard and the primary Record session.

### Notices
A grey ground plate with a 1.5px ink border and 3px radius, capped at 72ch, opening with a bold phrase that names the problem and continuing with what to do. Used for a run that did not finish, a missing input file, and the reason no portfolio could be produced. Not red, not yellow, no icon.

### Shoulder notes
Short notes at label size, each opened by a 1.5px ink rule, with a small bold heading (0.9375rem) and one or two sentences. Lists inside a note are unbulleted.

### Disclosures
Supporting tables ("Behind the numbers", each History entry) are native disclosures divided by 1px rules. The summary is weight 700 at width 90% with a soft-ink fact after it (a count, a period); it underlines on hover.

### Step tabs (plan)
A plan's sheet opens with five numbered steps (Research, Ideas, Limits, Allocation, Orders) on one line under a 1px rule. Each reached step is a link at weight 600 in soft ink, its number at weight 800 and width 78%, followed by a soft-ink fact at label size ("3 ideas", "2 selected", "Set", "Building", "Recorded"). The current step turns ink and carries a 4px ink bar along the bottom, the same mark as the current page in the band. Steps the plan has not reached are set in the rule colour and are not links. They are a sequence, not a chart: no line joins them and they have no stations.

### Plan list
Plans, newest first, as full-width rows divided by 1px rules: the date and time in bold, where the plan stands ("At Ideas", "Recorded 6 Dec 2026") at weight 600, then the selected ideas in soft ink at label size. A row turns ground grey on hover. Below 40rem the three parts stack.

### Claude's ETFs
Under each idea, the ETFs Claude chose as rows divided by soft rules: the ticker in bold and the fund name, then "you hold this" in ink at weight 600 for a held fund and the asset class as a soft-ink tag, with the target weight at weight 700 on the right. Claude's reason at body size, and one line of fund facts at label size in soft ink, separated by middle dots. A flag (expensive, too little history, vetoed for the next build) follows in ink at weight 600. A row the allocation holds sits on the ground grey. Each row ends with a small *Veto* disclosure in soft ink that opens a one-line form: a reason for Claude and a small button. Vetoed tickers are listed after the ideas, each with *Allow again*.
After the ETFs, *What happens to your holdings* lists each holding on a row divided by soft rules: the ticker in bold and Claude's note below in soft ink.

### Decision control
Three joined plates (Undecided, Selected, Rejected) with a 1.5px ink border and ink dividers, labels at label size. The chosen one fills with ink and its label turns white. A rejected idea keeps its place in the list with its title in soft ink, so the next session sees what was considered.

### Idea limits
On the Limits step, a table of the selected ideas: the title in bold with the kind and confidence in soft ink under it, then "At least" and "At most" fields with "%" after them, right-aligned. Saved with the rest of the form.

### Research log (Claude)
While Claude works, the Research, Ideas or Allocation step shows a status line: what Claude is doing now in bold (Thinking, a trial, reading a result), with the time so far, the counts of trials, researchers, searches and pages read, the thinking tokens and the model under it in soft ink at label size. While Claude thinks, its thinking streams into a ground-grey plate hung from a 4px rule-grey line, in italic soft ink. Claude's own checklist follows at label size: done items struck through, the current one in ink at weight 600. Each log line starts with its time in tabular figures; results, plan steps and what Claude says are in ink, finished thoughts in italic, warnings in band red. Below it is a log of its latest steps at label size, newest first, hung from a 4px ink rule on the left and scrolling after 24rem. Tool steps are in soft ink; what Claude says between steps is in ink, opened by "Claude" at weight 700. The section is set off from the tables above by a 4px ink rule across the sheet. The finished report opens in a disclosure and reads at 72ch, its headings at title size and its tables at label size.

### Build (Claude)
The Allocation step. While Claude builds, the research log shows, with the concerns and requests raised so far above it and the trials table below it. After the build, under the allocation's lead: the run's facts in soft ink, the verdict as a bordered plate at body size ("Worth adjusting." in bold, then its meaning; a sound verdict takes the bond line colour on its border, a rethink fills with the band red and white text), Claude's summary hung from a 4px ink rule, the setup in one line opened by "Setup." in bold, why that objective, and "What holds up" as a short list. Then the requests and the concerns, then the allocation tables, Claude's ETFs, the holdings and the trials.
Requests are rows divided by soft rules at 72ch: the change in bold (old and new values), the trial that shows it in soft ink, Claude's reason, the expected effect in soft ink, and Accept and Reject as small buttons. An open request sits on the ground grey; a decided one states the decision at label size and weight 600 in place of the buttons, and a rejected one turns its change to soft ink.
Concerns are a numbered list, most severe first: the severity at label size and weight 600 (High in band red, Medium in ink, Low in soft ink), the title in bold, the trial in soft ink, and the evidence at body size.
The trials table runs newest first: number, what the trial tested, then Sharpe ratio, volatility, largest position, effective positions and turnover in tabular figures. The chosen trial sits on the ground grey in weight 600 and says "chosen" under its number; refused or unsolved trials are in soft ink with the reason under their description.
A build that is out of date (the limits changed since) opens with a notice and the *Build again* disclosure open.

### Toast
A dark ink plate with white weight-600 text, centred at the bottom of the viewport, rising 0.5rem over 240ms. Confirms a saved change or reports a failed action in one sentence.

### Loading and empty states
While an analysis runs the sheet shows the current stage as a title-size line and a four-bar skeleton that shimmers between the two rule greys. An empty view states what will appear there in a title-size phrase followed by one sentence in soft ink.

### Motion
State changes run 160 to 240ms on the house ease; allocation strips take 500ms; the route line takes 700ms. Under reduced motion all transitions and animations collapse to an instant and the skeleton holds still.

## Do's and Don'ts

### Do:
- **Do** keep the band and the route line at the top of every view, at the same height and alignment.
- **Do** give each view one primary red button at most; every other action is a default or quiet button.
- **Do** use the line colour tokens for asset classes and map any unknown class to Other Graphite.
- **Do** pair every strip and swatch with the class name and its numbers in a table.
- **Do** state buy and sell in words, and show order size as a solid bar for a buy and a hollow bar for a sell.
- **Do** put caveats, provenance and method notes in the shoulder column under a 1.5px ink rule.
- **Do** set figures in tabular numerals and right-align numeric columns.
- **Do** build hierarchy from width (78% to 92%) and weight (600 to 800) in sentence case.
- **Do** keep red text on white surfaces, where it measures 5.1:1.
- **Do** honour reduced motion; the route animation is an enhancement, never the only signal that a session was recorded.

### Don't:
- **Don't** use red and green to mean sell and buy, loss and gain, or bad and good.
- **Don't** use red for decoration or emphasis; it is the band, the route, the primary action and what must be fixed.
- **Don't** add a second chart: no donut, sparkline, axis or gridline. The route line is the only chart.
- **Don't** show more than one display-size figure on a view, and don't build rows of metric tiles.
- **Don't** put shadows on sheets, buttons or notices; only the toast is lifted.
- **Don't** set labels in capitals or with letterspacing, and don't add small labels above headings.
- **Don't** use a line colour for text, borders or states.
- **Don't** colour notices red or yellow or give them an icon; they are grey plates with an ink border.
- **Don't** introduce a second typeface or a radius other than 3px.
- **Don't** place caveats inside the order table or between the figure and the primary action.
