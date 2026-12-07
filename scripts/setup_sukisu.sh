#!/usr/bin/env bash
# Usage: bash scripts/setup_sukisu.sh kernel_workspace true|false
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/sukisu_sources.env"

WORKSPACE="$(cd -- "${1:?kernel workspace required}" && pwd)"
SUSFS="${2:?SUSFS true or false required}"
case "$SUSFS" in
  true) BRANCH=builtin ;;
  false) BRANCH=main ;;
  *) echo "SUSFS must be true or false" >&2; exit 1 ;;
esac
test -d "$WORKSPACE/common/drivers"
test ! -e "$WORKSPACE/KernelSU" || { echo 'KernelSU already exists; use a clean workspace' >&2; exit 1; }

# The project moved from the Forgejo mirror to GitHub. Keep the mirror as a
# commit-level fallback because an already-published manager-ci build can point
# to a commit that has not been copied into the renamed GitHub repository yet.
clone_source() {
  local url="$1"
  rm -rf "$WORKSPACE/KernelSU"
  if git clone --filter=blob:none --no-tags --no-checkout --single-branch --branch main \
    "$url" "$WORKSPACE/KernelSU"; then
    return 0
  fi
  rm -rf "$WORKSPACE/KernelSU"
  git clone --no-tags --no-checkout --single-branch --branch main \
    "$url" "$WORKSPACE/KernelSU"
}

if clone_source "$SUKISU_REPOSITORY"; then
  SOURCE_REMOTE=origin
else
  echo "Official SukiSU-Nova repository unavailable; using the historical CI mirror" >&2
  clone_source "$SUKISU_REPOSITORY_FALLBACK"
  SOURCE_REMOTE=origin
fi

if [[ -n "${SUKISU_REPOSITORY_FALLBACK:-}" && "$SOURCE_REMOTE" != ci-source ]]; then
  git -C "$WORKSPACE/KernelSU" remote add ci-source "$SUKISU_REPOSITORY_FALLBACK"
fi

fetch_source_branch() {
  local remote="$1" branch="$2"
  if ! git -C "$WORKSPACE/KernelSU" fetch --filter=blob:none --no-tags "$remote" \
    "+refs/heads/$branch:refs/remotes/$remote/$branch"; then
    git -C "$WORKSPACE/KernelSU" fetch --no-tags "$remote" \
      "+refs/heads/$branch:refs/remotes/$remote/$branch"
  fi
}

fetch_source_branch "$SOURCE_REMOTE" main
CURRENT_MAIN_COMMIT="$(git -C "$WORKSPACE/KernelSU" rev-parse "refs/remotes/$SOURCE_REMOTE/main")"
git -C "$WORKSPACE/KernelSU" cat-file -e "$CURRENT_MAIN_COMMIT^{commit}"
test "$(git -C "$WORKSPACE/KernelSU" rev-parse --is-shallow-repository)" = false

# Select the remote that contains the commit named by the current manager-ci
# manifest. This prevents a new APK from being paired with an unrelated source
# history after a repository migration.
select_target_source() {
  local target="$1" remote
  local remotes=("$SOURCE_REMOTE")
  if git -C "$WORKSPACE/KernelSU" remote get-url ci-source >/dev/null 2>&1 &&
      [[ "$SOURCE_REMOTE" != ci-source ]]; then
    remotes+=(ci-source)
  fi
  for remote in "${remotes[@]}"; do
    if ! fetch_source_branch "$remote" main; then
      continue
    fi
    if git -C "$WORKSPACE/KernelSU" cat-file -e "$target^{commit}" 2>/dev/null &&
        git -C "$WORKSPACE/KernelSU" merge-base --is-ancestor "$target" \
          "refs/remotes/$remote/main"; then
      SOURCE_REMOTE="$remote"
      CURRENT_MAIN_COMMIT="$(git -C "$WORKSPACE/KernelSU" rev-parse "refs/remotes/$remote/main")"
      return 0
    fi
  done
  return 1
}

refresh_main() {
  fetch_source_branch "$SOURCE_REMOTE" main || return 1
  CURRENT_MAIN_COMMIT="$(git -C "$WORKSPACE/KernelSU" rev-parse "refs/remotes/$SOURCE_REMOTE/main")" || return 1
  git -C "$WORKSPACE/KernelSU" cat-file -e "$CURRENT_MAIN_COMMIT^{commit}" || return 1
}

RELEASE_JSON="$WORKSPACE/manager-ci.json"
for attempt in $(seq 1 "$SUKISU_CI_MAX_ATTEMPTS"); do
  if ! refresh_main; then
    if [[ "$attempt" -eq "$SUKISU_CI_MAX_ATTEMPTS" ]]; then
      echo "Unable to refresh SukiSU-Nova main after $attempt attempts" >&2
      exit 1
    fi
    echo "Unable to refresh SukiSU-Nova main; retrying ($attempt/$SUKISU_CI_MAX_ATTEMPTS)" >&2
    sleep "$SUKISU_CI_RETRY_SECONDS"
    continue
  fi

  # Resolve a single consistent release through the current official link.
  # Permanent 403/invalid endpoints fail explicitly instead of waiting for a
  # CI build that cannot repair a frozen publishing repository.
  if python3 "$SCRIPT_DIR/resolve_sukisu_ci.py" \
    --anchor-url "$SUKISU_CI_API/releases/tags/$SUKISU_CI_TAG" \
    --fallback-release-url "$SUKISU_CI_FALLBACK_RELEASE_URL" \
    --tag "$SUKISU_CI_TAG" --output "$RELEASE_JSON"; then
    manager_target="$(jq -r '.target' "$RELEASE_JSON")"
    manager_version="$(jq -r '.version' "$RELEASE_JSON")"
    manager_release_url="$(jq -r '.release_url' "$RELEASE_JSON")"
    manager_asset_name="$(jq -r '.asset.name' "$RELEASE_JSON")"
    manager_asset_url="$(jq -r '.asset.url' "$RELEASE_JSON")"
    if select_target_source "$manager_target"; then
      MAIN_COMMIT="$manager_target"
      COUNT="$(git -C "$WORKSPACE/KernelSU" rev-list --count "$manager_target")"
      VERSION="$manager_version"
      break
    fi
    echo "Published CI $manager_version target $manager_target is not present in a supported main history" >&2
  else
    resolver_status=$?
    if [[ "$resolver_status" -ne 2 ]]; then
      exit "$resolver_status"
    fi
  fi
  if [[ "$attempt" -eq "$SUKISU_CI_MAX_ATTEMPTS" ]]; then
    echo "Unable to pair a published SukiSU-Nova manager-ci release with its source after $attempt attempts" >&2
    exit 1
  fi
  echo "Transient release/source synchronization failure; retrying ($attempt/$SUKISU_CI_MAX_ATTEMPTS)" >&2
  sleep "$SUKISU_CI_RETRY_SECONDS"
done

manager_name="$manager_asset_name"
if [[ "$manager_name" =~ _v?([0-9]+[.][0-9]+[.][0-9]+)(-[^_]+)?_${manager_version}- ]]; then
  manager_name="${BASH_REMATCH[1]}"
else
  manager_name="$SUKISU_CI_TAG"
fi

fetch_source_branch "$SOURCE_REMOTE" "$BRANCH"
# A blobless clone can have two promisor remotes with diverged object sets.
# Only the selected source can supply its missing blobs; trying GitHub first
# for a Forgejo-only object produces misleading "not our ref" errors.
while IFS= read -r remote; do
  if [[ "$remote" != "$SOURCE_REMOTE" ]]; then
    git -C "$WORKSPACE/KernelSU" config "remote.$remote.promisor" false
  fi
done < <(git -C "$WORKSPACE/KernelSU" remote)
if [[ "$BRANCH" == main ]]; then
  COMMIT="$MAIN_COMMIT"
else
  COMMIT="$(git -C "$WORKSPACE/KernelSU" rev-parse "refs/remotes/$SOURCE_REMOTE/$BRANCH")"
fi
git -C "$WORKSPACE/KernelSU" checkout --detach "$COMMIT"
test "$(git -C "$WORKSPACE/KernelSU" rev-parse HEAD)" = "$COMMIT"
BUILTIN_COMMIT=''
if git -C "$WORKSPACE/KernelSU" cat-file -e "refs/remotes/$SOURCE_REMOTE/builtin^{commit}" 2>/dev/null; then
  BUILTIN_COMMIT="$(git -C "$WORKSPACE/KernelSU" rev-parse "refs/remotes/$SOURCE_REMOTE/builtin")"
fi

python3 "$SCRIPT_DIR/prepare_sukisu.py" "$WORKSPACE" --susfs "$SUSFS" \
  --version "$VERSION" --count "$COUNT" --ref "$MAIN_COMMIT" --tag "$manager_name"

mkdir -p "$WORKSPACE/manager-artifacts"
test -n "$manager_asset_name" && test -n "$manager_asset_url"
curl -fsSL --retry 3 --max-time 300 \
  -o "$WORKSPACE/manager-artifacts/$manager_asset_name.part" "$manager_asset_url"
mv "$WORKSPACE/manager-artifacts/$manager_asset_name.part" "$WORKSPACE/manager-artifacts/$manager_asset_name"
python3 "$SCRIPT_DIR/verify_manager_apk.py" "$WORKSPACE/manager-artifacts/$manager_asset_name" "$RELEASE_JSON"

SOURCE_URL="$(git -C "$WORKSPACE/KernelSU" remote get-url "$SOURCE_REMOTE")"
printf 'SukiSU-Nova: branch=%s commit=%s main=%s version=%s manager=%s\n' "$BRANCH" "$COMMIT" "$MAIN_COMMIT" "$VERSION" "$manager_name"
printf 'source=%s\nbranch=%s\ncommit=%s\nversion_source=%s\nKSUVER=%s\nci_release=%s\nci_target=%s\nmanager_version=%s\nmanager_name=%s\nmanager_release_page=%s\nmanager_asset=%s\n' \
  "$SOURCE_URL" "$BRANCH" "$COMMIT" "$MAIN_COMMIT" "$VERSION" "$SUKISU_CI_RELEASE_URL" "$manager_target" "$manager_version" "$manager_name" "$manager_release_url" "$manager_asset_url" \
  > "$WORKSPACE/sukisu-source.txt"
printf 'manager_metadata=%s\nmanager_sha256=%s\n' \
  "$(jq -r '.metadata_url' "$RELEASE_JSON")" \
  "$(sha256sum "$WORKSPACE/manager-artifacts/$manager_asset_name" | cut -d ' ' -f 1)" >> "$WORKSPACE/sukisu-source.txt"
if [[ -n "${GITHUB_ENV:-}" ]]; then
  printf 'KSUVER=%s\nSUKISU_CI_VERSION_CODE=%s\nSUKISU_MAIN_COMMIT=%s\nSUKISU_BUILTIN_COMMIT=%s\nSUKISU_COMMIT=%s\nSUKISU_BRANCH=%s\n' \
    "$VERSION" "$VERSION" "$MAIN_COMMIT" "$BUILTIN_COMMIT" "$COMMIT" "$BRANCH" >> "$GITHUB_ENV"
fi
if [[ -n "${GITHUB_OUTPUT:-}" ]]; then
  printf 'ksuver=%s\nmanager_version=%s\nmain_commit=%s\nbuiltin_commit=%s\n' \
    "$VERSION" "$manager_version" "$MAIN_COMMIT" "$BUILTIN_COMMIT" >> "$GITHUB_OUTPUT"
fi
