# yplug: reference

`yplug check PLUGIN_DIR [scenario.yml]` runs ONE plugin in a prebuilt sandbox: the real iced window headless (iced_test,
tiny-skia, same renderer as the look shots), the real core and the real `yapfast-plugins` helper, on the rich fixture,
signed in as a Discord account whose backend is a recorder. It builds only that plugin's wasm (cargo, wasm32, cached under the state dir), installs it in a throwaway data dir, runs the steps and prints one
compact report. Typical: 5-10 s per plugin (start about 1.5 s, load about 1 s), cold wasm build of a new plugin 3-40 s.

```sh
yplug check my-plugin                          # smoke run made from the manifest
yplug check my-plugin my-plugin/yplug.yml      # your own steps + asserts
yplug check my-plugin scen.yml --shots /tmp/x --themes dark,light     # PNG per step per theme
yplug check DIR --no-build          # use DIR/plugin.wasm as it is (e.g. an old module)
yplug check DIR --load folder       # Settings' bare Load folder; default = as installed
yplug build my-plugin               # only build the module and leave it where the manifest names it
yplug scenario my-plugin            # print the smoke scenario the manifest gives
yplug all [DIR] [--jobs 4] [--only a,b]   # every plugin folder under DIR, default + DIR/NAME/yplug.yml; SUMMARY.md
yplug watch my-plugin [shots.yml]   # one open window, rebuilt and replayed on every save
yplug settings my-plugin            # the settings page the manifest alone makes, dark + light
yplug setup | rebuild | status      # the sandbox binary (see the README)
```

The report, per step: ok/FAIL/skip and ms; `WIRE` = what Discord would get (REST line + exact content: sends, edits,
reactions, deletes, plugin asks such as `Spotify(Next)`); `DRAFT` (composer text a plugin inserted); `CLIPBOARD`;
`SLOT` (what the plugin drew per slot: buttons with ids, texts, tooltips; `(cleared)` when it went); `DECOR` (message
decorations, badges); `OVERLAY`; `NOTICE`, `NOTIFY`, `ASKED` (site questions), `NET` (http calls, answered by the stub);
`UI+` (new text on screen); `LOG` (plugin error lines); `STATUS` faults; after every `disable`: `LEFTOVERS` (every slot,
decoration, overlay, title, question still held, and an overlay taken away without telling the window). LINT flags any
Yapfast-internal id in text Discord or the user gets (`<@discord:...>`, `discord:<id>`, `d:<id>`, `n:<nonce>`, `@me:` ids).
Full JSON report + the screen text of every step (`*.stepNN.ui.txt`) stay in the system temp dir (`yplug-*`).

Scenario YAML (all keys optional; shorthand `- send: hi`, `- disable`):
```yaml
room: general                 # or "Server name/channel" or a room id
consent: deny                 # site questions: allow|deny (allow = Allow once)
load: installed               # or folder
net: {"https://translate.googleapis.com/": {status: 200, body: '{"sentences":[{"trans":"hi"}]}'}}   # url prefix -> answer
discord_answers: {"Spotify": {playing: true, track: "x"}}   # plugin asks whose Debug text holds the key -> HostReturn::Ok
smoke: true                   # run the manifest's smoke steps first, then these
steps:
  - open: "#random"
  - type: "draft text"          # sets the composer draft (composer_change fires)
  - send: "hello @Marcus"       # or `- send` to send the current draft; real Enter path incl. message_pre_send
  - command: {name: translate, args: "bonjour"}
  - edit: {of: own, text: "new words"}       - reply: {of: last-other}
  - menu: {target: message|user|server|server_header|channel|thread|dm|image|sticker|composer|role|emoji, of: last-other, row: "Quick Mention"}
  - hover: {of: last-other, button: mention}          # button = cell id, text, tooltip or icon; "" = first button
  - press: {slot: composer|account.panel|banner|toast|dialog|..., button: next, subject: "msg:last"}
  - click: "Visible text"       - key: escape
  - event: {kind: message_create, author: Marcus, body: "raw <@1400000000000000001>"}   # live shapes of the real Discord events
  - event: {kind: message_update|message_delete|reaction_add|reaction_remove, of: last-other, body: .., key: "👍", person: Bob}
  - event: {kind: typing|presence, person: Bob, presence: idle}
  - event: {kind: spotify_state, payload: {...}}      # any kind: payload as given; `envelope:` = the whole envelope
  - setting: {key: button, value: false}
  - disable / enable / reload   - wait: 500   - pointer: {x: 300, y: 260}   - theme: light   - size: {w: 1240, h: 800}
  - shot: name                  # PNG when --shots is given
  - assert: {wire_contains: "<@14", wire_not_contains: "discord:", ask_contains: "Spotify(Next)", draft_contains: "..",
             draft_equals: "..", ui_contains: "..", ui_not_contains: "..", clipboard_contains: "..", net_contains: "host",
             slot_contains: {account.panel: "Midnight"}, decoration_contains: "..", overlay: true, wire_count: 1,
             no_fault: true, no_leftovers: true}
```
Message selectors: `last`, `last-other`, `own`, `picture`, `index:N`, `id:<row id or item>`, `author:Name`, `text:words`.
Fixture names in event payloads: `$room`, `$server`, `$now`, `$snowflake`, `$msg:<selector>`, `$person:<name>`.
Examples: `examples/greeter/yplug.yml`, `examples/greeter/yplug.shots.yml`.


**Asserts that add up.** `wire_contains`, `clipboard_contains` and `ask_contains` look at everything since the start of the
run, not just the last step; `ui_*`, `slot_*`, `draft_*` and `decoration_*` look at the step they follow. Give each case its
own words or ids, use `draft_equals` from an emptied draft (`- type: ""`), or check toast text with `ui_added_contains`.

## How it works

`sandbox/yplug.rs` is an `#[ignore]` test (`tests::yplug::yplug_run`) in yapfast-iced's lib test binary. `yplug rebuild`
copies it into the patched Yapfast checkout (`patches/*.patch` adds the fake-account fixture and three test-only hooks:
`client.yplug_sink` = backend commands recorded and never sent, `client.yplug_overlay_told`, core
`plugins::state::YPLUG_NET` = stub transport + resolver), builds `-p yapfast-iced --features plugins --lib --no-run` and
the `yapfast-plugins` helper, and copies both to `<state>/sandbox/<sha>/` (`current` symlink). The sandbox: preview
fixture, then `state.preview=false` + account/discord_user set, so the signed-in paths run (mention wiring, pre_send
hooks, typed commands, Discord asks); the window's tasks are polled (messages fed back, clipboard writes recorded);
the overlay clock is ticked as the Pacer does; sends are acknowledged (SendResult); plugin asks are answered from
`discord_answers` or with an error; the process has no DISPLAY/WAYLAND/DBus, audio off, BROWSER=true, lean fonts
(`sandbox/fonts-lean.conf`, `YPLUG_FONTS=/etc/fonts/fonts.conf` for all fonts), fixture clock fixed
(YAPFAST_FIXTURE_NOW_MS).

## Limits

The window is iced_test's (no real compositor, no animation timing, no GPU); hover-bar and slot buttons are pressed by
sending the button's own message (menu rows and text are real simulated clicks); there is no real Discord REST: asks get
`discord_answers` or an error, a Discord-side echo of a send does not come (the row stays pending); plugin `time.now` and
overlay frame times are the real clock; `n:<nonce>` ids are random; https fixtures are matched by URL prefix only; the
see-through window is not in the sandbox; file save/open dialogs are dropped; no ask answer is ever delivered unless
`discord_answers` has it; `menu` cannot open the profile "..." menu; a setting change does not rebuild menu rows
(disable/enable does, but resets plugin-side settings to their defaults).
