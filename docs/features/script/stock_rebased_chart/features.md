# Stock Rebased Comparison Chart

## Requirement

- Reuse the shared modules in this project (rather than copying their logic) as much as possible.
- Get the data through stock_data.py's daily_history() (never from a provider directly), served by price_source.py: EODHD (EODHD_API_KEY), or Alpha Vantage (ALPHAVANTAGE_API_KEY) for Indian tickers, chosen from the Yahoo-notation ticker. Until 2026-10-21 this used Yahoo Finance's chart endpoint, which fails the source audit.
- Show any notes price_source returns (e.g. a free plan returning less history than asked).
- Use cli_utils.py's show_unavailable() to check, before fetching, that an interactive window can be opened.
- Use yahoo_finance.py's add_window_args() and build_params() for the window, and parse_date() for --base-date.
- Use indicators.py's rebase().
- Use matplotlib to draw the chart.

## Actions

- Run as python3 stock_rebased_chart.py from the repo root.
- Take:
    - {{Symbols}}: one or more tickers in Yahoo notation, e.g. AAPL MSFT VOD.L. Singapore (.SI), Tokyo (.T) and futures (=F) aren't supported for now and fail before any request.
    - The time window, one of:
        - A range: 5d, 1mo, 3mo, 6mo, ytd, 1y, 2y, 5y, 10y or max (default: 6mo).
        - The last N sessions (cannot be combined with a range).
        - A start date, and optionally an end date (default: today), both inclusive, so the same date twice is one day. This replaces a range; combined with the last N sessions, the window starts at the start date and only the final N sessions in it are kept.
    - The base date, where every series reads 100 (default: the first date of the first symbol's series, or of the first symbol that fetched if that one failed).
    - Optionally a {{Benchmark}} symbol (e.g. ^GSPC) to compare the others against.
        - It never sets the default base date.
        - If it is also one of the {{Symbols}}, it is drawn once, as the benchmark; if it is the only symbol, exit with code 2 before any network call.
    - The image path to write (default: rebased_chart.png), or open an interactive window instead.
- For each symbol, retrieve its daily closes, skipping sessions with no close.
    - If a symbol fails to fetch or has no close in the window, drop it with a warning on stderr and carry on.
- Rescale each series so its close on the base date is 100.
    - The base date must be a trading day in every series; a symbol with no close on that exact date is dropped with a warning.
- Draw all the rebased series on one chart, with a line at 100.
    - Above 100 means the stock has risen since the base date; below 100 means it has fallen.
    - Draw the benchmark, rebased the same way, as a heavier black dashed line labelled "{{Benchmark}} (benchmark)", behind the stocks and without using one of their colours.
        - If the benchmark fails to fetch or has no close on the base date, warn on stderr and draw the chart without it.
- Output: "Wrote {{Image Path}}", plus a warning for each dropped symbol.
- If no symbol has data, or none has a close on the base date, fail with an error (the benchmark alone does not count).
- Write stdout and stderr as UTF-8 on every platform, so non-ASCII text (°, accents, CJK, emoji) neither garbles nor crashes the script when output is piped on Windows.
- On failure:
    - A runtime or data failure (including matplotlib not being installed) exits with code 1, with "Error: ..." on stderr.
    - Asking for the interactive window where matplotlib can't open one (no display, so it uses a non-interactive backend such as Agg) exits with code 1, saying to leave the window out and write the PNG, before any network call.
    - An invalid option value exits with code 2, before any network call.
    - A date not in YYYY-MM-DD form exits with code 1 ("invalid date ..."), also before any network call.
