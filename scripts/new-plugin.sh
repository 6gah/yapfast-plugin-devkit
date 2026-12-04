#!/usr/bin/env bash
# new-plugin.sh NAME PLUGIN_ID [DIR]   a starter Rust plugin in DIR/NAME (default ./NAME), made from the pinned Yapfast
#                                      checkout's pdk/template, the same files `cargo generate` would write, no cargo-generate needed.
#   PLUGIN_ID is reverse-DNS and lowercase: io.github.you.search-link
# Writes: yapfast-plugin.json, rust/ (Cargo.toml, src/lib.rs, the PDK copy, build.sh), README.md, yplug.yml.
# Needs the checkout from `yplug setup` (YAPFAST_DIR in devkit.conf), or any Yapfast checkout with pdk/template.
set -euo pipefail
ROOT=$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)
name=${1:?usage: new-plugin.sh NAME PLUGIN_ID [DIR]}; id=${2:?usage: new-plugin.sh NAME PLUGIN_ID [DIR]}; dir=${3:-.}
tree=${YAPFAST_DIR:-$(python3 "$ROOT/lib/devkit.py" get yapfast_dir)}
tpl=$tree/pdk/template
[ -d "$tpl/rust" ] || { echo "new-plugin: no $tpl/rust (run \`yplug setup\`, or set YAPFAST_DIR to a Yapfast checkout)" >&2; exit 2; }
echo "$id" | grep -Eq '^([a-z0-9]|[a-z0-9][a-z0-9-]*[a-z0-9])(\.([a-z0-9]|[a-z0-9][a-z0-9-]*[a-z0-9]))+$' || { echo "new-plugin: PLUGIN_ID must be reverse-DNS, lowercase (io.github.you.name)" >&2; exit 2; }
out=$dir/$name
[ ! -e "$out" ] || { echo "new-plugin: $out exists" >&2; exit 2; }
crate=$(echo "$name" | tr '[:upper:]-' '[:lower:]_' | tr -c 'a-z0-9_\n' '_')
pretty=$name
mkdir -p "$out"
cp -r "$tpl/rust" "$out/rust"
rm -f "$out/rust/build.cmd.bak"
fill() { sed -e "s/{{crate_name}}/$crate/g" -e "s/{{project-name}}/$pretty/g" "$1"; }
fill "$tpl/rust/Cargo.toml" > "$out/rust/Cargo.toml"
fill "$tpl/rust/src/lib.rs" > "$out/rust/src/lib.rs"
sed -e "s/{{plugin_id}}/$id/g" -e "s/{{project-name}}/$pretty/g" -e '/{% if language == "tinygo" %}/d' -e 's/{% endif %}//' "$tpl/yapfast-plugin.json.liquid" > "$out/yapfast-plugin.json"
cat > "$out/README.md" <<R
# $pretty

A Yapfast plugin in Rust with one \`/hello\` command. Build it with \`sh rust/build.sh\` (it leaves \`plugin.wasm\` in
\`rust/\`; copy it up, or run \`yplug build .\`), then try it in the sandbox: \`yplug check .\`.
R
cat > "$out/yplug.yml" <<'Y'
# yplug scenario: yplug check . | yplug watch .
room: general
steps:
  - command: {name: hello, args: "name=Ada"}
  - assert: {ui_added_contains: "Hello, Ada", no_fault: true}
  - disable
  - assert: {no_leftovers: true}
Y
printf 'target/\nplugin.wasm\nrust/plugin.wasm\n' > "$out/.gitignore"
echo "new-plugin: $out written. Next: cd $out && yplug build . && yplug check ."
