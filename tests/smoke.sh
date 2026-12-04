#!/usr/bin/env bash
# Checks that need no sandbox build and no network: the lints, the manifest checks, the scenario maker, the patch script.
set -u
ROOT=$(cd "$(dirname "$0")/.." && pwd)
export YAPFAST_DEVKIT_CONF=/nonexistent DEVKIT_STATE=$(mktemp -d)
pass=0; fail=0
t() { local name=$1; shift; if "$@" >/dev/null 2>&1; then pass=$((pass+1)); echo "ok   $name"; else fail=$((fail+1)); echo "FAIL $name"; fi; }
nt() { local name=$1; shift; if "$@" >/dev/null 2>&1; then fail=$((fail+1)); echo "FAIL $name (expected a failure)"; else pass=$((pass+1)); echo "ok   $name"; fi; }

t "yport-lint selftest" "$ROOT/bin/yport-lint" --selftest
t "yport-lint clean on the example" "$ROOT/bin/yport-lint" "$ROOT/examples/greeter"
t "ytheme-lint clean on the example" "$ROOT/bin/ytheme-lint" "$ROOT/examples/greeter"
t "yport-check --static on the example" "$ROOT/bin/yport-check" --static "$ROOT/examples/greeter"
t "pics.py proof (flags, side-by-side)" bash -c "cd $ROOT/sandbox && python3 test_pics.py"
t "yplug scenario prints a smoke scenario" "$ROOT/bin/yplug" scenario "$ROOT/examples/greeter"

bad=$(mktemp -d)/bad; mkdir -p "$bad"
cat > "$bad/yapfast-plugin.json" <<'J'
{"api": 1, "id": "io.example.bad", "name": "Bad", "version": "0.1.0", "wasm": "plugin.wasm",
 "menus": [{"target": "message", "label": "Copy Message Link", "action": "copy"}],
 "settings": [{"key": "Engine", "type": "bool", "label": "x", "default": false}]}
J
nt "yport-check fails a bad setting key" "$ROOT/bin/yport-check" --static "$bad"
nt "yport-lint fails a Title Case menu row" "$ROOT/bin/yport-lint" "$bad"

# the patch script: a tree it cannot patch gives exit 1 and says why
repo=$(mktemp -d); git -C "$repo" init -q; echo x > "$repo/f"; git -C "$repo" add f
git -C "$repo" -c user.name=t -c user.email=t@example.com commit -qm init
"$ROOT/scripts/pinned-tree.sh" --tree "$repo" --check > "$repo/out" 2>&1; rc=$?
if [ $rc = 1 ] && grep -q "does NOT apply" "$repo/out"; then pass=$((pass+1)); echo "ok   pinned-tree.sh says why the patch does not apply"; else fail=$((fail+1)); echo "FAIL pinned-tree.sh error path (rc=$rc)"; fi

# the config: a conf file is read, the environment wins
conf=$(mktemp); echo 'YAPFAST_DIR=/tmp/from-conf' > "$conf"
[ "$(YAPFAST_DEVKIT_CONF=$conf python3 "$ROOT/lib/devkit.py" get yapfast_dir)" = /tmp/from-conf ] && { pass=$((pass+1)); echo "ok   devkit.conf is read"; } || { fail=$((fail+1)); echo "FAIL devkit.conf"; }
[ "$(YAPFAST_DEVKIT_CONF=$conf YAPFAST_DIR=/tmp/from-env python3 "$ROOT/lib/devkit.py" get yapfast_dir)" = /tmp/from-env ] && { pass=$((pass+1)); echo "ok   the environment beats devkit.conf"; } || { fail=$((fail+1)); echo "FAIL env override"; }

echo "$pass passed, $fail failed"
[ $fail = 0 ]
