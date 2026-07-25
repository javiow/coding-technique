"""GitHub Actions에서 PR diff를 GPT-4o로 리뷰하고 review.md로 저장한다."""

import json
import os
import urllib.request

MODEL = "gpt-4o"
MAX_DIFF_CHARS = 15000
NO_CHANGES_MESSAGE = "변경 사항이 없어 리뷰할 내용이 없습니다."

SCORE_MAX = {
    "security": 30,
    "scope": 20,
    "breaking_change": 20,
    "tests": 15,
    "migration": 15,
}

CATEGORY_LABELS = {
    "security": "보안",
    "scope": "스코프",
    "breaking_change": "Breaking Change",
    "tests": "테스트 커버리지",
    "migration": "마이그레이션",
}

# (이 점수 이하면 해당 등급) 오름차순으로 정렬되어야 한다.
RISK_BANDS = [
    (20, "🟢 낮음"),
    (40, "🟡 보통"),
    (60, "🟠 높음"),
    (100, "🔴 매우 높음"),
]

RISK_RUBRIC = """\
다음 기준으로 이 PR의 리스크를 각 항목별로 채점하라. 총점은 시스템이 합산하므로 \
너는 각 항목 점수만 정확히 매기고 근거를 한 문장으로 설명하면 된다.

1. 보안 (security) — 0~30점
   - 0점: 보안 표면에 영향 없는 변경
   - 30점: auth/권한 로직 변경, secret·암호화 관련 변경, 검증되지 않은 사용자 입력을 받는 \
새 외부 입력 경로 추가, 알려진 CVE가 있는 의존성 추가
   - 보안 이슈는 한 번 뚫리면 복구가 어려우므로 가장 높은 가중치를 둔다.

2. 스코프 (scope) — 0~20점
   - 변경된 파일 수·라인 수·영향받는 모듈 수에 비례해서 채점
   - 약 5개 파일/100줄 변경 = 낮은 점수, 30개 파일/2000줄 이상 = 만점에 근접
   - 큰 PR일수록 사람이 직접 리뷰해야 할 필요성이 커진다.

3. Breaking change — 0~20점
   - public API 시그니처 변경, DB 스키마 변경, 환경 변수 추가/제거, deprecated 마킹 여부로 채점
   - 하위 호환성을 깨는 정도가 클수록 높은 점수

4. 테스트 커버리지 (tests) — 0~15점 (신뢰도가 낮을수록 높은 점수)
   - 새로 추가된 코드에 대응하는 테스트가 없거나, 기존 테스트를 삭제했거나, \
커버리지가 하락한 것으로 보이면 높은 점수. 테스트가 충실히 추가되어 있으면 0점에 가깝게.

5. 마이그레이션 (migration) — 0~15점
   - DB 마이그레이션, 데이터 백필, 운영 환경 설정 변경이 동반되는지로 채점
   - 롤백이 어려운 변경일수록 높은 점수
"""

SYSTEM_PROMPT = f"""\
You are a senior software engineer reviewing a GitHub pull request diff. \
Point out bugs, security issues, and correctness problems. Respond in Korean.

{RISK_RUBRIC}

다음 JSON 형식으로만 응답하라. 다른 텍스트는 포함하지 마라.

{{
  "summary": "PR에 대한 2~3문장 요약",
  "issues": ["발견한 구체적 문제점", "..."],
  "scores": {{
    "security": {{"score": 0, "reason": "..."}},
    "scope": {{"score": 0, "reason": "..."}},
    "breaking_change": {{"score": 0, "reason": "..."}},
    "tests": {{"score": 0, "reason": "..."}},
    "migration": {{"score": 0, "reason": "..."}}
  }}
}}
"""


def truncate_diff(diff: str, max_chars: int = MAX_DIFF_CHARS) -> str:
    if len(diff) <= max_chars:
        return diff
    return diff[:max_chars] + "\n\n... (diff truncated)"


def build_payload(diff: str) -> dict:
    return {
        "model": MODEL,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"다음 PR diff를 리뷰해줘:\n\n{diff}"},
        ],
        "temperature": 0.2,
        "response_format": {"type": "json_object"},
    }


def call_openai(diff: str) -> str:
    req = urllib.request.Request(
        "https://api.openai.com/v1/chat/completions",
        data=json.dumps(build_payload(diff)).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        result = json.loads(resp.read())
    return result["choices"][0]["message"]["content"]


def empty_scores(reason: str) -> dict:
    return {cat: {"score": 0, "reason": reason} for cat in SCORE_MAX}


def parse_review(content: str) -> dict:
    """GPT가 반환한 JSON 문자열을 파싱하고 점수를 각 항목 범위로 clamp한다."""
    try:
        data = json.loads(content)
    except (json.JSONDecodeError, TypeError):
        return {
            "summary": content,
            "issues": [],
            "scores": empty_scores("채점 파싱 실패"),
        }

    raw_scores = data.get("scores") or {}
    scores = {}
    for cat, max_score in SCORE_MAX.items():
        entry = raw_scores.get(cat) or {}
        score = entry.get("score", 0)
        if not isinstance(score, (int, float)):
            score = 0
        scores[cat] = {
            "score": max(0, min(max_score, score)),
            "reason": entry.get("reason", ""),
        }

    return {
        "summary": data.get("summary", ""),
        "issues": data.get("issues") or [],
        "scores": scores,
    }


def compute_total(scores: dict) -> int:
    return sum(entry["score"] for entry in scores.values())


def risk_label(total: int) -> str:
    for threshold, label in RISK_BANDS:
        if total <= threshold:
            return label
    return RISK_BANDS[-1][1]


def review_diff(diff: str) -> dict:
    if not diff.strip():
        return {
            "summary": NO_CHANGES_MESSAGE,
            "issues": [],
            "scores": empty_scores("변경 없음"),
        }
    content = call_openai(truncate_diff(diff))
    return parse_review(content)


def format_comment(parsed: dict) -> str:
    scores = parsed["scores"]
    total = compute_total(scores)

    rows = "\n".join(
        f"| {CATEGORY_LABELS[cat]} | {scores[cat]['score']}/{max_score} | {scores[cat]['reason']} |"
        for cat, max_score in SCORE_MAX.items()
    )
    issues = "\n".join(f"- {issue}" for issue in parsed["issues"]) or "- (없음)"

    return f"""\
## \U0001f916 GPT 코드 리뷰

### 종합 리스크: {risk_label(total)} ({total}/100)

| 항목 | 점수 | 근거 |
|---|---|---|
{rows}

### 요약

{parsed['summary']}

### 발견된 이슈

{issues}
"""


def main() -> None:
    with open("diff.txt", "r", encoding="utf-8", errors="ignore") as f:
        diff = f.read()
    parsed = review_diff(diff)
    with open("review.md", "w", encoding="utf-8") as f:
        f.write(format_comment(parsed))


if __name__ == "__main__":
    main()
