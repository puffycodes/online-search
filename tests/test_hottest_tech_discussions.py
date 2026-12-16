"""Tests for hottest_tech_discussions: story records, ranking, the text report, and main()."""

import json

import pytest
import requests

import hottest_tech_discussions as hn


class TestStoryToDict:
    def test_story_to_dict_full(self):
        story = {"title": "T", "score": 5, "descendants": 3, "time": 1704067200,
                 "url": "http://x", "id": 9}
        row = hn.story_to_dict(1, story)
        assert row["rank"] == 1
        assert row["comments"] == 3
        assert row["url"] == "http://x"
        assert row["discussion_url"] == "https://news.ycombinator.com/item?id=9"

    def test_story_to_dict_defaults(self):
        row = hn.story_to_dict(2, {"id": 7})
        assert row["title"] == "(no title)"
        assert row["score"] == 0
        assert row["comments"] == 0
        assert row["url"] == row["discussion_url"] == "https://news.ycombinator.com/item?id=7"


class TestGetHottest:
    def _wire(self, monkeypatch, stories_by_id, ids=None):
        ids = ids if ids is not None else sorted(stories_by_id)
        monkeypatch.setattr(hn, "fetch_json", lambda url: list(ids))
        monkeypatch.setattr(hn, "fetch_story", lambda i: stories_by_id.get(i))

    def test_filters_non_story_types(self, monkeypatch):
        self._wire(monkeypatch, {
            1: {"id": 1, "type": "story", "score": 10},
            2: {"id": 2, "type": "job", "score": 99},
            3: {"id": 3, "type": "story", "score": 5},
        })
        out = hn.get_hottest_tech_discussions(limit=10)
        assert [s["id"] for s in out] == [1, 3]

    def test_sorts_by_score_desc_and_limits(self, monkeypatch):
        self._wire(monkeypatch, {
            1: {"id": 1, "type": "story", "score": 10},
            2: {"id": 2, "type": "story", "score": 50},
            3: {"id": 3, "type": "story", "score": 30},
        })
        out = hn.get_hottest_tech_discussions(limit=2)
        assert [s["id"] for s in out] == [2, 3]

    def test_only_inspects_candidate_pool(self, monkeypatch):
        stories = {i: {"id": i, "type": "story", "score": i} for i in range(1, 60)}
        # id 99 has the top score but sits past the candidate pool slice
        stories[99] = {"id": 99, "type": "story", "score": 9999}
        ids = list(range(1, 60)) + [99]
        self._wire(monkeypatch, stories, ids=ids)
        out = hn.get_hottest_tech_discussions(limit=5)
        assert 99 not in [s["id"] for s in out]

    def test_candidate_pool_scales_with_limit(self, monkeypatch):
        fetched = []
        stories = {i: {"id": i, "type": "story", "score": i} for i in range(1, 301)}
        monkeypatch.setattr(hn, "fetch_json", lambda url: list(range(1, 301)))
        monkeypatch.setattr(hn, "fetch_story", lambda i: fetched.append(i) or stories[i])
        out = hn.get_hottest_tech_discussions(limit=50)
        assert len(fetched) == 50 * hn.CANDIDATE_POOL_FACTOR
        # 50 results, not capped at a fixed pool: the top scores in the first 200.
        assert [s["id"] for s in out] == list(range(200, 150, -1))


class TestMain:
    def test_json_output(self, monkeypatch, capsys):
        monkeypatch.setattr(
            hn, "get_hottest_tech_discussions",
            lambda limit: [{"id": 1, "title": "T", "score": 5, "descendants": 2,
                            "time": 1704067200, "url": "http://x"}],
        )
        hn.main(["--json"])
        rows = json.loads(capsys.readouterr().out)
        assert rows[0]["rank"] == 1 and rows[0]["title"] == "T"

    def test_error_exits(self, monkeypatch, capsys):
        def boom(limit):
            raise requests.RequestException("down")

        monkeypatch.setattr(hn, "get_hottest_tech_discussions", boom)
        with pytest.raises(SystemExit):
            hn.main(["--json"])
        assert json.loads(capsys.readouterr().err) == {"error": "down"}

    def test_empty_text(self, monkeypatch, capsys):
        monkeypatch.setattr(hn, "get_hottest_tech_discussions", lambda limit: [])
        hn.main([])
        assert "No stories found." in capsys.readouterr().out

    @pytest.mark.parametrize("bad", ["0", "-1", "abc"])
    def test_invalid_limit_exits_2_before_fetch(self, monkeypatch, bad):
        def fail(limit):
            raise AssertionError("should not fetch")

        monkeypatch.setattr(hn, "get_hottest_tech_discussions", fail)
        with pytest.raises(SystemExit) as exc:
            hn.main(["--limit", bad])
        assert exc.value.code == 2


STORY = {"id": 42, "type": "story", "title": "Show HN: A thing", "score": 321,
         "descendants": 87, "time": 1704067200, "url": "https://example.com/thing"}


class TestFormatStory:
    def test_text_block(self):
        row = hn.story_to_dict(3, STORY)
        assert hn.format_story(row) == (
            "3. Show HN: A thing\n"
            "   Score: 321  |  Comments: 87  |  Posted: 2024-01-01 00:00 UTC\n"
            "   Link: https://example.com/thing\n"
            "   Discussion: https://news.ycombinator.com/item?id=42"
        )

    def test_self_post_links_to_its_discussion(self):
        # Ask HN and other self-posts have no url: the link is the HN thread.
        row = hn.story_to_dict(1, {k: v for k, v in STORY.items() if k != "url"})
        block = hn.format_story(row)
        assert "   Link: https://news.ycombinator.com/item?id=42" in block
        assert block.endswith("   Discussion: https://news.ycombinator.com/item?id=42")


class TestRankingEdgeCases:
    def test_failed_story_fetch_dropped(self, monkeypatch):
        # hn.fetch_story returns None when one item can't be fetched.
        monkeypatch.setattr(hn, "fetch_json", lambda url: [1, 2, 3])
        monkeypatch.setattr(hn, "fetch_story",
                            lambda i: None if i == 2 else {"id": i, "type": "story", "score": i})
        assert [s["id"] for s in hn.get_hottest_tech_discussions(limit=10)] == [3, 1]

    def test_story_without_score_ranks_last(self, monkeypatch):
        stories = {1: {"id": 1, "type": "story"}, 2: {"id": 2, "type": "story", "score": 1}}
        monkeypatch.setattr(hn, "fetch_json", lambda url: [1, 2])
        monkeypatch.setattr(hn, "fetch_story", stories.get)
        assert [s["id"] for s in hn.get_hottest_tech_discussions(limit=10)] == [2, 1]

    def test_top_stories_url(self, monkeypatch):
        seen = []
        monkeypatch.setattr(hn, "fetch_json", lambda url: seen.append(url) or [])
        assert hn.get_hottest_tech_discussions(limit=3) == []
        assert seen == ["https://hacker-news.firebaseio.com/v0/topstories.json"]


class TestMainOutput:
    def two_stories(self, limit):
        second = dict(STORY, id=7, title="Second", score=12, descendants=1)
        return [STORY, second]

    def test_text_report(self, monkeypatch, capsys):
        monkeypatch.setattr(hn, "get_hottest_tech_discussions", self.two_stories)
        hn.main([])
        first = hn.format_story(hn.story_to_dict(1, STORY))
        second = hn.format_story(hn.story_to_dict(2, dict(STORY, id=7, title="Second",
                                                          score=12, descendants=1)))
        assert capsys.readouterr().out == (
            "Fetching the hottest technology discussions from Hacker News...\n\n"
            f"{first}\n\n{second}\n\n"
        )

    def test_json_has_no_progress_line_and_ranks_in_order(self, monkeypatch, capsys):
        monkeypatch.setattr(hn, "get_hottest_tech_discussions", self.two_stories)
        hn.main(["--json"])
        out = capsys.readouterr().out
        assert not out.startswith("Fetching")
        rows = json.loads(out)
        assert [(r["rank"], r["title"]) for r in rows] == [(1, "Show HN: A thing"), (2, "Second")]
        assert set(rows[0]) == {"rank", "title", "score", "comments", "posted", "url",
                                "discussion_url"}

    def test_empty_json_is_an_empty_list(self, monkeypatch, capsys):
        monkeypatch.setattr(hn, "get_hottest_tech_discussions", lambda limit: [])
        hn.main(["--json"])
        assert json.loads(capsys.readouterr().out) == []

    def test_limit_passed_through(self, monkeypatch, capsys):
        seen = []
        monkeypatch.setattr(hn, "get_hottest_tech_discussions",
                            lambda limit: seen.append(limit) or [])
        hn.main(["--limit", "25", "--json"])
        assert seen == [25]

    def test_default_limit(self, monkeypatch, capsys):
        seen = []
        monkeypatch.setattr(hn, "get_hottest_tech_discussions",
                            lambda limit: seen.append(limit) or [])
        hn.main(["--json"])
        assert seen == [hn.RESULTS_TO_SHOW] == [10]

    def test_error_in_text_mode(self, monkeypatch, capsys):
        def boom(limit):
            raise requests.RequestException("503 Server Error")

        monkeypatch.setattr(hn, "get_hottest_tech_discussions", boom)
        with pytest.raises(SystemExit) as exc:
            hn.main([])
        assert exc.value.code == 1
        assert capsys.readouterr().err.strip() == "Error: 503 Server Error"
