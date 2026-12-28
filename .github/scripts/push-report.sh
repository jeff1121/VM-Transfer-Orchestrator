#!/usr/bin/env bash
# 推送自動產生的報告 commit。
#
# 同一次 push 會同時觸發多個報告工作流程。較慢完成的一方推送時，遠端已多出
# 另一份報告，推送會因 non-fast-forward 被拒絕，因此失敗時先 rebase 到遠端
# 最新版本再重試。
#
# 用法：bash .github/scripts/push-report.sh <分支名稱>
set -euo pipefail

branch="${1:?缺少分支名稱}"
max_attempts=5
report_commit=$(git rev-parse HEAD)

for ((attempt = 1; attempt <= max_attempts; attempt++)); do
  if git push origin "HEAD:${branch}"; then
    # 切回推送前的版本，讓後續步驟仍檢查觸發本次執行的程式碼。
    git checkout --quiet --detach "${report_commit}"
    exit 0
  fi

  if ((attempt < max_attempts)); then
    echo "推送失敗（第 ${attempt} 次），同步遠端後重試。"
    sleep $((attempt * 2))
    # 同名報告（重新執行工作流程時）以本次產生的內容為準。
    git pull --rebase -X theirs origin "${branch}"
  fi
done

echo "::error::報告推送失敗，已嘗試 ${max_attempts} 次。"
exit 1
