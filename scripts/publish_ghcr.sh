#!/usr/bin/env bash
# Публикация финальных образов в ghcr.io/bugyary (token: ghcr_io_pat.txt в корне репо, gitignored)
set -euo pipefail
cd /Users/bug/IdeaProjects/mediafarm
PAT_FILE=ghcr_io_pat.txt
[ -f "$PAT_FILE" ] || { echo "PUT-PAT-FIRST: создай $PAT_FILE (fine-grained PAT с allowed repo или classic с write:packages)"; exit 1; }
cat "$PAT_FILE" | docker login ghcr.io -u bugyary --password-stdin >/dev/null 2>&1 && echo LOGIN-OK || { echo LOGIN-FAIL; exit 1; }

declare -A MAP=(
  [mediafarm/ui:dev]=ghcr.io/bugyary/mf-ui:latest
  [mediafarm/watcher:dev]=ghcr.io/bugyary/mf-watcher:latest
  [mediafarm/worker:dev-cpu]=ghcr.io/bugyary/mf-wrk-cpu:latest
  [mediafarm/worker:dev-cuda]=ghcr.io/bugyary/mf-wrk-gpu:latest
  [mediafarm/migrations:dev]=ghcr.io/bugyary/mf-migrations:latest
)
for src in "${!MAP[@]}"; do docker tag "$src" "${MAP[$src]}"; done
for src in "${!MAP[@]}"; do
  echo "PUSH ${MAP[$src]} …"
  docker push "${MAP[$src]}" 2>&1 | tail -1
done
echo "PUBLISH-DONE"
# токен с диска после публикации не держим
shred -u "$PAT_FILE" 2>/dev/null || rm -f "$PAT_FILE"
