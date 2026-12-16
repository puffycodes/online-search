"""Tests for web_search_duckduckgo: the ddgs / duckduckgo_search / neither import
paths and the backend each pins, fetch via DDGS, result flattening, and main()."""

import importlib
import json
import sys
import types

import pytest

import web_search_duckduckgo as wsd


class FakeDDGS:
    """Duck-type of ddgs.DDGS: a context manager exposing .text()."""

    def __init__(self, results=None, exception=None):
        self.results = results if results is not None else []
        self.exception = exception
        self.calls = []

    def __call__(self, *args, **kwargs):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def text(self, query, max_results=None, backend=None):
        self.calls.append((query, max_results, backend))
        if self.exception is not None:
            raise self.exception
        return self.results


class TestFetchResults:
    def test_returns_list_of_results(self, monkeypatch):
        fake = FakeDDGS(results=[{"title": "A"}, {"title": "B"}, {"title": "C"}])
        monkeypatch.setattr(wsd, "DDGS", fake)
        results = wsd.fetch_results("python", 3)
        assert results == [{"title": "A"}, {"title": "B"}, {"title": "C"}]
        assert fake.calls == [("python", 3, wsd.BACKEND)]

    def test_backend_pinned_to_duckduckgo(self, monkeypatch):
        # ddgs's default "auto" backend also scrapes Google, Yahoo and others
        # whose robots.txt disallows it; only DuckDuckGo may be queried.
        fake = FakeDDGS()
        monkeypatch.setattr(wsd, "DDGS", fake)
        wsd.fetch_results("python", 3)
        assert fake.calls[0][2] in ("duckduckgo", "html")

    def test_propagates_ddgs_exception(self, monkeypatch):
        fake = FakeDDGS(exception=wsd.DDGSException("202 Ratelimit"))
        monkeypatch.setattr(wsd, "DDGS", fake)
        with pytest.raises(wsd.DDGSException):
            wsd.fetch_results("python", 3)


class TestResultToDict:
    def test_full_item(self):
        item = {"title": "Python", "href": "http://x", "body": "line1\nline2"}
        row = wsd.result_to_dict(1, item)
        assert row == {
            "rank": 1,
            "title": "Python",
            "url": "http://x",
            "snippet": "line1 line2",
        }

    def test_missing_fields_use_defaults(self):
        row = wsd.result_to_dict(2, {})
        assert row["title"] == "(no title)"
        assert row["url"] == ""
        assert row["snippet"] == ""


class TestParseArgs:
    def test_defaults(self):
        args = wsd.parse_args(["python"])
        assert args.query == "python"
        assert args.limit == wsd.RESULTS_TO_SHOW
        assert args.json is False

    def test_flags(self):
        args = wsd.parse_args(["python", "--limit", "5", "--json"])
        assert args.limit == 5
        assert args.json is True

    def test_invalid_limit_rejected(self):
        with pytest.raises(SystemExit):
            wsd.parse_args(["python", "--limit", "0"])


class TestMain:
    def test_missing_dependency_exits_json(self, monkeypatch, capsys):
        monkeypatch.setattr(wsd, "DDGS", None)
        with pytest.raises(SystemExit) as exc:
            wsd.main(["python", "--json"])
        assert exc.value.code == 1
        err = json.loads(capsys.readouterr().err)
        assert "ddgs" in err["error"]

    def test_missing_dependency_exits_text(self, monkeypatch, capsys):
        monkeypatch.setattr(wsd, "DDGS", None)
        with pytest.raises(SystemExit):
            wsd.main(["python"])
        assert "ddgs" in capsys.readouterr().err

    def test_search_error_exits_json(self, monkeypatch, capsys):
        def boom(*a, **k):
            raise wsd.DDGSException("202 Ratelimit")

        monkeypatch.setattr(wsd, "fetch_results", boom)
        with pytest.raises(SystemExit) as exc:
            wsd.main(["python", "--json"])
        assert exc.value.code == 1
        assert json.loads(capsys.readouterr().err) == {"error": "202 Ratelimit"}

    def test_json_output(self, monkeypatch, capsys):
        monkeypatch.setattr(
            wsd, "fetch_results",
            lambda q, l: [{"title": "A", "href": "u", "body": "d"}],
        )
        wsd.main(["python", "--json"])
        rows = json.loads(capsys.readouterr().out)
        assert rows == [{"rank": 1, "title": "A", "url": "u", "snippet": "d"}]

    def test_no_results(self, monkeypatch, capsys):
        monkeypatch.setattr(wsd, "fetch_results", lambda q, l: [])
        wsd.main(["python"])
        assert "No results found." in capsys.readouterr().out

    def test_text_output(self, monkeypatch, capsys):
        monkeypatch.setattr(
            wsd, "fetch_results",
            lambda q, l: [{"title": "A", "href": "u", "body": "d"}],
        )
        wsd.main(["python"])
        out = capsys.readouterr().out
        assert "Searching for: python" in out
        assert "1. A" in out
        assert "u" in out


@pytest.fixture
def reimport(monkeypatch):
    """Reload web_search_duckduckgo with some packages made unimportable or faked;
    reload it again afterwards so later tests see the real ddgs import."""

    def load(**modules):
        for name, module in modules.items():
            monkeypatch.setitem(sys.modules, name, module)  # None = ImportError
        return importlib.reload(wsd)

    yield load
    monkeypatch.undo()
    importlib.reload(wsd)


def fake_duckduckgo_search():
    """Stand-ins for the old duckduckgo_search package and its exceptions module."""
    class DuckDuckGoSearchException(Exception):
        pass

    package = types.ModuleType("duckduckgo_search")
    package.DDGS = type("DDGS", (), {})
    exceptions = types.ModuleType("duckduckgo_search.exceptions")
    exceptions.DuckDuckGoSearchException = DuckDuckGoSearchException
    package.exceptions = exceptions
    return package, exceptions


class TestImportPaths:
    def test_ddgs_pins_its_duckduckgo_backend(self):
        ddgs = pytest.importorskip("ddgs")
        from ddgs.exceptions import DDGSException
        assert wsd.DDGS is ddgs.DDGS
        assert wsd.DDGSException is DDGSException
        assert wsd.BACKEND == "duckduckgo"

    def test_falls_back_to_duckduckgo_search_with_html_backend(self, reimport):
        package, exceptions = fake_duckduckgo_search()
        mod = reimport(**{"ddgs": None, "ddgs.exceptions": None,
                          "duckduckgo_search": package,
                          "duckduckgo_search.exceptions": exceptions})
        assert mod.DDGS is package.DDGS
        assert mod.DDGSException is exceptions.DuckDuckGoSearchException
        # The old package's name for DuckDuckGo's own HTML endpoint.
        assert mod.BACKEND == "html"

    def test_neither_package_leaves_ddgs_unset_and_main_explains(self, reimport, capsys):
        mod = reimport(**{"ddgs": None, "ddgs.exceptions": None,
                          "duckduckgo_search": None, "duckduckgo_search.exceptions": None})
        assert mod.DDGS is None and mod.BACKEND is None
        assert mod.DDGSException is Exception
        with pytest.raises(SystemExit) as exc:
            mod.main(["python"])
        assert exc.value.code == 1
        assert capsys.readouterr().err.strip() == (
            "Error: The 'ddgs' package is required. Install it with: pip install ddgs")

    def test_reload_restores_real_import(self):
        # Runs after the tests above: the fixture's teardown reloaded the real ddgs.
        pytest.importorskip("ddgs")
        assert wsd.BACKEND == "duckduckgo"


class TestSearchErrors:
    @pytest.mark.parametrize("name", ["RatelimitException", "TimeoutException"])
    def test_ddgs_subclasses_exit_1_in_text_mode(self, monkeypatch, capsys, name):
        exceptions = pytest.importorskip("ddgs.exceptions")
        error = getattr(exceptions, name)

        def boom(query, limit):
            raise error("https://html.duckduckgo.com/html 202 Ratelimit")

        monkeypatch.setattr(wsd, "fetch_results", boom)
        with pytest.raises(SystemExit) as exc:
            wsd.main(["python"])
        assert exc.value.code == 1
        captured = capsys.readouterr()
        assert "Searching for: python" in captured.out
        assert captured.err.strip() == "Error: https://html.duckduckgo.com/html 202 Ratelimit"

    def test_limit_passed_through_to_ddgs(self, monkeypatch, capsys):
        fake = FakeDDGS(results=[{"title": "A", "href": "u", "body": "d"}])
        monkeypatch.setattr(wsd, "DDGS", fake)
        wsd.main(["python", "--limit", "3", "--json"])
        assert fake.calls == [("python", 3, wsd.BACKEND)]
        assert json.loads(capsys.readouterr().out)[0]["rank"] == 1
