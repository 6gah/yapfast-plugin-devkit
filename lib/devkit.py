"""Shared config for the devkit's tools: where the Yapfast checkout is, where the state lives, how builds run.

Config is a plain KEY=VALUE file (the same file the shell scripts source), found in this order:
  1. $YAPFAST_DEVKIT_CONF
  2. ./devkit.conf or any parent directory's devkit.conf
  3. $XDG_CONFIG_HOME/yapfast-plugin-devkit/devkit.conf  (default ~/.config/...)
  4. <devkit>/devkit.conf
No file is fine: every key has a default. An environment variable of the same name wins over the file.

Keys (see devkit.conf.example):
  YAPFAST_DIR         the Yapfast checkout the sandbox is built from       default $DEVKIT_STATE/yapfast
  DEVKIT_STATE        sandbox binaries, wasm build caches, runs            default ~/.local/share/yapfast-plugin-devkit
  YAPFAST_TARGET_DIR  cargo target dir for building the sandbox (~20 GB)   default $DEVKIT_STATE/target
  YAPFAST_REMOTE      where `yplug setup` clones the pinned base from      default the PIN file's url
  CARGO_WRAPPER       command that runs cargo for the Yapfast tree; {tree} and {target} are filled in, the cargo
                      arguments are appended.  default: `nix develop path:./nix --command cargo` when nix and
                      nix/ exist, else plain `cargo`.  Example: CARGO_WRAPPER="systemd-run --user --scope -p MemoryMax=10G -- cargo"
  PLUGIN_BUILD_CMD    replaces the built-in wasm build; run in the plugin folder, must leave the module the
                      manifest names (default plugin.wasm)
  PLUGIN_DIR          default folder for `yplug all` and yport-check --all
  FIXTURE_ASSETS      folder of pictures for the fake accounts (optional; without it pictures are blank)
  ORIGINALS_DIR       clones of Vencord/, Equicord/, BetterDiscord/ for yport-parity's lookup by name (optional)
"""
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def die(msg, code=2, tool="devkit"):
    print(f"{tool}: {msg}", file=sys.stderr)
    sys.exit(code)


def _parse(path):
    out = {}
    for line in Path(path).read_text().splitlines():
        m = re.match(r'\s*(?:export\s+)?([A-Z][A-Z0-9_]*)=(.*)$', line)
        if not m:
            continue
        v = m.group(2).strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        else:
            v = v.split(" #")[0].strip()
        out[m.group(1)] = os.path.expandvars(os.path.expanduser(v))
    return out


def find_conf():
    env = os.environ.get("YAPFAST_DEVKIT_CONF")
    if env and Path(env).is_file():
        return Path(env)
    if env:
        print(f"devkit: YAPFAST_DEVKIT_CONF={env} is not a file; using the defaults", file=sys.stderr)
    here = Path.cwd().resolve()
    for d in [here, *here.parents]:
        if (d / "devkit.conf").is_file():
            return d / "devkit.conf"
    xdg = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    for c in (xdg / "yapfast-plugin-devkit/devkit.conf", ROOT / "devkit.conf"):
        if c.is_file():
            return c
    return None


def read_pin():
    """PIN is KEY=VALUE too (BASE_URL, BASE_REF, BASE_SHA, DESU_URL, DESU_SHA, TEST_BUILD, PATCH)."""
    return _parse(ROOT / "PIN")


class Config:
    def __init__(self):
        self.path = find_conf()
        raw = _parse(self.path) if self.path else {}
        raw.update({k: v for k, v in os.environ.items() if k in KEYS})
        self.raw = raw
        self.pin = read_pin()
        self.state = Path(raw.get("DEVKIT_STATE") or Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "yapfast-plugin-devkit")
        self.yapfast_dir = Path(raw.get("YAPFAST_DIR") or self.state / "yapfast")
        self.target_dir = Path(raw.get("YAPFAST_TARGET_DIR") or self.state / "target")
        self.remote = raw.get("YAPFAST_REMOTE") or self.pin.get("BASE_URL", "")
        self.cargo_wrapper = raw.get("CARGO_WRAPPER", "")
        self.plugin_build_cmd = raw.get("PLUGIN_BUILD_CMD", "")
        self.plugin_dir = Path(raw["PLUGIN_DIR"]) if raw.get("PLUGIN_DIR") else None
        self.fixture_assets = raw.get("FIXTURE_ASSETS", "")

    def cargo_cmd(self, tree):
        """argv prefix that runs cargo for the Yapfast tree (nix dev shell, a wrapper, or plain)."""
        tree = Path(tree)
        if self.cargo_wrapper:
            return shlex.split(self.cargo_wrapper.replace("{tree}", str(tree)).replace("{target}", str(self.target_dir)))
        if shutil.which("nix") and (tree / "nix").is_dir() and os.environ.get("YAPFAST_NO_NIX") != "1":
            return ["nix", "develop", "path:./nix", "--command", "cargo"]
        return ["cargo"]

    def cargo_env(self, tree):
        env = dict(os.environ)
        env["CARGO_TARGET_DIR"] = str(self.target_dir)
        env.setdefault("NIX_CONFIG", "experimental-features = nix-command flakes")
        return env


KEYS = {"YAPFAST_DIR", "DEVKIT_STATE", "YAPFAST_TARGET_DIR", "YAPFAST_REMOTE", "CARGO_WRAPPER", "PLUGIN_BUILD_CMD",
        "PLUGIN_DIR", "FIXTURE_ASSETS", "ORIGINALS_DIR"}


def load():
    return Config()


# ------------------------------------------------------------------------------------------ plugin folders

def cargo_dir(plugin_dir):
    """The folder holding the plugin's Cargo.toml: the template's rust/ or the plugin folder itself."""
    plugin_dir = Path(plugin_dir)
    for d in (plugin_dir / "rust", plugin_dir):
        if (d / "Cargo.toml").is_file():
            return d
    return None


def crate_name(cdir):
    """The wasm file stem cargo writes: [lib] name, else [package] name, dashes as underscores."""
    text = (Path(cdir) / "Cargo.toml").read_text()
    lib = re.search(r'^\[lib\][^\[]*?^\s*name\s*=\s*"([^"]+)"', text, re.M | re.S)
    pkg = re.search(r'^\[package\][^\[]*?^\s*name\s*=\s*"([^"]+)"', text, re.M | re.S)
    name = (lib or pkg).group(1) if (lib or pkg) else Path(cdir).name
    return name.replace("-", "_")


def is_plugin_dir(p):
    return (Path(p) / "yapfast-plugin.json").is_file()


if __name__ == "__main__":
    # `python3 lib/devkit.py get yapfast_dir|state|target_dir|remote|plugin_dir|conf`: for the shell scripts
    cfg = load()
    if len(sys.argv) == 3 and sys.argv[1] == "get":
        v = {"conf": cfg.path}.get(sys.argv[2]) if sys.argv[2] == "conf" else getattr(cfg, sys.argv[2], None)
        print("" if v is None else v)
    else:
        die("usage: devkit.py get KEY", tool="devkit.py")
