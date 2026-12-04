#!/usr/bin/env bash
# pinned-tree.sh [TREE]                 the pinned Yapfast base checked out in TREE (default YAPFAST_DIR), sandbox patch applied
# pinned-tree.sh --tree TREE            only apply the patch to a checkout you already have (it is not moved)
# pinned-tree.sh --ref URL REF [TREE]   same as the first form, on another base (CI uses it for desu's newest feat/plugins)
# Options: --3way  try a 3-way apply when the plain one fails (can leave conflict markers)
#          --check apply nothing; say whether the patch would apply
#          --revert take the patch back out of TREE (before you commit something from that tree)
# Exit: 0 patched (or would apply), 1 the patch does not apply, 2 usage or git problem.
set -euo pipefail
ROOT=$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)
# shellcheck disable=SC1091
. "$ROOT/PIN"
PATCH_FILE=$ROOT/$PATCH
url=$BASE_URL; ref=$BASE_REF; sha=$BASE_SHA; tree=""; existing=0; way3=0; check=0; revert=0
while [ $# -gt 0 ]; do
  case $1 in
    --tree) tree=$2; existing=1; shift ;;
    --ref) url=$2; ref=$3; sha=""; shift 2 ;;
    --3way) way3=1 ;;
    --check) check=1 ;;
    --revert) revert=1 ;;
    -h|--help) sed -n 2,9p "$0"; exit 0 ;;
    -*) echo "pinned-tree: unknown option $1" >&2; exit 2 ;;
    *) tree=$1 ;;
  esac; shift
done
[ -n "$tree" ] || tree=$(python3 "$ROOT/lib/devkit.py" get yapfast_dir)
MARK=crates/yapfast-core/src/application/preview_rich.rs   # a file the patch adds

if [ $revert = 1 ]; then
  git -C "$tree" apply -R "$PATCH_FILE" && rm -f "$tree/crates/yapfast-iced/src/tests/yplug.rs" && echo "pinned-tree: patch taken out of $tree"
  exit 0
fi

if [ $existing = 0 ] && [ $check = 0 ]; then
  if [ ! -d "$tree/.git" ]; then
    echo "pinned-tree: fetching $url $ref into $tree ..."
    mkdir -p "$tree"
    git -C "$tree" init -q
    git -C "$tree" remote add origin "$url" 2>/dev/null || git -C "$tree" remote set-url origin "$url"
  fi
  want=${sha:-}
  fetched=""
  if [ -n "$want" ] && git -C "$tree" cat-file -e "$want^{commit}" 2>/dev/null; then fetched=$want
  elif [ -n "$want" ] && git -C "$tree" fetch -q --depth 1 origin "$want" 2>/dev/null; then fetched=$(git -C "$tree" rev-parse FETCH_HEAD)
  else
    git -C "$tree" fetch -q --depth 1 origin "$ref" || { echo "pinned-tree: cannot fetch $ref from $url" >&2; exit 2; }
    fetched=$(git -C "$tree" rev-parse FETCH_HEAD)
    if [ -n "$want" ] && [ "$fetched" != "$want" ]; then
      echo "pinned-tree: $ref is at ${fetched:0:9} now, the pin is ${want:0:9} and the server would not give me that commit." >&2
      echo "             Edit PIN (BASE_SHA) at your own risk: the patch may not apply to the newer tree." >&2
      exit 2
    fi
  fi
  head=$(git -C "$tree" rev-parse HEAD 2>/dev/null || true)
  if [ "$head" != "$fetched" ]; then
    # moving a tree that carries our patch: take the patch out first, put it back below
    if [ -f "$tree/$MARK" ] && git -C "$tree" apply -R --check "$PATCH_FILE" 2>/dev/null; then
      git -C "$tree" apply -R "$PATCH_FILE"; rm -f "$tree/crates/yapfast-iced/src/tests/yplug.rs"
    fi
    if [ -n "$(git -C "$tree" status --porcelain 2>/dev/null)" ] && [ -n "$head" ]; then
      echo "pinned-tree: $tree has uncommitted changes and is not at the pin; refusing to move it. Use another folder or --tree." >&2; exit 2
    fi
    git -C "$tree" checkout -q --detach -f "$fetched"
  fi
fi
[ -d "$tree/.git" ] || [ -f "$tree/.git" ] || { echo "pinned-tree: $tree is not a git checkout" >&2; exit 2; }

if [ -f "$tree/$MARK" ] && git -C "$tree" apply -R --check "$PATCH_FILE" 2>/dev/null; then
  echo "pinned-tree: the sandbox patch is already applied in $tree"; exit 0
fi

at=$(git -C "$tree" rev-parse --short=9 HEAD)
if ! err=$(git -C "$tree" apply --check "$PATCH_FILE" 2>&1); then
  if [ $way3 = 1 ] && [ $check = 0 ]; then
    git -C "$tree" apply --3way "$PATCH_FILE" && echo "pinned-tree: applied with --3way in $tree; check for conflict markers before building" && exit 0
  fi
  {
    echo "pinned-tree: the sandbox patch does NOT apply to $tree (at $at)."
    echo "  patch: $PATCH_FILE (made for $TEST_BUILD, ${BASE_SHA:0:9})"
    echo "$err" | sed -e 's/^error: //' -e 's/^/  git: /' | head -12
    echo "  What to do: use the pinned tree (run without --tree), or rebase the patch onto your tree: docs/patch-maintenance.md"
  } >&2
  exit 1
fi
if [ $check = 1 ]; then echo "pinned-tree: the patch applies to $tree (at $at)"; exit 0; fi
git -C "$tree" apply "$PATCH_FILE"
echo "pinned-tree: sandbox patch applied in $tree (at $at)"
