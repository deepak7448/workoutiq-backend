#!/usr/bin/env bash
# Adds a tag to the api, worker and backup images of one commit, at exactly the digests recorded when they were
# built (<digest dir>/<image>, from infra/build_images.sh): `staged-<sha>` after a staging deploy passed,
# `release-<sha>` before production deploys it (docs/DEPLOY.md "How a release is fenced").
# Stops (exit 1) when <from tag> isn't on the recorded digest, or <to tag> already exists on another digest:
# a tag someone else wrote. Tags are immutable in ECR, so that commit can't be released: release a new one.
# A re-run finds its own tags and changes nothing.
# Usage: infra/tag_images.sh <from tag> <to tag> <digest dir>   (AWS credentials of the deploy role; aws CLI, jq)
set -euo pipefail

from=$1
to=$2
digests=$3
types=(application/vnd.oci.image.manifest.v1+json application/vnd.docker.distribution.manifest.v2+json
       application/vnd.oci.image.index.v1+json application/vnd.docker.distribution.manifest.list.v2+json)

# The digest behind repo:tag, or nothing when there is no such tag.
digest_of() {
  aws ecr describe-images --repository-name "$1" --image-ids "imageTag=$2" \
    --query 'imageDetails[0].imageDigest' --output text 2> /dev/null || true
}

# Everything is checked before anything is tagged: a refused commit gets no new tag at all.
declare -A want
todo=()
for image in api worker backup; do
  repo="workoutiq-$image"
  want[$image]=$(cat "$digests/$image")
  if [ "$(digest_of "$repo" "$from")" != "${want[$image]}" ]; then
    echo "$repo:$from isn't ${want[$image]}, the digest recorded when this commit was built" >&2
    exit 1
  fi
  existing=$(digest_of "$repo" "$to")
  if [ -z "$existing" ]; then
    todo+=("$image")
  elif [ "$existing" != "${want[$image]}" ]; then
    echo "$repo:$to is $existing, not ${want[$image]}: a tag this commit's run didn't write" >&2
    exit 1
  else
    echo "$repo:$to = ${want[$image]} (already there)"
  fi
done

for image in "${todo[@]}"; do
  repo="workoutiq-$image"
  image_json=$(aws ecr batch-get-image --repository-name "$repo" --image-ids "imageDigest=${want[$image]}" \
    --accepted-media-types "${types[@]}" --output json)
  got=$(aws ecr put-image --repository-name "$repo" --image-tag "$to" \
    --image-manifest "$(jq -r '.images[0].imageManifest' <<< "$image_json")" \
    --image-manifest-media-type "$(jq -r '.images[0].imageManifestMediaType' <<< "$image_json")" \
    --query image.imageId.imageDigest --output text)
  # The same bytes give the same digest: anything else would be a different image under the new tag.
  if [ "$got" != "${want[$image]}" ]; then
    echo "$repo:$to is $got, not ${want[$image]}" >&2
    exit 1
  fi
  echo "$repo:$to = $got"
done
