"""yplug watch / settings: one sandbox window kept open, the plugin reloaded into it on every save.

Imported by bin/yplug, which calls bind(<its own module>) first (the helpers live there).

  watch(port, scenario, ...)   save -> wasm (fast profile, incremental) -> reload in the open window ->
                               the scenario's steps up to its shots -> pictures + flags, printed each round
  settings(port, ...)          the plugin's settings page from its manifest alone, dark and light
"""
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pics

yp = None  # bin/yplug's module: build helpers, scenario loader, sandbox env


def bind(module):
    global yp
    yp = module




def watch_target(port, release=False):
    return yp.wasm_target_for(port, "wasm-target-watch" + ("-release" if release else ""))


# ------------------------------------------------------------------------------------------ wasm, fast profile

FAST_PROFILE = {
    # The release profile is opt-level z + fat LTO + one codegen unit: right for the shipped module,
    # slow for a loop. This keeps panic=abort and the size-first levels, minus the whole-program pass.
    "CARGO_PROFILE_RELEASE_LTO": "off",
    "CARGO_PROFILE_RELEASE_CODEGEN_UNITS": "16",
    "CARGO_PROFILE_RELEASE_OPT_LEVEL": "1",
    "CARGO_PROFILE_RELEASE_INCREMENTAL": "true",
    "CARGO_INCREMENTAL": "1",
    # sccache refuses incremental builds ("Unset CARGO_INCREMENTAL"): the loop's own cache is the target dir
    "RUSTC_WRAPPER": "",
}


def build_wasm_fast(port, release=False):
    """The plugin's module for the loop. release=True is the shipped profile (own cache).
    Returns (wasm path or None, seconds, error text)."""
    ok, secs, err, wasm = yp.build_wasm(port, extra_env=None if release else FAST_PROFILE, target=watch_target(port, release))
    return (wasm if ok else None), secs, err


# ------------------------------------------------------------------------------------------ the sandbox process



def sync_folder(src, dest, wasm, wasm_name):
    """Puts the port's shipped files (manifest, assets, icon, the new module) into the sandbox's plugin
    folder; unchanged files are left alone so the folder's watcher sees only what moved."""
    src, dest = Path(src), Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    wanted = set()
    for p in src.rglob("*"):
        rel = p.relative_to(src)
        if any(part in ("src", "rust", "pdk", "target", "tests", "refs", ".git", ".cargo", "node_modules") for part in rel.parts):
            continue
        if p.is_dir():
            continue
        if p.name in ("Cargo.toml", "Cargo.lock", "yplug.yml") or p.suffix == ".rs" or p.name.startswith("README") or p.name == wasm_name:
            continue
        wanted.add(rel)
        d = dest / rel
        if d.exists() and d.stat().st_size == p.stat().st_size and d.read_bytes() == p.read_bytes():
            continue
        d.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, d)
    # the module
    d = dest / wasm_name
    if wasm is not None and (not d.exists() or d.read_bytes() != Path(wasm).read_bytes()):
        shutil.copy2(wasm, d)
    wanted.add(Path(wasm_name))
    for p in list(dest.rglob("*")):
        if p.is_file() and p.relative_to(dest) not in wanted:
            p.unlink()


class Sandbox:
    """The test binary in serve mode: stdin takes round commands, stdout answers them."""

    def __init__(self, tmp, plugin_dir, shots_dir, themes, room="general", w=1240, h=800, baseline=True):
        cur, meta = yp.current()
        self.meta = meta
        binary = os.environ.get("YPLUG_BINARY") or meta["binary"]
        spec = {
            "plugin_dir": str(plugin_dir), "out": str(tmp / "unused.json"), "room": room, "steps": [], "serve": True,
            "themes": themes, "shots": str(shots_dir), "baseline": baseline, "w": w, "h": h,
            "settle_ms": 250, "load": "installed", "net": {}, "discord_answers": {},
        }
        (tmp / "spec.json").write_text(json.dumps(spec))
        env = yp.sandbox_env(tmp, meta)
        env["YPLUG_SPEC"] = str(tmp / "spec.json")
        self.log = open(tmp / "sandbox.log", "w")
        self.proc = subprocess.Popen(
            [binary, "tests::yplug::yplug_run", "--ignored", "--exact", "--nocapture", "--test-threads=1"],
            env=env, cwd=tmp, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.log, text=True, bufsize=1)
        self.lines = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()
        self.tmp = tmp

    def _read(self):
        for line in self.proc.stdout:
            self.lines.put(line.rstrip("\n"))
        self.lines.put(None)

    def wait_for(self, prefix, timeout):
        end = time.time() + timeout
        while True:
            left = end - time.time()
            if left <= 0:
                return None
            try:
                line = self.lines.get(timeout=left)
            except queue.Empty:
                return None
            if line is None:
                return "EOF"
            at = line.find(prefix)  # libtest's "test name ... " can come first on the same line
            if at >= 0:
                return json.loads(line[at + len(prefix):].strip() or "{}")

    def alive(self):
        return self.proc.poll() is None

    def round(self, cmd, timeout=120):
        cmd = dict(cmd, cmd="round")
        try:
            self.proc.stdin.write(json.dumps(cmd) + "\n")
            self.proc.stdin.flush()
        except BrokenPipeError:
            return "EOF"
        return self.wait_for("YPLUG-ROUND ", timeout)

    def close(self):
        try:
            self.proc.stdin.write(json.dumps({"cmd": "quit"}) + "\n")
            self.proc.stdin.flush()
            self.proc.stdin.close()
        except Exception:
            pass
        try:
            self.proc.wait(timeout=5)
        except Exception:
            self.proc.kill()
        self.log.close()


# ------------------------------------------------------------------------------------------ planning

def plan(port, scen_path, manifest):
    """(steps, options) for a watch round: the scenario's steps up to its last `shot`; a scenario without
    shots stops before its first disable/enable/reload and gets a picture after every step that changed
    the screen's text, and a last one."""
    path = scen_path or yp.custom_scenario(port)
    data = yp.load_scenario(str(path) if path else None, manifest)
    steps = list(data["steps"])
    shots = [i for i, s in enumerate(steps) if s.get("op") == "shot"]
    changed = False
    if shots:
        steps = steps[: shots[-1] + 1]
    else:
        cut = next((i for i, s in enumerate(steps) if s.get("op") in ("disable", "enable", "reload")), len(steps))
        steps = steps[:cut] + [{"op": "shot", "name": "end"}]
        changed = True
    steps = [s for s in steps if s.get("op") not in ("assert",)]
    opts = {"room": data.get("room", "general"), "net": data.get("net", {}), "discord_answers": data.get("discord_answers", {}),
            "consent": data.get("consent", "deny"), "shot_changed": changed, "source": str(path) if path else "smoke from the manifest"}
    return steps, opts


def watched_files(port, extra=()):
    """(path -> (mtime_ns, size)) of everything whose change should trigger a round."""
    out = {}
    port = Path(port)
    for r in [port]:
        if not r.is_dir():
            continue
        for dirpath, dirs, files in os.walk(r):
            dirs[:] = [d for d in dirs if d not in ("target", ".git", "refs", "node_modules", ".local", "tests", "__pycache__")]
            for f in files:
                p = Path(dirpath) / f
                if p.name == "plugin.wasm":
                    continue
                try:
                    st = p.stat()
                except OSError:
                    continue
                out[str(p)] = (st.st_mtime_ns, st.st_size)
    for e in extra:
        try:
            st = Path(e).stat()
            out[str(e)] = (st.st_mtime_ns, st.st_size)
        except (OSError, TypeError):
            pass
    return out


# ------------------------------------------------------------------------------------------ the loop

def stamp():
    return time.strftime("%H:%M:%S")


def one_round(sb, port, plug, shots, themes, steps, opts, manifest, since, release, first=False):
    """Build, stage, replay, compare. Returns the printed lines and a timing dict."""
    t0 = time.time()
    tm = {}
    wasm, secs, err = build_wasm_fast(port, release=release)
    tm["build"] = secs
    if err:
        return [f"[{stamp()}] BUILD FAILED ({secs:.1f} s), the window keeps the last good copy:"] + [f"  {l}" for l in err.splitlines()[:30]], tm
    t1 = time.time()
    wasm_name = manifest.get("wasm", "plugin.wasm")
    if wasm is None:
        wasm = port / wasm_name
    sync_folder(port, plug, wasm, wasm_name)
    # a fresh pictures folder: stale shots of steps that no longer exist must not look current
    for old in Path(shots).glob("*"):
        if old.name.startswith("baseline-"):
            continue
        if old.is_file():
            old.unlink()
    tm["stage"] = time.time() - t1
    t2 = time.time()
    out = Path(shots) / "report.json"
    cmd = {"steps": steps, "shots": str(shots), "themes": themes, "out": str(out), "room": opts["room"], "net": opts["net"],
           "discord_answers": opts["discord_answers"], "consent": opts["consent"], "shot_changed": opts["shot_changed"],
           "reload": not first}
    answer = sb.round(cmd, timeout=150)
    tm["replay"] = time.time() - t2
    if not isinstance(answer, dict) or not answer.get("ok"):
        tail = ""
        try:
            tail = "\n".join((sb.tmp / "sandbox.log").read_text().splitlines()[-12:])
        except Exception:
            pass
        return [f"[{stamp()}] the sandbox gave no answer ({answer!r}); log {sb.tmp / 'sandbox.log'}", tail], tm
    tm["load"] = answer["load_ms"] / 1000
    tm["steps"] = answer["steps_ms"] / 1000
    t3 = time.time()
    res = pics.compare_shots(shots, port, themes)
    tm["compare"] = time.time() - t3
    tm["total"] = time.time() - t0
    report = {}
    try:
        report = json.loads(out.read_text())
    except Exception:
        pass
    lines = []
    problems = []
    for rec in report.get("steps", []):
        if not rec.get("ok") and not (rec.get("step") or {}).get("optional"):
            problems.append(f"step {rec['index']:02} {rec['op']}: {rec.get('error')}")
        if rec.get("plugin_status") and ("Faulted" in str(rec["plugin_status"]) or "Suspended" in str(rec["plugin_status"])):
            problems.append(f"step {rec['index']:02} plugin {rec['plugin_status']}")
    head = f"[{stamp()}] {'saved' if since is not None else 'first run'}"
    if since is not None:
        head += f" {time.time() - since:.1f} s ago"
    head += (f": build {tm['build']:.1f} s | stage {tm['stage']:.1f} s | reload {tm['load']:.1f} s | steps {tm['steps']:.1f} s"
             f" | pictures+checks {tm['compare']:.1f} s | window round {tm['replay']:.1f} s | total from the save {(time.time() - since) if since else tm['total']:.1f} s"
             f"  [{'release profile' if release else 'fast profile'}]")
    lines.append(head)
    for p in problems[:8]:
        lines.append(f"  STEP {p}")
    for png in sorted(Path(shots).glob("*.png")):
        if png.name.startswith("baseline-") or png.name.endswith(".side.png"):
            continue
        lines.append(f"  shot {png}")
    lines += [f"  {l}" for l in pics.render(res, port)]
    lines.append(f"  report {out}")
    return lines, tm


def watch(args):
    port = Path(args.port).resolve()
    manifest_path = port / "yapfast-plugin.json"
    if not manifest_path.is_file():
        yp.die(f"{port}: no yapfast-plugin.json")
    manifest = json.loads(manifest_path.read_text())
    themes = args.themes.split(",")
    shots = Path(args.out or f"{tempfile.gettempdir()}/yplug-watch-{port.name}").resolve()
    shots.mkdir(parents=True, exist_ok=True)
    scen = Path(args.scenario).resolve() if args.scenario else None
    tmp = Path(tempfile.mkdtemp(prefix=f"yplug-watch-{port.name}-"))
    plug = tmp / "plugin"
    wasm_name = manifest.get("wasm", "plugin.wasm")
    # the first copy is staged before the window opens (it needs a manifest and a module to load)
    print(f"[{stamp()}] first wasm build ({'release' if args.release else 'fast'} profile) ...", flush=True)
    wasm0, secs0, err0 = build_wasm_fast(port, release=args.release)
    if err0:
        print(err0)
        yp.die("build failed; fix it and start again", 1)
    print(f"[{stamp()}] wasm {secs0:.1f} s", flush=True)
    sync_folder(port, plug, wasm0 or port / wasm_name, wasm_name)
    steps, opts = plan(port, scen, manifest)
    print(f"[{stamp()}] scenario: {opts['source']}, {len(steps)} steps, shots in {shots}", flush=True)
    t = time.time()
    sb = Sandbox(tmp, plug, shots, themes, room=opts["room"])
    ready = sb.wait_for("YPLUG-READY ", 60)
    if not isinstance(ready, dict):
        yp.die(f"the sandbox did not start; log {tmp / 'sandbox.log'}", 1)
    print(f"[{stamp()}] window open in {time.time() - t:.1f} s (sandbox {sb.meta['sha']}); save a file in {port.name} to replay. Ctrl-C ends it.", flush=True)
    extra = [scen] if scen else []
    for p in (port / "yplug.yml",):
        extra.append(p)
    lines, tm = one_round(sb, port, plug, shots, themes, steps, opts, manifest, None, args.release, first=True)
    print("\n".join(lines), flush=True)
    seen = watched_files(port, extra)
    rounds = 0
    try:
        while True:
            time.sleep(0.1)
            if not sb.alive():
                print("the sandbox ended; log", tmp / "sandbox.log")
                break
            now = watched_files(port, extra)
            if now == seen:
                continue
            changed = [p for p in now if now.get(p) != seen.get(p)] + [p for p in seen if p not in now]
            # a save is often several writes: wait until it is quiet
            while True:
                time.sleep(0.12)
                again = watched_files(port, extra)
                if again == now:
                    break
                now = again
            since = max([now[p][0] for p in changed if p in now] or [time.time_ns()]) / 1e9
            since = min(since, time.time())
            seen = now
            rounds += 1
            try:
                manifest = json.loads(manifest_path.read_text())
                steps, opts = plan(port, scen, manifest)
            except Exception as e:
                print(f"[{stamp()}] cannot read the manifest or scenario: {e}", flush=True)
                continue
            print(f"[{stamp()}] changed: {', '.join(Path(p).name for p in changed[:4])}", flush=True)
            lines, tm = one_round(sb, port, plug, shots, themes, steps, opts, manifest, since, args.release)
            print("\n".join(lines), flush=True)
            if args.rounds and rounds >= args.rounds:
                break
    except KeyboardInterrupt:
        print()
    finally:
        sb.close()
        shutil.rmtree(tmp, ignore_errors=True)


# ------------------------------------------------------------------------------------------ settings page

STUB_WASM = b"\x00asm\x01\x00\x00\x00"


def settings(args):
    """The plugin's settings page as its manifest alone describes it: no module is built or run (a
    stub stands in, the plugin is switched off), so the page is the host's form, not the plugin's own."""
    port = Path(args.port).resolve()
    manifest_path = port / "yapfast-plugin.json"
    if not manifest_path.is_file():
        yp.die(f"{port}: no yapfast-plugin.json")
    manifest = json.loads(manifest_path.read_text())
    shots = Path(args.out or f"{tempfile.gettempdir()}/yplug-settings-{port.name}").resolve()
    if shots.exists():
        for f in shots.glob("*"):
            if f.is_file():
                f.unlink()
    shots.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=f"yplug-settings-{port.name}-"))
    stage = tmp / "port"
    wasm_name = manifest.get("wasm", "plugin.wasm")
    stub = tmp / "stub.wasm"
    stub.write_bytes(STUB_WASM)
    sync_folder(port, stage, stub, wasm_name)
    n = len(manifest.get("settings", []))
    height = max(1000, min(3600, 420 + 78 * n + 40 * len([s for s in manifest.get("settings", []) if s.get("type") in ("heading", "section")])))
    steps = [
        {"op": "disable"},
        {"op": "size", "w": 1240, "h": height},
        {"op": "settings_page"},
        {"op": "shot", "name": "settings"},
    ]
    t0 = time.time()
    summary, text = yp.run_check(stage, None, shots=shots, themes=args.themes.split(","), build=False,
                                 timeout=args.timeout, scenario_data={"room": "general", "steps": steps}, baseline=True, compare=False)
    res = pics.compare_shots(shots, None, args.themes.split(","), with_refs=False)
    print(f"yplug settings {port.name}: {n} settings in the manifest, window 1240x{height}, {time.time() - t0:.1f} s")
    for png in sorted(shots.glob("*.png")):
        if png.name.startswith("baseline-"):
            continue
        print(f"shot {png}")
    for line in pics.render(res):
        print(line)
    # what the page shows, read back from the screen text
    dump = sorted(shots.glob("*.ui.txt"))
    if summary.get("result") not in ("PASS", "FAIL"):
        print(text)
    shutil.rmtree(tmp, ignore_errors=True)
    return 0
