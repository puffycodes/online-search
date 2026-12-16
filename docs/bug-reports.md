# Bug Reports

- 3 November 2026:
    - Got the following message when running on Ubuntu:
        ```
        stock_candlestick_chart.py:282: UserWarning: FigureCanvasAgg is non-interactive, and thus cannot be shown
        plt.show()
        ```
    - **Status: known limitation, not fixed** (checked 2026-12-16). Line 282 runs only
      with `--show`, which needs an interactive matplotlib backend and a display; on a
      headless machine matplotlib falls back to its non-interactive Agg backend, warns,
      and shows nothing (no PNG is written either). `README.md` notes the limitation for
      both chart scripts (`stock_candlestick_chart.py` and `stock_rebased_chart.py`):
      omit `--show` and read the PNG. A fix would have `--show` check for an
      interactive backend and exit with a clear error, or write the PNG instead.
        