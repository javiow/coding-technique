#!/bin/bash
# Commit Review Guard — PreToolUse[Bash, "git commit*"]
# staged 변경사항의 해시와 마지막으로 통과한 /review 결과의 해시를 비교해,
# 리뷰 이후 변경이 없을 때만 커밋을 허용한다. (/review 통과 시 review.md가 마커를 기록)

MARKER="$CLAUDE_PROJECT_DIR/.claude/.review-passed"

# git 저장소가 아니거나 staged 변경이 없으면 이 훅의 대상이 아님 — git 자체가 처리하도록 통과
if ! git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  exit 0
fi

if git diff --staged --quiet 2>/dev/null; then
  exit 0
fi

# /review 마지막 단계와 동일한 방식으로 해시를 계산해야 값이 일치한다
STAGED_HASH=$(git diff --staged | sha256sum | cut -d' ' -f1)

if [ -f "$MARKER" ] && [ "$(cat "$MARKER")" = "$STAGED_HASH" ]; then
  exit 0
fi

cat << 'EOF'
{
  "hookSpecificOutput": {
    "hookEventName": "PreToolUse",
    "permissionDecision": "deny",
    "permissionDecisionReason": "COMMIT GUARD: staged 변경사항이 아직 리뷰를 통과하지 않았습니다. /review 를 먼저 실행해 체크리스트를 통과시킨 뒤 다시 커밋하세요."
  }
}
EOF
