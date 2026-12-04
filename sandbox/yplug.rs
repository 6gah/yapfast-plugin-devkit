//! yplug's sandbox: a test for yapfast-iced's lib test binary, not part of Yapfast. `yplug rebuild` (bin/yplug) copies it
//! to crates/yapfast-iced/src/tests/yplug.rs of the patched checkout (patches/*.patch adds the `mod yplug;` line).
//! One plugin in the real window, headless, on the fake-account fixture, as a signed-in Discord account whose backend
//! is a recorder.
//!
//! `YPLUG_SPEC=spec.json <test binary> tests::yplug::yplug_run --ignored --exact --nocapture`
//! The spec names the plugin folder, the steps and where the report goes; the wrapper
//! (`bin/yplug`) writes it and reads the report.

use std::collections::{BTreeMap, BTreeSet};
use std::net::{IpAddr, Ipv4Addr};
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use iced::futures::{FutureExt, StreamExt};
use iced::{Point, Settings};
use iced_test::Simulator;
use iced_test::selector::Candidate;
use serde_json::{Value, json};
use yapfast_core::application::Action;
use yapfast_core::chat::{Command, DiscordCommand, Event};
use yapfast_core::plugins::page::Request;
use yapfast_core::plugins::slots::Slot;
use yapfast_core::plugins::ui::{Cell, Tree};

use super::local;
use crate::app::{App, Message};

type Stream = iced::futures::stream::BoxStream<'static, iced_runtime::Action<Message>>;

fn now_ms() -> u64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0, |d| d.as_millis() as u64)
}

// ---------------------------------------------------------------- the stub network

struct StubNet {
    log: Arc<Mutex<Vec<Value>>>,
    fixtures: Arc<Mutex<Vec<(String, Value)>>>,
}

impl yapfast_core::plugins::network::Resolver for StubNet {
    fn resolve(
        &self,
        _host: String,
        _port: u16,
    ) -> iced::futures::future::BoxFuture<'static, anyhow::Result<Vec<IpAddr>>> {
        Box::pin(async { Ok(vec![IpAddr::V4(Ipv4Addr::new(93, 184, 216, 34))]) })
    }
}

impl yapfast_core::plugins::network::Transport for StubNet {
    fn send(
        &self,
        plan: yapfast_core::plugins::network::ConnectPlan,
    ) -> iced::futures::future::BoxFuture<'static, anyhow::Result<yapfast_core::plugins::network::Served>> {
        let url = format!("https://{}{}", plan.host, plan.path);
        let body = plan.body.as_ref().map(|b| String::from_utf8_lossy(b).chars().take(400).collect::<String>());
        let fixture = self
            .fixtures
            .lock()
            .unwrap()
            .iter()
            .find(|(prefix, _)| url.starts_with(prefix.as_str()))
            .map(|(_, answer)| answer.clone());
        self.log.lock().unwrap().push(json!({
            "method": plan.method, "url": url, "body": body,
            "headers": plan.headers.iter().map(|(k, _)| k.clone()).collect::<Vec<_>>(),
            "answered": if fixture.is_some() { "fixture" } else { "stub 503" },
        }));
        let (status, text, headers) = match fixture {
            Some(answer) => (
                answer["status"].as_u64().unwrap_or(200) as u16,
                match &answer["body"] {
                    Value::String(s) => s.clone(),
                    Value::Null => String::new(),
                    other => other.to_string(),
                },
                answer["headers"]
                    .as_object()
                    .map(|h| h.iter().map(|(k, v)| (k.clone(), v.as_str().unwrap_or_default().to_owned())).collect())
                    .unwrap_or_else(|| vec![("content-type".to_owned(), "application/json".to_owned())]),
            ),
            None => (503, "yplug: no network in the sandbox".to_owned(), vec![("content-type".to_owned(), "text/plain".to_owned())]),
        };
        Box::pin(async move {
            Ok(yapfast_core::plugins::network::Served {
                status,
                headers,
                url,
                body: iced::futures::stream::iter(vec![Ok(text.into_bytes())]).boxed(),
            })
        })
    }
}

// ---------------------------------------------------------------- describing things

fn short(s: &str, n: usize) -> String {
    let mut out: String = s.chars().take(n).collect();
    if s.chars().count() > n {
        out.push('…');
    }
    out
}

/// One backend command as Discord would get it (REST-shaped), or None for the noise.
fn describe(command: &Command) -> Option<Value> {
    use yapfast_core::chat::Command as C;
    let channel = |room: &str| room.rsplit(':').next().unwrap_or(room).to_owned();
    Some(match command {
        C::Send { room, body, reply, options, files } => json!({
            "op": "send", "room": room,
            "rest": format!("POST /channels/{}/messages", channel(room)),
            "content": body, "reply_to": reply, "silent": options.silent,
            "quiet_reply": options.quiet_reply, "files": files.len(),
        }),
        C::Edit { room, item, body } => json!({
            "op": "edit", "room": room, "item": item,
            "rest": format!("PATCH /channels/{}/messages/{}", channel(room), item.trim_start_matches("d:")),
            "content": body,
        }),
        C::Forward { room, item, target, note, silent } => json!({
            "op": "forward", "room": room, "item": item, "target": target, "note": note, "silent": silent,
        }),
        C::React { room, item, key } => json!({
            "op": "react", "room": room, "item": item, "key": key,
            "rest": format!("PUT /channels/{}/messages/{}/reactions/{}/@me", channel(room), item.trim_start_matches("d:"), key),
        }),
        C::Delete { room, item } => json!({
            "op": "delete", "room": room, "item": item,
            "rest": format!("DELETE /channels/{}/messages/{}", channel(room), item.trim_start_matches("d:")),
        }),
        C::Pin { room, item, pinned } => json!({ "op": if *pinned { "pin" } else { "unpin" }, "room": room, "item": item }),
        C::Typing { room, typing } => json!({ "op": "typing", "room": room, "typing": typing, "noise": true }),
        C::SaveDraft { .. } | C::Open(_) | C::CloseRoom | C::Aside(_) => return None,
        C::Discord(discord) => match discord {
            DiscordCommand::Pictures(_) | DiscordCommand::CancelPictures(_) | DiscordCommand::PrefetchPictures(_) => return None,
            DiscordCommand::ForPlugin { plugin, command } => {
                let mut inner = describe(command).unwrap_or(json!({ "op": "other" }));
                inner["for_plugin"] = json!(plugin);
                inner
            }
            DiscordCommand::PluginAsk { plugin, call, ask } => json!({
                "op": "plugin_ask", "plugin": plugin, "call": call, "ask": short(&format!("{ask:?}"), 600),
            }),
            DiscordCommand::PluginPresence { id, activities } => json!({ "op": "presence", "id": id, "activities": activities }),
            DiscordCommand::SetStatus(status) => json!({ "op": "set_status", "status": status }),
            DiscordCommand::SetCustomStatus(status) => json!({ "op": "set_custom_status", "status": format!("{status:?}") }),
            _ => json!({ "op": "discord (other)" }),
        },
        _ => json!({ "op": "other" }),
    })
}

/// Every cell of a tree, flattened: kind, id, text, tooltip, icon, value.
fn cells(tree: &Tree) -> Vec<&Cell> {
    fn walk<'a>(cells: &'a [Cell], out: &mut Vec<&'a Cell>) {
        for cell in cells {
            out.push(cell);
            for row in &cell.rows {
                walk(&row.cells, out);
            }
            walk(&cell.cells, out);
            for pane in &cell.tabs {
                for row in &pane.rows {
                    walk(&row.cells, out);
                }
            }
        }
    }
    let mut out = Vec::new();
    for row in &tree.rows {
        walk(&row.cells, &mut out);
    }
    out
}

fn tree_summary(tree: &Tree) -> Vec<String> {
    let mut out = toast_card(tree);
    out.extend(cells(tree)
        .into_iter()
        .filter_map(|cell| {
            let kind = format!("{:?}", cell.kind).to_lowercase();
            let mut parts = vec![kind];
            if !cell.id.is_empty() {
                parts.push(format!("#{}", cell.id));
            }
            if !cell.text.is_empty() {
                parts.push(format!("{:?}", short(&cell.text, 120)));
            }
            if !cell.tooltip.is_empty() {
                parts.push(format!("tip={:?}", short(&cell.tooltip, 80)));
            }
            if !cell.icon.is_empty() {
                parts.push(format!("icon={}", cell.icon));
            }
            if !cell.value.is_empty() {
                parts.push(format!("value={:?}", short(&cell.value, 80)));
            }
            (parts.len() > 1 || !matches!(cell.kind, yapfast_core::plugins::ui::Kind::Text)).then(|| parts.join(" "))
        }));
    out
}

/// A toast's own card (host-toasts): its title, where it's from, its picture or icon.
fn toast_card(tree: &Tree) -> Vec<String> {
    tree.toast
        .as_ref()
        .map(|card| {
            vec![format!(
                "toast-card title={:?} from={:?} avatar={:?} icon={:?} timeout={:?}",
                short(&card.title, 80),
                short(&card.from, 80),
                short(&card.avatar, 120),
                card.icon,
                card.timeout_ms
            )]
        })
        .unwrap_or_default()
}

// ---------------------------------------------------------------- the run

struct Run {
    app: App,
    _data: tempfile::TempDir,
    rx: tokio::sync::mpsc::UnboundedReceiver<Event>,
    plugin: String,
    folder: PathBuf,
    tasks: Vec<Stream>,
    sent_seen: usize,
    /// What this step produced.
    wire: Vec<Value>,
    clipboard: Vec<String>,
    events_in: usize,
    pointer: Option<(i32, i32)>,
    overlay_due: BTreeMap<String, Instant>,
    answers: Vec<(String, Value)>,
    net_log: Arc<Mutex<Vec<Value>>>,
    net_seen: usize,
    consent: String,
    consents: Vec<String>,
    send_ack: bool,
    snowflake: u64,
    log_seen: usize,
    themes: Vec<String>,
    shots: Option<PathBuf>,
    shot_every_step: bool,
    /// A picture after every step that changed what the screen says (`yplug watch` without its own shots).
    shot_changed: bool,
    errors: Vec<String>,
    ticks_off: bool,
    untold: u64,
    /// The first room's timeline before any plugin ran (serve mode puts it back between rounds).
    base_messages: Option<Arc<Vec<Arc<yapfast_core::chat::ChatMessage>>>>,
    base_room: Option<String>,
}

const DARK: &str = "bonfire";
const LIGHT: &str = "catppuccin-latte";

fn theme_id(name: &str) -> String {
    match name {
        "dark" => DARK.into(),
        "light" => LIGHT.into(),
        other => other.into(),
    }
}

impl Run {
    fn rt(&self) -> Arc<yapfast_core::runtime::BackgroundRuntime> {
        self.app.client.shared_runtime()
    }

    fn absorb(&mut self, task: iced::Task<Message>) {
        if let Some(stream) = iced_runtime::task::into_stream(task) {
            self.tasks.push(stream);
        }
    }

    /// Runs what the window's tasks can do here: their messages go back into `update`,
    /// a clipboard write is recorded, the rest (focus, window, dialogs) is dropped.
    fn poll_tasks(&mut self) {
        for _round in 0..8 {
            let mut messages = Vec::new();
            let mut keep = Vec::new();
            for mut stream in std::mem::take(&mut self.tasks) {
                let mut done = false;
                for _ in 0..64 {
                    match stream.next().now_or_never() {
                        Some(Some(iced_runtime::Action::Output(message))) => messages.push(message),
                        Some(Some(iced_runtime::Action::Clipboard(iced_runtime::clipboard::Action::Write { contents, .. }))) => {
                            self.clipboard.push(contents);
                        }
                        Some(Some(_)) => {}
                        Some(None) => {
                            done = true;
                            break;
                        }
                        None => break,
                    }
                }
                if !done {
                    keep.push(stream);
                }
            }
            self.tasks = keep;
            if messages.is_empty() {
                break;
            }
            for message in messages {
                let task = self.app.update(message);
                self.absorb(task);
            }
        }
        // A pending task that never ends (a timer the window keeps) stays bounded.
        if self.tasks.len() > 256 {
            self.tasks.drain(..self.tasks.len() - 256);
        }
    }

    fn update(&mut self, message: Message) {
        let rt = self.rt();
        let handle = rt.handle();
        let _entered = handle.enter();
        let task = self.app.update(message);
        self.absorb(task);
    }

    fn drain_sent(&mut self) {
        let new: Vec<Command> = self.app.client.sent[self.sent_seen..].to_vec();
        self.sent_seen = self.app.client.sent.len();
        for command in new {
            if let Some(described) = describe(&command) {
                if described["noise"].as_bool() != Some(true) {
                    self.wire.push(described);
                }
            }
            // What core hands Discord for a plugin is wrapped (`ForPlugin`); the session
            // unwraps it and answers the inner command, so the recorder does too.
            let mut command = &command;
            while let Command::Discord(DiscordCommand::ForPlugin { command: inner, .. }) = command {
                command = inner;
            }
            match command {
                Command::Send { room, body, .. } if self.send_ack => {
                    self.app.client.apply(Event::SendResult { room: room.clone(), body: body.clone(), result: Ok(()) });
                }
                // Discord's app commands for the room: none (a plugin's own commands are the
                // composer's; an unanswered index leaves the list "Loading commands…").
                Command::Discord(DiscordCommand::CommandIndex { room }) => {
                    let index = json!({ "version": "1", "applications": [], "application_commands": [] });
                    self.app.client.apply(Event::CommandIndex {
                        room: room.clone(),
                        index: Ok(Arc::new(yapfast_core::chat::CommandIndex::parse(&index, false))),
                    });
                }
                Command::Discord(DiscordCommand::PluginAsk { plugin, call, ask }) => {
                    let text = format!("{ask:?}");
                    let answer = self
                        .answers
                        .iter()
                        .find(|(needle, _)| text.contains(needle.as_str()))
                        .map(|(_, answer)| answer.clone());
                    let answer = match answer {
                        Some(value) => yapfast_plugin_api::call::HostReturn::Ok(value),
                        None => yapfast_plugin_api::call::HostReturn::Error {
                            message: "yplug: no Discord behind this sandbox (stubbed)".into(),
                        },
                    };
                    self.app.client.apply(Event::PluginAnswered { plugin: plugin.clone(), call: *call, answer });
                }
                _ => {}
            }
        }
    }

    /// The overlays' frame clock, as the window's Pacer runs it.
    fn tick_overlays(&mut self, force: bool) {
        let Some(ticker) = self.app.client.state().plugin_overlay_ticker.clone() else {
            return;
        };
        let size = (self.app.shell.frame.width as u32, self.app.shell.frame.height as u32);
        let paced: Vec<(String, u8)> = self
            .app
            .client
            .state()
            .plugin_overlays
            .iter()
            .filter(|(_, layer)| layer.fps > 0 || layer.pointer)
            .map(|(plugin, layer)| (plugin.clone(), layer.fps.max(10)))
            .collect();
        let now = Instant::now();
        for (plugin, fps) in paced {
            let due = self.overlay_due.get(&plugin).copied().unwrap_or(now);
            if force || now >= due {
                ticker.frame(&plugin, now_ms(), self.pointer, size);
                self.overlay_due.insert(plugin, now + Duration::from_millis(1000 / u64::from(fps)));
            }
        }
    }

    fn answer_consent(&mut self) {
        let Some(ask) = self.app.client.state().plugin_consent.clone() else {
            return;
        };
        self.consents.push(format!("{} asked to reach {}", ask.plugin.as_str(), ask.host));
        let label = if self.consent == "allow" { "Allow once" } else { "Deny" };
        if !self.click_text(label) {
            self.app.client.app.state.plugin_consent = None;
        }
    }

    /// One turn of the window's loop: the plugin system's news, the window's sync and tasks,
    /// the recorder, the overlay clock and the site question.
    fn turn(&mut self) -> bool {
        let rt = self.rt();
        let handle = rt.handle();
        let _entered = handle.enter();
        let mut busy = false;
        while let Ok(event) = self.rx.try_recv() {
            busy = true;
            self.events_in += 1;
            let had = self.app.client.state().plugin_overlays.contains_key(&self.plugin);
            let told = self.app.client.yplug_overlay_told;
            self.app.client.apply(event);
            // The window draws the overlay layer from what is kept and is told when it moves:
            // one taken away without a word leaves its last frame on the screen.
            if had && !self.app.client.state().plugin_overlays.contains_key(&self.plugin) && self.app.client.yplug_overlay_told == told {
                self.untold += 1;
            }
        }
        let task = self.app.sync();
        self.absorb(task);
        let before = self.app.client.sent.len();
        self.drain_sent();
        busy |= self.app.client.sent.len() != before || self.sent_seen != before;
        self.poll_tasks();
        if !self.ticks_off {
            self.tick_overlays(false);
        }
        self.answer_consent();
        busy
    }

    /// One stop, as the window sees it: the last frame answered, a fresh one in flight, the
    /// stop, and the Pacer still ticking for a moment (it does until the view is built again).
    fn disable_once(&mut self, step: &Value) {
        let paced: Vec<String> = self.app.client.state().plugin_overlays.keys().cloned().collect();
        let ticker = self.app.client.state().plugin_overlay_ticker.clone();
        let size = (self.app.shell.frame.width as u32, self.app.shell.frame.height as u32);
        if let (Some(ticker), false) = (&ticker, paced.is_empty()) {
            let quiet = Instant::now() + Duration::from_millis(250);
            while Instant::now() < quiet {
                let _ = self.turn_without_ticks();
                std::thread::sleep(Duration::from_millis(4));
            }
            for plugin in &paced {
                ticker.frame(plugin, now_ms(), self.pointer, size);
            }
        }
        self.request(Request::SetEnabled { plugin: self.plugin.clone(), enabled: false });
        if let (Some(ticker), false) = (ticker, paced.is_empty()) {
            let end = Instant::now() + Duration::from_millis(step["race_ms"].as_u64().unwrap_or(300));
            while Instant::now() < end {
                for plugin in &paced {
                    ticker.frame(plugin, now_ms(), self.pointer, size);
                }
                self.pump(25);
            }
        }
    }

    /// A turn with the overlay clock stopped.
    fn turn_without_ticks(&mut self) -> bool {
        self.ticks_off = true;
        let busy = self.turn();
        self.ticks_off = false;
        busy
    }

    fn pump(&mut self, ms: u64) {
        let end = Instant::now() + Duration::from_millis(ms);
        loop {
            let busy = self.turn();
            if Instant::now() >= end {
                break;
            }
            std::thread::sleep(Duration::from_millis(if busy { 1 } else { 4 }));
        }
    }

    /// Pumps until nothing came for `quiet` ms, at most `max` ms.
    fn settle(&mut self, quiet: u64, max: u64) {
        // A paced overlay never goes quiet (its frames are events): give it the quiet time only.
        let max = if self.app.client.state().plugin_overlays.values().any(|l| l.fps > 0) { max.min(quiet.max(300)) } else { max };
        let start = Instant::now();
        let mut last = Instant::now();
        let mut seen = (self.events_in, self.app.client.sent.len(), self.net_log.lock().unwrap().len());
        loop {
            self.turn();
            let now = (self.events_in, self.app.client.sent.len(), self.net_log.lock().unwrap().len());
            if now != seen {
                seen = now;
                last = Instant::now();
            }
            if last.elapsed() >= Duration::from_millis(quiet) || start.elapsed() >= Duration::from_millis(max) {
                break;
            }
            std::thread::sleep(Duration::from_millis(4));
        }
    }

    fn request(&mut self, request: Request) {
        let rt = self.rt();
        let handle = rt.handle();
        let _entered = handle.enter();
        self.app.client.plugin_request(request);
    }

    // ------------------------------------------------ the window's text

    /// Every text and field on screen, top to bottom: (x, y, text).
    fn texts(&self) -> Vec<(i32, i32, String)> {
        let window = iced::Rectangle::with_size(self.app.shell.frame);
        let mut ui = Simulator::with_size(Settings::default(), self.app.shell.frame, self.app.view());
        let found: Mutex<Vec<(i32, i32, String)>> = Mutex::new(Vec::new());
        let _ = ui.find(|candidate: Candidate<'_>| {
            let bounds = candidate.visible_bounds().and_then(|b| b.intersection(&window));
            let text = match &candidate {
                Candidate::Text { content, .. } => Some(content.to_string()),
                Candidate::TextInput { state, .. } => Some(format!("[{}]", state.text())),
                _ => None,
            };
            if let (Some(b), Some(t)) = (bounds, text)
                && !t.trim().is_empty()
            {
                found.lock().unwrap().push((b.x.round() as i32, b.y.round() as i32, t));
            }
            None::<()>
        });
        let mut found = found.into_inner().unwrap();
        found.sort_by_key(|(x, y, _)| (*y, *x));
        found.dedup();
        found
    }

    fn click_at(&mut self, point: Point) {
        self.click_at_n(point, 1);
    }

    /// `times` press-and-release pairs at `point` in one window, a beat apart as a hand does them: the widgets
    /// keep their state between them (a double click is told from two presses in the same tree), the way the
    /// app's window keeps its tree from frame to frame.
    fn click_at_n(&mut self, point: Point, times: usize) {
        let messages: Vec<Message> = {
            let mut ui = Simulator::with_size(Settings::default(), self.app.shell.frame, self.app.view());
            ui.point_at(point);
            for _ in 0..times {
                let _ = ui.simulate(iced_test::simulator::click());
                std::thread::sleep(Duration::from_millis(60));
            }
            ui.into_messages().collect()
        };
        for message in messages {
            self.update(message);
        }
    }

    /// Clicks the first text on screen reading `label` (or, with a leading `~`, holding it).
    fn click_text(&mut self, label: &str) -> bool {
        self.click_text_n(label, 1)
    }

    /// Clicks the text `times` times in a row (2 = a double click on it).
    fn click_text_n(&mut self, label: &str, times: usize) -> bool {
        let (contains, label) = match label.strip_prefix('~') {
            Some(rest) => (true, rest),
            None => (false, label),
        };
        let window = iced::Rectangle::with_size(self.app.shell.frame);
        let point = {
            let mut ui = Simulator::with_size(Settings::default(), self.app.shell.frame, self.app.view());
            let hit: Mutex<Option<Point>> = Mutex::new(None);
            let _ = ui.find(|candidate: Candidate<'_>| {
                if let Candidate::Text { content, .. } = &candidate {
                    let reads = if contains { content.contains(label) } else { *content == label };
                    if reads
                        && let Some(b) = candidate.visible_bounds().and_then(|b| b.intersection(&window))
                    {
                        let mut hit = hit.lock().unwrap();
                        if hit.is_none() {
                            *hit = Some(b.center());
                        }
                    }
                }
                None::<()>
            });
            hit.into_inner().unwrap()
        };
        match point {
            Some(point) => {
                self.click_at_n(point, times);
                true
            }
            None => false,
        }
    }

    // ------------------------------------------------ finding things in the fixture

    fn plugin_index(&self) -> Option<usize> {
        let slots = self.app.client.state().plugin_slots.as_deref()?;
        slots.names().iter().position(|name| name.id == self.plugin)
    }

    /// A message of the open room: `last`, `last-other` (newest not own), `own`, `index:N`
    /// (0 = oldest), `id:<row id>`, `author:<name>`, `text:<words>`. Answers (row id, item).
    fn message(&self, of: &str) -> Result<(String, String), String> {
        let messages = &self.app.client.state().messages;
        let texty = |m: &&Arc<yapfast_core::chat::ChatMessage>| !m.body.trim().is_empty() && !m.deleted;
        let found = match of.split_once(':') {
            Some(("index", n)) => n.parse::<usize>().ok().and_then(|n| messages.get(n)),
            Some(("id", id)) => messages.iter().find(|m| m.id == id || m.item == id),
            Some(("author", name)) => messages.iter().rev().filter(texty).find(|m| m.author.eq_ignore_ascii_case(name)),
            Some(("text", words)) => messages.iter().rev().find(|m| m.body.contains(words)),
            _ => match of {
                "last" | "" => messages.iter().rev().find(texty),
                "last-other" => messages.iter().rev().filter(texty).find(|m| !m.own),
                "own" => messages.iter().rev().filter(texty).find(|m| m.own),
                "picture" => messages.iter().rev().find(|m| m.attachments.iter().any(|a| a.image)),
                _ => None,
            },
        };
        found.map(|m| (m.id.clone(), m.item.clone())).ok_or_else(|| format!("no message `{of}` in the open room"))
    }

    fn row_view(&self, item: &str) -> Option<Value> {
        let m = self.app.client.state().messages.iter().find(|m| m.item == item || m.id == item)?.clone();
        let room = self.app.client.state().selected.clone().unwrap_or_default();
        let bare = m.sender.trim_start_matches("discord:").to_owned();
        Some(json!({
            "id": m.item, "room": room,
            "author": { "id": bare, "name": m.author, "display_name": m.author, "own": m.own, "bot": m.bot },
            "body": m.body, "body_raw": m.body, "at": m.timestamp, "edited": m.edited, "deleted": false,
            "attachments": m.attachments.iter().enumerate().map(|(i, _)| json!({ "id": format!("{}:{i}", m.item.trim_start_matches("d:")) })).collect::<Vec<_>>(),
            "reply_to": m.reply.as_ref().map(|_| Value::Null), "mentions_me": m.mentions_me, "pinned": m.pinned,
            "webhook": m.webhook, "stickers": [], "flags": m.flags, "embeds": [],
        }))
    }

    /// A person by name (member list, then the open room's authors) or a bare id: the bare id.
    fn person(&self, who: &str) -> Option<(String, String)> {
        if who.chars().all(|c| c.is_ascii_digit()) && !who.is_empty() {
            return Some((who.to_owned(), who.to_owned()));
        }
        let state = self.app.client.state();
        let member = state
            .members
            .iter()
            .flatten()
            .flat_map(|members| members.iter())
            .find(|member| member.name.eq_ignore_ascii_case(who) || member.username.as_deref().is_some_and(|u| u.eq_ignore_ascii_case(who)))
            .map(|member| (member.id.trim_start_matches("discord:").to_owned(), member.name.clone()));
        member.or_else(|| {
            state
                .messages
                .iter()
                .find(|m| m.author.eq_ignore_ascii_case(who))
                .map(|m| (m.sender.trim_start_matches("discord:").to_owned(), m.author.clone()))
        })
    }

    fn room(&self, name: &str) -> Option<String> {
        let state = self.app.client.state();
        if state.rooms.iter().any(|room| room.id == name) {
            return Some(name.to_owned());
        }
        let (server, room) = match name.split_once('/') {
            Some((server, room)) => (Some(server), room),
            None => (None, name),
        };
        let room = room.trim_start_matches('#');
        state
            .rooms
            .iter()
            .filter(|r| r.name.eq_ignore_ascii_case(room))
            .find(|r| {
                server.is_none_or(|server| {
                    let guild = yapfast_core::discord::parse_room(&r.id).map(|(g, _)| g.to_owned()).unwrap_or_default();
                    state.servers.iter().any(|s| s.name.eq_ignore_ascii_case(server) && yapfast_core::discord::parse_server(&s.id) == Some(guild.as_str()))
                })
            })
            .map(|r| r.id.clone())
    }

    fn open(&mut self, room: &str) -> Result<(), String> {
        let id = self.room(room).ok_or_else(|| format!("no room `{room}`"))?;
        // The rich fixture fills a room's timeline only for the preview.
        self.app.client.app.state.preview = true;
        {
            let rt = self.rt();
            let handle = rt.handle();
            let _entered = handle.enter();
            // A click on the room: SelectRoom alone (Open first would select it, and the
            // select that follows would then tell no plugin).
            self.app.client.dispatch(Action::SelectRoom(id.clone()));
            // Open it when no messages are held, or those held are another room's (a room of another server).
            let state = self.app.client.state();
            let stale = state.messages.first().is_some_and(|m| state.room_of(&m.item).map(String::as_str) != Some(id.as_str()));
            if state.messages.is_empty() || stale {
                self.app.client.dispatch(Action::Open(id));
            }
            let task = self.app.sync();
            self.absorb(task);
        }
        self.app.client.app.state.preview = false;
        Ok(())
    }

    fn set_draft(&mut self, text: &str) {
        let caret = text.len(); // a byte offset, as the field's caret is
        let rt = self.rt();
        let handle = rt.handle();
        let _entered = handle.enter();
        crate::composer::replace_text(&mut self.app, crate::composer::Writing::Draft, text.to_owned(), caret);
        crate::suggest::caret_moved(&mut self.app, crate::composer::Writing::Draft, text, caret);
        let task = self.app.sync();
        self.absorb(task);
    }

    fn send(&mut self, text: Option<&str>) {
        if let Some(text) = text {
            self.set_draft(text);
        }
        let before = self.app.client.sent.len();
        let messages: Vec<Message> = {
            let mut ui = Simulator::with_size(Settings::default(), self.app.shell.frame, self.app.view());
            let _ = ui.click(iced::widget::Id::new(crate::composer::COMPOSER));
            ui.tap_key(iced::keyboard::Key::Named(iced::keyboard::key::Named::Enter));
            ui.into_messages().collect()
        };
        for message in messages {
            self.update(message);
        }
        self.settle(120, 1500);
        if self.app.client.sent.len() == before && !self.app.composer.draft.text().is_empty() {
            // The field didn't take the key here: send as the composer's Enter does.
            let draft = self.app.composer.draft.text();
            let rt = self.rt();
            let handle = rt.handle();
            let _entered = handle.enter();
            self.app.client.dispatch(Action::SetDraft(draft));
            self.app.client.dispatch(Action::Send);
        }
    }

    fn slot_tree(&self, slot: Slot) -> Option<Arc<Tree>> {
        let slots = self.app.client.state().plugin_slots.as_deref()?;
        slots.drawn_by(&self.plugin, slot).map(|drawn| drawn.tree.clone())
    }

    fn press(&mut self, slot: Slot, button: &str, subject: String, given: Option<String>) -> Result<String, String> {
        let tree = self.slot_tree(slot).ok_or_else(|| format!("the plugin drew nothing in {}", slot.id()))?;
        let cell = cells(&tree)
            .into_iter()
            .find(|c| {
                if button.is_empty() {
                    matches!(c.kind, yapfast_core::plugins::ui::Kind::Button | yapfast_core::plugins::ui::Kind::Toggle)
                } else {
                    c.id == button || c.text == button || c.tooltip == button || c.icon == button
                }
            })
            .ok_or_else(|| format!("no `{button}` in {}: {:?}", slot.id(), tree_summary(&tree)))?;
        let id = cell.id.clone();
        let value = match given {
            Some(value) => value,
            None if matches!(cell.kind, yapfast_core::plugins::ui::Kind::Toggle) => (!cell.checked).to_string(),
            None => String::new(),
        };
        let scope = crate::plugin_slots::Scope { plugin: self.plugin.clone(), slot, subject };
        self.update(Message::PluginAct(scope, crate::plugin_tree::Act::Set { id: id.clone(), value }));
        Ok(id)
    }

    fn open_menu(&mut self, target: &str, of: &str) -> Result<String, String> {
        let at = Point::new(640.0, 300.0);
        let task = match target {
            "message" => {
                let (_, item) = self.message(of)?;
                let index = crate::timeline::row_of(&self.app, &item).ok_or("the row isn't in the timeline")?;
                crate::menus::open_menu(&mut self.app, index, at)
            }
            "image" | "sticker" => {
                let sticker = target == "sticker";
                let found = self.app.client.state().messages.iter().rev().find_map(|m| {
                    let at = m.attachments.iter().position(|a| a.image && (a.placement == yapfast_core::chat::Placement::Sticker) == sticker)?;
                    Some((m.item.clone(), at))
                });
                let (item, index) = found.ok_or("no picture row in the open room")?;
                self.app.pressed.set(at);
                crate::image_viewer::media_menu(&mut self.app, item, index, false)
            }
            "user" => {
                let (id, _) = self.person(if of.is_empty() { "Marcus" } else { of }).ok_or_else(|| format!("nobody called `{of}`"))?;
                let full = if self.app.client.state().members.iter().flatten().flat_map(|m| m.iter()).any(|m| m.id == id) { id } else { format!("discord:{id}") };
                crate::person_menu::open_person_menu(&mut self.app, &full, at, "member list")
            }
            "server" | "server_header" | "channel" | "thread" | "dm" | "group_dm" => {
                let state = self.app.client.state();
                let open = state.selected.clone().unwrap_or_default();
                let id = match target {
                    "server" | "server_header" => {
                        let guild = yapfast_core::discord::parse_room(&open).map(|(g, _)| g.to_owned()).unwrap_or_default();
                        state.servers.iter().find(|s| yapfast_core::discord::parse_server(&s.id) == Some(guild.as_str())).map(|s| s.id.clone())
                    }
                    "channel" => if of.is_empty() { Some(open.clone()) } else { self.room(of) },
                    "thread" => state.rooms.iter().find(|r| r.parent.is_some()).map(|r| r.id.clone()),
                    _ => state.rooms.iter().find(|r| r.direct).map(|r| r.id.clone()),
                }
                .ok_or_else(|| format!("no {target} to open a menu on"))?;
                crate::place_menus::open_place_menu(&mut self.app, &id, Point::new(80.0, 200.0), target == "server_header")
            }
            "composer" => self.app.update(Message::Write(crate::composer::Event::Field(
                crate::composer::Writing::Draft,
                crate::field::Event::Menu(Point::new(500.0, 600.0)),
            ))),
            "role" | "emoji" | "tab" => {
                self.app.pressed.set(at);
                let t = match target {
                    "role" => yapfast_core::plugins::ui::Target::Role,
                    "tab" => yapfast_core::plugins::ui::Target::Tab,
                    _ => yapfast_core::plugins::ui::Target::Emoji,
                };
                self.app.update(Message::PluginRows(t, if of.is_empty() { "1".into() } else { of.into() }))
            }
            other => return Err(format!("unknown menu target `{other}`")),
        };
        self.absorb(task);
        self.settle(60, 400);
        if self.app.win.menu.is_none() {
            return Err(format!("the {target} menu did not open"));
        }
        Ok(target.into())
    }

    // ------------------------------------------------ what the plugin left

    fn leftovers(&self) -> Vec<String> {
        let state = self.app.client.state();
        let mut left = Vec::new();
        if let Some(slots) = state.plugin_slots.as_deref() {
            for slot in Slot::ALL {
                if let Some(drawn) = slots.drawn_by(&self.plugin, slot) {
                    left.push(format!("slot {}: {:?}", slot.id(), tree_summary(&drawn.tree)));
                }
            }
            if slots.tabs().is_some_and(|(owner, _)| owner.id == self.plugin) {
                left.push("a tab strip (ui.set_tabs)".to_owned());
            }
            if slots.column().is_some_and(|(owner, _)| owner.id == self.plugin) {
                left.push("a column by the rail (ui.set_column)".to_owned());
            }
            if let Some(index) = self.plugin_index() {
                let n = slots.all_decorations().filter(|d| d.plugin == index).count();
                if n > 0 {
                    left.push(format!("{n} message decoration(s)"));
                }
            }
        }
        if self.untold > 0 {
            left.push(format!(
                "overlay taken away {} time(s) without telling the window: its last frame stays on screen until something else redraws",
                self.untold
            ));
        }
        if let Some(layer) = state.plugin_overlays.get(&self.plugin) {
            left.push(format!("overlay: {} sprite(s), fps {}", layer.sprites.len(), layer.fps));
        }
        macro_rules! held {
            ($field:ident, $what:expr) => {
                if state.$field.as_ref().is_some_and(|shown| shown.plugin.as_str() == self.plugin) {
                    left.push($what.to_owned());
                }
            };
        }
        held!(plugin_title, "window title words");
        held!(plugin_consent, "a site question");
        held!(plugin_powerful, "a powerful-access question");
        held!(plugin_sign_in, "a sign-in question");
        held!(plugin_agent, "the agent strip");
        held!(plugin_switcher, "a quick switcher order");
        held!(plugin_playing, "a playing-sound line");
        held!(plugin_rate_warning, "a rate warning");
        left
    }

    fn status(&self) -> Value {
        let Some(plugins) = self.app.client.state().plugins.as_ref() else {
            return json!({ "status": "no plugin system" });
        };
        let view = plugins.page();
        let Some(installed) = view.installed.iter().find(|i| i.id == self.plugin) else {
            // A refused manifest's reason is the window's notice ("Couldn't load ...: ... can't be used: ...").
            return json!({ "status": "not installed", "notice": self.app.client.state().notice });
        };
        json!({
            "status": format!("{:?}", installed.status),
            "enabled": installed.enabled,
            "capabilities": installed.capabilities,
            "settings_refused": installed.settings_refused,
            "discord_requests": installed.discord_requests,
            "log": installed.log.iter().map(|l| short(&format!("{l:?}"), 300)).collect::<Vec<_>>(),
        })
    }

    fn snapshot_state(&self) -> Value {
        let state = self.app.client.state();
        let mut slots = serde_json::Map::new();
        let mut decorations = Vec::new();
        if let Some(s) = state.plugin_slots.as_deref() {
            for slot in Slot::ALL {
                if let Some(drawn) = s.drawn_by(&self.plugin, slot) {
                    slots.insert(slot.id().to_owned(), json!(tree_summary(&drawn.tree)));
                }
            }
            // Round 21: the tab strip and the column are set, not drawn as trees.
            if let Some((owner, strip)) = s.tabs().filter(|(owner, _)| owner.id == self.plugin) {
                let _ = owner;
                let tabs: Vec<Value> = strip.tabs.iter().map(|t| json!({
                    "id": t.id, "label": t.label, "room": t.room, "active": t.active, "compact": t.compact,
                })).collect();
                let bookmarks: Vec<Value> = strip.bookmarks.iter().map(|t| json!({ "id": t.id, "label": t.label, "room": t.room })).collect();
                slots.insert("tabs".into(), json!({
                    "tabs": tabs, "bookmarks": bookmarks, "place": format!("{:?}", strip.place).to_lowercase(),
                    "add_button": strip.add_button, "numbers": format!("{:?}", strip.numbers).to_lowercase(),
                    "shown_top": crate::plugin_tabs::shown(&self.app, yapfast_core::plugins::prefs::StripPlace::Top),
                    "shown_bottom": crate::plugin_tabs::shown(&self.app, yapfast_core::plugins::prefs::StripPlace::Bottom),
                }));
            }
            if let Some((owner, column)) = s.column().filter(|(owner, _)| owner.id == self.plugin) {
                let _ = owner;
                let entries: Vec<Value> = column.entries.iter().map(|e| json!({ "kind": e.kind.id(), "id": e.id, "label": e.label, "badge": e.badge })).collect();
                let rows: Vec<Value> = self.app.plugin_column.items.iter().map(|i| json!({ "id": i.id, "name": i.name, "kind": format!("{:?}", i.kind), "badge": i.badge, "unread": i.unread })).collect();
                let closed_in_rail: Vec<String> = self.app.rail.items.iter().filter(|i| matches!(i.kind, crate::rail::Kind::Folder { open: false, .. }) && column.folders().any(|f| f == i.id)).map(|i| i.id.clone()).collect();
                slots.insert("rail.column".into(), json!({
                    "entries": entries, "rows": rows, "shown": column.shows(), "folder_faces": column.folder_faces,
                    "width": crate::plugin_column::width(&self.app), "closed_in_rail": closed_in_rail,
                }));
            }
            if let Some(index) = self.plugin_index() {
                for d in s.all_decorations().filter(|d| d.plugin == index) {
                    let mut flags = Vec::new();
                    for (on, name) in [(d.hide, "hide"), (d.hide_media, "hide_media"), (d.blur_media, "blur_media"), (d.hide_embeds, "hide_embeds")] {
                        if on {
                            flags.push(name);
                        }
                    }
                    decorations.push(json!({
                        "message": d.message, "flags": flags,
                        "tree": d.tree.as_ref().map(|t| tree_summary(t)),
                        "inline": short(&format!("{:?}", d.inline), 300),
                    }));
                }
            }
        }
        let selected = state.selected.clone().unwrap_or_default();
        json!({
            "room": selected,
            "draft": state.draft(),
            "composer": self.app.composer.draft.text(),
            "reply": state.compose().is_some(),
            "notice": state.notice,
            "leaving": self.app.leaving,
            "menu_open": self.app.win.menu.is_some(),
            "slots": slots,
            "decorations": decorations,
            "overlay": state.plugin_overlays.get(&self.plugin).map(|l| json!({ "sprites": l.sprites.len(), "fps": l.fps })),
            "title": state.plugin_title.as_ref().map(|t| short(&format!("{t:?}"), 200)),
        })
    }

    /// Between serve rounds: menus shut, the draft and the first room's timeline as they were
    /// before any plugin ran, the default theme and size.
    fn reset_ui(&mut self, frame: iced::Size) {
        for _ in 0..3 {
            self.update(Message::Key(iced::keyboard::Key::Named(iced::keyboard::key::Named::Escape), iced::keyboard::Modifiers::default()));
        }
        self.app.shell.frame = frame;
        crate::window_bar::fit_window(&mut self.app);
        if let Some(room) = self.base_room.clone() {
            let _ = self.open(&room);
        }
        self.set_draft("");
        if let Some(base) = self.base_messages.clone() {
            super::change(&mut self.app, |state| state.messages = base);
        }
        self.app.client.app.state.notice = None;
        self.set_theme("dark");
        self.wire.clear();
        self.clipboard.clear();
        self.consents.clear();
        self.errors.clear();
        self.overlay_due.clear();
        self.pointer = Some((600, 400));
        self.untold = 0;
        self.tasks.clear();
    }

    /// Every text on screen with its layout box and the part of it that shows (clipped by a
    /// scroller, a container or the window): what `yplug check`'s size and clipping flags read.
    fn layout(&self, theme: &str) -> Value {
        let window = iced::Rectangle::with_size(self.app.shell.frame);
        let mut ui = Simulator::with_size(Settings::default(), self.app.shell.frame, self.app.view());
        let found: Mutex<Vec<Value>> = Mutex::new(Vec::new());
        let r = |v: f32| v.round() as i32;
        let _ = ui.find(|candidate: Candidate<'_>| {
            let text = match &candidate {
                Candidate::Text { content, .. } => Some(content.to_string()),
                Candidate::TextInput { state, .. } => Some(format!("[{}]", state.text())),
                _ => None,
            };
            if let Some(t) = text
                && !t.trim().is_empty()
            {
                let b = candidate.bounds();
                let v = candidate.visible_bounds().and_then(|v| v.intersection(&window));
                found.lock().unwrap().push(json!({
                    "t": short(&t, 90),
                    "b": [r(b.x), r(b.y), r(b.width), r(b.height)],
                    "v": v.map(|v| json!([r(v.x), r(v.y), r(v.width), r(v.height)])),
                }));
            }
            None::<()>
        });
        let state = self.app.client.state();
        json!({
            "frame": [self.app.shell.frame.width, self.app.shell.frame.height],
            "theme": theme,
            "room": state.selected.clone().unwrap_or_default(),
            "plugin": self.plugin,
            "texts": found.into_inner().unwrap(),
            "pictures": self.pictures(),
        })
    }

    /// Pictures the plugin's own trees ask a size for: (where, kind, id, width, height).
    fn pictures(&self) -> Vec<Value> {
        let mut out = Vec::new();
        let state = self.app.client.state();
        let Some(slots) = state.plugin_slots.as_deref() else {
            return out;
        };
        let mut add = |place: String, tree: &Tree| {
            for cell in cells(tree) {
                if cell.width.is_some() || cell.height.is_some() {
                    out.push(json!({
                        "where": place, "kind": format!("{:?}", cell.kind).to_lowercase(), "id": cell.id,
                        "w": cell.width, "h": cell.height, "round": cell.round,
                    }));
                }
            }
        };
        for slot in Slot::ALL {
            if let Some(drawn) = slots.drawn_by(&self.plugin, slot) {
                add(format!("slot {}", slot.id()), &drawn.tree);
            }
        }
        if let Some(index) = self.plugin_index() {
            for d in slots.all_decorations().filter(|d| d.plugin == index) {
                if let Some(tree) = d.tree.as_ref() {
                    add("message decoration".to_owned(), tree);
                }
            }
        }
        out
    }

    fn shot(&mut self, name: &str) {
        let Some(dir) = self.shots.clone() else {
            return;
        };
        let themes = self.themes.clone();
        for theme in &themes {
            self.set_theme(theme);
            let _ = std::fs::write(dir.join(format!("{name}-{theme}.layout.json")), self.layout(theme).to_string());
            let mut ui = Simulator::with_size(Settings::default(), self.app.shell.frame, self.app.view());
            let Ok(snapshot) = ui.snapshot(&self.app.theme()) else {
                self.errors.push(format!("shot {name}: not drawn"));
                continue;
            };
            let folder = tempfile::tempdir_in(local()).expect("folder");
            let _ = snapshot.matches_image(folder.path().join("x.png"));
            if let Some(written) = std::fs::read_dir(folder.path()).ok().and_then(|d| d.flatten().next()) {
                let path = dir.join(format!("{name}-{theme}.png"));
                let _ = std::fs::copy(written.path(), &path);
            }
        }
    }

    fn set_theme(&mut self, name: &str) {
        self.app.themes.chosen = Some(theme_id(name));
        let shown = self.app.themes.shown();
        self.app.show_theme(shown);
        super::change(&mut self.app, |state| state.messages = Arc::new(state.messages.as_ref().clone()));
        self.update(Message::Nothing);
    }

    /// A string value naming the fixture: `$room`, `$server`, `$now`, `$msg:<sel>` (item),
    /// `$person:<name>` (bare id), `$snowflake` (a fresh one).
    fn resolve(&mut self, value: &mut Value) {
        match value {
            Value::String(s) if s.starts_with('$') => {
                let s2 = s.clone();
                let got = match s2.split_once(':') {
                    Some(("$msg", sel)) => self.message(sel).ok().map(|(_, item)| item),
                    Some(("$person", who)) => self.person(who).map(|(id, _)| id),
                    Some(("$room", name)) => self.room(name),
                    _ => match s2.as_str() {
                        "$room" => self.app.client.state().selected.clone(),
                        "$server" => self
                            .app
                            .client
                            .state()
                            .selected
                            .as_deref()
                            .and_then(|r| yapfast_core::discord::parse_room(r).map(|(g, _)| g.to_owned())),
                        "$now" => Some(now_ms().to_string()),
                        "$snowflake" => {
                            self.snowflake += 1;
                            Some(self.snowflake.to_string())
                        }
                        _ => None,
                    },
                };
                if let Some(got) = got {
                    *value = if s2 == "$now" { json!(now_ms()) } else { Value::String(got) };
                }
            }
            Value::Array(items) => items.iter_mut().for_each(|v| self.resolve(v)),
            Value::Object(map) => map.values_mut().for_each(|v| self.resolve(v)),
            _ => {}
        }
    }

    /// A gateway event as the real host hands it to plugins (WIRE-SHAPES.md: live shapes).
    fn event(&mut self, step: &Value) -> Result<String, String> {
        let kind = step["kind"].as_str().unwrap_or_default().to_owned();
        let room = self.app.client.state().selected.clone().unwrap_or_default();
        let mut envelope = if let Some(raw) = step.get("envelope") {
            raw.clone()
        } else {
            let (payload, author, own) = match kind.as_str() {
                "message_create" | "message_update" => {
                    let mut view = match step["of"].as_str() {
                        Some(of) => {
                            let (_, item) = self.message(of)?;
                            self.row_view(&item).ok_or("row gone")?
                        }
                        None => {
                            let who = step["author"].as_str().unwrap_or("Marcus");
                            let (id, name) = self.person(who).ok_or_else(|| format!("nobody called `{who}`"))?;
                            self.snowflake += 1;
                            json!({
                                "id": format!("d:{}", self.snowflake), "room": room,
                                "author": { "id": id, "name": name, "display_name": name, "own": false, "bot": false },
                                "body": "", "body_raw": "", "at": now_ms(), "edited": false, "deleted": false,
                                "attachments": [], "mentions_me": false, "pinned": false, "webhook": false,
                                "stickers": [], "flags": 0, "embeds": [],
                            })
                        }
                    };
                    if let Some(body) = step["body"].as_str() {
                        view["body"] = json!(body);
                        view["body_raw"] = json!(body);
                    }
                    if kind == "message_update" {
                        view["edited"] = json!(true);
                    }
                    let author = view["author"]["id"].as_str().map(str::to_owned);
                    let own = view["author"]["own"].as_bool().unwrap_or(false);
                    (view, author, own)
                }
                "message_delete" => {
                    let (_, item) = self.message(step["of"].as_str().unwrap_or("last"))?;
                    let view = self.row_view(&item).ok_or("row gone")?;
                    let author = view["author"]["id"].as_str().map(str::to_owned);
                    let own = view["author"]["own"].as_bool().unwrap_or(false);
                    (json!({ "id": item, "message": view }), author, own)
                }
                "reaction_add" | "reaction_remove" => {
                    let (_, item) = self.message(step["of"].as_str().unwrap_or("last"))?;
                    let who = step["person"].as_str().unwrap_or("Marcus");
                    let (id, _) = self.person(who).ok_or("nobody")?;
                    let key = step["key"].as_str().unwrap_or("👍");
                    (json!({ "message": item, "key": key, "emoji": step["emoji"].as_str().unwrap_or(key), "person": id }), Some(id), false)
                }
                "typing" => {
                    let who = step["person"].as_str().unwrap_or("Marcus");
                    let (id, name) = self.person(who).ok_or("nobody")?;
                    (json!({ "name": name }), Some(id), false)
                }
                "presence" => {
                    let who = step["person"].as_str().unwrap_or("Marcus");
                    let (id, name) = self.person(who).ok_or("nobody")?;
                    (json!({ "person": id, "presence": step["presence"].as_str().unwrap_or("online"), "name": name }), None, false)
                }
                _ => (step.get("payload").cloned().unwrap_or(json!({})), step["author"].as_str().map(str::to_owned), false),
            };
            json!({ "kind": kind, "network": "discord", "at": now_ms(), "room": room, "author": author, "own": own, "payload": payload })
        };
        self.resolve(&mut envelope);
        if envelope["author"].is_null() {
            envelope.as_object_mut().map(|o| o.remove("author"));
        }
        let parsed: yapfast_plugin_api::event::EventEnvelope =
            serde_json::from_value(envelope.clone()).map_err(|e| format!("envelope: {e}: {envelope}"))?;
        let rt = self.rt();
        let handle = rt.handle();
        let _entered = handle.enter();
        self.app.client.apply(Event::Plugin(yapfast_core::application::plugins::News::Observed(parsed)));
        Ok(short(&envelope.to_string(), 600))
    }

    fn setting(&mut self, key: &str, value: &Value) {
        use yapfast_core::plugins::settings::{Edit, Input};
        let value = match value {
            Value::Bool(b) => Input::Bool(*b),
            Value::String(s) => Input::Text(s.clone()),
            other => Input::Text(other.to_string()),
        };
        self.request(Request::Setting { plugin: self.plugin.clone(), edit: Edit::Set { key: key.to_owned(), value } });
    }

    fn step(&mut self, step: &Value) -> Result<Value, String> {
        let op = step["op"].as_str().unwrap_or_default();
        let s = |k: &str| step[k].as_str().unwrap_or_default().to_owned();
        let mut said = Value::Null;
        match op {
            "open" => self.open(&s("room"))?,
            "type" => self.set_draft(&s("text")),
            "send" => self.send(step["text"].as_str()),
            "command" => {
                let text = format!("/{} {}", s("name"), s("args"));
                self.send(Some(text.trim_end()));
            }
            "edit" => {
                let (_, item) = self.message(&s("of"))?;
                {
                    let rt = self.rt();
                    let handle = rt.handle();
                    let _entered = handle.enter();
                    self.app.client.dispatch(Action::Edit(item));
                    let task = self.app.sync();
                    self.absorb(task);
                }
                let text = s("text");
                let caret = text.len(); // a byte offset, as the field's caret is
                crate::composer::replace_text(&mut self.app, crate::composer::Writing::Edit, text, caret);
                let rt = self.rt();
                let handle = rt.handle();
                let _entered = handle.enter();
                self.app.client.dispatch(Action::SaveEdit);
            }
            "reply" => {
                let (_, item) = self.message(&s("of"))?;
                let rt = self.rt();
                let handle = rt.handle();
                let _entered = handle.enter();
                self.app.client.dispatch(Action::Reply(item));
            }
            "menu" => {
                self.open_menu(&s("target"), &s("of"))?;
                let wanted = s("row");
                let menu_texts: Vec<String> = self.texts().into_iter().map(|(_, _, t)| t).collect();
                said = json!({ "rows_on_screen": menu_texts.iter().filter(|t| t.len() < 60).cloned().collect::<Vec<_>>() });
                if step["absent"].as_bool() == Some(true) {
                    // The row must NOT be offered (folded rows unfolded first).
                    if !menu_texts.iter().any(|t| *t == wanted) && self.click_text("~more from plugins") {
                        self.settle(40, 300);
                    }
                    let now: Vec<String> = self.texts().into_iter().map(|(_, _, t)| t).collect();
                    if now.iter().any(|t| *t == wanted) {
                        return Err(format!("menu row `{wanted}` is offered"));
                    }
                } else if !wanted.is_empty() {
                    if !self.click_text(&wanted) {
                        // Past six, plugin rows fold under "N more from plugins".
                        if self.click_text("~more from plugins") {
                            self.settle(40, 300);
                        }
                        if !self.click_text(&wanted) {
                            return Err(format!("no menu row `{wanted}`"));
                        }
                    }
                }
            }
            "hover" => {
                let (_, item) = self.message(&s("of"))?;
                let index = crate::timeline::row_of(&self.app, &item).ok_or("the row isn't in the timeline")?;
                self.app.pointed.message = Some(crate::timeline::row_item(&self.app, index));
                self.update(Message::Nothing);
                self.settle(60, 400);
                said = json!({ "hover_bar": self.slot_tree(Slot::HoverBar).map(|t| tree_summary(&t)) });
                if step.get("button").is_some() {
                    let id = self.press(Slot::HoverBar, &s("button"), item, None)?;
                    said["pressed"] = json!(id);
                }
            }
            "press" => {
                let slot = Slot::from_id(&s("slot")).ok_or_else(|| format!("no slot `{}`", s("slot")))?;
                let subject = match step["subject"].as_str() {
                    Some(sel) if sel.starts_with("msg:") => self.message(&sel[4..])?.1,
                    Some(other) => other.to_owned(),
                    None => match slot {
                        Slot::Composer => self.app.client.state().selected.clone().unwrap_or_default(),
                        Slot::HoverBar | Slot::Message | Slot::MenuMessage => self.message("last")?.1,
                        _ => String::new(),
                    },
                };
                // `value`: a field's new text (or a toggle's `true`/`false`) instead of a press.
                let id = self.press(slot, &s("button"), subject, step["value"].as_str().map(str::to_owned))?;
                said = json!({ "pressed": id });
            }
            "click" => {
                if !self.click_text(&s("text")) {
                    return Err(format!("nothing on screen reads `{}`", s("text")));
                }
            }
            // Round 21: `- tab: {id: t2, do: select|close|add|reorder|middle, to: 1, bookmark: false}`
            // drives the plugin's strip as the person's clicks and drags would.
            "tab" => {
                use crate::plugin_tabs::Event as T;
                let id = s("id");
                let what = if s("do").is_empty() { "select".to_owned() } else { s("do") };
                let event = match what.as_str() {
                    "select" => T::Select(id.clone(), step["bookmark"].as_bool().unwrap_or(false)),
                    "close" | "middle" => T::Close(id.clone()),
                    "add" => T::Add,
                    "menu" => T::Menu(id.clone()),
                    "reorder" => {
                        // From the tab's own slot to `to`: a drag whose pointer lands there.
                        let to = step["to"].as_u64().unwrap_or(0) as usize;
                        let (from, width, before) = {
                            let st = self.app.client.state();
                            let strip = st.plugin_slots.as_deref().and_then(|s| s.tabs()).map(|(_, s)| s.clone()).ok_or("no strip")?;
                            let from = strip.tabs.iter().position(|t| t.id == id).ok_or("no such tab")?;
                            (from, 184.0f32, strip.tabs.iter().take(to).count())
                        };
                        let _ = before;
                        let task = self.app.update(Message::PluginTabs(T::Drag(id.clone(), from, width, Point::new(200.0 + from as f32 * 188.0, 20.0), Point::new(20.0, 10.0))));
                        self.absorb(task);
                        let x = 200.0 - 20.0 + to as f32 * 188.0 + 20.0 + 1.0;
                        let task = self.app.update(Message::PluginTabs(T::DragAt(Point::new(x, 20.0))));
                        self.absorb(task);
                        T::Drop
                    }
                    other => return Err(format!("unknown tab step `{other}`")),
                };
                let task = self.app.update(Message::PluginTabs(event));
                self.absorb(task);
                self.settle(60, 400);
                said = json!({ "tab": id, "did": what });
            }
            // `- folder: {id: "discord-folder:1", open: true}` opens or closes a rail folder as the
            // person's click on its tile would (a toggle when `open` is left out).
            "folder" => {
                let id = s("id");
                let is_open = crate::sidebar::tree::folders_shown(&self.app).contains(&id);
                let wanted = step["open"].as_bool();
                if wanted.is_none_or(|open| open != is_open) {
                    let task = self.app.update(Message::Rail(crate::rail::Event::Folder(id.clone())));
                    self.absorb(task);
                }
                self.settle(60, 400);
                said = json!({ "folder": id, "open": crate::sidebar::tree::folders_shown(&self.app).contains(&id) });
            }
            // `- column: {kind: server|folder|item, id: ...}` clicks a row of the plugin's column.
            "column" => {
                let id = s("id");
                let event = match s("kind").as_str() {
                    "folder" => crate::rail::Event::ColumnFolder(id.clone()),
                    "item" => crate::rail::Event::ColumnItem(format!("{}{}", crate::plugin_column::ITEM, id)),
                    _ => crate::rail::Event::ColumnServer(if id.starts_with("discord:") { id.clone() } else { format!("discord:{id}") }),
                };
                let task = self.app.update(Message::Rail(event));
                self.absorb(task);
                self.settle(60, 400);
                said = json!({ "column": id });
            }
            "doubleclick" => {
                // `text` is the words on screen; `of` (a message selector) clicks the text of that message.
                let mut label = s("text");
                if label.is_empty() && !s("of").is_empty() {
                    let (id, _) = self.message(&s("of"))?;
                    let body = self.app.client.state().messages.iter().find(|m| m.id == id).map(|m| m.body.clone()).unwrap_or_default();
                    label = format!("~{}", body.lines().next().unwrap_or_default().chars().take(24).collect::<String>());
                }
                if !self.click_text_n(&label, 2) {
                    return Err(format!("nothing on screen reads `{label}`"));
                }
            }
            "key" => {
                let key = match s("key").as_str() {
                    "escape" => iced::keyboard::Key::Named(iced::keyboard::key::Named::Escape),
                    "enter" => iced::keyboard::Key::Named(iced::keyboard::key::Named::Enter),
                    other => iced::keyboard::Key::Character(other.into()),
                };
                self.update(Message::Key(key, iced::keyboard::Modifiers::default()));
            }
            "event" => said = json!({ "envelope": self.event(step)? }),
            "setting" => self.setting(&s("key"), &step["value"]),
            "enable" => self.request(Request::SetEnabled { plugin: self.plugin.clone(), enabled: true }),
            "disable" => {
                // A plugin with a paced overlay races its frames in flight against the stop, and
                // which wins is the threads' choice: try it several times and keep the first
                // round that leaves something.
                let overlaid = self.app.client.state().plugin_overlays.values().any(|l| l.fps > 0);
                let rounds = step["rounds"].as_u64().unwrap_or(if overlaid { 3 } else { 1 });
                let mut ran = 0;
                for round in 0..rounds {
                    ran = round + 1;
                    self.disable_once(step);
                    self.settle(150, 800);
                    if !self.leftovers().is_empty() || round + 1 == rounds {
                        break;
                    }
                    self.request(Request::SetEnabled { plugin: self.plugin.clone(), enabled: true });
                    let until = Instant::now() + Duration::from_millis(4000);
                    while Instant::now() < until && !self.app.client.state().plugin_overlays.contains_key(&self.plugin) {
                        self.pump(30);
                    }
                    self.pump(200);
                }
                said = json!({ "rounds": ran });
            }
            "reload" => {
                let folder = self.folder.clone();
                self.request(Request::LoadFolder(folder));
            }
            "wait" => self.pump(step["ms"].as_u64().unwrap_or(500)),
            "pointer" => self.pointer = Some((step["x"].as_i64().unwrap_or(600) as i32, step["y"].as_i64().unwrap_or(400) as i32)),
            "theme" => self.set_theme(&s("name")),
            "size" => {
                self.app.shell.frame = iced::Size::new(step["w"].as_f64().unwrap_or(1240.0) as f32, step["h"].as_f64().unwrap_or(800.0) as f32);
                crate::window_bar::fit_window(&mut self.app);
            }
            "shot" => {
                let name = s("name");
                self.settle(60, 500);
                self.shot(&name);
            }
            "settings_page" => {
                // Settings, Plugins, then this plugin's page: the form its manifest describes
                // (what shows until, and unless, the plugin draws its own).
                use crate::settings::{Event, PluginEvent, Section};
                self.update(crate::app::settings(Event::Open(Section::Plugins)));
                self.settle(60, 400);
                self.update(crate::app::settings(Event::Plugin(PluginEvent::OpenSettings(self.plugin.clone()))));
                self.settle(60, 600);
            }
            "dump" | "assert" | "note" => {}
            other => return Err(format!("unknown op `{other}`")),
        }
        Ok(said)
    }
}

/// As Settings, Plugins, Load folder does, then what an install and a session's start do.
/// Returns the milliseconds it took.
fn load_plugin(run: &mut Run, spec: &Value, plugin_dir: &PathBuf, manifest: &Value) -> u128 {
    let t_load = Instant::now();
    run.request(Request::LoadFolder(plugin_dir.clone()));
    run.settle(spec["settle_ms"].as_u64().unwrap_or(250), 6000);
    // As installed (the default): off and on once. A bare folder load never declares the
    // plugin to the network gate (host bug, cdb5344fe), so its every http.fetch is refused.
    if spec["load"].as_str().unwrap_or("installed") == "installed" {
        run.request(Request::SetEnabled { plugin: run.plugin.clone(), enabled: false });
        run.settle(50, 1000);
        run.request(Request::SetEnabled { plugin: run.plugin.clone(), enabled: true });
        run.settle(50, 1000);
    }
    {
        let task = run.app.sync();
        run.absorb(task);
        run.app.refresh_plugins();
    }
    // As a session's start does for what is installed: a dev folder load alone doesn't
    // activate a `startup` plugin.
    {
        let rt = run.rt();
        let handle = rt.handle();
        let _entered = handle.enter();
        if let Some(plugins) = run.app.client.app.state.plugins.as_mut() {
            plugins.start();
        }
    }
    // Opening the room again is what starts a plugin that waits for `room_selected`, as a
    // person's click would; one waiting for `startup` started with the load.
    let room = spec["room"].as_str().unwrap_or("general").to_owned();
    let here = run.app.client.state().selected.clone();
    let other = run.app.client.state().rooms.iter().find(|r| Some(&r.id) != here.as_ref() && !r.direct).map(|r| r.id.clone());
    if let Some(other) = other {
        let _ = run.open(&other);
        run.settle(30, 300);
    }
    let _ = run.open(&room);
    run.settle(spec["settle_ms"].as_u64().unwrap_or(250), 4000);
    // A startup plugin's first compile can take seconds on a busy machine: wait for it to run.
    let startup = manifest["activation"]["on"].as_array().is_some_and(|on| on.iter().any(|a| a == "startup"));
    let until = Instant::now() + Duration::from_millis(spec["start_wait_ms"].as_u64().unwrap_or(15000));
    while startup && Instant::now() < until {
        let status = run.status()["status"].as_str().unwrap_or_default().to_owned();
        if status != "Idle" && status != "Updating" {
            break;
        }
        run.pump(50);
    }
    run.settle(spec["settle_ms"].as_u64().unwrap_or(250), 3000);
    t_load.elapsed().as_millis()
}

/// Runs the steps (the plugin's load first) and returns one record per step.
fn run_steps(run: &mut Run, spec: &Value, steps: Vec<Value>, out: &std::path::Path, plugin_dir: &PathBuf, baseline: &BTreeSet<String>) -> Vec<Value> {
    let mut records = Vec::new();
    let mut previous: BTreeSet<String> = baseline.clone();
    let mut prev_state = Value::Null;
    let first = json!({ "op": "load", "plugin": run.plugin, "folder": plugin_dir });
    for (index, step) in std::iter::once(first).chain(steps.into_iter()).enumerate() {
        let t = Instant::now();
        let op = step["op"].as_str().unwrap_or_default().to_owned();
        let idle_before = run.status()["status"].as_str() == Some("Idle");
        let result = if op == "load" { Ok(Value::Null) } else { run.step(&step) };
        // A step that wakes an idle plugin (its first command, menu row, event) waits
        // for it to start, or its answer lands a step late.
        if idle_before && matches!(op.as_str(), "command" | "menu" | "hover" | "press" | "send" | "event" | "click" | "doubleclick" | "key" | "tab" | "column" | "folder") {
            let until = Instant::now() + Duration::from_millis(6000);
            while Instant::now() < until && run.status()["status"].as_str() == Some("Idle") {
                run.pump(40);
            }
        }
        if op != "load" && op != "wait" && op != "assert" && op != "note" && op != "dump" {
            run.settle(step["settle_ms"].as_u64().unwrap_or(spec["settle_ms"].as_u64().unwrap_or(250)), step["max_ms"].as_u64().unwrap_or(5000));
        }
        let texts = run.texts();
        let now: BTreeSet<String> = texts.iter().map(|(_, _, t)| t.clone()).collect();
        let added: Vec<String> = now.difference(&previous).take(80).cloned().collect();
        let removed: Vec<String> = previous.difference(&now).take(40).cloned().collect();
        let dump_path = out.with_extension(format!("step{index:02}.ui.txt"));
        let _ = std::fs::write(&dump_path, texts.iter().map(|(x, y, t)| format!("{x:5} {y:5}  {t}\n")).collect::<String>());
        let state = run.snapshot_state();
        let net: Vec<Value> = {
            let log = run.net_log.lock().unwrap();
            let new = log[run.net_seen..].to_vec();
            run.net_seen = log.len();
            new
        };
        let status = run.status();
        let logs: Vec<Value> = status["log"].as_array().cloned().unwrap_or_default();
        let new_logs: Vec<Value> = logs.iter().skip(run.log_seen).cloned().collect();
        run.log_seen = logs.len();
        let alerts: Vec<String> = run.app.client.take_alerts().iter().map(|a| short(&format!("{a:?}"), 300)).collect();
        let sounds: Vec<String> = run.app.client.take_sounds().iter().map(|s| format!("{s:?}")).collect();
        let mut record = json!({
            "index": index, "op": op, "step": step, "ms": t.elapsed().as_millis(),
            "ok": result.is_ok(), "error": result.as_ref().err(), "said": result.as_ref().ok(),
            "wire": std::mem::take(&mut run.wire), "clipboard": std::mem::take(&mut run.clipboard),
            "net": net, "consents": std::mem::take(&mut run.consents),
            "alerts": alerts, "sounds": sounds,
            "ui_added": added, "ui_removed": removed, "ui_dump": dump_path,
            "state": state, "state_changed": state != prev_state,
            "plugin_status": status["status"], "log": new_logs,
        });
        if op == "disable" || op == "load" {
            record["leftovers"] = json!(if op == "disable" { run.leftovers() } else { Vec::<String>::new() });
            if op == "disable" {
                let extra: Vec<String> = now.difference(baseline).take(60).cloned().collect();
                record["ui_not_in_baseline"] = json!(extra);
            }
            if op == "load" {
                record["status_full"] = status.clone();
            }
        }
        if run.shots.is_some()
            && (run.shot_every_step
                || (run.shot_changed && !matches!(op.as_str(), "assert" | "note" | "dump" | "wait" | "shot") && (!record["ui_added"].as_array().is_none_or(|a| a.is_empty()) || !record["ui_removed"].as_array().is_none_or(|a| a.is_empty()))))
        {
            run.shot(&format!("step{index:02}-{op}"));
        }
        prev_state = state;
        previous = now;
        records.push(record);
    }
    records
}

fn report_of(run: &mut Run, plugin_dir: &PathBuf, records: Vec<Value>, started_ms: u128, load_ms: u128, total_ms: u128, baseline: &BTreeSet<String>) -> Value {
    json!({
        "plugin": run.plugin, "folder": plugin_dir,
        "timing_ms": { "start": started_ms, "load": load_ms, "total": total_ms },
        "baseline_texts": baseline.len(),
        "steps": records,
        "errors": run.errors,
        "final_status": run.status(),
        "leftovers_end": run.leftovers(),
        "tasks_pending": run.tasks.len(),
    })
}

/// Serve mode (`yplug watch`): the window stays open; each `round` line on stdin uninstalls the
/// plugin (its data too), puts the first room back, loads the folder again (the new module and
/// manifest), runs the steps and writes the report and shots. One line back: `YPLUG-ROUND {..}`.
fn serve(run: &mut Run, spec: &Value, stub: &StubNet, plugin_dir: &PathBuf, baseline: &BTreeSet<String>, started_ms: u128) {
    use std::io::BufRead;
    println!("YPLUG-READY {}", json!({ "start_ms": started_ms }));
    let mut loaded = false;
    let frame = run.app.shell.frame;
    let stdin = std::io::stdin();
    for line in stdin.lock().lines() {
        let Ok(line) = line else { break };
        let Ok(cmd) = serde_json::from_str::<Value>(&line) else { continue };
        match cmd["cmd"].as_str() {
            Some("quit") => break,
            Some("round") => {}
            _ => continue,
        }
        let t = Instant::now();
        let mut round = spec.clone();
        for key in ["room", "settle_ms", "load", "start_wait_ms"] {
            if cmd.get(key).is_some() {
                round[key] = cmd[key].clone();
            }
        }
        run.shots = cmd["shots"].as_str().map(PathBuf::from);
        if let Some(dir) = &run.shots {
            let _ = std::fs::create_dir_all(dir);
        }
        run.themes = cmd["themes"].as_array().map(|a| a.iter().filter_map(|v| v.as_str().map(str::to_owned)).collect()).unwrap_or_else(|| vec!["dark".into()]);
        run.shot_every_step = cmd["shot_every_step"].as_bool().unwrap_or(false);
        run.shot_changed = cmd["shot_changed"].as_bool().unwrap_or(false);
        run.consent = cmd["consent"].as_str().unwrap_or("deny").to_owned();
        run.answers = cmd["discord_answers"].as_object().map(|m| m.iter().map(|(k, v)| (k.clone(), v.clone())).collect()).unwrap_or_default();
        *stub.fixtures.lock().unwrap() = cmd["net"].as_object().map(|m| m.iter().map(|(k, v)| (k.clone(), v.clone())).collect()).unwrap_or_default();
        let manifest: Value = match std::fs::read_to_string(plugin_dir.join("yapfast-plugin.json")).map_err(|e| e.to_string()).and_then(|t| serde_json::from_str(&t).map_err(|e| e.to_string())) {
            Ok(m) => m,
            Err(e) => {
                println!("YPLUG-ROUND {}", json!({ "ok": false, "error": format!("manifest: {e}") }));
                continue;
            }
        };
        // 1. the old copy and its data out, the window as it was
        if loaded && cmd["reload"].as_bool().unwrap_or(true) {
            run.request(Request::Uninstall { plugin: run.plugin.clone(), delete_data: true });
            run.settle(30, 1500);
        }
        run.reset_ui(frame);
        loaded = true;
        run.plugin = manifest["id"].as_str().unwrap_or(&run.plugin).to_owned();
        // 2. the new copy in
        let load_ms = load_plugin(run, &round, plugin_dir, &manifest);
        let t_steps = Instant::now();
        let out = PathBuf::from(cmd["out"].as_str().unwrap_or("/tmp/yplug-round.report.json"));
        let steps = cmd["steps"].as_array().cloned().unwrap_or_default();
        let records = run_steps(run, &round, steps, &out, plugin_dir, baseline);
        let report = report_of(run, plugin_dir, records, 0, load_ms, t.elapsed().as_millis(), baseline);
        let _ = std::fs::write(&out, serde_json::to_vec_pretty(&report).unwrap_or_default());
        println!(
            "YPLUG-ROUND {}",
            json!({ "ok": true, "out": out, "ms": t.elapsed().as_millis(), "load_ms": load_ms, "steps_ms": t_steps.elapsed().as_millis() })
        );
    }
}

#[test]
#[ignore = "yplug's sandbox: run by bin/yplug"]
fn yplug_run() {
    let t0 = Instant::now();
    let spec_path = PathBuf::from(std::env::var("YPLUG_SPEC").expect("YPLUG_SPEC"));
    let spec: Value = serde_json::from_str(&std::fs::read_to_string(&spec_path).expect("spec")).expect("spec json");
    let out = PathBuf::from(spec["out"].as_str().expect("out"));
    let net_log = Arc::new(Mutex::new(Vec::new()));
    let fixtures: Vec<(String, Value)> = spec["net"].as_object().map(|m| m.iter().map(|(k, v)| (k.clone(), v.clone())).collect()).unwrap_or_default();
    let stub = Arc::new(StubNet { log: net_log.clone(), fixtures: Arc::new(Mutex::new(fixtures)) });
    let _ = yapfast_core::plugins::state::YPLUG_NET.set((stub.clone(), stub.clone()));

    yapfast_core::application::preview_rich::enable();
    // As tests::preview, with the plugin system's stream taken before the window's first
    // sync takes it: this loop is the window's loop.
    super::install_fonts();
    eprintln!("yplug: fonts at {} ms", t0.elapsed().as_millis());
    let data = tempfile::tempdir_in(local()).expect("test folder");
    let runtime = Arc::new(yapfast_core::runtime::BackgroundRuntime::new().expect("runtime"));
    let mut client = crate::client::Client::new(runtime, data.path().into());
    let rx = client.take_plugin_events().expect("the plugin system's stream");
    client.yplug_sink = true;
    {
        let rt = client.shared_runtime();
        let handle = rt.handle();
        let _entered = handle.enter();
        client.dispatch(Action::Preview);
    }
    let mut app = App::new(client, (1240, 800)).0;
    app.shell.window = Some(iced::window::Id::unique());
    app.shell.focused = true;
    app.shell.frame = iced::Size::new(spec["w"].as_f64().unwrap_or(1240.0) as f32, spec["h"].as_f64().unwrap_or(800.0) as f32);
    crate::window_bar::fit_window(&mut app);
    let plugin_dir = PathBuf::from(spec["plugin_dir"].as_str().expect("plugin_dir"));
    let manifest: Value = serde_json::from_str(&std::fs::read_to_string(plugin_dir.join("yapfast-plugin.json")).expect("manifest")).expect("manifest json");
    let plugin = manifest["id"].as_str().expect("id").to_owned();

    let mut run = Run {
        app,
        _data: data,
        rx,
        plugin,
        folder: plugin_dir.clone(),
        tasks: Vec::new(),
        sent_seen: 0,
        wire: Vec::new(),
        clipboard: Vec::new(),
        events_in: 0,
        pointer: Some((600, 400)),
        overlay_due: BTreeMap::new(),
        answers: spec["discord_answers"].as_object().map(|m| m.iter().map(|(k, v)| (k.clone(), v.clone())).collect()).unwrap_or_default(),
        net_log,
        net_seen: 0,
        consent: spec["consent"].as_str().unwrap_or("deny").to_owned(),
        consents: Vec::new(),
        send_ack: true,
        snowflake: 1_500_000_000_000_000_000,
        log_seen: 0,
        themes: spec["themes"].as_array().map(|a| a.iter().filter_map(|v| v.as_str().map(str::to_owned)).collect()).unwrap_or_else(|| vec!["dark".into()]),
        shots: spec["shots"].as_str().map(PathBuf::from),
        shot_every_step: spec["shot_every_step"].as_bool().unwrap_or(false),
        shot_changed: spec["shot_changed"].as_bool().unwrap_or(false),
        errors: Vec::new(),
        ticks_off: false,
        untold: 0,
        base_messages: None,
        base_room: None,
    };
    if let Some(dir) = &run.shots {
        let _ = std::fs::create_dir_all(dir);
    }
    // Signed in, online, on a Discord account: the paths the preview skips run.
    run.open(spec["room"].as_str().unwrap_or("general")).expect("the first room");
    {
        let state = &mut run.app.client.app.state;
        state.account = Some("Discord".into());
        state.discord_user = Some("1400000000000000001".into());
        state.discord_online = true;
        state.online = true;
        state.notice = None;
    }
    if let Some(theme) = spec["theme"].as_str() {
        run.set_theme(theme);
    }
    eprintln!("yplug: window and fixture at {} ms", t0.elapsed().as_millis());
    run.settle(50, 300);
    eprintln!("yplug: settled at {} ms", t0.elapsed().as_millis());
    let started_ms = t0.elapsed().as_millis();
    let baseline: BTreeSet<String> = run.texts().into_iter().map(|(_, _, t)| t).collect();
    eprintln!("yplug: baseline text at {} ms", t0.elapsed().as_millis());

    // The same window before the plugin ran: what `yplug check` compares a shot with.
    run.base_room = run.app.client.state().selected.clone();
    run.base_messages = Some(run.app.client.state().messages.clone());
    if spec["baseline"].as_bool().unwrap_or(false) && run.shots.is_some() {
        run.shot("baseline");
        run.set_theme("dark");
        eprintln!("yplug: baseline shots at {} ms", t0.elapsed().as_millis());
    }
    if spec["serve"].as_bool().unwrap_or(false) {
        serve(&mut run, &spec, &stub, &plugin_dir, &baseline, started_ms);
        return;
    }
    let load_ms = load_plugin(&mut run, &spec, &plugin_dir, &manifest);
    eprintln!("yplug: loaded at {} ms", t0.elapsed().as_millis());

    let steps = spec["steps"].as_array().cloned().unwrap_or_default();
    let records = run_steps(&mut run, &spec, steps, &out, &plugin_dir, &baseline);
    let report = report_of(&mut run, &plugin_dir, records, started_ms, load_ms, t0.elapsed().as_millis(), &baseline);
    std::fs::write(&out, serde_json::to_vec_pretty(&report).expect("report")).expect("write report");
    println!("YPLUG-REPORT {}", out.display());
}
