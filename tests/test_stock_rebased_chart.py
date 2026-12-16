"""Tests for stock_rebased_chart: fetch_closes and main() base-date / skip / exit logic."""

import datetime as dt

import pytest
import requests

import stock_data
import stock_rebased_chart as src
import yahoo_finance as yf


class TestFetchCloses:
    def test_skips_none_closes_and_returns_date_pairs(self, monkeypatch):
        history = {"source": "EODHD", "notes": [], "symbol": "AAA", "exchange": "X",
                   "currency": "USD", "bars": [
                       {"date": d, "open": None, "high": None, "low": None, "close": c,
                        "adj_close": None, "volume": None}
                       for d, c in (("2024-01-01", 10.0), ("2024-01-02", None),
                                    ("2024-01-03", 12.0))]}
        seen = []
        monkeypatch.setattr(stock_data, "daily_history",
                            lambda sym, params: seen.append((sym, params)) or history)
        got, rows = src.fetch_closes("AAA", {"range": "1mo"})
        assert seen == [("AAA", {"range": "1mo"})] and got is history
        assert rows == [(dt.date(2024, 1, 1), 10.0), (dt.date(2024, 1, 3), 12.0)]

    def test_notes_go_to_stderr(self, monkeypatch, capsys):
        history = {"source": "EODHD", "notes": ["limited to one year"], "symbol": "AAA",
                   "exchange": "X", "currency": "USD", "bars": []}
        monkeypatch.setattr(stock_data, "daily_history", lambda sym, params: history)
        src.fetch_closes("AAA", {})
        assert "Note: AAA: limited to one year" in capsys.readouterr().err


class TestMain:
    @pytest.fixture(autouse=True)
    def _capture_render(self, monkeypatch):
        calls = {}

        def fake_render(series, base_date, out_path, show, benchmark=None):
            calls["series"] = series
            calls["base_date"] = base_date
            calls["benchmark"] = benchmark

        monkeypatch.setattr(src, "render_chart", fake_render)
        self.render_calls = calls

    def test_all_symbols_fail_exits(self, monkeypatch, capsys):
        def boom(sym, params):
            raise requests.RequestException("nope")

        monkeypatch.setattr(src, "fetch_closes", boom)
        with pytest.raises(SystemExit):
            src.main(["AAA", "BBB"])
        assert "no price data found for any symbol" in capsys.readouterr().err

    def test_default_base_date_is_first_symbol_first_date(self, monkeypatch):
        data = {
            "AAA": [(dt.date(2024, 1, 1), 100.0), (dt.date(2024, 1, 2), 110.0)],
            "BBB": [(dt.date(2024, 1, 1), 50.0), (dt.date(2024, 1, 2), 40.0)],
        }
        monkeypatch.setattr(src, "fetch_closes", lambda sym, params: ({}, list(data[sym])))
        src.main(["AAA", "BBB"])
        assert self.render_calls["base_date"] == dt.date(2024, 1, 1)
        series = {name: values for name, _, values in self.render_calls["series"]}
        assert series["AAA"][0] == 100.0
        assert series["BBB"][1] == pytest.approx(80.0)

    def test_base_date_falls_back_when_first_symbol_missing(self, monkeypatch):
        def fetch(sym, params):
            if sym == "AAA":
                raise requests.RequestException("nope")
            return ({}, [(dt.date(2024, 2, 1), 10.0), (dt.date(2024, 2, 2), 20.0)])

        monkeypatch.setattr(src, "fetch_closes", fetch)
        src.main(["AAA", "BBB"])
        assert self.render_calls["base_date"] == dt.date(2024, 2, 1)

    def test_symbol_without_base_date_close_is_skipped(self, monkeypatch, capsys):
        def fetch(sym, params):
            if sym == "AAA":
                return ({}, [(dt.date(2024, 1, 1), 100.0), (dt.date(2024, 1, 2), 110.0)])
            return ({}, [(dt.date(2024, 1, 2), 50.0)])  # no close on 2024-01-01

        monkeypatch.setattr(src, "fetch_closes", fetch)
        src.main(["AAA", "BBB"])
        assert [name for name, _, _ in self.render_calls["series"]] == ["AAA"]
        assert "no settled close" in capsys.readouterr().err

    def test_invalid_base_date_exits(self, capsys):
        with pytest.raises(SystemExit):
            src.main(["AAA", "--base-date", "not-a-date"])
        assert "invalid date" in capsys.readouterr().err

    def test_last_zero_rejected_at_parse_time(self):
        with pytest.raises(SystemExit) as exc:
            src.main(["AAA", "--last", "0"])
        assert exc.value.code == 2


class TestBenchmark:
    DATA = {
        "AAA": [(dt.date(2024, 1, 2), 100.0), (dt.date(2024, 1, 3), 110.0)],
        "^IDX": [(dt.date(2024, 1, 1), 40.0), (dt.date(2024, 1, 2), 50.0),
                 (dt.date(2024, 1, 3), 55.0)],
    }

    @pytest.fixture(autouse=True)
    def _setup(self, monkeypatch):
        calls = {}

        def fake_render(series, base_date, out_path, show, benchmark=None):
            calls.update(series=series, base_date=base_date, benchmark=benchmark)

        fetched = []

        def fetch(sym, params):
            fetched.append(sym)
            if sym not in self.DATA:
                raise requests.RequestException("nope")
            return ({}, list(self.DATA[sym]))

        monkeypatch.setattr(src, "render_chart", fake_render)
        monkeypatch.setattr(src, "fetch_closes", fetch)
        self.calls, self.fetched = calls, fetched

    def test_benchmark_rebased_and_passed_separately(self):
        src.main(["AAA", "--benchmark", "^IDX"])
        assert [name for name, _, _ in self.calls["series"]] == ["AAA"]
        name, dates, values = self.calls["benchmark"]
        assert name == "^IDX"
        assert dates[0] == dt.date(2024, 1, 1)
        assert values[1:] == [100.0, pytest.approx(110.0)]

    def test_benchmark_does_not_set_default_base_date(self):
        # The benchmark starts a day earlier; the base still comes from AAA.
        src.main(["AAA", "--benchmark", "^IDX"])
        assert self.calls["base_date"] == dt.date(2024, 1, 2)

    def test_no_benchmark_by_default(self):
        src.main(["AAA"])
        assert self.calls["benchmark"] is None
        assert self.fetched == ["AAA"]

    def test_failed_benchmark_still_draws_chart(self, capsys):
        src.main(["AAA", "--benchmark", "^NOPE"])
        assert self.calls["benchmark"] is None
        assert [name for name, _, _ in self.calls["series"]] == ["AAA"]
        assert "failed to fetch prices for '^NOPE'" in capsys.readouterr().err

    def test_benchmark_without_base_date_close_is_dropped(self, capsys):
        # ^GAP was closed on AAA's first date (2024-01-02), e.g. a holiday.
        self.DATA = {**self.DATA, "^GAP": [(dt.date(2024, 1, 3), 7.0)]}
        src.main(["AAA", "--benchmark", "^GAP"])
        assert self.calls["benchmark"] is None
        assert [name for name, _, _ in self.calls["series"]] == ["AAA"]
        assert "'^GAP' has no settled close on 2024-01-02" in capsys.readouterr().err

    def test_benchmark_listed_as_symbol_is_drawn_once(self):
        src.main(["AAA", "^idx", "--benchmark", "^IDX"])
        assert [name for name, _, _ in self.calls["series"]] == ["AAA"]
        assert self.calls["benchmark"][0] == "^IDX"
        assert self.fetched == ["AAA", "^IDX"]

    def test_only_the_benchmark_exits_2(self, capsys):
        with pytest.raises(SystemExit) as exc:
            src.main(["^IDX", "--benchmark", "^IDX"])
        assert exc.value.code == 2
        assert "at least one symbol besides the --benchmark" in capsys.readouterr().err
        assert self.fetched == []

    def test_benchmark_alone_with_data_is_not_enough(self, capsys):
        with pytest.raises(SystemExit) as exc:
            src.main(["ZZZ", "--benchmark", "^IDX"])
        assert exc.value.code == 1
        assert "no price data found for any symbol" in capsys.readouterr().err


class TestRenderChart:
    def test_benchmark_line_is_dashed_and_labelled(self, tmp_path, monkeypatch):
        pytest.importorskip("matplotlib")
        import matplotlib.pyplot as plt

        lines = {}
        real_close = plt.close

        def grab(fig):
            for line in fig.axes[0].get_lines():
                lines[line.get_label()] = line
            real_close(fig)

        monkeypatch.setattr(plt, "close", grab)
        dates = [dt.date(2024, 1, 1), dt.date(2024, 1, 2)]
        out = tmp_path / "chart.png"
        src.render_chart([("AAA", dates, [100.0, 110.0])], dates[0], str(out), False,
                         benchmark=("^IDX", dates, [100.0, 105.0]))
        assert out.exists()
        bench = lines["^IDX (benchmark)"]
        assert bench.get_linestyle() == "--"
        assert bench.get_color() == src.BENCHMARK_COLOR
        assert lines["AAA"].get_linestyle() == "-"


class TestShowWithoutDisplay:
    def test_show_refused_before_fetching(self, monkeypatch, capsys):
        def no_fetch(*args, **kwargs):
            raise AssertionError("fetched prices despite --show being unusable")

        monkeypatch.setattr(stock_data, "daily_history", no_fetch)
        monkeypatch.setattr(src, "show_unavailable", lambda: "--show needs a display")
        with pytest.raises(SystemExit) as exc:
            src.main(["AAA", "BBB", "--show"])
        assert exc.value.code == 1
        assert capsys.readouterr().err.strip() == "Error: --show needs a display"

    def test_show_check_skipped_without_show(self, monkeypatch, capsys):
        def boom():
            raise AssertionError("checked the display without --show")

        monkeypatch.setattr(src, "show_unavailable", boom)
        monkeypatch.setattr(stock_data, "daily_history",
                            lambda *a, **k: (_ for _ in ()).throw(ValueError("stop here")))
        with pytest.raises(SystemExit) as exc:
            src.main(["AAA", "BBB"])
        assert exc.value.code == 1


class TestLoadCloses:
    def test_last_keeps_the_final_rows(self, monkeypatch):
        rows = [(dt.date(2024, 1, d), float(d)) for d in range(1, 6)]
        monkeypatch.setattr(src, "fetch_closes", lambda sym, params: ({}, rows))
        assert src.load_closes("AAA", {}, 2) == rows[-2:]

    def test_no_rows_warns_and_returns_none(self, monkeypatch, capsys):
        monkeypatch.setattr(src, "fetch_closes", lambda sym, params: ({}, []))
        assert src.load_closes("AAA", {}, None) is None
        assert capsys.readouterr().err.strip() == "Warning: no settled price data found for 'AAA'"

    @pytest.mark.parametrize("error", [requests.ConnectionError("down"), ValueError("bad"),
                                       KeyError("bars")])
    def test_fetch_failure_warns_and_returns_none(self, monkeypatch, capsys, error):
        def boom(sym, params):
            raise error

        monkeypatch.setattr(src, "fetch_closes", boom)
        assert src.load_closes("AAA", {}, None) is None
        assert "Warning: failed to fetch prices for 'AAA'" in capsys.readouterr().err


class TestMainExits:
    def test_no_symbol_has_the_given_base_date(self, monkeypatch, capsys):
        rows = [(dt.date(2024, 1, 2), 10.0), (dt.date(2024, 1, 3), 11.0)]
        monkeypatch.setattr(src, "fetch_closes", lambda sym, params: ({}, list(rows)))
        monkeypatch.setattr(src, "render_chart", lambda *a, **k: pytest.fail("rendered"))
        with pytest.raises(SystemExit) as exc:
            src.main(["AAA", "BBB", "--base-date", "2024-01-01"])
        assert exc.value.code == 1
        err = capsys.readouterr().err
        assert "Error: no symbol has a settled close on 2024-01-01" in err
        assert err.count("has no settled close on 2024-01-01, skipping") == 2

    def test_missing_matplotlib(self, monkeypatch, capsys):
        rows = [(dt.date(2024, 1, 1), 10.0)]
        monkeypatch.setattr(src, "fetch_closes", lambda sym, params: ({}, list(rows)))

        def no_mpl(*args, **kwargs):
            raise ImportError("No module named 'matplotlib'")

        monkeypatch.setattr(src, "render_chart", no_mpl)
        with pytest.raises(SystemExit) as exc:
            src.main(["AAA"])
        assert exc.value.code == 1
        assert capsys.readouterr().err.strip() == "Error: matplotlib is required (pip install matplotlib)"


class TestRenderChartOutput:
    @pytest.fixture
    def figure(self, monkeypatch):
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
        return kept

    def test_png_title_and_colours_cycle(self, figure, tmp_path, capsys):
        dates = [dt.date(2024, 1, 1), dt.date(2024, 1, 2)]
        count = len(src.COLOR_LINES) + 1  # one more than there are colours
        series = [(f"S{i}", dates, [100.0, 100.0 + i]) for i in range(count)]
        out = tmp_path / "rebased.png"
        src.render_chart(series, dates[0], str(out), False)
        assert out.read_bytes()[:4] == b"\x89PNG"
        assert capsys.readouterr().out.strip() == f"Wrote {out}"
        ax = figure["fig"].axes[0]
        assert ax.get_title(loc="left") == "Rebased to 2024-01-01"
        assert ax.get_ylabel() == "Rebased price (base = 100)"
        lines = {line.get_label(): line for line in ax.get_lines()}
        assert lines["S0"].get_color() == src.COLOR_LINES[0]
        assert lines[f"S{count - 1}"].get_color() == src.COLOR_LINES[0]  # cycled
        assert [t.get_text() for t in ax.get_legend().get_texts()][:2] == ["S0", "S1"]

    def test_show_opens_a_window_instead_of_writing(self, figure, tmp_path, monkeypatch, capsys):
        import matplotlib.pyplot as plt
        shown = []
        monkeypatch.setattr(plt, "show", lambda: shown.append(True))
        dates = [dt.date(2024, 1, 1)]
        out = tmp_path / "rebased.png"
        src.render_chart([("AAA", dates, [100.0])], dates[0], str(out), True)
        assert shown == [True]
        assert not out.exists() and capsys.readouterr().out == ""

    def test_main_end_to_end_with_last(self, figure, monkeypatch, tmp_path, capsys):
        rows = {"AAA": [(dt.date(2024, 1, d), 10.0 * d) for d in range(1, 6)],
                "BBB": [(dt.date(2024, 1, d), 5.0) for d in range(1, 6)]}
        monkeypatch.setattr(src, "fetch_closes", lambda sym, params: ({}, list(rows[sym])))
        out = tmp_path / "cmp.png"
        src.main(["AAA", "BBB", "--last", "2", "-o", str(out)])
        assert out.exists()
        ax = figure["fig"].axes[0]
        assert ax.get_title(loc="left") == "Rebased to 2024-01-04"  # first of the last 2
        aaa = next(line for line in ax.get_lines() if line.get_label() == "AAA")
        assert list(aaa.get_ydata()) == [100.0, pytest.approx(125.0)]
