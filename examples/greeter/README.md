# greeter

The starter plugin from Yapfast's own template (`pdk/template/rust` on desu's `feat/plugins` branch), with its id changed
and a yplug scenario added. One `/hello` command that answers "Hello, NAME!".

```sh
yplug build examples/greeter                  # cargo build, leaves examples/greeter/plugin.wasm
yplug check examples/greeter                  # the smoke run made from the manifest
yplug check examples/greeter examples/greeter/yplug.yml    # the steps and asserts in yplug.yml
yplug watch examples/greeter examples/greeter/yplug.shots.yml   # one open window, rebuilt on every save
yport-check examples/greeter                  # manifest checks, unit tests, lint notes
```

`rust/pdk/` is the template's copy of `yapfast-pdk` (GPL-3.0-or-later), as the template makes it. To start your own
plugin: `scripts/new-plugin.sh my-plugin io.github.you.my-plugin`.
