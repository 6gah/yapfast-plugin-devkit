# yapfast-plugin-devkit

Tools for making and testing [Yapfast](https://github.com/yapfast/yapfast) plugins: run a plugin in a headless copy of
the real app in about 5 seconds, replay your own scenarios, redo pictures on every save, and lint a plugin's manifest
and UI text before anyone else sees it.

Works with **plugins-test.13**, the tester build of Yapfast's plugin system (pin below).

Yapfast is wiredtenshi's client. The plugin system these tools test (the manifest, the `yapfast-plugins` helper, the
PDKs, `docs/plugins/`) is desu's, on the `feat/plugins` branch of
[blockgameentity/yapfast](https://github.com/blockgameentity/yapfast) (open as
[yapfast/yapfast#231](https://github.com/yapfast/yapfast/pull/231)). This repo is a contributor's side tool; it is not
part of Yapfast and nobody there has reviewed it.

Guide to writing a plugin: <https://hurt.bio/yapfast-plugins/make/>.
Finished plugins to read and copy from: <https://github.com/6gah/yapfast-plugins-catalog>.

## What is in here

| tool | what it does |
|---|---|
| `bin/yplug` | Runs one plugin in a sandbox: the real window (headless), the real core and plugin helper, a fake Discord account whose backend is a recorder. Smoke run from the manifest, or your own steps and asserts. `watch` keeps one window open and redoes the pictures on every save. |
| `bin/yport-lint` | Static lint of the manifest and the Rust UI strings, no build, about 1 second: Title Case menu rows, internal notes in user text, hard-coded colours, select options that clip, oversized pictures, em dashes and AI phrasing. |
| `bin/ytheme-lint` | Finds hard-coded colours, pixel sizes, radii and durations in plugin UI code that a theme should decide. |
| `bin/yport-check` | One summary line per plugin: manifest and file checks, native unit tests, the two lints as notes, optionally a build and a sandbox run. |
| `bin/yport-parity` | Compares a Vencord, Equicord or BetterDiscord original's settings with your manifest (missing, defaults, option lists). For ports only. |
| `scripts/new-plugin.sh` | A starter Rust plugin made from Yapfast's own template, without `cargo-generate`. |
| `scripts/pinned-tree.sh` | Checks out the pinned Yapfast base and applies the sandbox patch, with a clear error when it does not apply. |

Left out on purpose: the owner's private `port-kit` scaffolder (it writes code on a crate that is not public; only its
settings reader is here, inside `yport-parity`), `yapi` (writes new host API skeletons into Yapfast's own source, for
people changing the host, not plugins), and everything personal to one machine (build locks, swap scripts, PR helpers).

## Install

Needs: `git`, `python3` (3.10+) with `pyyaml` (scenarios) and `numpy` and `pillow` (pictures: `--shots`, `watch`), Rust 1.85
or newer with the wasm target, and about
20 GB of disk and 8 GB of RAM free for the one-time sandbox build.

```sh
git clone <this repo> ~/yapfast-plugin-devkit
export PATH=~/yapfast-plugin-devkit/bin:$PATH
python3 -m pip install --user pyyaml numpy pillow
rustup target add wasm32-unknown-unknown

yplug setup            # once: fetch the pinned Yapfast, apply the sandbox patch, build the sandbox (about 10 to 30 min)
yplug check ~/yapfast-plugin-devkit/examples/greeter    # builds the example's wasm and runs it in the sandbox
```

`yplug setup` clones the pin shallowly (about 100 MB) into `~/.local/share/yapfast-plugin-devkit/yapfast`, applies
`patches/test13-sandbox-fixture.patch`, and builds a test binary and the plugin helper into a target dir (about 20 GB).
Yapfast's own build wants its nix dev shell (`nix/` in the repo); if `nix` is installed the devkit uses it, otherwise it
runs plain `cargo` and you need Yapfast's native build dependencies installed (see `docs/development.md` in Yapfast).
Only the sandbox needs this. The lints need only Python.

Already have a Yapfast checkout (desu's branch, or a tester tree)? `yplug setup --tree /path/to/it` patches and builds
that one instead of cloning. If the patch does not apply you get the reason and what to do (`docs/patch-maintenance.md`).

### Config

Everything has a default. To change one, copy `devkit.conf.example` to `./devkit.conf` (or
`~/.config/yapfast-plugin-devkit/devkit.conf`):

```sh
YAPFAST_DIR=$HOME/yapfast-sandbox          # where the patched Yapfast checkout lives
PLUGIN_DIR=$HOME/my-plugins                # default folder for `yplug all` and `yport-lint --all`
CARGO_WRAPPER=systemd-run --user --scope -p MemoryMax=10G -- cargo   # cap the sandbox build's memory
```

The full list is at the top of `lib/devkit.py` and in `devkit.conf.example`. An environment variable of the same name
wins over the file.

## The pin

| | |
|---|---|
| Works with | **plugins-test.13** (Yapfast `0.5.0-nightly.20261128.22+plugins-test.13`) |
| Base the patch is made for | `6gah/yapfast` branch `wip/test13`, commit `a9b6bfb22` |
| desu's plugin branch it contains | `blockgameentity/yapfast` `feat/plugins`, commit `2c744f889` (every commit of it; the last two as cherry-picks) |
| Patch | `patches/test13-sandbox-fixture.patch` |

`PIN` is the machine-readable copy; `yplug setup` and `scripts/pinned-tree.sh` read it. The patch applies cleanly to
both the test13 commit and desu's `feat/plugins` at `2c744f889` (checked, and the sandbox was built and run on test13).
When Yapfast moves on the patch may stop applying: `.github/workflows/pin-check.yml` tries it every week against the
newest `feat/plugins` and opens an issue if it breaks (that workflow has not run yet).

The patch adds only test code: a fake busy Discord account for `--preview` (all made up) and three hooks the sandbox
uses to watch a plugin from outside. It changes nothing in a normal Yapfast build. Do not commit a tree that carries it:
`scripts/pinned-tree.sh --tree DIR --revert` takes it out.

## yplug

```sh
yplug build my-plugin                        # cargo build to wasm; leaves my-plugin/plugin.wasm
yplug check my-plugin                        # smoke run made from the manifest
yplug check my-plugin my-plugin/yplug.yml    # your own scenario
yplug watch my-plugin my-plugin/yplug.yml    # one open window, redone on every save
yplug all ~/my-plugins                       # every plugin folder under it
```

A plugin folder is what Yapfast loads: `yapfast-plugin.json` and the module it names, plus assets. yplug builds the
module for you from the template's `rust/` folder or from a `Cargo.toml` in the folder
(`cargo build --release --target wasm32-unknown-unknown`); set `PLUGIN_BUILD_CMD` to build some other way, or use
`--no-build` to run the `plugin.wasm` that is there.

A scenario (`yplug.yml` in the plugin folder is picked up by `yplug all` and `yplug watch`):

```yaml
room: general
steps:
  - command: {name: hello, args: "name=Ada"}        # typed /hello name=Ada
  - assert: {ui_added_contains: "Hello, Ada", no_fault: true}
  - disable
  - assert: {no_leftovers: true}                    # nothing the plugin drew is still on screen
```

Run it (this is the real output on `examples/greeter`, plugins-test.13):

```
$ yplug check examples/greeter examples/greeter/yplug.yml
yplug greeter (io.github.example.greeter): PASS  5/5 steps ok, 0 fail, 0 skipped   wasm 0.1 s, sandbox 2.5 s (start 671 ms, load 1015 ms)
  00 load (Running)                         ok       5ms
  01 /hello name=Ada                        ok     388ms
       NOTICE 'Hello, Ada!'
       UI+ 29/11/2026 01:44 | Dismiss | Great | Hello, Ada!
  02 assert                                 ok       3ms
  03 disable                                ok     408ms
       rounds 1
       leftovers: none
  04 assert                                 ok       3ms
final: Off enabled=False  leftovers at end: none
```

The report prints, per step, what Discord would have received (`WIRE`), composer drafts, what the plugin drew in each
slot, message decorations, overlays, toasts, network calls (answered by a stub) and leftover UI after a disable. Exit
code 0 is a pass. Steps can send messages, open menus, hover, press buttons, fire Discord events, change settings and
reload. The scenario language and every report line are in [docs/yplug.md](docs/yplug.md).

**Watch mode** keeps one sandbox window open. Save a file and only the wasm is rebuilt (fast profile), reloaded in the
window, and the steps up to the last `shot:` are replayed:

```
$ yplug watch my-plugin my-plugin/yplug.shots.yml
[12:51:50] scenario: my-plugin/yplug.shots.yml, 2 steps, shots in /tmp/yplug-watch-my-plugin
[12:51:51] window open in 0.7 s; save a file in my-plugin to replay. Ctrl-C ends it.
[12:51:54] first run: build 0.1 s | stage 0.0 s | reload 1.1 s | steps 0.9 s | pictures+checks 0.7 s | ...  [fast profile]
  shot /tmp/yplug-watch-my-plugin/hello-dark.png
[12:51:57] changed: lib.rs
[12:52:00] saved 2.9 s ago: build 0.2 s | stage 0.0 s | reload 1.1 s | steps 0.9 s | ...  [fast profile]
```

Pictures are 2x. Fake people have no avatars unless you set `FIXTURE_ASSETS` to a folder of your own pictures (the
fixture's own are not shipped, see below). If your plugin has `refs/ref-NAME[-dark|-light].png` (crops of the original it
copies), `check --shots` also writes `NAME.side.png` (original beside yours) and prints size and clipping flags.

Limits, from the real thing: the window is a headless iced window, not a compositor, so there are no animation timings
and no real GPU; Discord replies are not simulated beyond what a scenario's `discord_answers` gives; the network is a stub
(`net:` in a scenario answers by URL prefix). Nothing reaches the network or your desktop and your own Yapfast is not
touched.

## yport-lint

```
$ yport-lint examples/flawed
5 finding(s) (4 to fix) in 1 of 1 plugin(s)
flawed/src/lib.rs:2: colour[fix]: hard-coded colour: const ACCENT: &str = "#ff8800"; -> a tone (ui::toned / badge tone) or the theme's accent/text/muted/danger/link; `// ytheme-ok why` if it is data
flawed/yapfast-plugin.json:6: prose[fix]: description reads like AI copy ("seamless"): "A seamless, effortless way to copy things" -> say the plain thing, short and concrete, as Yapfast's own settings do
flawed/yapfast-plugin.json:10: case[fix]: menu row "Copy Message Link" is Title Case -> sentence case like Yapfast's own: "Copy message link"
flawed/yapfast-plugin.json:12: case[note]: setting Engine label "Search Engine" is Title Case -> sentence case like Yapfast's own: "Search engine"
flawed/yapfast-plugin.json:13: select[fix]: setting Engine option "Search the whole web with the default engine" is 44 characters (the select clips past ~24) -> shorten to 24 or fewer; the explanation belongs in the setting's description
```

Exit 1 when a `fix` finding is left. `--rule case,colour`, `--fix-only`, `--summary`, `--json`, `--all [DIR]`. Silence a
finding with `// ylint-ok why` on the line (or the line above), or a line in `ylint-allow.txt`. The rules follow Yapfast's
own look (sentence case, short select options); they are advice for plugins that want to look native, not a spec.

## yport-check

```
$ yport-check examples/greeter
greeter: ok
$ yport-check --static examples/flawed
flawed: FAIL setting key "Engine" breaks ^[a-z][a-z0-9_]{0,63}$
```

Checks per plugin folder: the manifest is JSON with no repeated keys, setting keys match `^[a-z][a-z0-9_]{0,63}$` and are
unique, the module exists and is not older than the source, `cargo test` runs natively (add `"rlib"` next to `"cdylib"`
in the crate type to have anything to test), plus the two lints as notes. `--build` builds first, `--yplug` adds a
sandbox run, `--entry FILE` runs the helper's `verify-entry` on a catalog entry. `--static` is files only.

## yport-parity

Porting a Vencord, Equicord or BetterDiscord plugin? This reads the original's settings from its source and reports
what your manifest is missing, which defaults differ and which select options are not there:

```
$ yport-parity --original ~/Vencord/src/plugins/translate --list my-translate
my-translate:
  [Vencord translate: 5 settings, 3 in the manifest, 0 on its own page, 2 noted in port.json] no differences
```

Without `--original` it finds the original from `port.json` and the clones under `ORIGINALS_DIR`. Its reader is a cut
of the owner's `port-kit`; the scaffolding half of that tool is not included.

## Making a plugin from scratch

```sh
yplug setup                                              # once
scripts/new-plugin.sh search-link io.github.you.search-link ~/my-plugins
cd ~/my-plugins/search-link
yplug build . && yplug check . yplug.yml
yplug watch . yplug.yml                                  # then edit rust/src/lib.rs
```

`new-plugin.sh` copies Yapfast's own `pdk/template/rust` from the pinned checkout (the plugin's `rust/pdk/` is the
template's copy of `yapfast-pdk`, as `cargo generate` makes it). The guide at <https://hurt.bio/yapfast-plugins/make/>
covers what to put in the manifest and how the plugin API works; to load your folder into a real Yapfast, use Settings,
Plugins, Advanced, Load development folder.

## Checks that exist but are not run in CI

`tests/smoke.sh` needs no sandbox and no network: the lints on the examples, the manifest checks, the scenario maker, the
patch script's error path, the config. `.github/workflows/pin-check.yml` is the weekly job (patch applies to the newest
`feat/plugins`, sandbox builds, the example passes); it has not been run on GitHub yet.

## Things to know

- The sandbox build is big (about 20 GB of target dir, 10 to 30 minutes, the same Rust workspace Yapfast builds). It is
  once per Yapfast version. A memory cap (`CARGO_WRAPPER`) is worth setting on a 16 GB machine.
- The fixture's pictures (avatars, banners, embeds) are not included: some are Discord's own, some are third-party photos
  with their own licences. Without `FIXTURE_ASSETS` they are blank; text, layout and plugin behaviour are unaffected.
- Linux only (the sandbox is built and tested on Linux).
- No mod's code is copied anywhere here. `yport-parity` only reads settings from files you point it at.

## License

GPL-3.0-or-later, see `LICENSE`. The sandbox patch and `sandbox/yplug.rs` are made of and link into Yapfast's GPL code,
and the example's `rust/pdk/` is Yapfast's PDK, so the whole repo is GPL. The tools in `bin/` and `lib/` are the author's
own and are released under the same license so there is one answer.

## Credits

- **Yapfast** by wiredtenshi, <https://github.com/yapfast/yapfast>: the client, its test fixtures and `--preview`, iced_test.
- **desu** (blockgameentity): the plugin system, the manifest and ABI, the `yapfast-plugins` helper, the PDKs and the
  template these tools build on.
- **6gah**: yplug, the lints, the sandbox patch and this packaging, as a contributor to Yapfast's plugin work.
