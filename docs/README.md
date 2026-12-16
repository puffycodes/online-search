# docs

Plain-English explanations of the analysis tools in this repository — written for
someone who knows a little about stocks but not the underlying maths.

| File | Covers | Module |
|---|---|---|
| [indicators.md](indicators.md) | Price indicators: moving averages, price-vs-average, moving-average crossovers and their "flips", rebasing a series to a chosen day, the up/down/flat trend classifier, and the risk metrics: daily returns, volatility, maximum drawdown and correlation | [`../indicators.py`](../indicators.py) |
| [valuations.md](valuations.md) | Intrinsic-value methods: discounted cash flow, reverse DCF, the Gordon growth / dividend model, and price & enterprise multiples | [`../valuation.py`](../valuation.py) |

The project [`README.md`](../README.md) has the precise, function-by-function API
reference. These pages are the friendly version: what each tool tells you, how to
read the result, and what to watch out for.

**A note on all of them:** the indicators *describe* what prices have already
done — they do not predict. The valuation tools *estimate* what a business might
be worth, but every estimate depends on assumptions you choose, and the answer
moves a lot when the assumptions move. Nothing here is investment advice.

## Backlog

[`things-to-explore.md`](things-to-explore.md) lists data sources and features that
could be added on top of the existing scripts. Open items (`- [ ]`) are ideas only, not
implemented yet; ticked items (`- [x]`) have been built and stay for their notes.

## Source audit

[`source-audit.md`](source-audit.md) records the robots.txt-and-terms check of every
outside service the scripts call (first run 2026-10-20, with each source added
since checked and recorded there too): what each one allows, what
the repo does to comply, and what is still open.

## Agent feature specs

[`features/agent/`](features/agent/) holds one `features.md` per Claude Code subagent
in [`../.claude/agents/`](../.claude/agents/), in a folder named after the agent
(e.g. [`features/agent/weather/features.md`](features/agent/weather/features.md)
for `.claude/agents/weather.md`). Each spec states which script(s) the agent must
use and what it does, in the same Requirement / Actions format as the web apps'
specs in `app/*/docs/features.md`. They live here rather than in `.claude/agents/`
because Claude Code loads every `.md` file in that folder as an agent. Fifteen of the
folders (the agents with judgement rules, starting with
[`hottest-tech-discussion-summary`](features/agent/hottest-tech-discussion-summary/test-runs.md))
also have a `test-runs.md`: targeted live runs for checking that agent's edge-case
rules after an edit.

## Script feature specs

[`features/script/`](features/script/) holds one `features.md` per runnable script at
the repo root, in a folder named after the script without `.py` (e.g.
[`features/script/weather/features.md`](features/script/weather/features.md) for
`weather.py`). Each spec states which data source and shared modules the script uses,
its inputs and defaults, what it outputs (including the `--json` shape), and how it
fails. The nine helper modules with no command line (`cli_utils.py`, `daily_prices.py`,
`hn.py`, `indicators.py`, `price_source.py`, `robots.py`, `stock_data.py`, `valuation.py`,
`yahoo_finance.py`) have no spec here; `indicators.py` and
`valuation.py` are explained in the pages above.
