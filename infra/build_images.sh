#!/usr/bin/env bash
# Builds and pushes the api, worker and backup images of one commit (tag = the SHA), and writes each pushed
# digest to <digest dir>/<image>. The workflow keeps that folder as the run's `image-digests` artifact: the
# only digests staging and later production deploy (docs/DEPLOY.md "How a release is fenced").
# An existing SHA tag is accepted only at the digest already recorded in <digest dir>: by an earlier attempt
# of this run, or, for a manual run, by the push run on main that built and staged this commit (the workflow
# fetches and checks those first). Anything else stops the build: someone else pushed that tag.
# Usage, from the backend root: infra/build_images.sh <sha> <digest dir>
#   (AWS credentials of the staging deploy role, REGISTRY, docker buildx, jq)
set -euo pipefail

sha=$1
digests=$2
mkdir -p "$digests"

for image in api worker backup; do
  repo="workoutiq-$image"
  pushed=$(aws ecr describe-images --repository-name "$repo" --image-ids "imageTag=$sha" \
    --query 'imageDetails[0].imageDigest' --output text 2> /dev/null || true)
  if [ -n "$pushed" ]; then
    recorded=$(cat "$digests/$image" 2> /dev/null || true)
    if [ "$pushed" != "$recorded" ]; then
      echo "$repo:$sha is $pushed, not a digest this run recorded (recorded: ${recorded:-nothing})" >&2
      exit 1
    fi
    echo "$repo:$sha = $pushed (already pushed, as recorded)"
    continue
  fi
  # --provenance=false: one image manifest, so the digest buildx reports is the one ECR lists.
  docker buildx build --target "$image" --build-context seed=../fitzone-design/data -f docker/Dockerfile \
    --provenance=false --metadata-file "$digests/$image.json" -t "$REGISTRY/$repo:$sha" --push .
  jq -r '."containerimage.digest"' "$digests/$image.json" > "$digests/$image"
  rm "$digests/$image.json"
  echo "$repo:$sha = $(cat "$digests/$image")"
done
