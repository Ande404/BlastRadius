#!/usr/bin/env bash
# Put the files in proposal/ on a branch and open a pull request, or update the one that is open.
set -euo pipefail

month=$(jq -r .asOf proposal/meta.json | cut -c1-7)
[[ $month =~ ^20[0-9]{2}-[0-9]{2}$ ]] || { echo "::error::Unexpected month in meta.json"; exit 1; }
branch="data/$month"
title="Data for $month"

cp proposal/{packages.json,links.bin,meta.json} published/
git add published
if git diff --cached --quiet; then
  echo "The data is the same as on $BASE. Nothing to propose." | tee -a "$GITHUB_STEP_SUMMARY"
  exit 0
fi

git config user.name 'github-actions[bot]'
git config user.email '41898282+github-actions[bot]@users.noreply.github.com'
git switch --quiet --create "$branch"
git commit --quiet --message "$title"
git push --quiet --force origin "$branch"      # only this job writes to data/ branches

{
  cat proposal/summary.md
  printf '\n---\nMerge to put this live. Close it to skip this month: the site keeps its data.\n'
} > body.md
open=$(gh pr list --head "$branch" --base "$BASE" --state open --json number --jq '.[0].number // empty')
if [[ -n $open ]]; then
  gh pr edit "$open" --title "$title" --body-file body.md
elif ! gh pr create --base "$BASE" --head "$branch" --title "$title" --body-file body.md; then
  echo "::error::The new data is on branch $branch, but the pull request could not be opened. Allow it under Settings > Actions > General > Workflow permissions, then run this again."
  exit 1
fi
