"""Configuration: ~/.config/piwnica-dashboard/config.toml, written on first start.

Everything defaults to "auto" and is detected at start-up; the file only exists so that
a user can override a guess. ``piwnica-dashboard detect`` prints what was detected.
"""
import copy
import os
import subprocess
import tomllib

DEFAULTS = {
    'display': {'monitor': 'auto', 'traces_on_other_monitors': True, 'tint': 0.45, 'fps': 30,
                'dashboard_in_games': True, 'bar_fx': True,
                'panels': ['pacman', 'updates', 'builds', 'proxmox', 'claude', 'nfs', 'luneta', 'now', 'forge']},
    'holdout': {'path': 'auto'},
    'network': {'interface': 'auto'},
    'gpu': {'backend': 'auto'},
    'temps': {'cpu_limit': 0, 'gpu_limit': 0, 'nvme_limit': 0},
    'infra': {'url': '', 'token': '', 'interval': 300},
    'pacman': {'enabled': True, 'pending_interval': 1800, 'aur': True},
    'nfs': {'enabled': True},
    'proxmox': {'enabled': True, 'host': '', 'token_file': '~/.config/piwnica-dashboard/proxmox.token',
                'fingerprint': '', 'node': 'auto', 'ssh_user': 'root'},
    'afterlife': {'enabled': True, 'base_url': 'https://ariku.pl', 'token_file': '~/.config/piwnica-dashboard/luneta.token'},
    'forge': {'enabled': True, 'comfyui': 'http://127.0.0.1:8188'},
    'anvil': {'enabled': True, 'sound': False, 'volume': 0.5, 'quiet_hours': [22, 8], 'interval': 60},
    'updates': {'enabled': True, 'show_ok': False, 'focus': 'security', 'interval': 300, 'status_enabled': True,
                'status_token_file': '~/.config/piwnica-dashboard/updater-status.token'},
    'claude': {'enabled': True, 'credentials': '~/.claude/.credentials.json', 'interval': 60,
               'antigravity': 'auto', 'proxy_host': 'auto', 'ssh_user': 'root', 'pool': 'auto',
               'codex_credentials': '~/.codex/auth.json', 'copilot': True,
               'opencode': True, 'opencode_models': []},
    'builds': {'enabled': True, 'forgejo_url': 'https://git.ariku.pl',
               'token_file': '~/.config/piwnica-dashboard/forgejo.token',
               'repos': ['afterlife', 'luneta', 'companion_app'],
               'interval': 30},
    'mascot': {'enabled': False, 'model': '', 'core': '', 'libs': '', 'rect': 'auto', 'fps': 24,
               'zoom': 1.0, 'eyes': 0.2, 'reach': 700, 'fade': 0.0, 'idle_skip': [],
               'acts': ['gesture', 'emote', 'dance', 'idle'], 'act_every': [20, 60], 'act_skip': [],
               'act_catalog': '', 'act_log': False, 'holdout_hide': [], 'under_panels': False, 'bubble': 'auto',
               'talk_box': 'auto', 'in_games': False},
    'wise_one': {'enabled': False, 't3_home': '~/.t3', 't3': 't3', 't3_interval': 30,
                 't3_ask': ['question', 'plan', 'failed', 'finished'],
                 'vikunja_url': '', 'token_file': '~/.config/piwnica-dashboard/vikunja.token', 'vikunja_interval': 300,
                 'due_days': 2, 'overdue_max_days': 30, 'repos_dir': '~/Projects', 'repos': {}, 'skip_repos': [],
                 'candidates': 5,
                 'claude': 'claude', 'agy': 'auto', 'triage_model': 'claude-sonnet-5-6', 'triage_daily': 10,
                 'slots': ['teraz', '20:00', 'jutro 9:00'], 'models': {}, 'limit_gate': 90, 'late_minutes': 20,
                 'quiet_hours': [23, 8], 'in_games': False, 'in_media': False, 'morning': 9, 'ask_every': 90, 'ask_timeout_min': 10,
                 'queue_wait_min': 20,
                 'propose_every_h': 3, 'skip_task_h': 24, 'context': True,
                 'rhythm': True, 'rhythm_morning': [8, 12], 'rhythm_evening': [20, 23],
                 'talk': True, 'persona_file': '', 'talk_model': 'claude-sonnet-5-6', 'talk_fallback': 'claude-haiku-5-5',
                 'talk_effort': 'low', 'talk_timeout': 90, 'talk_tools': [], 'talk_history': 8, 'talk_show_min': 3,
                 'talk_daily': 200,
                 'talk_actions': ['remind', 'task', 'task_close', 'thread', 'thread_reply', 'light', 'genesis_note',
                                  'find_phone', 'build_rerun', 'game_restart'],
                 'auto_actions': ['light', 'remind', 'task', 'genesis_note', 'find_phone'],
                 'find_phone_command': [],
                 'task_project': 'Inbox',
                 'forgejo_url': '', 'forgejo_token_file': '',
                 'genesis': 'genesis', 'stt': True, 'stt_model': 'medium', 'stt_idle_min': 10, 'stt_threads': 8,
                 'stt_python': '', 'stt_models_dir': '',
                 'mic': False, 'mic_key': '<Super>q', 'mic_source': '', 'mic_silence': 4, 'moods': {},
                 'ha_url': '', 'ha_token_file': '~/.config/piwnica-dashboard/home-assistant.token',
                 'voice': False, 'voice_url': '', 'voice_command': [], 'voice_guard': [], 'voice_model': 'tts', 'voice_name': '',
                 'voice_volume': 0.8, 'voice_rate': 24000,
                 'voice_asks': True, 'voice_player': [], 'voice_player_wake': [], 'voice_idle_min': 10,
                 'phone_listen': '', 'phone_token_file': '~/.config/piwnica-dashboard/phone.token',
                 'phone_station_token_file': '~/.config/piwnica-dashboard/station.token', 'phone_model': '',
                 'phone_models': [],
                 'link_url': '', 'link_token_file': '~/.config/piwnica-dashboard/luneta.token', 'link_timeout': 4},
}

TEMPLATE = """\
# PiwnicaStyleDashboard -- every value can stay "auto" (detected at start-up).
# `piwnica-dashboard detect` shows what was detected on this machine.

[display]
# Monitor for the dashboard: "auto" = first portrait monitor, else the primary one;
# or a connector name as reported by xrandr, e.g. "DP-1".
monitor = "auto"
# Animated PCB traces (without panels) on the other monitors too.
traces_on_other_monitors = true
# Darkening of the wallpaper under the traces, 0..1.
tint = 0.45
fps = 30
# While a game runs (or a fullscreen window has focus) the traces on the other monitors
# switch off; the dashboard monitor keeps running -- set to false to switch it off too.
dashboard_in_games = true
# CRT look on the bars (df -h, sensors): scanlines and a scanning beam sweeping along them.
bar_fx = true
# Extra panels, most wanted first; each goes into the free space left by the ones before it and is
# skipped when nothing fits (sysmon, df -h and sensors always come first).
panels = ["pacman", "updates", "builds", "proxmox", "claude", "nfs", "luneta", "now", "forge"]

[holdout]
# Mask that keeps the animation and the panels off a character on the wallpaper:
# a PNG of the monitor's exact size, alpha > 0 where the character is.
# "auto" = holdout-<W>x<H>.png next to the monitor's XFCE wallpaper;
# a directory = holdout-<W>x<H>.png inside it; a file; or "" for none.
path = "auto"

# Hand-placed panels for one monitor size, [x, y, width, height] in pixels; the rest are placed
# automatically. A spot that touches the character, leaves the screen or overlaps another panel is
# ignored (the log says so), so a new wallpaper never ends up covered.
# [layout."1200x1920"]
# sysmon = [20, 20, 1160, 290]
# now = [380, 330, 380, 200]

[network]
# "auto" = the interface with the default route.
interface = "auto"

[gpu]
# "auto", "intel", "amd" or "nvidia".
backend = "auto"

[temps]
# Temperature limits in C, 0 = automatic (hardware-reported or vendor spec).
# AMD CPUs do not report TjMax: 90 C is assumed -- check "Max. Operating Temperature"
# on your CPU's product page and set cpu_limit if it differs.
cpu_limit = 0
gpu_limit = 0
nvme_limit = 0

[infra]
# Optional: a JSON endpoint listing what needs attention in your homelab (see README).
# Empty url = off. The token is sent as "Authorization: Bearer <token>" -- keep this
# file private (chmod 600) if you set it.
url = ""
token = ""
interval = 300

[pacman]
# Panel with the progress of a running pacman / yay update (download, install, hooks, AUR builds
# with time estimates) and, between updates, the last -Syu, pending updates, reboot needed, .pacnew.
enabled = true
# Seconds between checks for pending updates (checkupdates from pacman-contrib, `yay -Qua`
# when aur = true); they use the network. 0 = never.
pending_interval = 1800
aur = true

[nfs]
# Every nfs share from /etc/fstab: usage, traffic, and whether the server answers.
enabled = true

[proxmox]
# Proxmox VE host: load, guests (and which are down), storages, NFS shares, physical disks and backup job;
# the stream line shows whether this PC is sending RTMP. For example: host = "192.168.1.100", node = "ariku".
# Needs a read-only API token, e.g. on the PVE host:
#   pveum user add dash@pve; pveum acl modify / --users dash@pve --roles PVEAuditor
#   pveum user token add dash@pve dashboard --privsep 0
# then put "dash@pve!dashboard=<secret>" into token_file (chmod 600), and the certificate's
# fingerprint (openssl s_client -connect HOST:8006 | openssl x509 -noout -fingerprint -sha256).
# Disk SMART and guest package/Docker inventory require SSH access (default root) to the PVE node.
# The scan runs read-only every 30 min using pct and QEMU Guest Agent; it installs nothing.
enabled = true
host = ""
token_file = "~/.config/piwnica-dashboard/proxmox.token"
fingerprint = ""
node = "auto"
ssh_user = "root"

[afterlife]
# Luneta: game resets, dailies, events and the recording analysis, read from the local Luneta agent.
# With a device token from ariku.pl/luneta in token_file the states refresh from the server and
# the "co teraz" panel (companion /api/companion/now) works.
enabled = true
base_url = "https://ariku.pl"
token_file = "~/.config/piwnica-dashboard/luneta.token"

[forge]
# Kuźnia on this PC: ComfyUI queue and the gpu-softstart clock cap.
enabled = true
comfyui = "http://127.0.0.1:8188"

[updates]
# What in the homelab needs an update or an intervention (Proxmox, LXC/VM, Docker, services, router,
# PCs, IoT), as judged by the ariku.pl inventory; uses the Luneta device token from [afterlife].
enabled = true
# false = only what needs attention, true = also everything that is ok.
# Picked up while the dashboard runs, no restart needed.
show_ok = false
# "security" = what an attacker could use: security updates, known-vulnerable versions, outages, the
# Proxmox host, the router, network services and community-scripts apps; routine updates (IoT firmware,
# game-server images, HA add-ons, plain package updates in guests) are only counted.
# "all" = every item. Also picked up without a restart.
focus = "security"
# Seconds between refreshes.
interval = 300
# Status of the ariku.pl Proxmox/LXC updater on top of the panel (running / ok / failed, stage, which host or
# LXC failed, the last log lines). Read-only, with its own service token -- SYSTEM_UPDATER_STATUS_TOKEN from
# OpenBao kv/afterlife/prod, saved to this file (chmod 600); not the Luneta token. Refreshes every 15 s while an
# update runs. Installing is done in the ariku.pl panel (SYSTEM -> Updater), never from here.
status_enabled = true
status_token_file = "~/.config/piwnica-dashboard/updater-status.token"

[builds]
# Forgejo CI builds (git.ariku.pl): monitor long-running builds (afterlife, luneta, companion_app).
# Needs a personal access token from git.ariku.pl (Settings → Applications → Generate Token)
# in token_file (chmod 600).
enabled = true
forgejo_url = "https://git.ariku.pl"
token_file = "~/.config/piwnica-dashboard/forgejo.token"
repos = ["afterlife", "luneta", "companion_app"]
interval = 30

[claude]
# AI plan limits: Claude Code's 5h session, the shared week, the scoped per-model weeks and extra usage,
# plus the local Antigravity CLI (the same `agy` login T3 Code uses) with a group per account, so it is clear
# which account still has quota. antigravity "auto" finds ~/.local/bin/agy or ~/.gemini/bin/agy ("" turns it
# off); proxy_host adds the 228/228-2 CLIProxyAPI accounts ("auto" reads the host from ARIKU_GEMINI_URL in
# ~/.claude/settings.json; "" turns them off). Also ChatGPT / Codex and GitHub Copilot.
# Reads Claude Code's OAuth token from `credentials` (read-only, never refreshed here) and asks
# api.anthropic.com/api/oauth/usage -- an undocumented endpoint, the panel says so when it changes.
enabled = true
credentials = "~/.claude/.credentials.json"
# Local Antigravity CLI (`agy usage --json`): "auto", a path, or "".
antigravity = "auto"
codex_credentials = "~/.codex/auth.json"
# GitHub Copilot monthly quotas, with the GitHub CLI's login (`gh auth token`); false turns them off.
copilot = true
# OpenCode free models: availability, context limits and recently deprecated models (from `opencode models` + models.dev).
opencode = true
opencode_models = []
proxy_host = "auto"
ssh_user = "root"
pool = "auto"
# Seconds between refreshes.
interval = 60

[mascot]
# A Live2D character on the dashboard monitor whose head and eyes follow the mouse cursor
# (a transparent WebKit window under the other windows; needs webkit2gtk-4.1). Nothing of the
# model ships with this program: point at your own files.
#   model = the .model3.json; core = live2dcubismcore.min.js (Cubism SDK for Web, Live2D licence);
#   libs = a directory with pixi.min.js (pixi.js 6) and cubism4.min.js (pixi-live2d-display 0.4).
# Hidden while a game or a fullscreen window runs (in_games = true keeps her on the dashboard
# monitor during a game; Wise One's questions still wait). `piwnica-dashboard mascot-holdout <png>`
# writes the character's outline as a holdout mask, so the traces and the panels keep off it.
enabled = false
in_games = false
model = ""
core = ""
libs = ""
# [x, y, width, height] on the monitor, or "auto" = bottom centre, half the monitor wide.
rect = "auto"
# 24 fps costs ~7% of one core here (30: ~9%, 20: ~5%).
fps = 24
# Model size in the box (1 = fits it) and where its eyes are, as a fraction of its height from the top.
zoom = 1.0
eyes = 0.2
# Bottom part of the box (0..1) over which the model fades out -- for a waist-up model that does not
# stand on the screen edge.
fade = 0.0
# Cursor distance (px) at which the head is turned all the way; closer, it turns less.
reach = 700
# Idle motions left out here, by file name without .motion3.json (e.g. ["hair_fix"]): a gesture that
# reaches far to the side would make the holdout -- and so the gap between the panels -- much wider.
idle_skip = []
# Now and then the character does something by itself: a "gesture" or a longer "idle" (the model's
# motion groups outside Idle), a "dance" (groups named dance*, looped a few times) or an "emote"
# (one of its expressions, for a few seconds). [] = it only rests. Costs nothing extra: the same frames.
acts = ["gesture", "emote", "dance", "idle"]
# Shortest and longest pause between two of them, in seconds.
act_every = [20, 60]
# Motion groups and expressions never played, by name (with act_catalog also by tag, e.g. "combat").
act_skip = []
# Optional JSON describing the motions: {"main": {"model3": "...", "motions": {"<group>": {"category":
# "gesture" | "dance" | "idle", "tags": [...], "face": false, "duration": 3.2}}}}. Without it the kind
# comes from the group name. `piwnica-dashboard mascot-acts` plays them all once and leaves out the ones
# the window edge would cut off (run it again after changing the model, rect or zoom).
act_catalog = ""
# Log every act ("mascot act gesture wave").
act_log = false
# Model parts (cdi3 part ids, e.g. a wide tail) left out of the mascot-holdout outline: the panels may
# then stand over them.
holdout_hide = []
# The dashboard panels show through the character wherever they overlap it (a tail, a wide gesture):
# the character stands behind them instead of over them.
under_panels = false
# [x, y, width] of the speech bubble ([wise_one]) in the character's window, or "auto" (top, centred).
bubble = "auto"
# [x, y, width] of the box to write to her in (`piwnica-dashboard talk`), in the character's window, or "auto"
# (as wide as the bubble, under her chin).
talk_box = "auto"

[anvil]
# A hammer strike with sparks on the dashboard monitor when a task gets closed in Vikunja (by anyone;
# no title is shown). Uses vikunja_url and token_file from [wise_one] below -- off while vikunja_url is
# empty, Wise One herself may stay off. Several closed at once make one strike.
enabled = true
# A synthesised clang through paplay / pw-play; volume 0..1, silent in quiet_hours ([] = never silent).
sound = false
volume = 0.5
quiet_hours = [22, 8]
# Seconds between looks (30 at least).
interval = 60

[wise_one]
# The character asks in a speech bubble (only the bubble takes clicks): T3 Code threads that wait for
# you, Vikunja due dates that are near or past, and which task to hand to an agent -- when, and on which
# model. At the chosen time a T3 Code thread is started for the task in a new worktree. Needs [mascot].
enabled = false
# T3 Code's data directory (its state database is read, read-only) and its CLI (to start threads).
t3_home = "~/.t3"
t3 = "t3"
# What counts as waiting: "question" (a question or an approval), "plan" (a plan to accept),
# "failed", "finished" (a finished run you have not opened yet).
t3_ask = ["question", "plan", "failed", "finished"]
# Vikunja: "" = off. token_file holds an API token (chmod 600). It is read, and written only for
# talk_actions below: a new task (needs a token that may create tasks) and a task marked done, or a new one taken
# back (needs one that may edit them). Nothing is ever deleted there.
vikunja_url = ""
token_file = "~/.config/piwnica-dashboard/vikunja.token"
# Due dates up to this many days ahead; ones overdue for longer than overdue_max_days are left alone.
due_days = 2
overdue_max_days = 30
# A task an agent may take says "Kto bierze: sesja w repo <name> (<host>)": <name> is a git repo in
# repos_dir, or a key in repos = { name = "/path" }. skip_repos: repos worked on on another machine.
repos_dir = "~/Projects"
skip_repos = []
# Triage: `claude -p` on this model judges whether a task is ready and needs Opus; at most triage_daily a day.
claude = "claude"
triage_model = "claude-sonnet-5-6"
triage_daily = 10
# Times offered for a start: "teraz", "HH:MM" (today, or tomorrow once past), "jutro HH:MM", "+2h".
slots = ["teraz", "20:00", "jutro 9:00"]
# The models a thread starts on (T3 provider, model slug, effort); defaults: Sonnet 5.6 medium, Opus 5.6 high.
# [wise_one.models.opus]
# provider = "claudeAgent"
# model = "claude-opus-5-6"
# effort = "high"
# With the week's Claude limit (from the claude panel) at this % or more, a start asks first.
limit_gate = 90
# No questions between these hours (a start you scheduled still runs); [] = any time.
quiet_hours = [23, 8]
# Questions also while a game runs (needs [mascot] in_games, else she is hidden then).
in_games = false
# Questions and voice also while watching video/anime (Jellyfin, Netflix, local video players, fullscreen
# browser video on any monitor). false = never interrupt while watching, even when in_games = true.
in_media = false
# Seconds between two questions; an unanswered one steps aside after ask_timeout_min minutes for an hour.
ask_every = 90
ask_timeout_min = 10
# Hours between two task proposals.
propose_every_h = 3
# She tells when a CI job has waited this many minutes for a runner (any repository on [builds] forgejo_url), and
# when no runner that is up can take one; once per jam. 0 = never.
queue_wait_min = 20
# What you are doing now: questions about the project whose T3 Code thread you opened last (half an hour) come
# first, and a short sentence says what she noticed (a game, that project, threads at work, the program in
# front -- its name only, never the window title).
context = true
# Daily rhythm: a morning plan (calendar, Vikunja deadlines, T3 threads, homelab alerts) and an evening
# wrap-up, at most once each a day (kept across restarts). rhythm = false turns both off.
rhythm = true
rhythm_morning = [8, 12]
rhythm_evening = [20, 23]
# Talking to her: `piwnica-dashboard talk` opens a box to write in (bind it to a key), `piwnica-dashboard talk
# <words>` sends the words straight away. A short `claude -p` call (no MCP servers, no settings) answers in the
# bubble with a face or a gesture that fits. She is told what the dashboard knows -- the time, T3 Code, Vikunja,
# the Claude limits, the panels, the name of the program in front -- and keeps the conversation in
# ~/.local/state/piwnica-dashboard/ (wise-one-talk.jsonl, wise-one-memory.json). false = she only asks.
talk = true
# Who she is: a text file with her persona, used as the system prompt. "" = a plain, friendly helper.
persona_file = ""
# The model, and the lighter one used once the week's limit for it is at limit_gate ("" = never).
# Claude models ("claude-sonnet-5-6") run via `claude -p`; Gemini models ("gemini-4-neon-low",
# "gemini-4-neon-medium") run via the local Antigravity CLI (`agy`). Switching talk_model in this file
# takes effect on the next sentence without a restart.
talk_model = "claude-sonnet-5-6"
talk_fallback = "claude-haiku-5-5"
# Antigravity CLI path for gemini-* talk models: "auto", a path, or "agy".
agy = "auto"
# Tools she may use to look something up: [] = none, or "WebSearch" and "WebFetch" (they only read the web;
# an answer that needs them takes longer). Nothing else is accepted here. A page she reads is then in the
# same call as what she knows (the titles of your tasks and threads): [] is the careful choice.
talk_tools = []
# Earlier exchanges she is reminded of, minutes an answer stays on screen (one with a proposal: 15, unless a
# reminder is due), the most answers a day.
talk_history = 8
talk_show_min = 3
talk_daily = 200
# What she may propose to do when you ask for it: "remind" (a reminder in the bubble at a time you name), "task" (a
# new Vikunja task), "task_close" (mark a Vikunja task done), "thread" (a T3 Code thread for an order, in a new
# worktree of a repo in repos_dir), "thread_reply" (send a message to a T3 thread), "light" (one light of the home on
# or off, needs ha_url below), "genesis_note" (append a note to a Genesis topic), "find_phone" (your lost phone rings,
# needs find_phone_command below), "build_rerun" (rerun a Forgejo CI
# build), "game_restart" (restart an allowed game server via the phone). Every step is kept in
# ~/.local/state/piwnica-dashboard/wise-one-actions.jsonl. [] = she only talks.
talk_actions = ["remind", "task", "task_close", "thread", "thread_reply", "light", "genesis_note", "find_phone", "build_rerun", "game_restart"]
# Small actions run at once with an "Undo" button (at most 2 per answer; genesis_note cannot be undone and says so).
# Only ["light", "remind", "task", "genesis_note", "find_phone"] are ever allowed here; [] = every action waits for a tap/click.
auto_actions = ["light", "remind", "task", "genesis_note", "find_phone"]
# Your own command that makes your lost phone ring, e.g. ["~/.local/bin/find-my-phone"]: it returns at once with 0 when
# the phone rings, stops it with --stop, and the last line it prints is shown to you. [] = she cannot do it.
find_phone_command = []
# The Genesis CLI: she is told who works on what and can add a note to a topic. Not installed, or "" = without it.
genesis = "genesis"
# The Vikunja project for a new task that fits none of the others.
task_project = "Inbox"
# The lights of your home: the address of Home Assistant and a file (chmod 600) with a long-lived access token (your
# profile there > Security). Asked only when you write to her, for the names, rooms and states of the lights; they
# are then part of what she is told. Only entities called light.* are ever switched. "" = off.
ha_url = ""
ha_token_file = "~/.config/piwnica-dashboard/home-assistant.token"
# Her answers read aloud by a speech server: one with OpenAI's POST /v1/audio/speech (streamed PCM or a WAV), at
# "http://127.0.0.1:8080" or on a Unix socket, "unix:/path/to/socket". It gets the words of her answers, so keep it
# on this computer. voice = false silences her at once, without a restart; she is also silent in quiet_hours and
# while a game or anything fullscreen is on.
voice = false
voice_url = ""
# The command that starts the server, [] = it runs by itself. Started when you write to her, stopped after
# voice_idle_min minutes without a word and when a game starts, so the graphics card is free in between.
voice_command = []
voice_idle_min = 10
# Asked right before voice_command: a command of yours that says whether the graphics card is free, 0 = yes, 2 = busy.
# Busy, or no answer in 10 s: the server is not started and her answer stands in the bubble only. [] = not asked.
voice_guard = []
# "model" and "voice" in the request ("" = the server's own voice), and how loud, 0..1 (paplay or pacat).
voice_model = "tts"
voice_name = ""
voice_volume = 0.8
# Samples a second of the server's PCM, when its answer does not say (24000 is OpenAI's; too low sounds slow and deep).
voice_rate = 24000
# Her own questions in the bubble too, each once and only while somebody is at the computer (mouse or keyboard in the
# last two minutes); reminders always. true = all (short spoken form for project/task alerts), false = only answers,
# or a list of kinds to read aloud, e.g. ["remind", "t3", "due", "task", "start", "daily", "queue", "note"]. Picked up live.
voice_asks = true
# Another speaker: a command that plays raw 16-bit mono PCM from stdin, with {rate} and {volume} (0..100) filled in.
# When it ends with an error (the speaker is off) the sentence comes from this computer; tried again after a minute.
# [] = paplay here.
# voice_player = ["ssh", "-o", "ConnectTimeout=3", "speaker", "aplay -q -t raw -f S16_LE -c 1 -r {rate}"]
voice_player = []
# A command that connects that speaker, 0 = it is ready. Started when you write or speak to her, so a speaker you have just
# switched on is there for the answer; the answer waits for it, 15 s at most. [] = the speaker is always there.
# voice_player_wake = ["ssh", "-o", "ConnectTimeout=3", "speaker", "bluetoothctl connect AA:BB:CC:DD:EE:FF"]
voice_player_wake = []
# Talking to her from your phone (the Companion app): this computer's address on the home network, "address" or
# "address:port" (8791), where she answers with the same persona, memory and Claude login. Only private addresses
# get in and only with the token in phone_token_file: `piwnica-dashboard phone` makes one and shows it as a QR code.
# Plain HTTP, for the home network and a VPN into it: do not forward the port to the internet. "" = off.
phone_listen = ""
phone_token_file = "~/.config/piwnica-dashboard/phone.token"
# Separate token for a dedicated voice station (`piwnica-dashboard phone --stacja`): revocable on its own, no restarts or builds.
phone_station_token_file = "~/.config/piwnica-dashboard/station.token"
# The model for the phone ("" = talk_model) and those the app may choose from ([] = Sonnet, Opus, Haiku, Fable,
# and Gemini Neon when agy is installed).
phone_model = ""
phone_models = []
# Speech recognition on this computer, for the microphone below and for the phone's recordings when the phone has
# none of its own: a Python with faster-whisper (stt_python) and the directory with its models (stt_models_dir). Either one empty = off. Its
# process ends after stt_idle_min minutes without a recording and when a game starts.
stt = true
stt_python = ""
stt_models_dir = ""
stt_model = "medium"
stt_idle_min = 10
stt_threads = 8
# Talking to her with the microphone: hold mic_key, speak, let go; the words go to her as if you had typed them. Needs
# stt_python and stt_models_dir above and parec (libpulse). The microphone is open only while the key is held, a tap
# does nothing and Esc drops the recording; mic_silence seconds of silence end it too (0 = only the key does), and so
# does a minute. While a game runs, and with mic = false (at once, without a restart), the key belongs to the other
# programs again. mic_source = a source from `pactl list short sources`, "" = the system's default microphone.
mic = false
mic_key = "<Super>q"
mic_source = ""
mic_silence = 4
# One memory for the desktop and for where else she talks to you: the address of a server that keeps it
# (the one in [afterlife] base_url; the route and the fields are in docs/CONTRACT.md) and the file with your device
# token for it. Before an answer she asks it for what it knows about the two of you (lessons, summaries, the last
# exchanges held elsewhere, and her persona when persona_file is ""); after an answer the exchange and what you
# told her to remember go there. Exchanges from before this was set stay on this machine. "" = no server.
link_url = ""
link_token_file = "~/.config/piwnica-dashboard/luneta.token"
# The face and the gesture that go with the mood of an answer (neutral, happy, amused, curious, thinking,
# surprised, worried, sad, proud, shy, annoyed, sleepy, love): names of the model's motions and expressions;
# the first motion and the first expression it has are played. Unlisted moods keep the built-in names.
# [wise_one.moods]
# happy = ["excited_bounce", "sparkle"]
"""


def config_path():
    base = os.environ.get('XDG_CONFIG_HOME') or os.path.expanduser('~/.config')
    return os.path.join(base, 'piwnica-dashboard', 'config.toml')


def load(path=None, create=True):
    path = path or config_path()
    cfg = copy.deepcopy(DEFAULTS)
    cfg['_path'] = path  # for switches re-read while running (updates.show_ok)
    if not os.path.exists(path):
        if create:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'w') as f:
                f.write(TEMPLATE)
        return cfg
    with open(path, 'rb') as f:
        user = tomllib.load(f)
    for section, values in user.items():
        if isinstance(values, dict):
            cfg.setdefault(section, {}).update(values)
    return cfg


def fixed_layout(cfg, w, h):
    """Hand-placed panel spots for a w x h monitor from [layout."WxH"]: {name: [x, y, w, h]}."""
    spots = (cfg.get('layout') or {}).get(f'{w}x{h}') or {}
    return {k: v for k, v in spots.items() if isinstance(v, (list, tuple)) and len(v) == 4}


def read_value(path, section, key, default=None):
    """One value from the config file as it is now (for switches that work without a restart)."""
    try:
        with open(path, 'rb') as f:
            return tomllib.load(f).get(section, {}).get(key, default)
    except (OSError, tomllib.TOMLDecodeError, AttributeError):
        return default


def pick_monitor(monitors, wanted='auto'):
    """monitors: [{'name': 'DP-1', 'w': 1200, 'h': 1920, 'primary': False}, ...] -> index.
    A named monitor wins; "auto" = first portrait, else primary, else the first."""
    if not monitors:
        return None
    if wanted not in ('auto', '', None):
        for i, m in enumerate(monitors):
            if m['name'] == wanted:
                return i
    for i, m in enumerate(monitors):
        if m['h'] > m['w']:
            return i
    for i, m in enumerate(monitors):
        if m.get('primary'):
            return i
    return 0


def xfce_wallpaper(connector, run=subprocess.run):
    """Wallpaper file of a monitor in XFCE (xfconf), or None."""
    try:
        r = run(['xfconf-query', '-c', 'xfce4-desktop', '-p',
                 f'/backdrop/screen0/monitor{connector}/workspace0/last-image'], capture_output=True, text=True, timeout=2)
    except (OSError, subprocess.SubprocessError):
        return None
    path = r.stdout.strip() if r.returncode == 0 else ''
    return path or None


def resolve_holdout(setting, connector, w, h, wallpaper_of=xfce_wallpaper):
    """Path of the holdout PNG for a monitor, or None."""
    name = f'holdout-{w}x{h}.png'
    setting = os.path.expanduser(setting or '')
    if not setting:
        return None
    if setting == 'auto':
        wall = wallpaper_of(connector) if connector else None
        cand = os.path.join(os.path.dirname(wall), name) if wall else None
        return cand if cand and os.path.isfile(cand) else None
    if os.path.isdir(setting):
        cand = os.path.join(setting, name)
        return cand if os.path.isfile(cand) else None
    return setting if os.path.isfile(setting) else None
