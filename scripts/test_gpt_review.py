"""gpt_review.py 단위 테스트."""

import json
import sys
from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import gpt_review as gr


# ---------------------------------------------------------------------------
# truncate_diff
# ---------------------------------------------------------------------------

class TestTruncateDiff:
    def test_within_limit_unchanged(self):
        assert gr.truncate_diff("short diff", max_chars=100) == "short diff"

    def test_exact_boundary_unchanged(self):
        diff = "a" * 100
        assert gr.truncate_diff(diff, max_chars=100) == diff

    def test_over_limit_truncated_with_suffix(self):
        diff = "a" * 150
        result = gr.truncate_diff(diff, max_chars=100)
        assert result.startswith("a" * 100)
        assert "truncated" in result


# ---------------------------------------------------------------------------
# build_payload
# ---------------------------------------------------------------------------

class TestBuildPayload:
    def test_model_is_gpt4o(self):
        payload = gr.build_payload("diff content")
        assert payload["model"] == "gpt-4o"

    def test_includes_diff_in_user_message(self):
        payload = gr.build_payload("MY_DIFF_CONTENT")
        user_msg = next(m for m in payload["messages"] if m["role"] == "user")
        assert "MY_DIFF_CONTENT" in user_msg["content"]

    def test_requests_json_object_format(self):
        payload = gr.build_payload("diff")
        assert payload["response_format"] == {"type": "json_object"}


# ---------------------------------------------------------------------------
# call_openai
# ---------------------------------------------------------------------------

class TestCallOpenai:
    def _mock_response(self, content: str):
        body = json.dumps({"choices": [{"message": {"content": content}}]}).encode()
        cm = MagicMock()
        cm.__enter__.return_value.read.return_value = body
        return cm

    def test_uses_api_key_from_env(self):
        with patch.dict("os.environ", {"OPENAI_API_KEY": "sk-test"}):
            with patch("urllib.request.urlopen", return_value=self._mock_response("{}")) as mock_open:
                gr.call_openai("some diff")
            req = mock_open.call_args[0][0]
            assert req.get_header("Authorization") == "Bearer sk-test"

    def test_returns_message_content(self):
        with patch.dict("os.environ", {"OPENAI_API_KEY": "sk-test"}):
            with patch("urllib.request.urlopen", return_value=self._mock_response('{"summary": "ok"}')):
                result = gr.call_openai("some diff")
        assert result == '{"summary": "ok"}'


# ---------------------------------------------------------------------------
# parse_review
# ---------------------------------------------------------------------------

class TestParseReview:
    def _valid_payload(self, **overrides):
        scores = {cat: {"score": 5, "reason": f"{cat} reason"} for cat in gr.SCORE_MAX}
        scores.update(overrides.get("scores", {}))
        return json.dumps({
            "summary": overrides.get("summary", "요약입니다"),
            "issues": overrides.get("issues", ["issue 1"]),
            "scores": scores,
        })

    def test_valid_json_parsed(self):
        result = gr.parse_review(self._valid_payload())
        assert result["summary"] == "요약입니다"
        assert result["issues"] == ["issue 1"]
        assert result["scores"]["security"]["score"] == 5

    def test_clamps_score_above_max(self):
        content = self._valid_payload(scores={"security": {"score": 999, "reason": "x"}})
        result = gr.parse_review(content)
        assert result["scores"]["security"]["score"] == gr.SCORE_MAX["security"]

    def test_clamps_negative_score(self):
        content = self._valid_payload(scores={"scope": {"score": -5, "reason": "x"}})
        result = gr.parse_review(content)
        assert result["scores"]["scope"]["score"] == 0

    def test_missing_category_defaults_zero(self):
        content = json.dumps({"summary": "s", "issues": [], "scores": {}})
        result = gr.parse_review(content)
        assert result["scores"]["migration"]["score"] == 0

    def test_non_numeric_score_defaults_zero(self):
        content = self._valid_payload(scores={"tests": {"score": "high", "reason": "x"}})
        result = gr.parse_review(content)
        assert result["scores"]["tests"]["score"] == 0

    def test_invalid_json_falls_back(self):
        result = gr.parse_review("not valid json {{{")
        assert result["summary"] == "not valid json {{{"
        assert result["issues"] == []
        assert all(entry["score"] == 0 for entry in result["scores"].values())


# ---------------------------------------------------------------------------
# compute_total / risk_label
# ---------------------------------------------------------------------------

class TestComputeTotal:
    def test_sums_all_scores(self):
        scores = {cat: {"score": 1, "reason": ""} for cat in gr.SCORE_MAX}
        assert gr.compute_total(scores) == len(gr.SCORE_MAX)


class TestRiskLabel:
    @pytest.mark.parametrize("total,expected", [
        (0, "🟢 낮음"),
        (20, "🟢 낮음"),
        (21, "🟡 보통"),
        (40, "🟡 보통"),
        (41, "🟠 높음"),
        (60, "🟠 높음"),
        (61, "🔴 매우 높음"),
        (100, "🔴 매우 높음"),
    ])
    def test_boundaries(self, total, expected):
        assert gr.risk_label(total) == expected


# ---------------------------------------------------------------------------
# review_diff
# ---------------------------------------------------------------------------

class TestReviewDiff:
    def test_empty_diff_returns_no_changes(self):
        result = gr.review_diff("   \n  ")
        assert result["summary"] == gr.NO_CHANGES_MESSAGE
        assert all(entry["score"] == 0 for entry in result["scores"].values())

    def test_nonempty_diff_calls_openai_and_parses(self):
        fake_content = json.dumps({
            "summary": "요약",
            "issues": [],
            "scores": {cat: {"score": 1, "reason": ""} for cat in gr.SCORE_MAX},
        })
        with patch.object(gr, "call_openai", return_value=fake_content) as mock_call:
            result = gr.review_diff("+ added line")
        mock_call.assert_called_once_with("+ added line")
        assert result["summary"] == "요약"


# ---------------------------------------------------------------------------
# format_comment
# ---------------------------------------------------------------------------

class TestFormatComment:
    def _parsed(self, **overrides):
        scores = {cat: {"score": 0, "reason": "근거"} for cat in gr.SCORE_MAX}
        scores.update(overrides.get("scores", {}))
        return {
            "summary": overrides.get("summary", "요약 내용"),
            "issues": overrides.get("issues", ["문제 A"]),
            "scores": scores,
        }

    def test_contains_header(self):
        assert "GPT 코드 리뷰" in gr.format_comment(self._parsed())

    def test_contains_total_and_label(self):
        scores = {cat: {"score": 10, "reason": "r"} for cat in gr.SCORE_MAX}
        result = gr.format_comment(self._parsed(scores=scores))
        total = gr.compute_total(scores)
        assert f"{total}/100" in result
        assert gr.risk_label(total) in result

    def test_contains_all_category_rows(self):
        result = gr.format_comment(self._parsed())
        for label in gr.CATEGORY_LABELS.values():
            assert label in result

    def test_contains_summary(self):
        result = gr.format_comment(self._parsed(summary="이것은 요약"))
        assert "이것은 요약" in result

    def test_contains_issues(self):
        result = gr.format_comment(self._parsed(issues=["버그 발견"]))
        assert "버그 발견" in result

    def test_no_issues_shows_placeholder(self):
        result = gr.format_comment(self._parsed(issues=[]))
        assert "없음" in result


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

class TestMain:
    def test_writes_review_md(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "diff.txt").write_text("+ some change", encoding="utf-8")

        fake_parsed = {
            "summary": "요약",
            "issues": [],
            "scores": {cat: {"score": 0, "reason": ""} for cat in gr.SCORE_MAX},
        }
        with patch.object(gr, "review_diff", return_value=fake_parsed):
            gr.main()

        review = (tmp_path / "review.md").read_text(encoding="utf-8")
        assert "GPT 코드 리뷰" in review
        assert "요약" in review
