# Keeping the sandbox patch current

`patches/test13-sandbox-fixture.patch` is what turns a Yapfast checkout into a checkout the sandbox can be built from.
It is pinned to one base (see `PIN`). When Yapfast moves on, the patch can stop applying. The weekly workflow
(`.github/workflows/pin-check.yml`) tells you when; this page is how to fix it.

## What is in the patch

Two things, both test-only (nothing in a normal Yapfast build changes):

- **The fixture**: `crates/yapfast-core/src/application/preview_rich.rs` and friends. A busy fake account for `--preview`:
  five servers, DMs, friends in every state, voice rooms, every kind of message. Everyone in it is made up. The pictures
  it points at are read from `FIXTURE_ASSETS` at run time and are not shipped.
- **Three test hooks** the sandbox needs to watch a plugin from outside: `client.yplug_sink` (backend commands are
  recorded and never sent), `client.yplug_overlay_told`, and `plugins::state::YPLUG_NET` (a stub network transport and
  resolver, so `http.fetch` answers from the scenario and nothing leaves the machine).

`sandbox/yplug.rs` is not in the patch. `yplug rebuild` copies it to `crates/yapfast-iced/src/tests/yplug.rs`; the patch
only adds the `mod yplug;` line.

## When `git apply` fails

```sh
scripts/pinned-tree.sh --tree ~/path/to/your-yapfast --check      # says whether it applies, and why not
scripts/pinned-tree.sh --ref https://github.com/blockgameentity/yapfast.git feat/plugins /tmp/yf --check
```

1. Get a clean tree at the new base: `git clone --depth 50 -b feat/plugins https://github.com/blockgameentity/yapfast.git`.
2. Apply the old patch with `git apply --3way patches/test13-sandbox-fixture.patch`. Fix the conflicts by hand; they are
   almost always a struct that got a new field (the fixture builds `Profile`, `Embed`, `Poll` and friends by hand) or a
   function that moved.
3. `cargo test --profile fast -p yapfast-iced --features plugins --lib --no-run` until it compiles. A compile error in
   `preview_rich*.rs` is a missing field; a compile error in `yplug.rs` is an API the sandbox uses that changed.
4. `git diff > patches/<new-name>.patch` (exclude `crates/yapfast-iced/src/tests/yplug.rs`), update `PATCH` and the SHAs in
   `PIN`, and keep the old patch if it still applies to the old pin.
5. `yplug rebuild && yplug check examples/greeter examples/greeter/yplug.yml`.

## Why it is pinned

The fixture builds many `yapfast-core` types by hand (profiles, embeds, polls, activities, voice people), so a new
field on any of them breaks it. Pinning to the tester build means everyone who runs the sandbox runs it against the same Yapfast, and the
weekly job says in advance when desu's branch has moved far enough to break it.
