"""Tests for stock_candlestick_chart: the --ma / --flip-ma arg parsers, extract_rows
(from stock_data's neutral daily history), render_chart (drawn for real with
matplotlib's Agg backend and inspected), and main() end to end to a PNG."""

import argparse
import datetime as dt

import pytest

import stock_candlestick_chart as scdl
import stock_data


class TestParseMaArg:
    def test_sorted_and_deduplicated(self):
        assert scdl._parse_ma_arg("50,20,10,5,20") == [5, 10, 20, 50]

    @pytest.mark.parametrize("raw", ["", "none", "off", "  NONE  ", "Off"])
    def test_disable_values(self, raw):
        assert scdl._parse_ma_arg(raw) == []

    def test_skips_empty_parts(self):
        assert scdl._parse_ma_arg("5, ,10") == [5, 10]

    @pytest.mark.parametrize("raw", ["3,-1", "0,5"])
    def test_non_positive_rejected(self, raw):
        with pytest.raises(argparse.ArgumentTypeError, match="positive"):
            scdl._parse_ma_arg(raw)

    def test_non_integer_rejected(self):
        with pytest.raises(argparse.ArgumentTypeError, match="comma-separated integers"):
            scdl._parse_ma_arg("a,b")


class TestParseFlipMaArg:
    def test_pair_order_preserved(self):
        assert scdl._parse_flip_ma_arg("50,20") == (50, 20)

    @pytest.mark.parametrize("raw", ["", "none", "off"])
    def test_disable_values(self, raw):
        assert scdl._parse_flip_ma_arg(raw) is None

    @pytest.mark.parametrize("raw", ["20", "20,50,100"])
    def test_needs_exactly_two(self, raw):
        with pytest.raises(argparse.ArgumentTypeError, match="exactly two"):
            scdl._parse_flip_ma_arg(raw)

    def test_non_positive_rejected(self):
        with pytest.raises(argparse.ArgumentTypeError, match="positive"):
            scdl._parse_flip_ma_arg("0,50")

    def test_non_integer_rejected(self):
        with pytest.raises(argparse.ArgumentTypeError, match="two comma-separated integers"):
            scdl._parse_flip_ma_arg("a,b")


class TestExtractRows:
    def _history(self):
        """A neutral stock_data.daily_history() result; the third bar has no open."""
        def bar(date, o, h, low, c, v):
            return {"date": date, "open": o, "high": h, "low": low, "close": c,
                    "adj_close": c, "volume": v}

        return {"source": "EODHD", "notes": [], "symbol": "AAA", "exchange": "X",
                "currency": "USD", "bars": [
                    bar("2024-01-01", 10.0, 10.5, 9.5, 10.2, 1000),
                    bar("2024-01-02", 11.0, 11.5, 10.5, 11.2, None),
                    bar("2024-01-03", None, 12.5, 11.5, 12.2, 3000),
                ]}

    def test_skips_bar_with_missing_ohlc(self):
        assert len(scdl.extract_rows(self._history())) == 2

    def test_date_is_naive_midnight_datetime(self):
        rows = scdl.extract_rows(self._history())
        assert rows[0]["date"] == dt.datetime(2024, 1, 1)

    def test_volume_none_safe(self):
        rows = scdl.extract_rows(self._history())
        assert rows[1]["volume"] is None
        assert rows[0]["volume"] == 1000


class TestMain:
    def test_invalid_start_date_exits_1(self, capsys):
        # No monkeypatching: build_params/parse_date rejects the date before
        # any network call, so this exercises the real error path.
        with pytest.raises(SystemExit) as exc:
            scdl.main(["AAA", "--start", "not-a-date"])
        assert exc.value.code == 1
        assert "invalid date" in capsys.readouterr().err


class TestShowWithoutDisplay:
    def test_show_refused_before_fetching(self, monkeypatch, capsys):
        def no_fetch(*args, **kwargs):
            raise AssertionError("fetched prices despite --show being unusable")

        monkeypatch.setattr(stock_data, "daily_history", no_fetch)
        monkeypatch.setattr(scdl, "show_unavailable", lambda: "--show needs a display")
        with pytest.raises(SystemExit) as exc:
            scdl.main(["AAA", "--show"])
        assert exc.value.code == 1
        assert capsys.readouterr().err.strip() == "Error: --show needs a display"

    def test_show_check_skipped_without_show(self, monkeypatch, capsys):
        def boom():
            raise AssertionError("checked the display without --show")

        monkeypatch.setattr(scdl, "show_unavailable", boom)
        monkeypatch.setattr(stock_data, "daily_history",
                            lambda *a, **k: (_ for _ in ()).throw(ValueError("stop here")))
        with pytest.raises(SystemExit) as exc:
            scdl.main(["AAA"])
        assert exc.value.code == 1


def bar_row(day, o, h, l, c, v=1000):
    return {"date": dt.datetime(2024, 1, day), "open": o, "high": h, "low": l,
            "close": c, "volume": v}


# A rising bar, a falling bar and a doji (open == close).
ROWS = [bar_row(1, 10, 12, 9, 11), bar_row(2, 11, 11.5, 9.5, 10), bar_row(3, 10, 10.5, 9.8, 10)]


@pytest.fixture
def drawn(monkeypatch):
    """Render through the real render_chart and keep the figure for inspection."""
    pytest.importorskip("matplotlib")
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    kept = {}
    real_close = plt.close

    def grab(fig):
        kept["fig"] = fig
        real_close(fig)

    monkeypatch.setattr(plt, "close", grab)

    def render(rows=ROWS, ma_series=None, flip_dir=None, flip_ma=None, with_volume=False,
               interval="1d", exchange="NMS", currency="USD", out_path="unused.png", show=False):
        scdl.render_chart("AAA", exchange, currency, interval, rows, ma_series or {},
                          flip_dir, flip_ma, str(out_path), show, with_volume)
        return kept["fig"]

    return render


class TestRenderChart:
    def test_writes_png_and_reports_path(self, drawn, tmp_path, capsys):
        out = tmp_path / "chart.png"
        drawn(out_path=out)
        assert out.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
        assert capsys.readouterr().out.strip() == f"Wrote {out}"

    def test_rising_hollow_falling_filled_doji_a_line(self, drawn, tmp_path):
        from matplotlib.colors import to_hex
        fig = drawn(out_path=tmp_path / "c.png")
        ax = fig.axes[0]
        bodies = [p for p in ax.patches]
        assert len(bodies) == 2  # the doji gets a line, not a rectangle
        rising, falling = bodies
        assert to_hex(rising.get_facecolor()) == scdl.COLOR_SURFACE
        assert to_hex(rising.get_edgecolor()) == scdl.COLOR_UP
        assert to_hex(falling.get_facecolor()) == scdl.COLOR_DOWN
        assert (rising.get_y(), rising.get_height()) == (10, 1)
        assert (falling.get_y(), falling.get_height()) == (10, 1)
        # Wicks (one vlines collection per bar) plus the doji's hlines.
        assert len(ax.collections) == len(ROWS) + 1

    def test_title_labels_and_legend(self, drawn, tmp_path):
        fig = drawn(out_path=tmp_path / "c.png")
        ax = fig.axes[0]
        assert ax.get_title(loc="left") == "AAA  ·  NMS\n3 1d bars   2024-01-01 → 2024-01-03"
        assert ax.get_ylabel() == "Price (USD)"
        assert [t.get_text() for t in ax.get_legend().get_texts()] == ["Close ≥ Open", "Close < Open"]

    def test_unknown_exchange_and_no_currency_left_out(self, drawn, tmp_path):
        fig = drawn(exchange="?", currency=None, out_path=tmp_path / "c.png")
        ax = fig.axes[0]
        assert ax.get_title(loc="left").startswith("AAA\n")
        assert ax.get_ylabel() == "Price"

    def test_moving_averages_drawn_where_defined(self, drawn, tmp_path):
        ma = {2: [None, 10.5, 10.0], 5: [None, None, None]}  # MA5 has no point yet
        fig = drawn(ma_series=ma, out_path=tmp_path / "c.png")
        ax = fig.axes[0]
        lines = ax.get_lines()
        assert len(lines) == 1
        assert list(lines[0].get_xdata()) == [1, 2]
        assert list(lines[0].get_ydata()) == [10.5, 10.0]
        assert lines[0].get_color() == scdl.COLOR_MA[0]
        legend = [t.get_text() for t in ax.get_legend().get_texts()]
        assert "MA2" in legend and "MA5" not in legend

    def test_cross_flip_arrows_below_low_and_above_high(self, drawn, tmp_path):
        fig = drawn(flip_dir=["above", None, "below"], flip_ma=(20, 50),
                    out_path=tmp_path / "c.png")
        ax = fig.axes[0]
        scatters = [c for c in ax.collections if c.get_offsets().shape[0] and
                    type(c).__name__ == "PathCollection"]
        assert len(scatters) == 2
        pad = (12 - 9) * 0.08
        up, down = (c.get_offsets()[0] for c in scatters)
        assert up[0] == 0 and up[1] == pytest.approx(9 - pad)
        assert down[0] == 2 and down[1] == pytest.approx(10.5 + pad)
        legend = [t.get_text() for t in ax.get_legend().get_texts()]
        assert legend[-2:] == ["MA20/50 cross ↑", "MA20/50 cross ↓"]

    def test_no_flip_fired_adds_no_arrows(self, drawn, tmp_path):
        fig = drawn(flip_dir=[None, None, None], flip_ma=(20, 50), out_path=tmp_path / "c.png")
        legend = [t.get_text() for t in fig.axes[0].get_legend().get_texts()]
        assert not any("cross" in label for label in legend)

    def test_volume_panel_bars_colours_and_units(self, drawn, tmp_path):
        from matplotlib.colors import to_hex
        rows = [bar_row(1, 10, 12, 9, 11, v=2_500_000_000), bar_row(2, 11, 11.5, 9.5, 10, v=None),
                bar_row(3, 10, 10.5, 9.8, 10.2, v=4_000)]
        fig = drawn(rows=rows, with_volume=True, out_path=tmp_path / "c.png")
        price_ax, vol_ax = fig.axes
        bars = vol_ax.patches
        assert [b.get_height() for b in bars] == [2_500_000_000, 4_000]  # no bar for None
        assert to_hex(bars[0].get_facecolor()) == scdl.COLOR_UP
        assert vol_ax.get_ylabel() == "Volume"
        fmt = vol_ax.yaxis.get_major_formatter()
        assert [fmt(v, 0) for v in (2.5e9, 3e6, 4e3, 7)] == ["2.5B", "3M", "4K", "7"]

    def test_falling_volume_bar_is_red(self, drawn, tmp_path):
        from matplotlib.colors import to_hex
        fig = drawn(rows=[bar_row(1, 11, 12, 9, 10, v=500)], with_volume=True,
                    out_path=tmp_path / "c.png")
        assert to_hex(fig.axes[1].patches[0].get_facecolor()) == scdl.COLOR_DOWN

    @pytest.mark.parametrize("interval, label", [("1d", "2024-01-02"), ("1wk", "2024-01-02"),
                                                 ("1mo", "2024-01")])
    def test_date_axis_labels(self, drawn, tmp_path, interval, label):
        fig = drawn(interval=interval, out_path=tmp_path / "c.png")
        fmt = fig.axes[0].xaxis.get_major_formatter()
        assert fmt(1, 0) == label
        assert fmt(-1, 0) == fmt(3, 0) == ""  # outside the bars

    def test_date_labels_go_on_volume_axis(self, drawn, tmp_path):
        fig = drawn(with_volume=True, out_path=tmp_path / "c.png")
        assert fig.axes[1].xaxis.get_major_formatter()(0, 0) == "2024-01-01"

    def test_show_opens_window_instead_of_writing(self, drawn, tmp_path, monkeypatch, capsys):
        import matplotlib.pyplot as plt
        shown = []
        monkeypatch.setattr(plt, "show", lambda: shown.append(True))
        out = tmp_path / "c.png"
        drawn(out_path=out, show=True)
        assert shown == [True]
        assert not out.exists() and capsys.readouterr().out == ""


class TestMainRendersPng:
    def history(self, closes):
        bars = [{"date": f"2024-01-{i + 1:02d}", "open": c - 0.5, "high": c + 1, "low": c - 1,
                 "close": c, "adj_close": None, "volume": 1000 + i}
                for i, c in enumerate(closes)]
        return {"source": "EODHD", "notes": ["free plan: one year only"], "symbol": "VOD.L",
                "exchange": "LSE", "currency": "GBp", "bars": bars}

    def test_end_to_end_with_volume_and_last(self, monkeypatch, tmp_path, capsys):
        pytest.importorskip("matplotlib")
        closes = [10, 11, 12, 11, 10, 9, 10, 11, 12, 13]
        monkeypatch.setattr(stock_data, "daily_history", lambda sym, params: self.history(closes))
        drawn = {}
        real = scdl.render_chart

        def spy(*args):
            drawn["args"] = args
            real(*args)

        monkeypatch.setattr(scdl, "render_chart", spy)
        out = tmp_path / "vod.png"
        scdl.main(["VOD.L", "--last", "4", "--ma", "3", "--flip-ma", "2,3",
                   "--volume", "-o", str(out)])
        symbol, exchange, currency, interval, rows, ma, flip_dir, flip_ma, path, show, vol = drawn["args"]
        assert (symbol, exchange, currency, interval) == ("VOD.L", "LSE", "GBp", "1d")
        assert [r["close"] for r in rows] == [10, 11, 12, 13]  # trimmed to --last 4
        # MA3 computed on the full series, so even the first shown bar has a value.
        assert ma[3] == [pytest.approx(29 / 3), 10, 11, 12]
        assert len(flip_dir) == 4 and flip_ma == (2, 3)
        assert (path, show, vol) == (str(out), False, True)
        assert out.read_bytes()[:4] == b"\x89PNG"
        printed = capsys.readouterr().out
        assert "Note: free plan: one year only" in printed and f"Wrote {out}" in printed

    def test_default_output_name(self, monkeypatch, tmp_path, capsys):
        pytest.importorskip("matplotlib")
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(stock_data, "daily_history",
                            lambda sym, params: self.history([10, 11, 12]))
        scdl.main(["VOD.L", "--ma", "none", "--flip-ma", "none"])
        assert (tmp_path / "VOD_L_candlestick.png").exists()

    def test_no_bars_exits_1(self, monkeypatch, capsys):
        empty = dict(self.history([]), notes=[])
        monkeypatch.setattr(stock_data, "daily_history", lambda sym, params: empty)
        with pytest.raises(SystemExit) as exc:
            scdl.main(["VOD.L"])
        assert exc.value.code == 1
        assert "no price data found for 'VOD.L'" in capsys.readouterr().err

    def test_fetch_failure_exits_1(self, monkeypatch, capsys):
        def boom(sym, params):
            raise ValueError("unknown ticker")

        monkeypatch.setattr(stock_data, "daily_history", boom)
        with pytest.raises(SystemExit) as exc:
            scdl.main(["NOPE"])
        assert exc.value.code == 1
        assert "failed to fetch prices for 'NOPE': unknown ticker" in capsys.readouterr().err

    def test_missing_matplotlib_exits_1(self, monkeypatch, capsys):
        monkeypatch.setattr(stock_data, "daily_history", lambda sym, params: self.history([10, 11]))

        def no_mpl(*args):
            raise ImportError("No module named 'matplotlib'")

        monkeypatch.setattr(scdl, "render_chart", no_mpl)
        with pytest.raises(SystemExit) as exc:
            scdl.main(["VOD.L"])
        assert exc.value.code == 1
        assert "matplotlib is required" in capsys.readouterr().err
