#!/usr/bin/env bash
# Production's input (docs/DEPLOY.md "How a release is fenced"): the image digests this commit's successful
# deploy run on main recorded when it built them (its `image-digests` artifact), into <digest dir>. Only a run
# of .github/workflows/deploy.yml for a push to main of this repository counts: not a pull request, a fork, a
# manual run or another workflow. The newest such run wins.
# Usage: infra/release_digests.sh <sha> <digest dir>   (gh with GH_TOKEN allowed `actions: read`, jq,
#   GITHUB_REPOSITORY)
set -euo pipefail

sha=$1
digests=$2

run=$(gh api "repos/$GITHUB_REPOSITORY/actions/workflows/deploy.yml/runs?head_sha=$sha&event=push&branch=main&status=success" |
  jq -r --arg repo "$GITHUB_REPOSITORY" --arg sha "$sha" '
    [.workflow_runs[]
     | select(.path == ".github/workflows/deploy.yml" and .event == "push" and .head_branch == "main"
              and .head_sha == $sha and .conclusion == "success" and .head_repository.full_name == $repo)]
    | max_by(.run_number) | .id // empty')
if [ -z "$run" ]; then
  echo "no successful deploy run on main (CI + staging) for $sha: release a commit staging passed" >&2
  exit 1
fi
gh run download "$run" --repo "$GITHUB_REPOSITORY" --name image-digests --dir "$digests"
echo "digests from deploy run $run on main: $(cd "$digests" && grep -H . api worker backup | tr '\n' ' ')"
