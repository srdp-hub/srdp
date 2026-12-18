#!/usr/bin/env bash
# Tags the signed digest of every built image as VERSION, and as latest when STABLE is true.
# Reads one file per image from DIGESTS_DIR (default: digests), named after the image and holding its digest.
# A version tag never moves. A tag that already points at the digest is skipped, so a re-run finishes a release.
# latest moves only after every image has its version tag.
set -euo pipefail

: "${VERSION:?VERSION is required}"
: "${STABLE:?STABLE is required}"
DIGESTS_DIR="${DIGESTS_DIR:-digests}"
REGISTRY="${REGISTRY:-ghcr.io/srdp-hub}"

# Prints nothing for a missing tag, and fails on any other error.
current_digest() {
  local out
  if out=$(regctl image digest "$1" 2>&1); then
    echo "$out"
  elif [[ "$out" != *"[http 404]"* ]]; then
    echo "::error::Cannot read $1: $out" >&2
    return 1
  fi
}

shopt -s nullglob
files=("$DIGESTS_DIR"/*)
if [ "${#files[@]}" -eq 0 ]; then
  echo "::error::$DIGESTS_DIR holds no digests, refusing to tag." >&2
  exit 1
fi

for file in "${files[@]}"; do
  if ! grep -qxE 'sha256:[0-9a-f]{64}' "$file" || [ "$(wc -l < "$file")" -gt 1 ]; then
    echo "::error::$file does not hold exactly one sha256 digest, refusing to tag." >&2
    exit 1
  fi
done

# Check every image before changing any tag.
for file in "${files[@]}"; do
  image="$REGISTRY/$(basename "$file")"
  existing=$(current_digest "$image:$VERSION")
  if [ -n "$existing" ] && [ "$existing" != "$(cat "$file")" ]; then
    echo "::error::$image:$VERSION already points at $existing, refusing to move a version tag." >&2
    exit 1
  fi
done

tag_all() {
  local file image digest current tagged
  for file in "${files[@]}"; do
    image="$REGISTRY/$(basename "$file")"
    digest=$(cat "$file")
    current=$(current_digest "$image:$1")
    if [ "$current" = "$digest" ]; then
      echo "$image:$1 already points at $digest"
      continue
    fi
    regctl image copy --referrers "$image@$digest" "$image:$1"
    tagged=$(current_digest "$image:$1")
    if [ "$tagged" != "$digest" ]; then
      echo "::error::$image:$1 points at ${tagged:-nothing}, not at $digest." >&2
      exit 1
    fi
  done
}

tag_all "$VERSION"
if [ "$STABLE" = "true" ]; then
  tag_all latest
fi
