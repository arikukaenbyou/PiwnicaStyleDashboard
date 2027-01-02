<img src="packaging/piwnica-dashboard.png" width="96" align="right" alt="">

# PiwnicaStyleDashboard

An animated **PCB desktop layer** with a **system dashboard** for Arch Linux (X11): faint circuit
traces over your wallpaper, signal pulses running along them with a green afterglow, and
terminal-style panels showing CPU, GPU, RAM, IOWait, network, system, physical disks and temperatures.
It lives under your windows and above the wallpaper, lets every click through to the desktop,
and **keeps off the character on your wallpaper** (holdout mask).

<p align="center"><img src="docs/screenshot.png" width="420" alt="Dashboard on a portrait monitor (demo data)"></p>

*Screenshot rendered with `piwnica-dashboard screenshot --demo` (fake data), wallpaper from `examples/orin`.*

## Features

- **Adapts to the machine by itself** — nothing to configure for a typical setup:
  - monitor: the first **portrait** monitor gets the dashboard (else the primary one); the others get the traces only;
  - GPU: **Intel** (i915 / xe, engine load from DRM fdinfo like `intel_gpu_top`), **AMD** (amdgpu sysfs),
    **NVIDIA** (`nvidia-smi`), picking the card that drives a display;
  - network: the interface with the default route;
  - disks: real disks from `lsblk` (no loop/zram/removable), usage in % and GB, read/write rate;
  - temperatures with **limits and colour zones**: green = idle/light work, yellow = normal under load,
    red = close to the limit (not recommended for long periods). Limits come from the hardware
    (Intel TjMax, amdgpu `temp*_crit`, NVIDIA slowdown temp) or vendor specs (AMD CPUs 90 °C,
    Intel Arc 90 °C, NVMe min(70 °C, drive WCTEMP)), each overridable.
- **pacman / yay panel**: while an update runs, a bar for the current package and one for the whole run, each
  with an estimated time left, the phase (download → verify → install → hooks, with the hook's name), download
  speed with a sparkline, downloaded/total size and how much disk space the update adds; `yay` AUR builds show
  the package being built. Between updates: the last `-Syu` (when, how many packages, how long), pending
  updates (`checkupdates` from `pacman-contrib`, `yay -Qua`, every 30 min), packages changed per day over 30 days,
  **reboot needed** (the running kernel's modules are gone, or glibc / systemd / mesa / firmware changed after boot)
  and leftover `.pacnew` files. No root: it reads `/var/log/pacman.log`, `/proc` and the package cache.
  pacman does not tell anyone else which package it is unpacking, so the per-package bar while installing is
  an estimate (marked `~`), as is the download bar when the file in progress sits in pacman's root-only temp dir.
- **Proxmox VE panel**: reads node load, guests, storage usage, configured NFS shares and physical disk inventory
  through a read-only API token. Configure `[proxmox]` with `host = "192.168.1.100"` and `node = "ariku"` for
  that PVE host; the dashboard polls disk inventory every minute and storage configuration every five minutes.
  SMART is polled every five minutes and guest package/Docker inventories are scanned read-only every 30 minutes
  over SSH to the PVE node (default user `root`), using `pct` and QEMU Guest Agent; nothing is installed in
  the guests. Run
  `piwnica-dashboard inventory` for the full disk, SMART, LXC/VM package-version and Docker image-tag report.
  Known application executables are queried separately with read-only version commands. Package update
  candidates come from each guest's cached package-manager metadata; Docker registry tags are not checked online.
- **Updates panel** — what in the homelab needs an update or an intervention: the Proxmox host, LXC/VM guests,
  Docker containers, services, the router, PCs and IoT devices, most urgent first. It shows the verdict of the
  ariku.pl inventory (`GET /api/infra/inventory`, the same list as the companion app), so the dashboard never judges
  on its own: red = critical (security updates, a known-vulnerable version, down for 15+ min), yellow = needs
  attention (container restarting, updates waiting 30+ days, a source that stopped reporting), green = an update
  is available. It uses the Luneta device token (`~/.config/piwnica-dashboard/luneta.token`, owner only) and
  refreshes every 5 min. The list of versions stays in memory, never on disk. Guest package updates show up
  once the afterlife PVE collector (`deploy/inventory`) runs on the Proxmox host.
  **Switch: hide or show what is ok** (picked up while the dashboard runs, no restart):

  ```toml
  [updates]
  show_ok = false   # false = only what needs attention (default), true = also everything that is ok
  ```

  **Focus on the attack surface** (default): security updates, known-vulnerable versions and outages always show;
  of the rest only the Proxmox host, the router, network services and community-scripts apps (`cs:*`, from LXCs
  installed with `bash -c "$(curl … community-scripts/ProxmoxVE/main/ct/<app>.sh)"`) stay on screen. IoT firmware,
  game-server images, HA add-ons and plain package updates in guests are only counted (`N routine hidden`):

  ```toml
  [updates]
  focus = "security"   # or "all"; picked up without a restart
  ```

  `piwnica-dashboard updates` prints the same list in a terminal; `--all` includes the ok ones and the routine
  updates, `--json` gives raw output.

  **Updater status** on top of the panel: whether a Proxmox/LXC update from the ariku.pl updater is running, how
  the last one ended, when it started and how long it took, the current stage (target and step from the log), the
  last error with a few log lines, and the last attempt per host and LXC. It reads
  `GET /api/infra/system-updater/status` with its own read-only service token (not the Luneta token, not the
  Proxmox token); the server trims the log and masks anything that looks like a credential. While an update runs
  the panel refreshes every 15 s; status older than three intervals is marked as such.

  ```sh
  install -m 600 /dev/null ~/.config/piwnica-dashboard/updater-status.token
  bao kv get -mount=kv -field=SYSTEM_UPDATER_STATUS_TOKEN afterlife/prod > ~/.config/piwnica-dashboard/updater-status.token
  ```

  ```toml
  [updates]
  status_enabled = true
  status_token_file = "~/.config/piwnica-dashboard/updater-status.token"
  ```

  Updates are installed only in the ariku.pl panel (SYSTEM → Updater). `piwnica-dashboard updater` (and
  `scripts/update-homelab.py`, kept for old habits) prints the status; the script no longer runs its own
  plan/apply over SSH -- two apt runners on the same hosts could not see each other's runs.
- **Anvil** — a hammer strike with sparks when a task is closed in Vikunja, whoever closed it; no title on screen.
  On once `[wise_one] vikunja_url` and its token are set (read-only, one request a minute); the sound is off by
  default (`[anvil] sound = true`, needs `paplay` or `pw-play`) and silent from 22 to 8. Nothing is drawn or
  computed between strikes, and what was closed while the dashboard or the network was down is not replayed.
- **What now panel** (with a Luneta device token) — the companion's next step, the next fixed item, the Chaos
  Meter, the day bar with its reserve (the bar stops at 100 %, the number does not) and the Majster level.
- **AI limits panel** — every AI plan limit in one place, with live reset countdowns: Claude Code's 5-hour
  session, the shared week, the scoped per-model weeks (`week sonnet` and the like, with their share of the
  weekly allowance) and extra usage when enabled, the local Antigravity CLI (`agy usage --json` — the same
  login T3 Code's `antigravity` provider uses; `antigravity = "auto"` finds `~/.local/bin/agy` or
  `~/.gemini/bin/agy`, `""` turns it off) with a group per account, the optional `228` and `228-2` CLIProxyAPI
  accounts (`proxy_host`, `""` turns them off), plus ChatGPT / Codex (`~/.codex/auth.json`) and GitHub Copilot
  monthly quotas. It reads Claude Code's OAuth token from `~/.claude/.credentials.json` (read-only, never
  refreshed here -- that would log Claude Code out) and asks `api.anthropic.com/api/oauth/usage` every minute.
  The endpoint is not documented and may change; an expired token (no Claude Code use for ~8 h) keeps the last
  numbers on screen. `piwnica-dashboard claude` prints them.
- **Builds panel (Forgejo Actions)** — monitors long-running CI/CD builds on Forgejo (`git.ariku.pl`),
  specifically projects like `afterlife`, `luneta` and `companion_app` (Android). It shows their current progress
  (running stage, elapsed time, progress bar with sweeping beam animation, queued jobs) and detected versions/tags.
  While anything runs or waits for a runner in **any** repository, the panel lists that queue instead: the running
  jobs, then the longest waiting, each with its branch or pull request, the runner label it needs and its time
  (red: no runner that is up can take it); the last builds stay below as far as there is room. The whole
  queue and the runners need an administrator's token, another one sees its own repositories.
  Uses a Forgejo personal access token (`~/.config/piwnica-dashboard/forgejo.token`, chmod 600) and polls every 30 s:

  ```toml
  [builds]
  enabled = true
  forgejo_url = "https://git.ariku.pl"
  token_file = "~/.config/piwnica-dashboard/forgejo.token"
  repos = ["afterlife", "luneta", "companion_app"]
  interval = 30
  ```

  `piwnica-dashboard builds` prints current CI build progress, versions and the queue in the terminal (`--json` for raw output).
- **Holdout**: give it a PNG mask (alpha = character) and neither the animation, the tint nor the panels
  touch that area; the panels are placed in the free space around the character, or skipped if there is none.
- **Cheap**: only changed areas are repainted (~30 fps), rendered client-side so the X server only copies
  them; data is sampled once per second, slow sensors every 5 s. About 20 % of one CPU core for three
  monitors with the dashboard (plus ~4 % in Xorg). **While a game runs** (Steam/Proton, Lutris, Heroic/Wine,
  gamescope -- even windowed or alt-tabbed) or a fullscreen window has focus, the traces on the other monitors
  switch off and the **dashboard keeps running**, to watch the game's load (`dashboard_in_games = false` to stop it too).
- **Click-through**, in the "below" window layer: desktop icons and the desktop menu keep working.

## Optional: homelab alerts

Set `[infra] url` and `token` in the config and the `sysmon.sh` title bar shows what
needs attention in your homelab -- counts of critical/warning items and the most urgent
ones, polled every 5 minutes in the background. Any server can feed it; it expects

```json
{"counts": {"critical": 0, "warning": 2, "info": 5},
 "alerts": [{"level": "critical|warning|info", "title": "...", "reason": "..."}]}
```

with the token sent as `Authorization: Bearer <token>`. Empty `url` = off (the default).
If the server is unreachable, the last counts stay on screen, dimmed and marked stale.

## Requirements

Arch Linux, an X11 session with a **compositing** window manager (XFCE: *Window Manager Tweaks → Compositor*;
elsewhere e.g. `picom`). Wayland is not supported.

```sh
sudo pacman -S --needed python python-gobject python-cairo python-numpy gtk3 xorg-xprop ttf-jetbrains-mono
```

## Install

User-local, no sudo:

```sh
git clone https://github.com/arikukaenbyou/PiwnicaStyleDashboard.git
cd PiwnicaStyleDashboard
./install.sh            # runs the tests, installs to ~/.local, autostarts on login, starts now
./install.sh --remove   # uninstall
```

System-wide package: `cd packaging && makepkg -si` (after a release tag exists).

## Usage

```sh
piwnica-dashboard claude      # Claude plan limits (5h session, week)
piwnica-dashboard builds      # Forgejo CI builds progress and versions
piwnica-dashboard updates     # what in the homelab needs an update (--all: also the ok ones)
piwnica-dashboard detect      # what was detected: monitors, holdouts, GPU, network, disks, sensors + limits
piwnica-dashboard talk        # write to the Live2D character (optional, see below)
piwnica-dashboard run         # start (the autostart entry does this on login)
piwnica-dashboard screenshot --demo out.png --wallpaper wall.png --holdout holdout.png
```

Configuration: `~/.config/piwnica-dashboard/config.toml` is written on first start with every value set to
`auto` and commented. Set a monitor by connector name (`monitor = "DP-1"`), a holdout path, or a temperature
limit (`cpu_limit = 95`) when the automatic guess is wrong.

### Tokens from a secret store (pre-start hook)

Before every `run` (autostart, `install.sh`, a restart from a watcher, a manual start) the launcher runs
`~/.config/piwnica-dashboard/pre-start` if it exists and is executable (30 s limit, output to the log; a missing
or failing hook never blocks the start, `PIWNICA_NO_PRESTART=1` skips it). Use it to write panel tokens from a
secret store into the `token_file` paths, e.g. a tmpfs under `$XDG_RUNTIME_DIR`, instead of keeping them on
disk. A token file that appears later is picked up without a restart.

### Holdout mask

A PNG with **exactly the monitor's size**; alpha > 0 where the character is (a soft, blurred edge looks best).
With `path = "auto"` (default) it is looked up as `holdout-<W>x<H>.png` **next to the monitor's XFCE wallpaper**,
so keeping the wallpaper and its mask in one folder is enough. See `examples/orin/` for a pair.

The panels are placed automatically along the screen edges. For a wallpaper where you want them
somewhere else (e.g. a column above the character's head), pin them per monitor size:

```toml
[layout."1200x1920"]
now = [380, 330, 380, 200]   # x, y, width, height
```

A pinned spot that touches the character, leaves the screen or overlaps another panel is ignored and
the panel is placed automatically. Check the result with `screenshot --demo`.

### Live2D character (optional)

`[mascot]` puts a Live2D model on the dashboard monitor, in a transparent window under the other windows;
its head and eyes follow the mouse cursor. It needs `webkit2gtk-4.1` and your own files, none of which
ship here: the `.model3.json`, Cubism Core (`live2dcubismcore.min.js`, Live2D licence) and a directory with
`pixi.min.js` (pixi.js 6) and `cubism4.min.js` (pixi-live2d-display 0.4). It is hidden while a game runs and
costs ~7% of one core at the default 24 fps. Use a wallpaper without a character and write the model's outline
as its holdout, so the traces and the panels keep off it:

```sh
piwnica-dashboard mascot-holdout ~/Pictures/wall/holdout-1200x1920.png
```

The holdout covers every pose of the model's Idle motions. A rest gesture that reaches far to the side
can be left out on the desktop (and out of the holdout) with `idle_skip = ["<motion file name>"]`.

Between the rest motions the character does something by itself every 20 to 60 seconds (`act_every`):
a gesture or a longer idle (the model's motion groups outside `Idle`), a dance (groups named `dance*`,
looped a few times) or one of its expressions for a few seconds. `acts = []` turns that off, `acts =
["gesture", "emote"]` keeps only those kinds and `act_skip = ["<name>"]` leaves single ones out. It costs
no extra CPU: one timer, the same frames. The window is only as wide as `rect`, so a wide gesture would
be cut off at its edge; this plays every motion once (a few minutes) and leaves out the ones that are:

```sh
piwnica-dashboard mascot-acts
```

Run it again after changing the model, `rect` or `zoom`. With `act_catalog = "<file>.json"` the kind,
the length and the tags of each motion come from a description file (format in the config template)
instead of the group names, and `act_skip` also takes tags. `act_log = true` logs every act.

A model wider than the gap between the panels (a long tail, say) can stand behind them: `holdout_hide =
["<part id>"]` leaves those parts out of the outline `mascot-holdout` writes, so the panels keep their
places, and `under_panels = true` shapes the character's window around the panels, so they show over it.

`piwnica-dashboard mascot-act heart_hands love` makes the running character play those motions and
expressions now, in turn (any motion group or expression name of the model).

### The character asks (optional)

With `[wise_one] enabled = true` the character asks you things in a speech bubble over its head; only the
bubble takes clicks, the rest of its window still lets them through. One question at a time, a pause between two,
none in `quiet_hours`; one left unanswered for 10 minutes steps aside for an hour. It asks about:

- **T3 Code threads that wait for you:** a question or an approval, a plan to accept, a failed run, a finished run
  you have not opened. Read from T3 Code's state database, read-only, in a few milliseconds: the `t3` CLI would
  cost almost a second of CPU per call. *Otwórz* opens the thread in the T3 Code app, or in the
  browser when no app is registered for `t3code://` links.
- **Vikunja due dates** that are near (`due_days`) or past. Needs `vikunja_url` and an API token in `token_file`;
  asking writes nothing to Vikunja.
- **A jam in the CI queue** (the builds panel's Forgejo): a job has waited `queue_wait_min` minutes (20; 0 = off) for a
  runner, or no runner that is up can take it. Once per jam; *Otwórz* opens the run (`queue` in `voice_asks`).
- **Which task to hand to an agent, when, and on which model.** A task whose description says `Kto bierze: sesja
  w repo <repo> (<host>)`, for a git repo in `repos_dir` on this host and not taken yet, is judged once by a short
  `claude -p` call on Sonnet (no tools, no MCP, no settings): is it ready for an agent, and does it need Opus? You
  pick a time (`slots`) or switch the model; at that time `t3 thread start` starts a thread for it in a new
  worktree (Sonnet 5.6 medium or Opus 5.6 high, see `[wise_one.models.*]`). If the week's Claude limit for that
  model is at `limit_gate`% or more, or the start is late (the dashboard was off), it asks first.

It notices what you are doing: questions about the project whose T3 Code thread you opened last (within half an
hour) come first, and a short sentence says why it asks now (a game, that project, how many threads already work,
or the program in front, by its name; window titles are never read). `context = false` turns it off.

```sh
piwnica-dashboard wise-one            # what it would ask about now, the verdicts, the scheduled starts
piwnica-dashboard wise-one --triage   # judge the candidates without a verdict now
piwnica-dashboard wise-one --ask-test # a test question in the running bubble
piwnica-dashboard wise-one --cancel 943   # a scheduled start, or a reminder by the id listed
```

Its state (answers, snoozes, verdicts, scheduled starts, reminders) is kept in `~/.local/state/piwnica-dashboard/wise-one.json`.
Polling costs ~8 ms of CPU a minute.

### Talking to the character (optional)

With `[wise_one]` on you can also write to her. `piwnica-dashboard talk` opens a one-line box under her chin (bind
the command to a key in your desktop's keyboard settings); Enter sends, Esc or a click elsewhere closes it. The
sentence stands in the bubble while a short `claude -p` call answers, a few seconds on Sonnet, then her answer takes
its place, with a face and a gesture that fit its mood. *Odpowiedz* opens the box again with the answer still in
sight. This is your own doing, so it shows at once: in the quiet hours, during a game, in front of a question.

- **What she knows:** the time, the name of the program in front (never a window title), the T3 Code threads at
  work and waiting, Vikunja due dates and the tasks ready for an agent, the scheduled starts, the Claude limits,
  and from the panels the task of the moment, load and temperatures, what in the homelab needs a look and the
  builds in flight. All of it goes to the model together with your sentence, on your own Claude login.
- **Who she is:** `persona_file` names a text file with her persona, used as the system prompt; without one she is
  a plain, friendly helper. No persona ships with this repository.
- **What she keeps:** every exchange (`wise-one-talk.jsonl`) and what you tell her to remember for good
  (`wise-one-memory.json`), in `~/.local/state/piwnica-dashboard/`, readable by you alone. The last `talk_history`
  exchanges and everything remembered are part of each question, so a restart forgets nothing. Tell her to forget a
  thing, or drop it with `talk --forget N`. When an answer makes her keep or drop something, a line under it says
  what (*Zapisane w pamięci: …*, *Usunięte z pamięci: …*) and the journal keeps it with the exchange: nothing she
  remembers changes out of your sight, and one answer drops five things at most.
- **What she can do when you ask:** a reminder in the bubble at a time you name, a new Vikunja task, a T3 Code thread
  for an order (a new worktree of a clone in `repos_dir`; Sonnet or Opus, now or later), a light of the home on or
  off, a note in Genesis, a message to a T3 thread, a task marked done, a CI build run again.
  Small things happen at once and a button takes them back: `auto_actions` lists them (a light, a reminder, a new
  task, your lost phone, a Genesis note, which alone cannot be taken back), at most two per answer. Everything else,
  and everything with `auto_actions = []`, she only proposes: under her answer the dashboard says in its own words
  exactly what would happen, and it happens after you click *Tak*; a long order has to be scrolled to its end first.
  *Nie*, fifteen minutes of silence or your next sentence let it go (a due reminder already after `talk_show_min`). Every proposal, your decision and the outcome is a line
  in `wise-one-actions.jsonl` next to her other files; what cannot be written there is not done. A reminder survives
  a restart, shows also in the quiet hours and during a game (once she is on screen: with `[mascot] in_games = false`
  that is after it) and stays until you click it. `talk_actions` picks the kinds (`[]` = she only talks), a task that
  fits no project goes to `task_project`. A new task needs a token that may create tasks; marking one done, or
  *Cofnij* under a new one, needs a token that may edit them. Nothing here deletes a task. `talk --here` cannot do any of this: there is nothing to click.
- **The lights (optional):** `ha_url` with the address of your Home Assistant and a long-lived access token in
  `ha_token_file` (chmod 600) let her switch one light at a time, on or off. She is told the name, room and state of
  every `light.*` entity; `piwnica-dashboard wise-one` lists them. Nothing else is read or switched: a lamp that
  Home Assistant knows as a `switch.*` is not on the list until you make it a light there (*Settings > Devices &
  services > Helpers > Change device type of a switch*). After the switch the dashboard looks whether the light has
  followed and says so when it has not. Home Assistant is asked only when you write to her, never in the background.
  Its token can do everything your account there can, the limit to lights is the dashboard's: guard the file.
- **Your lost phone (optional):** `find_phone_command`, a command of your own that makes the phone ring, for example
  through the notify service of Home Assistant's app. Ask her where your phone is and she runs it at once; *Ucisz*
  (on the phone *Cofnij*) runs it with `--stop`. It returns 0 when the phone rings, and its last line is shown to
  you. It runs as it stands in the config, without a shell and with nothing from the model in it.
- **What the model behind her can reach:** nothing by itself. The call has no MCP servers, no settings and no tools. `talk_tools = ["WebSearch",
  "WebFetch"]` lets her look things up on the web (such an answer takes about ten seconds); nothing else is
  accepted there. With them on, the text of a page she reads is in the same call as what she knows (the titles
  of your tasks and threads), and a page written to mislead a model could try to make her fetch an address that
  carries some of it, or to do one of the small things of `auto_actions` or propose another you did not ask for:
  read what stands in the bubble. After a look at the web a Genesis note waits for your *Tak* too, since it cannot be
  taken back. Leave the tools off, or set `auto_actions = []`, if that matters to you.
- **Daily rhythm (`rhythm`, `rhythm_morning`, `rhythm_evening`):** once in the morning (`[8, 12]`) she gives a short
  plan of the day from the calendar / „co teraz” panel, Vikunja deadlines, waiting T3 threads, reminders and homelab
  alerts, and once in the evening (`[20, 23]`) she asks for a wrap-up (what started today, what still hangs). Dates
  are stored in `wise-one.json`, so restarts never repeat a summary; `rhythm = false` turns both off.
- **Her voice (optional):** `voice = true` with `voice_url` reads her answers aloud: any speech server on this computer
  with OpenAI's `POST /v1/audio/speech` (streamed PCM, or a WAV), over http or on a Unix socket. It gets the words of
  her answers, so keep it local. With `voice_command` the dashboard starts the server when you write to her and stops
  it after `voice_idle_min` minutes without a word, so the graphics card is free in between. `voice_guard`, a command of
  your own, is asked right before that start: 0 = the card is free, 2 = another program has it, and then (or without an
  answer in 10 s) she answers in the bubble only. An answer is read
  sentence by sentence, each while the rest of it is being made; a click on the bubble or your next sentence stops her. Her own questions are read too (`voice_asks` — `true`, `false`, or a list of kinds like `["remind", "t3", "due", "task", "start", "daily"]`, picked up live without a restart), each once
  and only while somebody is at the computer, using a short spoken form (for T3 threads, just the project name and question type, without active window names). `voice_player` sends the sound to another speaker, over ssh for
  example, and `voice_player_wake` connects it (a Bluetooth one, say) while she thinks. She is silent in `quiet_hours`, during
  a game and over anything fullscreen, and `voice = false` silences her at once, without a restart. No voice and no
  model come with the dashboard.
- **The microphone (optional):** with `mic = true` you hold `mic_key` (Super+Q), speak and let go: the words go to her as
  if you had typed them. The bubble says *Słucham…* from the moment the microphone is open and *Rozpoznaję…* while
  the speech is turned into text, on this computer's processor: a Python with
  [faster-whisper](https://github.com/SYSTRAN/faster-whisper) in `stt_python` and its models in `stt_models_dir`. The
  microphone is open only while the key is down; a tap does nothing, Esc drops the recording, and `mic_silence` seconds
  of silence or a full minute end it too. She is quiet while you speak. The recording is deleted as soon as it is text
  and never leaves the computer; the text then goes the way of a typed sentence. `mic_source` picks a microphone
  other than the system's default. While a game runs the key belongs to the game and the model leaves the memory;
  `mic = false` gives the key back at once, without a restart. On a busy Ryzen 5 5600 `medium` takes 4-5 s from letting go to
  the text and 1.3 GB of memory, which is free again after `stt_idle_min` minutes; `stt_model = "small"` takes about 2 s
  and 0.7 GB, with more words misheard. Needs `parec` (libpulse).
- **One memory with a server (optional):** `link_url` names a server that keeps her memory too, so the desktop and
  wherever else she talks to you share it; `link_token_file` holds your device token for it. Before an answer she
  asks it for what it knows about the two of you (lessons, summaries of earlier conversations, the last exchanges
  held elsewhere, and her persona when `persona_file` is empty); after an answer the exchange and what you told
  her to remember go there. Only over https, and the server refuses every account but the owner's. While it is
  away she answers from what is on this machine and from the last memory it gave. Exchanges from before the
  link was set are not sent. The route and its fields are in [docs/CONTRACT.md](docs/CONTRACT.md); `talk
  --memory` tries the link out and says what came.
- **From your phone (optional):** `phone_listen` with this computer's address on the home network lets the owner's
  Companion app talk to the same character: the same persona, memory and logins, and the model of your choice
  (Claude, or Gemini through `agy` when it is installed).
  `piwnica-dashboard phone` makes the token and shows it as a QR code (`qrencode`). Without the token nobody gets an
  answer, and only private addresses are served. It is plain HTTP, meant for the home network and a VPN into it: do
  not forward the port. What she does about the app's own plan is done by the phone after a tap; her actions
  at home are done here, the small ones at once with *Cofnij*, the rest after a tap. `phone --stacja` makes a second
  token for a voice station (an old phone on a shelf): it restarts and rebuilds nothing and starts no T3 Code threads. The route is
  in [docs/CONTRACT.md](docs/CONTRACT.md).
- **What it costs:** one call per sentence on `talk_model` (Sonnet 5.6, effort low). Once the week's Claude limit
  for it reaches `limit_gate`%, the lighter `talk_fallback` (Haiku 5.5) answers; `talk_daily` caps the answers a day.

```sh
piwnica-dashboard talk                   # the box to write in
piwnica-dashboard talk co mam dziś?      # the words, straight to the running character
piwnica-dashboard talk przypomnij mi o 18:30 o praniu   # she proposes, you click
piwnica-dashboard talk zapal światło w kuchni   # the same with a light of the home
piwnica-dashboard talk --here co tam?    # her answer in this terminal (the dashboard may be off)
piwnica-dashboard phone                  # let your phone talk to her: a QR code (--new locks the old phone out)
piwnica-dashboard talk --memory          # what she keeps and how the memory link is; --forget N drops thing N
```

The faces and gestures are the model's own motions and expressions, picked by name (`thinking`, `laughing`,
`happy`, …); `[wise_one.moods]` maps a mood to other names for a model that calls them differently. `[mascot]
talk_box = [x, y, width]` moves the box. Nothing runs while nobody talks: one directory listing every 0.4 s.

### Health file (for a watcher)

Every 10 s the running dashboard rewrites `$XDG_RUNTIME_DIR/piwnica-dashboard/health.json` (tmpfs): its pid,
start time, a timestamp, whether a game paused the effects, the Live2D state and the panel sources that
report an error (`no token`, a failed request). A file that stops changing while the pid lives means a hung
main loop; no file or a dead pid means it is not running. The schema is in `piwnica_dashboard/health.py`.

## Tests

```sh
python -m unittest discover -s tests -t .
```

The collectors are tested on fake `/proc` and `/sys` trees (Intel i915/xe, AMD, NVIDIA, Intel and AMD CPUs,
NVMe, Super I/O), plus monitor choice, config, panel layout around the example character and the rendered
frame (nothing is drawn over the character). CI runs them in an Arch Linux container.

What the dashboard reads from other services (routes, fields, what shows when they are missing) is written
down in [docs/CONTRACT.md](docs/CONTRACT.md) (in Polish); `tests/test_contract.py` keeps it honest.

## Licence

MIT for the code, see [LICENSE](LICENSE). Characters and artwork are not covered: the author's character
**Wise One** (name, likeness, artwork, Live2D model) is all rights reserved, is not in this repository and may not
be used in forks without written permission. MłodyVerter may fork the code and use it with his own character
Fox Girl. The example wallpaper has its own note in [examples/orin](examples/orin/README.md).

---

## Po polsku

**PiwnicaStyleDashboard** to animowana warstwa pulpitu dla Arch Linuksa (X11). Na tapecie rysuje ścieżki
płytki drukowanej z impulsami i zielonym afterglow, a do tego panele w stylu terminala: CPU, GPU, RAM,
IOWait, sieć, system, dyski fizyczne (% i GB) oraz temperatury. Warstwa leży pod oknami, przepuszcza
kliknięcia i omija postać na tapecie (maska holdout).

- **Sama się dopasowuje:** dashboard trafia na pierwszy pionowy monitor, GPU Intel, AMD i NVIDIA są
  rozpoznawane automatycznie, sieć to interfejs z trasą domyślną, dyski to fizyczne dyski z `lsblk`.
- **Temperatury z progami:** zielony to spoczynek, żółty to norma pod obciążeniem, czerwony to blisko
  limitu. Limity pochodzą ze sprzętu albo ze specyfikacji producenta i można je nadpisać w configu.
- **Instalacja:** `./install.sh` bez sudo (zależności wypisze do `sudo pacman -S …`).
  Diagnostyka: `piwnica-dashboard detect`. Konfiguracja: `~/.config/piwnica-dashboard/config.toml`.
- **Panel pacman / yay:** w trakcie aktualizacji pasek bieżącej paczki i całości z szacowanym czasem do końca,
  faza (pobieranie, weryfikacja, instalacja, hooki), prędkość pobierania i przyrost zajętego miejsca, budowanie
  paczek AUR przez yay. Poza aktualizacją: ostatni `-Syu`, oczekujące paczki (`checkupdates`, `yay -Qua`),
  potrzebny restart i pliki `.pacnew`. Bez roota, z `/var/log/pacman.log` i `/proc`.
- **Panel Proxmox VE:** obciążenie węzła, maszyny wirtualne, wykorzystanie storage, skonfigurowane udziały NFS
  i inwentarz fizycznych dysków pobierane przez token API tylko do odczytu. Dla PVE `ariku` ustaw
  `[proxmox] host = "192.168.1.100"` i `node = "ariku"`.
  SMART jest odczytywany co 5 minut, a wersje pakietów/obrazów Docker skanowane tylko do odczytu co 30 minut
  przez SSH do hosta PVE (domyślnie `root`), za pomocą `pct` i QEMU Guest Agent; nic nie jest instalowane
  w gościach. Znane aplikacje są odpytane ich poleceniami wersji tylko do odczytu.
  `piwnica-dashboard inventory` wyświetla pełny raport. Aktualizacje pakietów pochodzą z lokalnego cache
  metadanych gości, a tagi obrazów Docker nie są sprawdzane online w rejestrach.
- **Panel aktualizacji (`updates`):** co w ekosystemie wymaga aktualizacji albo interwencji: host Proxmoxa, LXC/VM,
  kontenery Dockera, usługi, router, komputery i IoT, od najpilniejszych. Statusy liczy inwentarz ariku.pl
  (`/api/infra/inventory`, ta sama lista co w companion app), a dashboard tylko je pokazuje. Czerwony to krytyczne,
  żółty to wymaga uwagi, zielony to dostępna aktualizacja. Potrzebny jest token urządzenia Lunety
  (`~/.config/piwnica-dashboard/luneta.token`), odświeżanie jest co 5 min, a lista nie jest zapisywana na dysku.
  **Przełącznik ukrywania pozycji „ok”:** `[updates] show_ok = false` (domyślnie, tylko to, co wymaga uwagi)
  albo `true` (wszystko). Zmiana działa bez restartu. W terminalu: `piwnica-dashboard updates [--all]`.
- **Gry:** gdy działa gra (Steam/Proton, Lutris, Heroic/Wine, gamescope), także w oknie i po Alt+Tab,
  animacja na pozostałych monitorach się wyłącza, a dashboard działa dalej (`dashboard_in_games = false`, żeby też gasł).
- **Maska postaci:** PNG w rozmiarze monitora, gdzie alfa > 0 oznacza postać. Plik
  `holdout-<szer>x<wys>.png` obok tapety XFCE jest wykrywany sam. Przykład jest w `examples/orin/`.
- **Postać Live2D:** `[mascot]` stawia model Live2D na monitorze dashboardu, a jego głowa i oczy podążają
  za kursorem. Potrzebne są `webkit2gtk-4.1` i własne pliki (model, Cubism Core, pixi). Żaden z nich nie jest
  w repo. Maskę holdout z sylwetki modelu zapisuje `piwnica-dashboard mascot-holdout <png>`.
  Co 20–60 s (`act_every`) postać sama robi gest, minę albo taniec z ruchów i ekspresji modelu.
  `acts = []` to wyłącza, `act_skip` pomija wybrane. `piwnica-dashboard mascot-acts` odtwarza każdy ruch raz
  i odsiewa te, które krawędź okna by ucięła (powtórz po zmianie modelu, `rect` albo `zoom`).
  Szeroką część modelu (np. ogon) można schować za panelami: `holdout_hide` pomija ją w masce układu,
  a `under_panels = true` wycina panele z okna postaci.
- **Kowadło (`[anvil]`):** uderzenie młota z iskrami, gdy w Vikunji zamkniesz zadanie (ty albo agent). Bez tytułu
  na ekranie. Działa po ustawieniu `vikunja_url` i tokenu w `[wise_one]`. Dźwięk jest domyślnie wyłączony
  (`sound = true`, głośność `volume`, cisza 22–8).
- **Wise One pyta (`[wise_one]`):** postać zadaje pytania w dymku nad głową. Kliknięcia łapie tylko dymek.
  Pyta o wątki T3 Code czekające na Ciebie (pytanie, zgoda, plan, błąd, nieobejrzany koniec), o terminy z Vikunji
  i o to, które zadanie dać agentowi, kiedy i jakim modelem: Sonnet 5.6, a Opus 5.6 przy trudnym (ocena krótkim
  `claude -p` na Sonnecie). O wybranej porze sama odpala wątek T3 w nowym worktree. Przy prawie zużytym limicie
  tygodnia pyta jeszcze raz. Samo pytanie nic do Vikunji nie pisze. *Otwórz* otwiera wątek
  w aplikacji T3 Code (bez niej w przeglądarce). `piwnica-dashboard wise-one` pokazuje, o co by zapytała.
  Widzi, co teraz robisz: najpierw pyta o projekt, którego wątek T3 otwierałeś ostatnio, i jednym zdaniem mówi,
  co zauważyła (gra, ten projekt, liczba pracujących wątków albo nazwa programu na wierzchu, nigdy tytuł okna).
  Wyłącza to `context = false`.
- **Rozmowa z nią (`piwnica-dashboard talk`):** polecenie otwiera pole do pisania pod jej brodą (przypnij je do
  skrótu klawiszowego), Enter wysyła. Zdanie stoi w dymku, a krótkie `claude -p` (bez MCP, ustawień i narzędzi)
  odpowiada w kilka sekund jej głosem, z miną i gestem do nastroju. Wie to, co dashboard: godzinę, nazwę programu
  na wierzchu, wątki T3, terminy i zadania z Vikunji, limity Claude i panele. Personę bierze z pliku
  `persona_file` (żadnej nie ma w repo). Rozmowy i to, co każesz jej zapamiętać, trzyma w
  `~/.local/state/piwnica-dashboard/` (pliki tylko dla właściciela), więc pamięta po restarcie. Gdy odpowiedź
  coś w tej pamięci zapisuje albo usuwa, pod odpowiedzią stoi „Zapisane w pamięci: …” albo „Usunięte z pamięci:
  …”.
  `talk_tools = ["WebSearch", "WebFetch"]` pozwala jej zajrzeć do sieci (treść strony trafia wtedy do tego samego
  wywołania co tytuły Twoich zadań i wątków, więc przy wrażliwych danych zostaw to wyłączone). Przy prawie
  zużytym limicie tygodnia odpowiada lżejszy model. `talk --here <słowa>` odpowiada w terminalu, `talk --memory`
  pokazuje pamięć. `link_url` łączy jej pamięć z serwerem: przed odpowiedzią pobiera lekcje, streszczenia i
  ostatnie rozmowy spoza pulpitu, po odpowiedzi dosyła wymianę (tylko właściciel, tylko https; trasa w
  `docs/CONTRACT.md`).
- **Akcje (`talk_actions`, `auto_actions`):** drobne robi od razu i pokazuje „Cofnij”: światło, przypomnienie, nowe
  zadanie w Vikunji, dzwonienie na telefon i notatkę w Genesis (tej jednej cofnąć się nie da). Najwyżej dwie na
  odpowiedź; `auto_actions = []` znaczy „zawsze pytaj”. Resztę tylko proponuje: wątek T3 Code, wiadomość do wątku,
  zamknięcie zadania, ponowienie builda. Dymek pokazuje słowami dashboardu, co dokładnie się stanie, i dzieje się to
  dopiero po kliknięciu „Tak” (długie polecenie trzeba najpierw przewinąć do końca). „Nie”, kwadrans ciszy albo
  następne zdanie kasują propozycję (przypomnienie, na które przyszła pora, już po `talk_show_min`). Każda propozycja, decyzja i wynik zostają w `wise-one-actions.jsonl`.
  Przypomnienie przetrwa restart, pokazuje się także w ciszy nocnej i czeka na kliknięcie; odwołuje je
  `wise-one --cancel <id>`. Zadanie bez pasującego projektu trafia do `task_project`, a token musi mieć prawo
  tworzenia zadań (do zamykania i „Cofnij”: edycji). `talk_actions = []` zostawia samą rozmowę.
- **Światła (`ha_url`, `ha_token_file`):** z adresem Home Assistanta i długoterminowym tokenem w pliku (chmod 600)
  przełącza jedno światło naraz. Zna nazwę, pokój i stan każdej encji `light.*` (lista: `piwnica-dashboard wise-one`).
  Lampy, którą Home Assistant ma jako `switch.*`, nie zobaczy, dopóki nie zrobisz z niej światła w Home Assistancie
  (*Ustawienia > Urządzenia oraz usługi > Pomocnicy > Zmień typ przełącznika*). Po przełączeniu dashboard sprawdza, czy
  światło się przełączyło, i mówi, gdy nie. Pyta tylko wtedy, gdy do niej piszesz, nigdy w tle.
- **Zgubiony telefon (`find_phone_command`):** Twoje polecenie, które dzwoni na telefon, na przykład przez powiadomienie
  aplikacji Home Assistant. Zapytana, gdzie jest telefon, uruchamia je od razu; „Ucisz” (w telefonie „Cofnij”) woła je
  z `--stop`. Kod 0 znaczy, że telefon dzwoni, a ostatnią linię wyniku widzisz w dymku. Model nic do niego nie dopisuje.
- **Rytm dnia (`rhythm`, `rhythm_morning`, `rhythm_evening`):** najwyżej raz rano (`[8, 12]`) podaje plan dnia z
  kalendarza / panelu „co teraz”, terminów Vikunji, czekających wątków T3, przypomnień i alertów homelabu, a raz
  wieczorem (`[20, 23]`) pyta o domknięcie (co dziś ruszyło i co jeszcze wisi). Daty zapisują się w `wise-one.json`,
  więc restart nie powtarza podsumowania; `rhythm = false` wyłącza oba.
- **Głos (`voice`, `voice_url`, `voice_command`):** czyta jej odpowiedzi na głos przez serwer mowy na tym komputerze
  (`POST /v1/audio/speech`, strumień PCM albo WAV; http albo gniazdo `unix:/ścieżka`). Dashboard sam go odpala, gdy do niej piszesz,
  i zatrzymuje po `voice_idle_min` minutach ciszy oraz przy starcie gry. Tuż przed startem pyta Twoje polecenie `voice_guard`, czy
  karta graficzna jest wolna (kod 0 = wolna, 2 = zajęta); przy zajętej albo bez odpowiedzi w 10 s odpowiada tylko w dymku. Klik w dymek albo następne zdanie przerywa
  czytanie. Czyta też swoje pytania (`voice_asks`: `true`, `false` albo lista kategorii np. `["remind", "t3", "due", "task", "start", "daily"]`, odczytywana na żywo bez restartu), każde raz i tylko, gdy ktoś siedzi przy komputerze, w krótkiej wersji głosowej (przy wątkach T3 sam projekt i rodzaj pytania, bez nazwy aktywnego okna).
  `voice_player` wysyła dźwięk na inny głośnik, np. przez ssh, a `voice_player_wake` łączy go (np. Bluetooth), zanim odpowie. Milczy w `quiet_hours`, w grze i przy pełnym ekranie; `voice = false` ucisza ją od razu, bez restartu.
  Głosu ani modelu nie ma w repo.
- **Mikrofon (`mic`, `mic_key`, `mic_source`, `mic_silence`):** przytrzymujesz Super+Q, mówisz i puszczasz, a zdanie trafia do
  niej tak jak wpisane. W dymku stoi „Słucham…”, gdy mikrofon jest otwarty, a potem „Rozpoznaję…”. Mowę rozpoznaje
  lokalnie faster-whisper na procesorze (`stt_python`, `stt_models_dir`), ten sam co dla telefonu. Mikrofon działa tylko przy
  wciśniętym klawiszu: stuknięcie nic nie robi, Esc przerywa, a nagranie kończy też cisza (`mic_silence`, 4 s) albo
  minuta. Nagranie znika zaraz po rozpoznaniu i nie opuszcza komputera; tekst idzie dalej jak każde wpisane zdanie. W grze skrót wraca do gry, a model zwalnia
  pamięć; `mic = false` oddaje skrót od razu, bez restartu. Na obciążonym Ryzenie 5 5600 model `medium` potrzebuje 4–5 s
  od puszczenia do tekstu i 1,3 GB RAM-u (zwalnia go po `stt_idle_min` minutach), a `stt_model = "small"` ok. 2 s i
  0,7 GB, ale częściej myli słowa. Wymaga `parec` (libpulse).
- **Własny układ:** `[layout."1200x1920"]` z `panel = [x, y, szer, wys]` przypina panele w danym miejscu.
  Miejsce, które dotyka postaci, wychodzi poza ekran albo nachodzi na inny panel, jest pomijane.
- **Licencja:** MIT tylko dla kodu. Postać **Wise One** (imię, wizerunek, grafiki, model Live2D) jest chroniona,
nie ma jej w repo i nie wolno jej używać w forkach bez pisemnej zgody. MłodyVerter może forkować kod i używać go
ze swoją postacią Fox Girl. Szczegóły w [LICENSE](LICENSE).
