"""Tests for stock_tech_buzz_agent: name normalisation, title matching, aggregation, and main()."""

import json

import pytest
import requests

import stock_tech_buzz_agent as agent


class TestNormalizeCompanyName:
    @pytest.mark.parametrize("raw,expected", [
        ("NVIDIA Corporation", "NVIDIA"),
        ("Apple Inc.", "Apple"),
        ("Nu Holdings Ltd.", "Nu Holdings"),
        ("Ford Motor Company", "Ford Motor"),
        ("APPLE INC", "APPLE"),
        ("Berkshire Hathaway", "Berkshire Hathaway"),
        ("  Tesla, Inc.  ", "Tesla"),
    ])
    def test_strips_one_outer_suffix(self, raw, expected):
        assert agent.normalize_company_name(raw) == expected


class TestStockMentionsInTitle:
    def test_symbol_whole_word_match(self):
        assert agent.stock_mentions_in_title({"symbol": "NVDA"}, "NVDA earnings beat") is True

    def test_symbol_match_is_case_sensitive(self):
        quote = {"symbol": "NVDA", "name": "NVIDIA"}
        assert agent.stock_mentions_in_title(quote, "the nvda rumor") is False

    def test_ambiguous_symbol_not_matched(self):
        assert agent.stock_mentions_in_title({"symbol": "AI", "name": "C3.ai"},
                                             "AI is everywhere") is False

    def test_company_name_match_case_insensitive(self):
        quote = {"symbol": "NVDA", "name": "NVIDIA Corporation"}
        assert agent.stock_mentions_in_title(quote, "Why nvidia keeps winning") is True

    def test_no_substring_false_positive(self):
        quote = {"symbol": "XOM", "name": "Exxon"}
        assert agent.stock_mentions_in_title(quote, "Exxonmobil posts profit") is False

    def test_short_name_below_three_chars_skipped(self):
        assert agent.stock_mentions_in_title({"symbol": "GO", "name": "GO"},
                                             "GO GO GO") is False

    def test_no_match(self):
        assert agent.stock_mentions_in_title({"symbol": "TSLA", "name": "Tesla"},
                                             "Apple ships new laptop") is False


class TestGetTopVolumeStocks:
    def test_dedupes_across_exchanges(self, monkeypatch):
        by_exchange = {
            "nyse": [{"symbol": "AAA"}, {"symbol": "BBB"}],
            "nasdaq": [{"symbol": "AAA"}, {"symbol": "CCC"}],
        }
        seen = []
        monkeypatch.setattr(agent.stock_data, "top_movers",
                            lambda ex, metric, limit: seen.append((ex, metric, limit))
                            or {"source": "Test", "notes": [], "movers": list(by_exchange[ex])})
        stocks = agent.get_top_volume_stocks(limit_per_exchange=5)
        assert seen == [("nyse", "volume", 5), ("nasdaq", "volume", 5)]
        assert [s["symbol"] for s in stocks] == ["AAA", "BBB", "CCC"]
        assert stocks[0]["_exchange"] == "nyse"
        assert stocks[2]["_exchange"] == "nasdaq"


class TestFindStockBuzz:
    def test_matches_stock_to_discussion(self, monkeypatch):
        monkeypatch.setattr(agent, "get_top_volume_stocks",
                            lambda limit_per_exchange: [
                                {"symbol": "NVDA", "name": "NVIDIA", "_exchange": "nasdaq"}])
        monkeypatch.setattr(agent.hn, "get_hottest_tech_discussions",
                            lambda limit: [{"title": "NVDA soars on earnings", "score": 100},
                                           {"title": "Rust 2.0 released", "score": 90}])
        results, stocks, discussions = agent.find_stock_buzz()
        assert len(results) == 1
        assert results[0]["stock"]["symbol"] == "NVDA"
        assert len(results[0]["discussions"]) == 1

    def test_no_overlap(self, monkeypatch):
        monkeypatch.setattr(agent, "get_top_volume_stocks",
                            lambda limit_per_exchange: [
                                {"symbol": "TSLA", "name": "Tesla", "_exchange": "nasdaq"}])
        monkeypatch.setattr(agent.hn, "get_hottest_tech_discussions",
                            lambda limit: [{"title": "Apple ships laptop", "score": 10}])
        results, _, _ = agent.find_stock_buzz()
        assert results == []


class TestResultToDict:
    def test_shape(self):
        result = {
            "stock": {"symbol": "NVDA", "name": "NVIDIA", "exchange": "NasdaqGS",
                      "volume": 5, "price": 1.0, "change_percent": 2.0, "currency": "USD",
                      "_exchange": "nasdaq"},
            "discussions": [{"title": "T", "score": 3, "descendants": 4, "id": 9}],
        }
        row = agent.result_to_dict(result)
        assert (row["symbol"], row["name"]) == ("NVDA", "NVIDIA")
        assert row["exchange"] == "NASDAQ"  # the market asked for, not the listing
        assert (row["volume"], row["price"], row["change_percent"]) == (5, 1.0, 2.0)
        assert row["discussions"][0]["discussion_url"] == "https://news.ycombinator.com/item?id=9"


    def test_missing_values_default(self):
        stock = {"symbol": None, "name": None, "exchange": None, "volume": None,
                 "price": None, "change_percent": None, "currency": None, "_exchange": "nyse"}
        row = agent.result_to_dict({"stock": stock, "discussions": []})
        assert (row["symbol"], row["name"], row["volume"], row["price"],
                row["change_percent"]) == ("?", "(unknown)", 0, 0, 0)


class TestMain:
    def test_json_no_overlap(self, monkeypatch, capsys):
        monkeypatch.setattr(agent, "find_stock_buzz", lambda **k: ([], [1, 2], [3, 4]))
        agent.main(["--json"])
        assert json.loads(capsys.readouterr().out) == []

    def test_error_exits(self, monkeypatch, capsys):
        def boom(**k):
            raise requests.RequestException("down")

        monkeypatch.setattr(agent, "find_stock_buzz", boom)
        with pytest.raises(SystemExit):
            agent.main(["--json"])
        assert json.loads(capsys.readouterr().err) == {"error": "down"}

    def test_malformed_payload_exits_json(self, monkeypatch, capsys):
        def boom(**k):
            raise KeyError("finance")

        monkeypatch.setattr(agent, "find_stock_buzz", boom)
        with pytest.raises(SystemExit) as exc:
            agent.main(["--json"])
        assert exc.value.code == 1
        assert "error" in json.loads(capsys.readouterr().err)

    def test_text_shows_price_change_and_comments(self, monkeypatch, capsys):
        stock = {"symbol": "NVDA", "name": "NVIDIA Corporation", "exchange": "NasdaqGS",
                 "volume": 1234567, "price": 120.5, "change_percent": -2.25,
                 "currency": "USD", "_exchange": "nasdaq"}
        story = {"id": 1, "title": "NVDA ships a chip", "score": 300, "descendants": 45}
        monkeypatch.setattr(
            agent, "find_stock_buzz",
            lambda **k: ([{"stock": stock, "discussions": [story]}], [stock], [story]),
        )
        agent.main([])
        out = capsys.readouterr().out
        assert "Volume: 1,234,567" in out
        assert "Price: 120.50" in out
        assert "Change: -2.25%" in out
        assert "Comments: 45" in out

    @pytest.mark.parametrize("flag", ["--stock-limit", "--discussion-limit"])
    @pytest.mark.parametrize("bad", ["0", "-1", "abc"])
    def test_invalid_limit_exits_2_before_fetch(self, monkeypatch, flag, bad):
        def fail(**k):
            raise AssertionError("should not fetch")

        monkeypatch.setattr(agent, "find_stock_buzz", fail)
        with pytest.raises(SystemExit) as exc:
            agent.main([flag, bad])
        assert exc.value.code == 2


class TestMainText:
    STOCK = {"symbol": "NVDA", "name": "NVIDIA Corporation", "volume": 1234567, "price": 120.5,
             "change_percent": -2.25, "_exchange": "nasdaq"}
    OTHER = {"symbol": "F", "name": "Ford Motor Company", "volume": 9_000_000, "price": 11.0,
             "change_percent": 0.5, "_exchange": "nyse"}
    STORY = {"id": 1, "title": "NVDA ships a chip", "score": 300, "descendants": 45}

    def test_no_overlap_names_the_counts(self, monkeypatch, capsys):
        monkeypatch.setattr(agent, "find_stock_buzz", lambda **k: ([], [1, 2, 3], [4, 5]))
        agent.main([])
        assert capsys.readouterr().out.splitlines()[-1] == (
            "No overlap found between the top 3 volume stocks and the top 2 tech discussions.")

    def test_progress_line_and_limits_passed(self, monkeypatch, capsys):
        seen = {}
        monkeypatch.setattr(agent, "find_stock_buzz", lambda **k: seen.update(k) or ([], [], []))
        agent.main(["--stock-limit", "5", "--discussion-limit", "40"])
        assert seen == {"limit_per_exchange": 5, "discussion_limit": 40}
        assert capsys.readouterr().out.startswith(
            "Fetching top 5 NYSE + top 5 Nasdaq stocks by volume, and searching the "
            "top 40 tech discussions...\n\n")

    def test_json_has_no_progress_line(self, monkeypatch, capsys):
        monkeypatch.setattr(agent, "find_stock_buzz", lambda **k: ([], [], []))
        agent.main(["--json"])
        assert capsys.readouterr().out.strip() == "[]"

    def test_ranked_blocks_with_blank_lines(self, monkeypatch, capsys):
        results = [{"stock": self.STOCK, "discussions": [self.STORY]},
                   {"stock": self.OTHER, "discussions": [dict(self.STORY, id=2, title="Ford EV")]}]
        monkeypatch.setattr(agent, "find_stock_buzz",
                            lambda **k: (results, [self.STOCK, self.OTHER], [self.STORY]))
        agent.main([])
        out = capsys.readouterr().out
        first = agent.format_result(1, agent.result_to_dict(results[0]))
        second = agent.format_result(2, agent.result_to_dict(results[1]))
        assert out.endswith(f"{first}\n\n{second}\n\n")
        assert first.splitlines() == [
            "1. NVDA - NVIDIA Corporation (NASDAQ)",
            "   Volume: 1,234,567  |  Price: 120.50  |  Change: -2.25%",
            '   - "NVDA ships a chip" (Score: 300, Comments: 45)',
            "     https://news.ycombinator.com/item?id=1",
        ]
        assert "Change: +0.50%" in second  # a gain gets its sign

    def test_error_in_text_mode(self, monkeypatch, capsys):
        def boom(**k):
            raise ValueError("screener answered with no quotes")

        monkeypatch.setattr(agent, "find_stock_buzz", boom)
        with pytest.raises(SystemExit) as exc:
            agent.main([])
        assert exc.value.code == 1
        assert capsys.readouterr().err.strip() == "Error: screener answered with no quotes"
