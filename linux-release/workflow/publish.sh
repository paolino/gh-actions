#!/usr/bin/env bash
# The one place files reach a release. It attaches the files of every build,
# each of them checked against the record of its install test, to the release of
# the tag (release mode) or to the development release of each program
# (dev-linux mode), and compares the checksum GitHub shows for each file with
# the tested one. Nothing is written until every build is checked.
#
# Reads INPUT_MODE, INPUT_TAG, INPUT_TITLE, INPUT_MAKE_LATEST, BUILDS (the matrix), FILES (the
# folder the workflow artifacts were downloaded into), NOTES (the release notes,
# a file), GITHUB_REPOSITORY, GITHUB_SHA, GITHUB_REF and GH_TOKEN. Needs gh and
# jq.
set -euo pipefail
export LC_ALL=C

here="$(cd "$(dirname "$0")" && pwd -P)"
repo="${GITHUB_REPOSITORY:?}"
mode="${INPUT_MODE:?}"
settle="${SETTLE_SECONDS:-3}"

fail() {
  echo "publish: $*" >&2
  exit 1
}

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

count=$(jq 'length' <<<"${BUILDS:-[]}")
[ "$count" -gt 0 ] || fail "no build to publish"

# 1. every build is the tested one; its files are listed under their release
tags=()
declare -A program_of
for ((i = 0; i < count; i++)); do
  name=$(jq -r ".[$i].name" <<<"$BUILDS")
  system=$(jq -r ".[$i].system" <<<"$BUILDS")
  built="$FILES/linux-packages-built-$name-$system"
  record="$FILES/linux-packages-tested-$name-$system/tested.sha256"
  bash "$here/tested.sh" verify "$built" "$record"
  case $mode in
    release) tag="${INPUT_TAG:?}" ;;
    dev-linux)
      tag=$(jq -r ".[$i].\"dev-tag\"" <<<"$BUILDS")
      [[ $tag == dev-* ]] || fail "not a development tag: [$tag]"
      ;;
    *) fail "unknown mode $mode" ;;
  esac
  slot=${tag//\//_}
  if [ -z "${program_of[$tag]:-}" ]; then
    program_of[$tag]=$name
    tags+=("$tag")
    : >"$work/$slot.files"
  fi
  while read -r sum file; do
    printf '%s\t%s\t%s\n' "$sum" "$file" "$built/$file" >>"$work/$slot.files"
  done <"$record"
done
for tag in "${tags[@]}"; do
  twice=$(cut -f 2 "$work/${tag//\//_}.files" | sort | uniq -d)
  [ -z "$twice" ] || fail "two builds give $tag a file of one name: $twice"
done

# releases_of TAG: the ids of every release that carries the tag, drafts too
releases_of() {
  gh api --paginate "repos/$repo/releases?per_page=100" |
    jq -r --arg tag "$1" '.[] | select(.tag_name == $tag) | .id'
}
# at_most_one TAG: prints the release of the tag, or nothing
at_most_one() {
  local ids
  ids=$(releases_of "$1") || fail "the releases cannot be listed"
  [ "$(grep -c . <<<"$ids")" -le 1 ] ||
    fail "more than one release carries the tag $1 (ids: $(tr '\n' ' ' <<<"$ids")): remove all but one, then run again"
  printf '%s' "$ids"
}

# 2. no tag has two releases, before anything is written
for tag in "${tags[@]}"; do
  at_most_one "$tag" >/dev/null
done

move_tag() {
  local tag=$1
  if gh api "repos/$repo/git/ref/tags/$tag" >/dev/null 2>&1; then
    gh api -X PATCH "repos/$repo/git/refs/tags/$tag" -f "sha=${GITHUB_SHA:?}" -F force=true >/dev/null
  else
    gh api -X POST "repos/$repo/git/refs" -f "ref=refs/tags/$tag" -f "sha=${GITHUB_SHA:?}" >/dev/null
  fi
}

# 3. one release for each tag, then the files, then what GitHub holds
for tag in "${tags[@]}"; do
  slot=${tag//\//_}
  if [ "$mode" = release ]; then
    title="${INPUT_TITLE:-}"
    [ -n "$title" ] || title="${repo#*/} $tag"
    notes="${NOTES:?}"
    flags=(--verify-tag)
    [ "${INPUT_MAKE_LATEST:-}" != no ] || flags+=(--latest=false)
  else
    title="${program_of[$tag]} dev Linux bundles"
    notes="$work/$slot.notes"
    printf 'Development Linux %s bundles for %s\n\nBuilt from %s.\n' \
      "${program_of[$tag]}" "${GITHUB_SHA:?}" "${GITHUB_REF:?}" >"$notes"
    flags=(--prerelease)
    move_tag "$tag"
  fi

  id=$(at_most_one "$tag")
  if [ -z "$id" ]; then
    gh release create "$tag" --repo "$repo" --title "$title" --notes-file "$notes" "${flags[@]}"
    for _ in 1 2 3 4 5; do
      id=$(at_most_one "$tag")
      [ -z "$id" ] || break
      sleep "$settle"
    done
    [ -n "$id" ] || fail "the release of $tag does not show after it was made"
  elif [ "$mode" = dev-linux ]; then
    gh release edit "$tag" --repo "$repo" --title "$title" --notes-file "$notes" --prerelease
  fi

  mapfile -t paths < <(cut -f 3 "$work/$slot.files")
  gh release upload "$tag" "${paths[@]}" --clobber --repo "$repo"

  gh api --paginate "repos/$repo/releases/$id/assets?per_page=100" |
    jq -r '.[] | [.name, .state, .digest // ""] | @tsv' >"$work/$slot.shown"
  while IFS=$'\t' read -r sum file _; do
    shown=$(awk -F '\t' -v name="$file" '$1 == name { print $2 " " $3 }' "$work/$slot.shown")
    [ "$shown" = "uploaded sha256:$sum" ] ||
      fail "the release of $tag does not hold the tested $file (GitHub shows: ${shown:-no such file})"
  done <"$work/$slot.files"
  echo "publish: ${#paths[@]} files on the release of $tag, as tested"
done
