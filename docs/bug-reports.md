# Bug Reports

Each report is labelled `BR-<YYYY>-<NNN>`: the year it was reported and a running
number within that year, from `001`. A new report takes the next number; a label is
never reused or changed, so commits and other documents can refer to it.

- **BR-2026-001** — 3 November 2026:
    - Got the following message when running on Ubuntu:
        ```
        stock_candlestick_chart.py:282: UserWarning: FigureCanvasAgg is non-interactive, and thus cannot be shown
        plt.show()
        ```
    - **Status: fixed** on 2026-12-16, in commit `fa6b018`, which adds
      `cli_utils.show_unavailable()`. Line 282 runs only with `--show`, which needs an
      interactive matplotlib backend and a display; on a headless machine matplotlib
      fell back to its non-interactive Agg backend, warned, and showed nothing (no PNG
      was written either). Both chart scripts (`stock_candlestick_chart.py` and
      `stock_rebased_chart.py`) now check the backend before fetching any prices, and
      with a non-interactive one exit with code 1 and
      `Error: --show needs a display, but matplotlib is using its non-interactive 'agg'
      backend (...); leave out --show to write the chart to a PNG instead`.
      Checked on Windows with `MPLBACKEND=agg` standing in for a headless machine;
      not rerun on Ubuntu.

- **BR-2026-002** — 16 December 2026:
    - Found while adding tests, not seen in a live run: `air_quality.us_aqi_category()`
      labelled a `NaN` US AQI `Hazardous`, the worst category.
    - `NaN` fails every comparison, so it fell through every EPA band to the function's
      last line, which returned `Hazardous`. Open-Meteo sends a missing value as JSON
      `null`, which was already handled, but Python's `json` module also reads a bare
      `NaN`. A `NaN` would also have printed as `nan (Hazardous)` in the report and as
      invalid JSON (`NaN`) with `--json`. In the `--forecast` daily worst hour (also used
      by `trip_weather.py`), `max()` returned `NaN` when it was the day's first hour and
      ignored it in a later one.
    - **Status: fixed** on 2026-12-16, in commit `f10c359`, which adds
      `air_quality.reading()`: a `NaN` reading is treated as missing, like `null`. It
      gets no category, `daily_maxima()` skips it, and `get_air_quality()` turns it
      into `None`. Covered by offline tests; there's no live case to rerun, since
      Open-Meteo hasn't been seen sending `NaN`.
