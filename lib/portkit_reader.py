"""portkit_reader: reads a Vencord / Equicord / BetterDiscord plugin's settings straight from its source.

Cut from port-kit (the scaffolding half of that tool is not here: it generates code on a crate that is not public).
What is left is the reader: a small JS/TS literal reader, definePlugin / definePluginSettings (+ hidden()/disabled()
checks), OptionType, BetterDiscord meta headers and settings arrays. yport-parity uses it to diff an original's
settings against a plugin's manifest.

  Source(path)      path = a plugin folder, its index.ts[x], or a BetterDiscord .plugin.js
                    .settings = the settings in manifest form, .meta, .mod ("Vencord", "Equicord", "BetterDiscord")
  resolve(name)     a plugin NAME -> paths, searched in the clones under ORIGINALS_DIR (Vencord/, Equicord/, BetterDiscord/)

ORIGINALS_DIR (devkit.conf or the environment) is a folder holding clones of the originals' repositories; it is only
needed to look originals up by name. Reading by path needs nothing.
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

SRC = Path(os.environ.get("ORIGINALS_DIR") or "/nonexistent-originals")


def set_originals(path):
    global SRC
    SRC = Path(path)


KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
ICONS = set("""previous play shuffle repeat repeat-one pause next stop volume volume-off music star bell pin link download
refresh search settings inbox users user message image clock eye eye-off shield file sticker gif trash copy pencil plus
check close mic hash palette history ban at calendar globe smile forward bell-off pin-off folder headphones mic-off crown
gamepad lock reply translate bold italic strikethrough code pencil-off text-case bot sparkles chevron-left chevron-right
id external chain""".split())


# ----------------------------------------------------------------------------------------------------------------
# A small JS/TS literal reader: enough for settings objects, definePlugin({...}) and BD config arrays.
# Anything that is not a literal comes back as Raw(text, line) so nothing is lost.
class Raw:
    def __init__(self, text, line):
        self.text, self.line = text.strip(), line

    def __repr__(self):
        return f"Raw({self.text[:40]!r}@{self.line})"


class Func(Raw):
    pass


PUNCT3 = ("===", "!==", "...", "**=", "<<=", ">>=", "&&=", "||=", "??=")
PUNCT2 = ("=>", "==", "!=", "<=", ">=", "&&", "||", "??", "?.", "++", "--", "+=", "-=", "*=", "/=", "**", "<<", ">>")
REGEX_BEFORE = set("(,=:[!&|?{};+-*%<>~^") | {"return", "typeof", "case", "=>", "&&", "||", "??", "==", "===", "!=", "!=="}


def tokenize(s):
    """[(kind, value, start, end)] kind: str tmpl num id p re"""
    toks, i, n = [], 0, len(s)
    while i < n:
        c = s[i]
        if c in " \t\r\n":
            i += 1
            continue
        if s.startswith("//", i):
            j = s.find("\n", i)
            i = n if j < 0 else j
            continue
        if s.startswith("/*", i):
            j = s.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        if c in "\"'":
            j, buf = i + 1, []
            ok = False
            while j < n:
                d = s[j]
                if d == "\\" and j + 1 < n:
                    nx = s[j + 1]
                    buf.append({"n": "\n", "t": "\t", "r": "", "\n": ""}.get(nx, nx))
                    j += 2
                    continue
                if d == c:
                    ok = True
                    break
                if d == "\n":  # a JS string can't hold a raw newline: this was JSX text (don't) etc.
                    break
                buf.append(d)
                j += 1
            if ok:
                toks.append(("str", "".join(buf), i, j + 1))
                i = j + 1
            else:
                toks.append(("p", c, i, i + 1))
                i += 1
            continue
        if c == "`":
            j = skip_template(s, i)
            toks.append(("tmpl", s[i + 1:j - 1], i, j))
            i = j
            continue
        if c.isdigit() or (c == "." and i + 1 < n and s[i + 1].isdigit()):
            m = re.match(r"0[xX][0-9a-fA-F_]+n?|0[bB][01_]+n?|(\d[\d_]*)?\.?\d*([eE][+-]?\d+)?n?", s[i:])
            t = m.group(0) or c
            toks.append(("num", t, i, i + len(t)))
            i += len(t)
            continue
        if c.isalpha() or c in "_$" or ord(c) > 127:
            m = re.match(r"[\w$\u0080-￿]+", s[i:])
            toks.append(("id", m.group(0), i, i + len(m.group(0))))
            i += len(m.group(0))
            continue
        if c == "/":
            prev = toks[-1] if toks else None
            if prev is None or (prev[0] in ("p", "id") and prev[1] in REGEX_BEFORE):
                j, cls = i + 1, False
                while j < n and s[j] != "\n":
                    if s[j] == "\\":
                        j += 2
                        continue
                    if s[j] == "[":
                        cls = True
                    elif s[j] == "]":
                        cls = False
                    elif s[j] == "/" and not cls:
                        break
                    j += 1
                if j < n and s[j] == "/":
                    j += 1
                    while j < n and s[j].isalpha():
                        j += 1
                    toks.append(("re", s[i:j], i, j))
                    i = j
                    continue
        for p in PUNCT3 + PUNCT2:
            if s.startswith(p, i):
                toks.append(("p", p, i, i + len(p)))
                i += len(p)
                break
        else:
            toks.append(("p", c, i, i + 1))
            i += 1
    return toks


def skip_template(s, i):
    j, n = i + 1, len(s)
    while j < n:
        if s[j] == "\\":
            j += 2
            continue
        if s[j] == "`":
            return j + 1
        if s.startswith("${", j):
            depth, j = 1, j + 2
            while j < n and depth:
                if s[j] in "\"'":
                    q, j = s[j], j + 1
                    while j < n and s[j] != q and s[j] != "\n":
                        j += 2 if s[j] == "\\" else 1
                elif s[j] == "`":
                    j = skip_template(s, j) - 1
                elif s[j] == "{":
                    depth += 1
                elif s[j] == "}":
                    depth -= 1
                j += 1
            continue
        j += 1
    return n


OPEN, CLOSE = {"(": ")", "[": "]", "{": "}"}, {")", "]", "}"}


class Reader:
    def __init__(self, text):
        self.s = text
        self.t = tokenize(text)
        self.lines = [0]
        for m in re.finditer("\n", text):
            self.lines.append(m.end())

    def line(self, pos):
        lo, hi = 0, len(self.lines) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self.lines[mid] <= pos:
                lo = mid
            else:
                hi = mid - 1
        return lo + 1

    def tok(self, k):
        return self.t[k] if k < len(self.t) else ("eof", "", len(self.s), len(self.s))

    def skip_group(self, k):
        """k at an opening bracket: index after its match."""
        depth = 0
        while k < len(self.t):
            v = self.t[k]
            if v[0] == "p" and v[1] in OPEN:
                depth += 1
            elif v[0] == "p" and v[1] in CLOSE:
                depth -= 1
                if depth == 0:
                    return k + 1
            k += 1
        return k

    def skip_expr(self, k):
        """to the next , ) ] } at depth 0"""
        while k < len(self.t):
            v = self.t[k]
            if v[0] == "p" and v[1] in OPEN:
                k = self.skip_group(k)
                continue
            if v[0] == "p" and (v[1] in CLOSE or v[1] in (",", ";")):
                return k
            k += 1
        return k

    def value(self, k):
        """-> (value, next_k)"""
        start = k
        v = self.tok(k)
        out, k2 = None, None
        if v[0] == "p" and v[1] == "{":
            out, k2 = self.obj(k)
        elif v[0] == "p" and v[1] == "[":
            out, k2 = self.arr(k)
        elif v[0] in ("str", "tmpl"):
            out, k2 = (v[1] if v[0] == "str" or "${" not in v[1] else Raw("`" + v[1] + "`", self.line(v[2]))), k + 1
        elif v[0] == "num":
            out, k2 = num(v[1]), k + 1
        elif v[0] == "p" and v[1] == "-" and self.tok(k + 1)[0] == "num":
            out, k2 = -num(self.tok(k + 1)[1]), k + 2
        elif v[0] == "id" and v[1] in ("true", "false", "null", "undefined"):
            out, k2 = {"true": True, "false": False, "null": None, "undefined": None}[v[1]], k + 1
        end = self.skip_expr(k2 if k2 is not None else k)
        if k2 is not None:
            rest = self.t[k2:end]
            if not rest or (rest[0][0] == "id" and rest[0][1] in ("as", "satisfies")):
                return out, end
        if end <= start:
            return None, end
        text = self.s[self.t[start][2]:self.t[end - 1][3]]
        is_fn = any(t[0] == "p" and t[1] == "=>" for t in self.t[start:min(end, start + 12)]) or (v[0] == "id" and v[1] in ("function", "async"))
        return (Func if is_fn else Raw)(text, self.line(self.t[start][2])), end

    def obj(self, k):
        out, k = {}, k + 1
        out["__line__"] = self.line(self.tok(k - 1)[2])
        while k < len(self.t):
            v = self.tok(k)
            if v[0] == "p" and v[1] == "}":
                return out, k + 1
            if v[0] == "p" and v[1] == ",":
                k += 1
                continue
            if v[0] == "p" and v[1] == "...":
                k = self.skip_expr(k + 1)
                continue
            # key
            if v[0] == "id" and v[1] in ("get", "set", "async", "static") and self.tok(k + 1)[0] in ("id", "str") and self.tok(k + 2)[1] == "(":
                k += 1
                v = self.tok(k)
            if v[0] == "p" and v[1] == "[":
                e = self.skip_group(k)
                key = self.s[v[2]:self.tok(e - 1)[3]]
                k = e
            elif v[0] in ("id", "str", "num"):
                key = v[1]
                k += 1
            else:
                k = self.skip_expr(k + 1)
                continue
            n = self.tok(k)
            if n[0] == "p" and n[1] == ":":
                val, k = self.value(k + 1)
                out[key] = val
            elif n[0] == "p" and n[1] == "(":  # method
                st = k
                k = self.skip_group(k)
                if self.tok(k)[0] == "p" and self.tok(k)[1] == ":":  # return type
                    k = self.skip_expr(k + 1) if self.tok(k + 1)[1] != "{" else k
                while self.tok(k)[1] != "{" and k < len(self.t):
                    k += 1
                k = self.skip_group(k)
                out[key] = Func(self.s[self.t[st - 1][2]:self.tok(k - 1)[3]], self.line(self.t[st][2]))
            else:  # shorthand
                out[key] = Raw(key, self.line(v[2]))
        return out, k

    def arr(self, k):
        out, k = [], k + 1
        while k < len(self.t):
            v = self.tok(k)
            if v[0] == "p" and v[1] == "]":
                return out, k + 1
            if v[0] == "p" and v[1] == ",":
                k += 1
                continue
            if v[0] == "p" and v[1] == "...":
                k = self.skip_expr(k + 1)
                continue
            val, k2 = self.value(k)
            out.append(val)
            k = k2 if k2 > k else k + 1
        return out, k

    def calls(self, name):
        """args of every `name(` call: [(args, line)]"""
        res = []
        for k, v in enumerate(self.t):
            if v[0] == "id" and v[1] == name and self.tok(k + 1)[1] == "(" and not (k and self.t[k - 1][1] in (".", "function")):
                args, j = [], k + 2
                while j < len(self.t) and self.tok(j)[1] != ")":
                    if self.tok(j)[1] == ",":
                        j += 1
                        continue
                    a, j2 = self.value(j)
                    args.append(a)
                    j = j2 if j2 > j else j + 1
                res.append((args, self.line(v[2])))
        return res

    def assigned(self, pattern):
        """values of `NAME = {...}` / `NAME: {...}` for NAME matching pattern (also this.NAME)"""
        res = []
        rx = re.compile(pattern)
        for k, v in enumerate(self.t):
            if v[0] == "id" and rx.fullmatch(v[1]) and self.tok(k + 1)[1] in ("=", ":") and self.tok(k + 2)[1] in ("{", "["):
                val, _ = self.value(k + 2)
                res.append((v[1], val, self.line(v[2])))
        return res


def num(t):
    t = t.replace("_", "").rstrip("n")
    try:
        if t.lower().startswith("0x"):
            return int(t, 16)
        if t.lower().startswith("0b"):
            return int(t, 2)
        f = float(t)
        return int(f) if f.is_integer() and "." not in t and "e" not in t.lower() else f
    except ValueError:
        return 0


def plain(v):
    """the value as JSON-able, Raw -> None"""
    if isinstance(v, dict):
        return {k: plain(x) for k, x in v.items() if k != "__line__"}
    if isinstance(v, list):
        return [plain(x) for x in v]
    if isinstance(v, Raw):
        return None
    return v


def text_of(v):
    if isinstance(v, str):
        return v
    if isinstance(v, Raw):
        m = re.findall(r'"([^"]{3,})"|`([^`$]{3,})`', v.text)
        if m and re.search(r"\?[^:]*:", v.text):  # IS_WEB ? "a" : "b" -> the desktop branch
            return m[-1][0] or m[-1][1]
        return " / ".join(a or b for a, b in m) if m else ""
    return "" if v is None else str(v)


# ----------------------------------------------------------------------------------------------------------------
# Names and keys
def snake(name):
    s = re.sub(r"([A-Z]{2,})s(?=[A-Z_\W\d]|$)", lambda m: m.group(1) + "S", str(name))  # URLs, IDs: one word
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s)
    s = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", s)
    s = re.sub(r"[^A-Za-z0-9]+", "_", s).strip("_").lower()
    s = re.sub(r"_+", "_", s)
    if not s or not s[0].isalpha():
        s = "s_" + s
    return s[:64].rstrip("_")


def kebab(name):
    return snake(name).replace("_", "-")


def humanize(key):
    words = snake(key).split("_")
    return " ".join(words).capitalize()


def clip(text, n):
    text = " ".join(str(text).split())
    if len(text) <= n:
        return text
    cut = text[: n - 1].rsplit(" ", 1)[0]
    return cut.rstrip(",.;:") + "…"


# ----------------------------------------------------------------------------------------------------------------
# Feature mapping: what an original uses -> our host API
EVENTS = {  # Discord flux action -> (our event, capability)
    "MESSAGE_CREATE": ("message_create", "messages.read"), "MESSAGE_UPDATE": ("message_update", "messages.read"),
    "MESSAGE_DELETE": ("message_delete", "messages.read"), "MESSAGE_DELETE_BULK": ("message_delete", "messages.read"),
    "MESSAGE_REACTION_ADD": ("reaction_add", "messages.read"), "MESSAGE_REACTION_REMOVE": ("reaction_remove", "messages.read"),
    "MESSAGE_REACTION_ADD_MANY": ("reaction_add", "messages.read"),
    "CHANNEL_SELECT": ("room_selected", "servers.read"), "GUILD_CREATE": ("server_join", "servers.read"),
    "GUILD_DELETE": ("server_remove", "servers.read"), "CHANNEL_RECIPIENT_REMOVE": ("group_dm_remove", "servers.read"),
    "VOICE_STATE_UPDATES": ("voice_state", "voice.read"), "VOICE_CHANNEL_SELECT": ("voice_state", "voice.read"),
    "RTC_CONNECTION_STATE": ("voice_state", "voice.read"), "SPEAKING": ("speaking", "voice.read"),
    "TYPING_START": ("typing", "messages.read"), "PRESENCE_UPDATES": ("presence", "people.read"),
    "PRESENCES_REPLACE": ("presence", "people.read"), "GUILD_MEMBER_ADD": ("member_join", "people.read"),
    "GUILD_MEMBER_REMOVE": ("member_leave", "people.read"), "CONNECTION_OPEN": ("account_ready", None),
    "POST_CONNECTION_OPEN": ("account_ready", None), "WINDOW_FOCUS": ("app_focus", None),
    "USER_PROFILE_MODAL_OPEN": ("profile_open", "people.read"), "USER_PROFILE_FETCH_SUCCESS": ("profile_open", "people.read"),
    "SPOTIFY_PLAYER_STATE": ("spotify_state", "spotify.control"), "RELATIONSHIP_ADD": ("relationship_add", "relationships.read"),
    "RELATIONSHIP_REMOVE": ("relationship_remove", "relationships.read"), "RUNNING_GAMES_CHANGE": ("game_start", "activity.read"),
    "LOCAL_ACTIVITY_UPDATE": ("game_start", "activity.read"), "DRAFT_CHANGE": ("composer_change", "drafts.read"),
    "MEDIA_VIEWER_OPEN": ("media_open", "media.read"),
}
MENUS = {  # Vencord nav id / BD ContextMenu name -> manifest menu target
    "message": "message", "user-context": "user", "user-profile-actions": "user_profile",
    "user-profile-overflow-menu": "user_profile", "channel-context": "channel", "thread-context": "thread",
    "gdm-context": "group_dm", "guild-context": "server", "guild-header-popout": "server_header",
    "image-context": "image", "expression-picker": "emoji", "textarea-context": "composer",
    "channel-attach": "attach", "stream-context": "stream", "dev-context": "role", "guild-settings-role-context": "role",
    "MessageContextMenu": "message", "UserContextMenu": "user", "GuildContextMenu": "server",
    "ChannelContextMenu": "channel", "message-actions": "message",
}
# (regex, feature, our API, capabilities, activation, needs-host or None)
HINTS = [
    (r"\bnative\.tsx?\b|VencordNative\.pluginHelpers|IS_DISCORD_DESKTOP|require\([\"'](fs|child_process|electron|path|os)[\"']\)",
     "native code (Node/Electron)", None, [], [], "native code: plugins never run native code; find a host call or drop it"),
    (r"\bfetch\(|BdApi\.Net\.fetch|require\([\"']request[\"']\)|\.Net\.fetch", "web request", "http.fetch (kit Host::ask)", ["network"], [], None),
    (r"\bRestAPI\.(get|post|put|patch|del)\b|\bHTTP\.(get|post)\b|APIRequest", "Discord REST call", "a host call per route (messages.*, discord.*, servers.*)", [], [], "Discord REST route: map each route to a host call, else needs host: <route>"),
    (r"\bDataStore\b|BdApi\.Data|BdApi\.(saveData|loadData)|BDFDB\.DataUtils", "keeps data", "storage.get/set (kit Host storage)", ["storage"], [], None),
    (r"showToast\(|Toasts\.show|BdApi\.UI\.showToast|BDFDB\.NotificationUtils\.toast", "toast", "ui.set_slot toast (kit toast builder)", [], [], None),
    (r"openModal\(|ModalRoot|showConfirmationModal|BdApi\.UI\.alert|openModalLazy", "modal/dialog", "ui.set_slot dialog", [], [], None),
    (r"Clipboard\.copy|copyWithToast|copyToClipboard|clipboard\.writeText|DiscordNative\.clipboard", "copy to clipboard", "clipboard.write (gesture)", ["clipboard.write"], [], None),
    (r"NavigationRouter\.transitionTo|transitionToGuild|jumpToMessage", "navigate / jump", "discord.open_room / messages.jump_to (gesture)", [], [], None),
    (r"\bsendMessage\(|MessageActions\.sendMessage|_sendMessage", "send a message", "messages.send (gesture; from events/timers also messages.send.background)", ["messages.send"], [], None),
    (r"\b(editMessage|deleteMessage)\(|MessageActions\.(editMessage|deleteMessage)", "edit/delete a message", "messages.edit / messages.delete", ["messages.send"], [], None),
    (r"insertTextIntoChatInputBox|INSERT_TEXT|ComponentDispatch\.dispatch", "write into the composer", "composer.insert / composer.set_draft (gesture)", [], [], None),
    (r"\b(UserStore|GuildMemberStore|UserProfileStore|PresenceStore)\b", "reads people", "people.get / people.member", ["people.read"], [], None),
    (r"\bRelationshipStore\b", "reads friends", "relationships (relationships.read) / people.get", ["relationships.read"], [], None),
    (r"\b(GuildStore|ChannelStore|PermissionStore|GuildRoleStore|GuildChannelStore)\b", "reads servers/channels/roles", "rooms.get / rooms.list / servers.details", ["servers.read"], [], None),
    (r"\b(SelectedChannelStore|SelectedGuildStore)\b", "the open conversation", "rooms.selected + event room_selected", ["servers.read"], ["event:room_selected"], None),
    (r"\bMessageStore\b|fetchMessages", "reads messages", "messages.get / messages.history", ["messages.read"], [], None),
    (r"\b(VoiceStateStore|MediaEngineStore|RTCConnectionStore)\b", "calls/voice", "voice.state / voice.settings + event voice_state", ["voice.read"], [], None),
    (r"\bSpotifyStore\b|SpotifyActions|spotify", "Spotify", "spotify.now / spotify.* + event spotify_state", ["spotify.control"], [], None),
    (r"\bReadStateStore\b|\back\(|markAsRead|bulkAck", "read states", "discord.mark_read", ["notifications.manage"], [], None),
    (r"showNotification\(|new Notification\(|BdApi\.UI\.showNotice", "OS notification", "notify.send", ["notifications"], [], None),
    (r"\b(setInterval|setTimeout)\(", "timer", "timers::after / timers::every (Plugin::timer)", [], [], None),
    (r"addEventListener\([\"']key(down|up)|KeyboardEvent|keybind", "keyboard shortcut", "manifest keybinds + Input::Keybind", ["keybinds"], [], None),
    (r"document\.(querySelector|getElement|createElement|body)|MutationObserver|\.classList\.", "DOM changes", "named parts (manifest ui/tweaks, ui.modify) or slots", [], [], "DOM: Yapfast has no DOM; use named parts / slots, else needs host: <part>"),
    (r"setStatus|updateLocalSettings|PresenceActions|\bstatus:\s*[\"'](dnd|idle|invisible)", "status/presence", "discord.set_status / set_custom_status", ["presence.write"], [], None),
    (r"downloadFile|saveFile|fileManager\.saveWithDialog|showSaveDialog", "save a file", "files.save (gesture)", ["files.save"], [], None),
    (r"window\.open\(|openUrl|shell\.openExternal", "open a link", "open.url (open.app, gesture)", ["open.app"], [], None),
    (r"UploadHandler|promptToUpload|uploadFiles|UploadManager", "uploads", "attachment_pre_upload hook (uploads.intercept) / messages.attach", [], [], None),
    (r"\bEmojiStore\b|StickersStore", "emoji/stickers", "picker (ui.picker_options) / media.get", [], [], None),
    (r"\bStreamerModeStore\b", "streamer mode", None, [], [], "needs host: streamer mode state"),
    (r"editHistory|\bdeleted:\s*true|\.deleted\s*=\s*true|MLMessage|deletedMessages", "keeps deleted/edited messages", "messages.retain (deleted rows stay) + decorate", ["messages.retain"], ["decorate"], None),
    (r"shouldHide|hideMessage|collapseDeleted|isBlocked\(|\bblocked\b.*message", "hides messages", "decorate hide (messages.filter)", ["messages.filter"], ["decorate"], None),
    (r"\bTypingActions\b|startTyping|TYPING_START_LOCAL", "typing indicator", "typing_pre_send hook", ["typing.intercept"], [], None),
    (r"\bgetCurrentUser\(\)", "own account", "account.me", [], [], None),
]
DEF_KEYS = {  # definePlugin keys -> (feature, our API, caps, activation, export, needs-host)
    "renderMessageAccessory": ("draws under a message", "decorate (kit Decorate) / message slot", ["messages.read"], ["decorate"], "decorate", None),
    "renderMessageDecoration": ("decorates a message's author line", "decorate annotation/marks, or identity.decorate", ["messages.read"], ["decorate"], "decorate", None),
    "renderMemberListDecorator": ("member list badge", "member.decorate (kit Badge)", ["people.read"], ["member.decorate"], "member_decorate", None),
    "userProfileBadge": ("profile badge", "profile.badges slot (event profile_open)", ["people.read"], ["event:profile_open"], None, None),
    "userProfileBadges": ("profile badges", "profile.badges slot (event profile_open)", ["people.read"], ["event:profile_open"], None, None),
    "messagePopoverButton": ("hover bar button", "message.actions slot (2 buttons)", [], ["startup"], None, None),
    "renderMessagePopoverButton": ("hover bar button", "message.actions slot (2 buttons)", [], ["startup"], None, None),
    "chatBarButton": ("composer button", "composer slot", [], ["startup"], None, None),
    "renderChatBarButton": ("composer button", "composer slot", [], ["startup"], None, None),
    "onBeforeMessageSend": ("changes outgoing messages", "message_pre_send hook", ["messages.intercept"], ["startup"], "hook:message_pre_send", None),
    "onBeforeMessageEdit": ("changes edits", "message_pre_edit hook", ["messages.intercept"], ["startup"], "hook:message_pre_edit", None),
    "onMessageClick": ("message click", "event message_click", ["messages.read"], ["event:message_click"], None, None),
    "toolboxActions": ("toolbox actions", "header_buttons / commands", [], ["menu"], None, None),
    "settingsAboutComponent": ("settings page component", "settings.page slot (widget)", [], ["startup"], None, None),
    "managedStyle": ("CSS", "theme tokens / named parts only (THEME RULE)", [], [], None, None),
}
BD_PATCH_HINTS = {  # BDFDB modulePatches / Patcher targets -> our surface
    "MessageButtons": "message.actions slot", "HeaderBar": "header_buttons", "HeaderBarContainer": "header_buttons",
    "ChannelTextAreaButtons": "composer slot", "ChannelTextAreaContainer": "composer slot",
    "MessageContent": "decorate", "Message": "decorate", "Messages": "decorate", "MessageHeader": "identity.decorate / decorate marks",
    "MessageUsername": "identity.decorate", "UserPopout": "profile.section / profile.badges", "UserPopoutAvatar": "profile.badges",
    "UserProfile": "profile.section", "MemberListItem": "member.decorate", "MemberCard": "member.decorate",
    "GuildItem": "ui.mark_place (rail marks)", "Guild": "ui.mark_place", "ChannelItem": "rooms marks (needs host?)",
    "PrivateChannel": "ui.mark_place (friend/DM)", "Embed": "decorate hide_embeds / discord.unfurl",
    "MessageToolbar": "message.actions slot", "AccountDetails": "account.panel slot", "PanelButton": "voice.panel slot",
    "VoiceUser": "voice.person slot (needs host)", "RTCConnection": "voice.panel slot",
}


# ----------------------------------------------------------------------------------------------------------------
class Source:
    """One original, read."""

    def __init__(self, path):
        self.path = Path(path)
        self.files = []
        self.mod = None
        self.meta = {}
        self.settings = []     # converted settings
        self.features = []     # dicts: what, api, caps, act, needs, ref
        self.menus = []
        self.commands = []
        self.events = set()
        self.exports = set()
        self.css = []
        self.hosts = set()
        self.raw_settings = {}  # original key -> original def (plain)
        self.read()

    # -- locate
    def read(self):
        p = self.path
        if p.is_dir():
            files = sorted([*p.rglob("*.ts"), *p.rglob("*.tsx"), *p.rglob("*.js"), *p.rglob("*.css")])
            self.dir = p
        else:
            self.dir = p.parent
            if p.name.endswith(".plugin.js") or p.suffix == ".js" and "/src/plugins" not in str(p) and "equicordplugins" not in str(p):
                files = [p]
            else:
                files = sorted([*p.parent.rglob("*.ts"), *p.parent.rglob("*.tsx"), *p.parent.rglob("*.css")])
        self.files = [f for f in files if f.is_file()]
        main = p if p.is_file() else next((f for f in self.files if f.stem == "index"), self.files[0] if self.files else None)
        if main is None:
            raise SystemExit(f"portkit_reader: nothing to read at {p}")
        self.main = main
        s = str(main)
        if main.name.endswith(".plugin.js") or ("/BetterDiscord/" in s or "/bd/" in s):
            self.mod = "BetterDiscord"
            self.read_bd()
        else:
            self.mod = "Equicord" if "Equicord" in s else "Vencord"
            self.read_vencord()
        self.scan_hints()

    def rel(self, f, line):
        try:
            r = f.relative_to(SRC)
        except ValueError:
            r = f
        return f"{r}:{line}"

    def feat(self, what, api, caps=(), act=(), needs=None, ref="", export=None):
        self.features.append({"what": what, "api": api, "caps": list(caps), "act": list(act), "needs": needs, "ref": ref})
        if export:
            self.exports.add(export)

    # -- Vencord / Equicord
    def read_vencord(self):
        readers = {f: Reader(f.read_text(errors="replace")) for f in self.files if f.suffix in (".ts", ".tsx", ".js")}
        self.readers = readers
        plugin, pf, pline = None, self.main, 1
        for f, r in readers.items():
            for args, line in r.calls("definePlugin"):
                if args and isinstance(args[0], dict) and "name" in args[0]:
                    plugin, pf, pline = args[0], f, line
                    break
            if plugin:
                break
        if plugin is None:
            raise SystemExit(f"portkit_reader: no definePlugin({{...}}) in {self.dir}")
        self.def_file = pf
        name = plugin.get("name")
        self.meta = {
            "name": name if isinstance(name, str) else text_of(name) or self.dir.name,
            "description": text_of(plugin.get("description")),
            "authors": self.authors(plugin.get("authors")),
            "tags": [t for t in (plain(plugin.get("tags")) or []) if isinstance(t, str)],
            "line": pline,
        }
        # settings: definePluginSettings anywhere in the folder (first object with OptionType defs), legacy options
        defs, checks, sf, sline = None, {}, None, 0
        for f, r in readers.items():
            for args, line in r.calls("definePluginSettings"):
                if args and isinstance(args[0], dict):
                    defs, sf, sline = args[0], f, line
                    if len(args) > 1 and isinstance(args[1], dict):
                        checks = args[1]
                    break
            if defs:
                break
        if defs is None and isinstance(plugin.get("options"), dict):
            defs, sf, sline = plugin["options"], pf, pline
        if defs:
            self.vencord_settings(defs, checks, sf, readers[sf])
        # definePlugin's own keys
        for key, val in plugin.items():
            if key in DEF_KEYS:
                what, api, caps, act, export, needs = DEF_KEYS[key]
                line = val.line if isinstance(val, Raw) else pline
                if key == "managedStyle":
                    self.css.append(self.rel(pf, line))
                self.feat(what, api, caps, act, needs, self.rel(pf, line), export)
        for i, patch in enumerate(plugin.get("patches") or []):
            if not isinstance(patch, dict):
                continue
            find = patch.get("find")
            find = find if isinstance(find, str) else (find.text if isinstance(find, Raw) else "?")
            reps = patch.get("replacement")
            reps = reps if isinstance(reps, list) else [reps]
            what = []
            for rp in reps:
                if isinstance(rp, dict):
                    m = rp.get("match")
                    what.append(m.text[:70] if isinstance(m, Raw) else str(m)[:70])
            pred = patch.get("predicate")
            hint = guess_patch(find + " " + " ".join(what))
            self.feat(f"patch #{i + 1}: find {clip(find, 60)!r}" + (f" ({len(reps)} replacement{'s' if len(reps) > 1 else ''})" if reps else "")
                      + (" [behind a setting]" if pred else ""),
                      hint, [], [], None if hint else "needs host: TODO (say which surface this patch changes)", self.rel(pf, patch.get("__line__", pline)))
        cmds = plugin.get("commands")
        if isinstance(cmds, list):
            for c in cmds:
                if isinstance(c, dict):
                    self.command(c, pf)
        cm = plugin.get("contextMenus")
        if isinstance(cm, dict):
            for nav, fn in cm.items():
                if nav == "__line__":
                    continue
                self.menu(nav.strip("\"'"), fn, pf)
        flux = plugin.get("flux")
        if isinstance(flux, dict):
            for action, fn in flux.items():
                if action == "__line__":
                    continue
                self.flux(action, fn.line if isinstance(fn, Raw) else flux.get("__line__", pline), pf)
        for f, r in readers.items():  # API-style registrations in start()
            txt = r.s
            for m in re.finditer(r"addContextMenuPatch\(\s*\[?\s*[\"']([\w-]+)[\"']", txt):
                self.menu(m.group(1), None, f, r.line(m.start()))
            for m in re.finditer(r"FluxDispatcher\.subscribe\(\s*[\"'](\w+)[\"']", txt):
                self.flux(m.group(1), r.line(m.start()), f)
            for rx, key in ((r"addMessagePreSendListener", "onBeforeMessageSend"), (r"addMessagePreEditListener", "onBeforeMessageEdit"),
                            (r"addMessageAccessory", "renderMessageAccessory"), (r"addMemberListDecorator", "renderMemberListDecorator"),
                            (r"addMessageDecoration", "renderMessageDecoration"), (r"addBadge\(", "userProfileBadge"),
                            (r"addMessagePopoverButton|addButton\(", "messagePopoverButton"), (r"addChatBarButton", "chatBarButton"),
                            (r"addMessageClickListener", "onMessageClick")):
                for m in re.finditer(rx, txt):
                    what, api, caps, act, export, needs = DEF_KEYS[key]
                    self.feat(what, api, caps, act, needs, self.rel(f, r.line(m.start())), export)
        for f in self.files:
            if f.suffix == ".css" and f.name not in [Path(c.split(":")[0]).name for c in self.css]:
                self.css.append(self.rel(f, 1))

    def authors(self, v):
        out = []
        for a in (v if isinstance(v, list) else []):
            t = a.text if isinstance(a, Raw) else (a.get("name") if isinstance(a, dict) else str(a))
            m = re.match(r"(Equicord)?Devs\.(\w+)", t or "")
            out.append(dev_name(m.group(1) or "", m.group(2)) if m else (t or "?"))
        return out

    def command(self, c, f):
        name = c.get("name")
        name = name if isinstance(name, str) else text_of(name)
        if not name:
            return
        opts = []
        for o in (c.get("options") or []) if isinstance(c.get("options"), list) else []:
            if not isinstance(o, dict):
                continue
            t = o.get("type").text if isinstance(o.get("type"), Raw) else str(o.get("type"))
            kind = next((v for k, v in (("STRING", "string"), ("INTEGER", "integer"), ("NUMBER", "number"), ("BOOLEAN", "bool"),
                                        ("USER", "person"), ("CHANNEL", "channel"), ("ROLE", "string"), ("MENTIONABLE", "person"),
                                        ("ATTACHMENT", None), ("SUB_COMMAND", None)) if k in t), "string")
            oname = o.get("name") if isinstance(o.get("name"), str) else "option"
            if kind is None:
                self.feat(f"command /{name} option {oname} ({t})", None, [], [], f"needs host: command option type {t.split('.')[-1].lower()}", self.rel(f, o.get("__line__", 0)))
                continue
            entry = {"name": snake(oname)[:32], "type": kind}
            d = text_of(o.get("description"))
            if d:
                entry["description"] = clip(d, 100)
            if o.get("required") is True:
                entry["required"] = True
            ch = o.get("choices")
            if isinstance(ch, list) and ch:
                entry["type"] = "choice"
                entry["choices"] = [str(plain(x).get("value") if isinstance(x, dict) else x) for x in ch][:25]
            opts.append(entry)
        desc = text_of(c.get("description")) or f"{name} (from the original)"
        cmd = {"name": snake(name)[:32].replace("_", "-"), "description": clip(desc, 100)}
        if opts:
            cmd["options"] = opts
        self.commands.append(cmd)
        self.feat(f"command /{name}", f"manifest commands + Plugin::command ({cmd['name']})", [], ["command"], None, self.rel(f, c.get("__line__", 0)))

    def menu(self, nav, fn, f, line=None):
        target = MENUS.get(nav)
        line = line or (fn.line if isinstance(fn, Raw) else 0)
        body = fn.text if isinstance(fn, Raw) else ""
        if re.fullmatch(r"[\w$]+", body):  # a named callback: its definition
            for f2, r2 in getattr(self, "readers", {}).items():
                m = re.search(rf"(?:const|let|var|function)\s+{re.escape(body)}\b", r2.s)
                if m:
                    body = r2.s[m.start(): m.start() + 6000]
                    line = r2.line(m.start())
                    f = f2
                    break
        labels = re.findall(r"label[=:]\s*[{]?\s*[\"']([^\"']{2,64})[\"']", body)
        ids = re.findall(r"\bid[=:]\s*[{]?\s*[\"']([\w-]{2,64})[\"']", body)
        if target is None:
            self.feat(f"context menu {nav!r}", None, [], [], f"needs host: menu target for {nav!r}", self.rel(f, line))
            return
        rows = list(zip(ids, labels)) or [(f"{snake(nav)}_action", labels[0] if labels else f"TODO label ({nav})")]
        for rid, label in rows[:4]:
            action = re.sub(r"[^A-Za-z0-9_.-]", "-", rid.removeprefix("vc-"))[:64]
            if any(m["target"] == target and m["action"] == action for m in self.menus):
                continue
            self.menus.append({"target": target, "label": clip(label, 64), "action": action})
        self.feat(f"context menu {nav!r}: {', '.join(l for _, l in rows[:4])}", f"manifest menus target {target} + Input::Menu", [], ["menu"], None, self.rel(f, line))

    def flux(self, action, line, f):
        ev = EVENTS.get(action)
        if ev:
            self.events.add(ev[0])
            self.feat(f"flux {action}", f"event:{ev[0]}", [ev[1]] if ev[1] else [], [f"event:{ev[0]}"], None, self.rel(f, line))
        else:
            self.feat(f"flux {action}", None, [], [], f"needs host: event for Discord's {action}", self.rel(f, line))

    def vencord_settings(self, defs, checks, f, r):
        order = [k for k in defs if k != "__line__"]
        for key in order:
            d = defs[key]
            if not isinstance(d, dict):
                continue
            self.raw_settings[key] = plain(d)
            t = d.get("type").text if isinstance(d.get("type"), Raw) else str(d.get("type"))
            t = t.split(".")[-1]
            desc = text_of(d.get("description"))
            disp = text_of(d.get("displayName")) or text_of(d.get("name"))
            s = {"orig": key, "line": d.get("__line__"), "file": self.rel(f, d.get("__line__")), "mod": self.mod}
            label = disp or (desc if desc and len(desc) <= 64 else humanize(key))
            s["label"] = label
            if desc and desc != label:
                s["description"] = desc
            hid = d.get("hidden")
            if hid is True:
                s["hidden"] = True
            if d.get("restartNeeded"):
                s["note"] = "restartNeeded in the original (ours applies at once: settings.on_change)"
            dflt = d.get("default")
            if t == "BOOLEAN":
                s.update(type="bool", default=bool(dflt) if isinstance(dflt, bool) else False)
            elif t in ("STRING", "BIGINT"):
                s["type"] = "text" if d.get("multiline") is True else "string"
                s["default"] = dflt if isinstance(dflt, str) else ("" if dflt is None else str(dflt) if not isinstance(dflt, Raw) else "")
                ph = text_of(d.get("placeholder"))
                if ph:
                    s["placeholder"] = clip(ph, 128)
                if t == "BIGINT":
                    s["pattern"], s["pattern_message"] = r"\d{0,20}", "A Discord id (digits)."
                if re.search(r"\b(ids?|user ids?|channel ids?|server ids?|guild ids?)\b", desc, re.I) and re.search(r"comma|separated|list", desc, re.I):
                    s["todo"] = "a list of ids: make it a picker (person/channel/server with multiple) per owner rule 56"
                if isinstance(dflt, Raw):
                    s["todo"] = f"default is an expression: {clip(dflt.text, 60)}"
            elif t in ("NUMBER", "INTEGER"):
                s["type"] = "integer" if t == "INTEGER" or isinstance(dflt, int) else "number"
                s["default"] = dflt if isinstance(dflt, (int, float)) and not isinstance(dflt, bool) else 0
            elif t == "SELECT":
                opts = d.get("options")
                if isinstance(opts, list) and opts:
                    o2, chosen = [], None
                    for o in opts:
                        if not isinstance(o, dict):
                            continue
                        val = o.get("value")
                        val = val if isinstance(val, (str, int, float, bool)) else (val.text if isinstance(val, Raw) else str(val))
                        o2.append({"value": str(val).lower() if isinstance(val, bool) else str(val), "label": clip(text_of(o.get("label")) or str(val), 64), "_orig": val})
                        if o.get("default") is True:
                            chosen = o2[-1]["value"]
                    s["type"] = "select"
                    s["options"] = o2
                    s["default"] = chosen if chosen is not None else (str(dflt) if dflt is not None and not isinstance(dflt, Raw) else o2[0]["value"] if o2 else "")
                else:
                    s.update(type="string", default="", todo=f"select options come from code: {clip(opts.text if isinstance(opts, Raw) else '?', 60)}")
            elif t == "SLIDER":
                marks = d.get("markers")
                mk = [x for x in marks if isinstance(x, (int, float))] if isinstance(marks, list) else []
                if isinstance(marks, Raw):
                    m = re.search(r"makeRange\(\s*(-?[\d.]+)\s*,\s*(-?[\d.]+)\s*(?:,\s*(-?[\d.]+))?", marks.text)
                    if m:
                        lo, hi, st = float(m.group(1)), float(m.group(2)), float(m.group(3) or 1)
                        mk = [lo, hi]
                        s["step"] = st
                lo, hi = (min(mk), max(mk)) if mk else (0, 100)
                s.update(type="slider", min=lo, max=hi)
                if d.get("stickToMarkers") is not False and len(mk) > 2:
                    steps = sorted({round(b - a, 6) for a, b in zip(sorted(mk), sorted(mk)[1:])})
                    if len(steps) == 1:
                        s["step"] = steps[0]
                    else:
                        s["todo"] = f"markers {mk} are uneven: pick a step or make it a select"
                s["default"] = dflt if isinstance(dflt, (int, float)) and not isinstance(dflt, bool) else lo
            elif t == "COMPONENT":
                s.update(type="widget", todo="a COMPONENT in the original: draw it (settings.page or a widget setting)")
                s.pop("default", None)
            elif t == "CUSTOM":
                s.update(type="string", hidden=True, default="", todo="CUSTOM (any JSON the plugin keeps): use storage or a list setting")
            else:
                s.update(type="string", default="", todo=f"unknown OptionType {t}")
            # checks: hidden()/disabled() -> when
            chk = checks.get(key) if isinstance(checks, dict) else None
            for kind, field in (("show", "hidden"), ("enable", "disabled")):
                fn = chk.get(field) if isinstance(chk, dict) else None
                fn = fn or d.get(field) if not isinstance(d.get(field), bool) else fn
                if isinstance(fn, Raw):
                    w = when_from(fn.text, kind)
                    if w:
                        s.setdefault("when_orig", {})[kind] = w
                    else:
                        s.setdefault("todo", f"{field}() in the original: {clip(fn.text, 70)}")
            self.settings.append(s)

    # -- BetterDiscord
    def read_bd(self):
        txt = self.main.read_text(errors="replace")
        r = Reader(txt)
        self.readers = {self.main: r}
        self.def_file = self.main
        m = re.match(r"\s*/\*\*(.*?)\*/", txt, re.S)
        meta = {}
        if m:
            for mm in re.finditer(r"@(\w+)\s+([^\n]*)", m.group(1)):
                meta[mm.group(1)] = mm.group(2).strip()
        self.meta = {"name": meta.get("name", self.main.name.split(".")[0]), "description": meta.get("description", ""),
                     "authors": [a.strip() for a in meta.get("author", "?").split(",")], "tags": [], "line": 1,
                     "source": meta.get("source") or meta.get("website") or "", "version": meta.get("version", ""),
                     "license": meta.get("license", "")}
        # BDFDB defaults {group: {key: {value, description, options}}}
        got = False
        for name, val, line in r.assigned(r"defaults"):
            if isinstance(val, dict) and any(isinstance(g, dict) for k, g in val.items() if k != "__line__"):
                self.bdfdb_settings(val, line)
                got = True
                break
        # BdApi.UI.buildSettingsPanel / ZLibrary defaultConfig: arrays of {type, id, name, note, value}
        if not got:
            best = None
            for k, v in enumerate(r.t):
                if v[0] == "p" and v[1] == "[":
                    arr, _ = r.value(k)
                    if isinstance(arr, list) and arr and all(isinstance(x, dict) for x in arr) and \
                            sum(1 for x in arr if isinstance(x.get("type"), str) and ("id" in x)) >= max(1, len(arr) // 2):
                        if best is None or len(json.dumps(plain(arr))) > len(json.dumps(plain(best[0]))):
                            best = (arr, r.line(v[2]))
            if best:
                self.bd_panel(best[0], None)
                got = True
        if not got:  # plain default objects
            for name, val, line in r.assigned(r"(?i)default(s|Settings|Config|_settings|_config)\w*|DEFAULTS?|settings"):
                if isinstance(val, dict) and val and all(isinstance(x, (bool, int, float, str)) for k, x in val.items() if k != "__line__"):
                    for k, x in val.items():
                        if k == "__line__":
                            continue
                        self.raw_settings[k] = x
                        self.settings.append(self.bd_one(k, x, humanize(k), "", None, line))
                    break
        # surfaces
        for mm in re.finditer(r"(?:ContextMenu\.patch|patchContextMenu)\(\s*[\"']([\w-]+)[\"']", txt):
            self.menu(mm.group(1), None, self.main, r.line(mm.start()))
        for mm in re.finditer(r"\bon(Message|User|Guild|Channel|Native)ContextMenu\s*\(", txt):
            nav = {"Message": "message", "User": "user-context", "Guild": "guild-context", "Channel": "channel-context", "Native": "image-context"}[mm.group(1)]
            seg = txt[mm.end(): mm.end() + 4000]
            lab = re.findall(r"label:\s*[\"']([^\"']{2,64})[\"']", seg)[:2]
            self.menu(nav, Raw("label: " + " ".join(f'"{x}"' for x in lab), r.line(mm.start())), self.main, r.line(mm.start()))
        for name, val, line in r.assigned(r"modulePatches"):
            if isinstance(val, dict):
                for when, mods in val.items():
                    for mod in (mods if isinstance(mods, list) else []):
                        if isinstance(mod, str):
                            hint = BD_PATCH_HINTS.get(mod)
                            self.feat(f"patches {mod} ({when})", hint, [], [], None if hint else f"needs host: TODO (what {mod} changes)", self.rel(self.main, line))
        for mm in re.finditer(r"Patcher\.(after|before|instead)\(\s*[^,]*,\s*([^,]+),\s*[\"'](\w+)[\"']", txt):
            hint = guess_patch(mm.group(2) + " " + mm.group(3))
            self.feat(f"Patcher.{mm.group(1)} {clip(mm.group(2), 40)}.{mm.group(3)}", hint, [], [], None if hint else "needs host: TODO", self.rel(self.main, r.line(mm.start())))
        for mm in re.finditer(r"\b(onSwitch|observer|onMessageUpdate|processMessages)\b", txt):
            pass
        for mm in re.finditer(r"Dispatcher\.subscribe\(\s*[\"'](\w+)[\"']|FluxUtils\.\w+\([^)]*[\"']([A-Z_]{6,})[\"']", txt):
            self.flux(mm.group(1) or mm.group(2), r.line(mm.start()), self.main)
        if re.search(r"this\.css\s*=|BdApi\.(DOM\.addStyle|injectCSS)|DOM\.addStyle|BdApi\.injectCSS", txt):
            self.css.append(self.rel(self.main, r.line(re.search(r"this\.css\s*=|addStyle|injectCSS", txt).start())))

    def bd_one(self, key, value, label, desc, opts, line):
        s = {"orig": key, "line": line, "file": self.rel(self.main, line), "mod": "BetterDiscord", "label": label}
        if desc and desc != label:
            s["description"] = desc
        if isinstance(opts, list) and opts:
            o2 = [{"value": str(plain(o).get("value") if isinstance(o, dict) else o), "label": clip(text_of(o.get("label")) if isinstance(o, dict) else str(o), 64)} for o in opts]
            s.update(type="select", options=o2, default=str(value) if value is not None else o2[0]["value"])
        elif isinstance(value, bool):
            s.update(type="bool", default=value)
        elif isinstance(value, int):
            s.update(type="integer", default=value)
        elif isinstance(value, float):
            s.update(type="number", default=value)
        elif isinstance(value, str):
            s.update(type="string", default=value)
        elif isinstance(value, list):
            rows = [plain(x) for x in value]
            if rows and all(isinstance(x, dict) for x in rows):
                keys = [k for k in rows[0] if isinstance(rows[0][k], (str, int, float, bool))][:8]
                fields = [{"key": snake(k), "type": "bool" if isinstance(rows[0][k], bool) else "integer" if isinstance(rows[0][k], int) else "number" if isinstance(rows[0][k], float) else "string", "label": humanize(k)} for k in keys]
                s.update(type="list", fields=fields, default=[{snake(k): r.get(k) for k in keys} for r in rows][:64], max_rows=64)
            elif all(isinstance(x, (str, int, float)) for x in rows):
                s.update(type="list", fields=[{"key": "value", "type": "string", "label": "Value"}], default=[{"value": str(x)} for x in rows][:64], max_rows=64)
                s["todo"] = "a list of plain values: name the field (and if these are ids, make it a picker)"
            else:
                s.update(type="string", hidden=True, default="", todo="a list in the original: make it a list setting / picker")
        else:
            s.update(type="string", default="", todo=f"value from code: {clip(value.text if isinstance(value, Raw) else value, 60)}")
        return s

    def bdfdb_settings(self, groups, line):
        for g, items in groups.items():
            if g == "__line__" or not isinstance(items, dict):
                continue
            self.settings.append({"heading": True, "orig": g, "label": humanize(g), "mod": "BetterDiscord", "file": self.rel(self.main, items.get("__line__", line))})
            for k, d in items.items():
                if k == "__line__":
                    continue
                if not isinstance(d, dict):
                    self.raw_settings[f"{g}.{k}"] = plain(d)
                    self.settings.append(self.bd_one(f"{g}.{k}", d, humanize(k), "", None, items.get("__line__", line)))
                    continue
                self.raw_settings[f"{g}.{k}"] = plain(d)
                desc = text_of(d.get("description")) or text_of(d.get("name"))
                label = desc if desc and len(desc) <= 64 else humanize(k)
                s = self.bd_one(f"{g}.{k}", d.get("value"), label, desc if len(desc) > 64 else "", d.get("options") if isinstance(d.get("options"), list) else None, d.get("__line__", line))
                if isinstance(d.get("options"), Raw):
                    s["todo"] = f"options from code: {clip(d['options'].text, 50)}"
                if isinstance(d.get("value"), Raw):
                    s["todo"] = f"default from code: {clip(d['value'].text, 50)}"
                if isinstance(d.get("min"), (int, float)) and s["type"] in ("integer", "number"):
                    s["min"] = d["min"]
                if isinstance(d.get("max"), (int, float)) and s["type"] in ("integer", "number"):
                    s["max"] = d["max"]
                self.settings.append(s)
            # BD keeps it as settings.<group>.<key> (BDFDB: <group>.<key> in the config file)

    def bd_panel(self, arr, group):
        for d in arr:
            if not isinstance(d, dict):
                continue
            t = d.get("type")
            key = d.get("id") if isinstance(d.get("id"), str) else None
            name = text_of(d.get("name"))
            note = text_of(d.get("note"))
            line = d.get("__line__")
            if t == "category":
                self.settings.append({"heading": True, "orig": key or name, "label": name or humanize(key or "section"), "description": note, "mod": "BetterDiscord", "file": self.rel(self.main, line)})
                self.bd_panel(d.get("settings") or [], key)
                continue
            if not key:
                continue
            full = f"{group}.{key}" if group else key
            self.raw_settings[full] = plain(d)
            label = name or humanize(key)
            v = d.get("value")
            if t in ("switch", "checkbox"):
                s = self.bd_one(full, bool(v) if isinstance(v, bool) else False, label, note, None, line)
            elif t in ("dropdown", "radio", "select"):
                s = self.bd_one(full, v, label, note, d.get("options") if isinstance(d.get("options"), list) else [], line)
            elif t == "slider":
                s = self.bd_one(full, v if isinstance(v, (int, float)) else 0, label, note, None, line)
                lo, hi = d.get("min", 0), d.get("max", 100)
                s.update(type="slider", min=lo if isinstance(lo, (int, float)) else 0, max=hi if isinstance(hi, (int, float)) else 100)
                if isinstance(d.get("step"), (int, float)):
                    s["step"] = d["step"]
                if isinstance(d.get("markers"), list):
                    s["note"] = f"markers {plain(d['markers'])}"
            elif t in ("number",):
                s = self.bd_one(full, v if isinstance(v, (int, float)) else 0, label, note, None, line)
                for f in ("min", "max", "step"):
                    if isinstance(d.get(f), (int, float)):
                        s[f] = d[f]
            elif t in ("color",):
                s = self.bd_one(full, "", label, note, None, line)
                s.update(type="color")
                s.pop("default", None)
                if isinstance(v, str) and re.fullmatch(r"#[0-9a-fA-F]{3,8}", v):
                    s["default"] = v
            elif t in ("text", "textbox"):
                s = self.bd_one(full, v if isinstance(v, str) else "", label, note, None, line)
                if isinstance(d.get("placeholder"), str):
                    s["placeholder"] = d["placeholder"]
            elif t == "keybind":
                s = {"orig": full, "keybind": True, "label": label, "mod": "BetterDiscord", "file": self.rel(self.main, line)}
            elif t in ("fixed", "custom", "button", "file", "position"):
                s = {"orig": full, "type": "widget", "label": label, "mod": "BetterDiscord", "file": self.rel(self.main, line), "todo": f"BD {t} setting: draw it on the settings page"}
            else:
                s = self.bd_one(full, v, label, note, None, line)
                s.setdefault("todo", f"BD setting type {t!r}")
            self.settings.append(s)

    # -- usage hints over all files
    def scan_hints(self):
        for f in self.files:
            if f.suffix == ".css":
                continue
            txt = f.read_text(errors="replace")
            for marker in ("(([Plugin, BDFDB]) =>", "(([Plugin, Api]) =>", "([Plugin, Library]) =>"):
                at = txt.find(marker)
                if at > 0:  # the library loader before it (downloads BDFDB/ZLibrary with fs + fetch) is not the plugin
                    txt = "\n" * txt[:at].count("\n") + txt[at:]
                    break
            for rx, what, api, caps, act, needs in HINTS:
                m = re.search(rx, txt) or (re.search(rx, f.name) if "native" in rx else None)
                if m:
                    line = txt[: m.start()].count("\n") + 1 if m.re.pattern and m.string is txt else 1
                    self.feat(what, api, caps, act, needs, self.rel(f, line))
            for m in re.finditer(r"https://([a-z0-9.-]+\.[a-z]{2,})(/[^\s\"'`]*)?", txt):
                h = m.group(1)
                if not re.search(r"(discord\.com|discordapp|github\.com|githubusercontent|vencord|equicord|betterdiscord|paypal|patreon|mwittrien|ko-fi|youtube\.com/watch)", h):
                    ctx = txt[max(0, m.start() - 120): m.start()]
                    if re.search(r"fetch|request|Net\.|https?\.get|url\s*[:=]|endpoint|api", ctx, re.I):
                        self.hosts.add(h)


DEVS = None


def dev_name(prefix, key):
    global DEVS
    if DEVS is None:
        DEVS = {}
        for repo, var in (("Vencord", "Devs"), ("Equicord", "Devs"), ("Equicord", "EquicordDevs")):
            p = SRC / repo / "src/utils/constants.ts"
            if not p.exists():
                continue
            t = p.read_text(errors="replace")
            m = re.search(rf"export const {var}\s*=.*?Object\.freeze\(\{{(.*?)\n\}}\)", t, re.S)
            if m:
                for mm in re.finditer(r"\n\s{4}(\w+):\s*\{\s*name:\s*\"([^\"]+)\"", m.group(1)):
                    DEVS.setdefault((("Equicord" if var == "EquicordDevs" else ""), mm.group(1)), mm.group(2))
    return DEVS.get((prefix, key)) or DEVS.get(("", key)) or key


def guess_patch(text):
    t = text.lower()
    for words, api in (
        (("contextmenu", "menu"), "manifest menus"), (("typing",), "typing_pre_send hook (typing.intercept)"),
        (("blocked", "isblocked", "ignored"), "decorate hide (messages.filter)"), (("avatar",), "identity.decorate / ui.media_options"),
        (("username", "nickname", "displayname", "nick"), "identity.decorate"), (("badge",), "profile.badges / identity marks"),
        (("crown", "owner"), "identity.decorate marks"), (("timestamp", "moment"), "ui.time_options / decorate annotation"),
        (("embed",), "decorate hide_embeds / discord.unfurl"), (("attachment", "upload"), "attachment_pre_upload hook"),
        (("spoiler",), "messages.reveal_spoilers"), (("notification",), "notification_pre_show hook"),
        (("quickswitcher", "switcher"), "switcher_rank hook"), (("presence", "activity"), "activity_pre_publish hook"),
        (("voice", "rtc", "call"), "voice.* calls / voice.panel slot"), (("role", "colour", "color"), "identity.decorate (name colour)"),
        (("guild", "server"), "ui.mark_place / servers.details"), (("emoji", "sticker", "expression"), "ui.picker_options / expression_pick"),
        (("image", "media", "video"), "ui.media_options / media_open"), (("link", "url"), "link_open hook / decorate"),
    ):
        if any(w in t for w in words):
            return api + " (guess from the patch's find/match; confirm)"
    return None


def when_from(code, kind):
    """`this.store.x !== "a" && ...` / `return !settings.store.y` -> our when test (named by ORIGINAL key)."""
    tests = []
    for m in re.finditer(r"(?:this\.store|settings\.store|store)\.(\w+)\s*(===|!==|==|!=)\s*[\"']([^\"']*)[\"']", code):
        tests.append((m.group(1), m.group(2), m.group(3)))
    for m in re.finditer(r"(!?)\s*(?:this\.store|settings\.store)\.(\w+)\s*(?=[)&|;}]|$)", code):
        if not re.match(r"\s*(===|!==|==|!=)", code[m.end():]):
            tests.append((m.group(2), "bool", m.group(1) != "!"))
    if not tests:
        return None
    # hidden()/disabled() return true when NOT shown/enabled: invert
    if "&&" in code and all(op in ("!==", "!=") for _, op, _ in tests if op != "bool") and len({k for k, *_ in tests}) == 1:
        return {"setting": tests[0][0], "in": [v for _, _, v in tests]}
    k, op, v = tests[0]
    if op == "bool":
        return {"setting": k, "is": not v}
    if op in ("===", "=="):
        return {"setting": k, "not": v}
    return {"setting": k, "is": v}


# ----------------------------------------------------------------------------------------------------------------
# Built-in check

def resolve(arg):
    """a path, or a plugin name looked up in the clones under ORIGINALS_DIR -> [paths]"""
    p = Path(arg).expanduser()
    if p.exists():
        return [p]
    if (SRC / arg).exists():
        return [SRC / arg]
    key = re.sub(r"[^a-z0-9]", "", arg.lower())
    for d in [*SRC.glob("Vencord/src/plugins/*"), *SRC.glob("Equicord/src/equicordplugins/*"), *SRC.glob("Equicord/src/plugins/*")]:
        if re.sub(r"[^a-z0-9]", "", d.name.split(".")[0].lower()) == key:
            return [d]
    for f in SRC.glob("BetterDiscord/*.plugin.js"):
        if re.sub(r"[^a-z0-9]", "", f.name.split(".")[0].lower()) == key:
            return [f]
    raise SystemExit(f"portkit_reader: can't find {arg!r} (a path, or a name in the clones under ORIGINALS_DIR={SRC})")
