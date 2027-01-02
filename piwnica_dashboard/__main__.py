"""piwnica-dashboard run | detect | screenshot | inventory | updates | wise-one | talk | phone"""
import argparse
import os
import sys

from . import __version__
from . import config as config_mod


def cmd_detect(cfg):
    from .collect import gpu as gpu_mod
    from .collect.system import SystemCollector
    from .collect.temps import find_sensors
    sysc = SystemCollector(iface=cfg['network']['interface'])
    d = sysc.sample(0.0)
    g = gpu_mod.detect(cfg['gpu']['backend'])
    print(f'config:    {config_mod.config_path()}')
    try:
        from .app import monitors
        mons = monitors()
        i = config_mod.pick_monitor(mons, cfg['display']['monitor'])
        for j, m in enumerate(mons):
            hold = config_mod.resolve_holdout(cfg['holdout']['path'], m['name'], m['w'], m['h'])
            print(f'monitor:   {m["name"]} {m["w"]}x{m["h"]}{"  <- dashboard" if j == i else ""}'
                  f'{"  holdout " + hold if hold else ""}')
    except Exception as e:  # noqa: BLE001 -- detect must work without a display too
        print(f'monitor:   (no display: {e})')
    print(f'gpu:       {g.vendor + " / " + g.name if g else "none supported"}')
    print(f'network:   {d["iface"] or "none"}')
    for dk in d['disks']:
        print(f'disk:      {dk["name"]} {dk["model"]} {" ".join(dk["mounts"])}')
    for s in find_sensors(cfg['temps'], {dk['name']: dk['model'] for dk in d['disks']}):
        print(f'sensor:    {s.label:<16} limit {s.limit:g} C  (yellow from {s.yellow:g}, red from {s.red:g})')
    if cfg['pacman'].get('enabled', True):
        import shutil

        from .collect.pacman import PacmanCollector
        pc = PacmanCollector(pending_interval=0, background=False)
        last = pc.state.last()
        tools = ', '.join(t for t in ('checkupdates', 'yay') if shutil.which(t)) or 'none'
        print(f'pacman:    {len(pc.state.per_pkg)} past runs in the log, '
              f'{pc.state.sec_per_pkg():.2f} s/package, last -Syu {last["pkgs"] if last else 0} packages; '
              f'pending via: {tools}')
    if cfg.get('claude', {}).get('enabled', True):
        from .collect.claude import read_codex_credentials, read_credentials, resolve_antigravity_cli, resolve_proxy_host
        cl = cfg.get('claude', {})
        cr = read_credentials(cl.get('credentials', '~/.claude/.credentials.json'))
        ph = resolve_proxy_host(cl.get('proxy_host', 'auto'))
        ag = resolve_antigravity_cli(cl.get('antigravity', 'auto'))
        cx = read_codex_credentials(cl.get('codex_credentials', '~/.codex/auth.json'))
        print(f'claude:    {"login found, plan " + str(cr["plan"]) if cr else "no Claude Code login"}'
              f'{", antigravity (agy): " + ag if ag else ""}'
              f'{", 228/228-2: configured" if ph else ""}'
              f'{", chatgpt: login found" if cx else ""}')
    if cfg.get('builds', {}).get('enabled', True):
        from .collect.builds import read_token
        bu = cfg.get('builds', {})
        tok = read_token(bu.get('token_file', '~/.config/piwnica-dashboard/forgejo.token'))
        repos = ', '.join(bu.get('repos', ['afterlife', 'luneta', 'companion_app']))
        print(f'builds:    {bu.get("forgejo_url", "https://git.ariku.pl")}, repos: {repos}; token: {"ok" if tok else "missing"}')


def cmd_screenshot(args, cfg):
    import cairo
    from .collector import DemoCollector
    from .scene import Scene, load_holdout
    w, h = (int(x) for x in args.size.split('x'))
    holdout = load_holdout(args.holdout, w, h)
    scene = Scene(w, h, seed=args.seed, tint=float(cfg['display']['tint']), holdout=holdout, panels=cfg['display'].get('panels'),
                  collector=DemoCollector() if args.demo else None, fixed=config_mod.fixed_layout(cfg, w, h))
    for _ in range(args.frames):  # let a few pulses appear
        scene.tick()
    out = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
    cr = cairo.Context(out)
    if args.wallpaper:
        wall = cairo.ImageSurface.create_from_png(args.wallpaper)
        cr.scale(w / wall.get_width(), h / wall.get_height())
        cr.set_source_surface(wall, 0, 0)
        cr.paint()
        cr.identity_matrix()
    layer = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
    scene.draw(cairo.Context(layer))
    cr.set_source_surface(layer, 0, 0)
    cr.paint()
    out.write_to_png(args.out)
    print(f'wrote {args.out}' + (f', panels: {scene.dash.rects}' if scene.dash else ''))


def cmd_inventory(cfg, as_json=False):
    import json
    from .collect.proxmox import ProxmoxCollector

    px = cfg.get('proxmox', {})
    if not px.get('enabled', True) or not px.get('host'):
        print('Proxmox is not configured; set [proxmox].host in the dashboard config.')
        return 1
    collector = ProxmoxCollector(
        px['host'], px.get('token_file', ''), px.get('fingerprint', ''), px.get('node', 'auto'),
        background=False, ssh_user=px.get('ssh_user', 'root'),
    )
    data = collector.sample()
    if data.get('error') == 'no token':
        print('Proxmox API token is missing or invalid.')
        return 1
    if as_json:
        print(json.dumps(data, indent=2, default=list))
        return 0

    print(f'Proxmox node: {data.get("node") or "unavailable"}')
    if data.get('error'):
        print(f'  API error: {data["error"]}')
    print('\nPhysical disks / SMART')
    for disk in data.get('disks') or []:
        smart = data.get('smart', {}).get(disk['name']) or {}
        facts = [smart.get('health') or 'SMART unavailable']
        for label, key, suffix in (('temp', 'temperature', 'C'), ('hours', 'hours', 'h'),
                                   ('cycles', 'cycles', ''), ('wear', 'wear', '%'),
                                   ('reallocated', 'reallocated', ''), ('pending', 'pending', ''),
                                   ('uncorrectable', 'uncorrectable', ''), ('media errors', 'media_errors', ''),
                                   ('error log', 'error_log_entries', '')):
            if smart.get(key) is not None:
                facts.append(f'{label} {smart[key]}{suffix}')
        print(f'  {disk["name"]:<14} {disk["model"]:<28} {disk["size"] / 2**40:.2f} TiB  '
              f'{disk.get("used", "unknown")}  ' + ' · '.join(facts))
    if data.get('disk_error'):
        print(f'  SMART/disk API error: {data["disk_error"]}')

    print('\nLXC / VM application inventory')
    for guest in data.get('inventory') or []:
        kind = guest['type'].upper()
        state = guest.get('status') or 'unknown'
        print(f'  {kind} {guest["id"]} {guest["name"]} — {state}')
        if guest.get('os'):
            print(f'    OS: {guest["os"]}')
        if guest.get('error'):
            print(f'    Scan: {guest["error"]}')
            continue
        for app in guest.get('app_versions') or []:
            print(f'    app: {app}')
        for package in guest.get('packages') or []:
            print(f'    pkg: {package}')
        updates = guest.get('updates') or []
        print(f'    cached package updates: {len(updates)}')
        for update in updates:
            print(f'      update: {update}')
        if guest.get('docker_error'):
            print(f'    Docker: {guest["docker_error"]}')
        for container in guest.get('docker') or []:
            print(f'    Docker: {container["name"]:<24} {container["image"]:<40} {container["status"]}')
    if data.get('inventory_error'):
        print(f'\nGuest scan error: {data["inventory_error"]}')
    print('\nUpdate checks use package-manager metadata already cached in each guest; '
          'Docker output reports local image tags and does not contact registries.')
    return 0


def cmd_updates(cfg, show_all=False, as_json=False):
    import json
    from .collect.updates import UpdatesCollector

    al = cfg.get('afterlife', {})
    up = cfg.get('updates', {})
    show_ok = show_all or bool(up.get('show_ok', False))
    focus = 'all' if show_all else up.get('focus', 'security')
    data = UpdatesCollector(al.get('base_url', 'https://ariku.pl'), al.get('token_file', '~/.config/piwnica-dashboard/luneta.token'),
                            show_ok, background=False, focus=focus).sample()
    if data.get('error') == 'no token':
        print('Luneta device token missing: add a device on ariku.pl/luneta and save its token to '
              f'{al.get("token_file", "~/.config/piwnica-dashboard/luneta.token")}')
        return 1
    if 'items' not in data:
        print(f'inventory unavailable: {data.get("error")}')
        return 1
    if as_json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return 0
    c = data['counts']
    print(' · '.join(f'{s} {c[s]}' for s in c) + f'  ({data["total"]} items)')
    for it in data['items']:
        ver = it.get('version') or ''
        if it.get('latestVersion') and it['latestVersion'] != ver:
            ver = f'{ver} → {it["latestVersion"]}'.strip()
        print(f'  {it.get("status") or "?":<9} {it.get("kind") or "?":<9} {it.get("name") or it.get("id") or "?":<28} '
              f'{ver:<24} {it.get("reason") or ""}'.rstrip())
    if data.get('hidden_routine'):
        print(f'  … {data["hidden_routine"]} routine updates hidden (IoT, game servers, add-ons, guest packages without '
              'security fixes; --all, or [updates] focus = "all")')
    if data['hidden_ok']:
        print(f'  … {data["hidden_ok"]} ok hidden (--all, or [updates] show_ok = true)')
    return 0


def cmd_updater(cfg, as_json=False):
    """Status of the ariku.pl Proxmox/LXC updater (read-only). Installing is done in the ariku.pl panel."""
    import json
    import time
    from .collect.updater_status import UpdaterStatusCollector

    al = cfg.get('afterlife', {})
    up = cfg.get('updates', {})
    token_file = up.get('status_token_file', '~/.config/piwnica-dashboard/updater-status.token')
    data = UpdaterStatusCollector(al.get('base_url', 'https://ariku.pl'), token_file, background=False).sample()
    if data.get('error') == 'no token':
        print(f'updater status token missing: save SYSTEM_UPDATER_STATUS_TOKEN (from OpenBao kv/afterlife/prod) '
              f'to {token_file} (chmod 600)')
        return 1
    if 'run' not in data:
        print(f'updater status unavailable: {data.get("error")}')
        return 1
    if as_json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return 0
    run = data['run']
    if not run:
        print('no updater runs yet')
    else:
        kind = 'install' if run.get('kind') == 'apply' else 'check'
        took = f'{int(run["duration"]) // 60}m{int(run["duration"]) % 60:02d}s' if run.get('duration') is not None else '?'
        started = time.strftime('%Y-%m-%d %H:%M', time.localtime(run['started'])) if run.get('started') else '?'
        print(f'{kind}: {run["state"]}, started {started}, {took}')
        if run.get('stage'):
            print(f'  stage: {run["stage"]}')
        if run.get('error'):
            print(f'  error: {run["error"]}')
        for line in run.get('log') or []:
            print(f'  | {line}')
    for t in data['targets']:
        when = time.strftime('%Y-%m-%d %H:%M', time.localtime(t['at'])) if t.get('at') else ''
        print(f'  {t["state"]:<9} {t["name"]:<28} {when}  {t.get("error") or ""}'.rstrip())
    lc = data.get('last_check')
    if lc and lc.get('at'):
        print(f'last check {time.strftime("%Y-%m-%d %H:%M", time.localtime(lc["at"]))}: '
              f'{lc.get("pending") or 0} to update, {lc.get("security") or 0} security updates')
    if data.get('stale'):
        print(f'warning: status is {int(data["age"])}s old')
    print('Install updates in the ariku.pl panel: SYSTEM → Updater.')
    return 1 if run and run['state'] in ('failed', 'stale') else 0


def cmd_claude(cfg, as_json=False):
    import json
    import time
    from .collect.claude import ClaudeCollector
    from .draw import fmt_at, fmt_left

    cl = cfg.get('claude', {})
    data = ClaudeCollector(
        cl.get('credentials', '~/.claude/.credentials.json'),
        background=False,
        proxy_host=cl.get('proxy_host', 'auto'),
        ssh_user=cl.get('ssh_user', 'root'),
        pool=cl.get('pool', 'auto'),
        antigravity_cli=cl.get('antigravity', 'auto'),
        codex_credentials=cl.get('codex_credentials', '~/.codex/auth.json'),
        copilot=bool(cl.get('copilot', True)),
        opencode=bool(cl.get('opencode', True)),
        opencode_models=cl.get('opencode_models') or (),
    ).sample()
    if 'limits' not in data:
        print(f'Claude limits unavailable: {data.get("error")}')
        return 1
    if as_json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return 0
    now = time.time()
    cur_group = None
    for lim in data['limits']:
        grp = lim.get('group') or 'Claude'
        if grp != cur_group:
            cur_group = grp
            hdr = f'{grp} ({data["plan"]})' if grp == 'Claude' and data.get('plan') else grp
            print(f'{hdr}:')
        lbl = lim.get('short_label') or lim['label']
        val = lim.get('value')
        if val:
            print(f'  {lbl:<22} {val}' + (f'  ({lim["severity"]})' if lim['severity'] != 'normal' else ''))
            continue
        reset = f'  resets {fmt_at(lim["resets_at"])} (in {fmt_left(lim["resets_at"] - now)})' if lim.get('resets_at') else ''
        sh = lim.get('share')
        share = f'  ({sh["used"]:g}/{sh["allowance"]:g} of the week)' if sh else ''
        print(f'  {lbl:<12} {lim["pct"]:>4.0f}%{reset}{share}' + (f'  ({lim["severity"]})' if lim['severity'] != 'normal' else ''))
    if data.get('extra'):
        print(f'  extra usage  {data["extra"]["pct"] or 0:>4.0f}%')
    if data.get('breakdown'):
        print('  week by product: ' + ', '.join(f'{r["name"]} {r["pct"]:.0f}%' for r in data['breakdown']))
    if data.get('error'):
        print(f'  note: {data["error"]}')
    return 0


def cmd_builds(cfg, as_json=False):
    import json
    import time
    from .collect.builds import BuildsCollector

    bu = cfg.get('builds', {})
    data = BuildsCollector(
        bu.get('forgejo_url', 'https://git.ariku.pl'),
        bu.get('token_file', '~/.config/piwnica-dashboard/forgejo.token'),
        bu.get('repos', ['afterlife', 'luneta', 'companion_app']),
        background=False,
    ).sample()
    if data.get('error') == 'no token':
        print('Forgejo token missing: create one on git.ariku.pl (Settings → Applications) and save to '
              f'{bu.get("token_file", "~/.config/piwnica-dashboard/forgejo.token")}')
        return 1
    if 'items' not in data:
        print(f'builds unavailable: {data.get("error")}')
        return 1
    if as_json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return 0
    active = data.get('active', 0)
    print(f'Forgejo CI builds (git.ariku.pl): {active} active / {data.get("total", 0)} monitored')
    for it in data['items']:
        dur = f' {it["duration"] / 60:.1f}m' if it.get('duration') else (f' {it["elapsed"] / 60:.1f}m' if it.get('elapsed') else '')
        wf = it.get('workflow') or ''
        job = f' ({it["job"]})' if it.get('job') else ''
        q = f' (+{it["queued_runs"]} queued)' if it.get('queued_runs') else ''
        print(f'  {it["status"].upper():<9} {it["name"]:<22} {it.get("version") or "?":<10} '
              f'{wf}{job}{dur}{q}'.rstrip())
    queue = data.get('queue')
    if queue is None:
        print('CI queue: unavailable (the token may not list it)')
        return 0
    waiting = sum(1 for q in queue if q['status'] == 'waiting')
    print(f'CI queue, all repositories: {len(queue) - waiting} running, {waiting} waiting')
    for q in queue:
        needs = f'  {"NO RUNNER: " if q["stuck"] else ""}{"+".join(q["runs_on"])}' if q['status'] == 'waiting' else ''
        print(f'  {q["status"].upper():<9} {q["repo"]:<22} {q["job"]:<16} {max(0, time.time() - q["since"]) / 60:>5.0f}m  '
              f'#{q["run"]} {q["ref"]}{needs}'.rstrip())
    return 0


def cmd_mascot_act(args):
    from .mascot import act_path, request_act
    request_act(args.names)
    print(f'piwnica-dashboard: asked the character to {" ".join(args.names)} ({act_path()})')
    return 0


def vikunja_now(sec):
    """One look at Vikunja with the [wise_one] settings, in this process: {'due', 'candidates', 'error'}."""
    from .collect.vikunja import VikunjaCollector
    return VikunjaCollector(sec['vikunja_url'], sec.get('token_file', ''), repos_dir=sec.get('repos_dir', '~/Projects'),
                            repos=sec.get('repos') or {}, due_days=sec.get('due_days', 2),
                            overdue_max_days=sec.get('overdue_max_days', 30), candidates=sec.get('candidates', 5),
                            skip_repos=sec.get('skip_repos') or (), background=False).sample()


def cmd_talk(args, cfg):
    """Write to the character: a box on screen, or the words given. --here answers in this terminal,
    --memory shows what she keeps, --forget drops one of the remembered things."""
    import time

    from . import health, memory_link, talk, wise_one
    sec = cfg.get('wise_one') or {}
    memory = talk.Memory()
    if args.forget is not None:
        _added, gone = memory.learn(forget=[args.forget])
        print(f'forgotten: {gone[0]}' if gone else f'nothing is remembered under number {args.forget}')
        link = memory_link.from_config(sec) if gone else None
        if link is not None:
            link.push(memory)  # the server forgets it too
        return 0 if gone else 1
    if args.memory:
        now = time.time()
        notes, past = memory.notes(), memory.all()
        print(f'remembered ({len(notes)}, {talk.notes_path()}):')
        for i, n in enumerate(notes, 1):
            print(f'  {i:>2}. {n["text"]}')
        print(f'exchanges ({len(past)}, {talk.log_path()}), the last ones:')
        for e in past[-10:]:
            print(f'  {wise_one.fmt_when(e.get("at") or now, now)}  [{e.get("mood") or "?"}]\n'
                  f'    you: {e["you"]}\n    she: {e["she"]}')
        link = memory_link.from_config(sec)
        if link is None:
            print('memory link: off ([wise_one] link_url), her memory stays on this machine')
            return 0
        link.pull(fresh=0)  # asked now, whatever is at hand: this is also how the link is tried out
        s = link.status()
        when = wise_one.fmt_when(s['pulled_at'], now) if s['pulled_at'] else 'never'
        print(f'memory link: {s["url"]}' + ('' if s['token'] else ', no device token')
              + (f'\n  trouble: {s["error"]}' if s['error'] else '')
              + f'\n  from the server ({when}): persona {s["persona"]} characters, {s["lessons"]} lessons, '
                f'{s["summaries"]} summaries, {s["recent"]} exchanges held elsewhere'
              + '\n  sent from here: '
              + (f'everything until {wise_one.fmt_when(s["sent_until"], now)}' if s['sent_until'] else 'nothing yet'))
        return 0
    words = ' '.join(args.words).strip()
    if args.here:
        if not words:
            print('piwnica-dashboard: talk --here needs the words to say', file=sys.stderr)
            return 2
        from .collect import t3code
        w = wise_one.WiseOne(sec, log=lambda s: None)
        w.feed(t3=t3code.waiting(sec.get('t3_home', '~/.t3')), vik=vikunja_now(sec) if sec.get('vikunja_url') else None)
        # act: nobody could click "Tak" here; spawn: what is sent to a linked memory goes before this process ends
        talker = talk.Talker.for_wise(sec, w, act=False, log=lambda s: None, spawn=lambda fn: fn())
        try:
            r = talker.answer(words)
        finally:
            talker.close()
        if not r['text']:
            print(f'piwnica-dashboard: no answer: {r["error"]}', file=sys.stderr)
            return 1
        print(f'[{r["mood"]}] {r["text"]}' + (f'\n{r["note"]}' if r['note'] else ''))
        return 0
    if not sec.get('enabled') or not sec.get('talk', True):
        print('piwnica-dashboard: talking is off ([wise_one] enabled and talk); `talk --here <words>` answers in the '
              'terminal', file=sys.stderr)
        return 1
    if not os.path.exists(health.default_path()):
        print('piwnica-dashboard: the dashboard is not running, nobody would answer; `talk --here <words>` answers '
              'in the terminal', file=sys.stderr)
        return 1
    if words:
        talk.request_say(words)
        print(f'piwnica-dashboard: said to the running character ({talk.say_dir()})')
        return 0
    from . import talkbox
    return talkbox.run(cfg)


def cmd_phone(args, cfg):
    """The token for the owner's phone (or voice station with --stacja), as a QR code the Companion app opens."""
    import shutil
    import subprocess

    from . import phone
    sec = cfg.get('wise_one') or {}
    at = phone.listen_at(sec.get('phone_listen'))
    if at is None:
        print('piwnica-dashboard: set [wise_one] phone_listen to the address of this computer on the home network first',
              file=sys.stderr)
        return 1
    stacja = bool(getattr(args, 'stacja', False))
    read_fn = phone.read_station_token if stacja else phone.read_token
    new_fn = phone.new_station_token if stacja else phone.new_token
    path_fn = phone.station_token_path if stacja else phone.token_path
    had = read_fn(sec)
    token = new_fn(sec) if args.new or not had else had
    url = f'http://{at[0]}:{at[1]}'
    link = phone.pair_link(url, token, role='stacja' if stacja else None)
    if shutil.which('qrencode'):  # on stdin: the token stays off the command line
        subprocess.run(['qrencode', '-t', 'ansiutf8', '-m', '2'], input=link.encode(), check=False)
        kind = 'Wise One Stacja' if stacja else 'the Companion app'
        print(f'Scan it with the camera of the phone that has {kind}. It is a key: show it to nobody.')
    else:
        print('(install qrencode to get a QR code)')
    print(f'address: {url}\ntoken:   {path_fn(sec)}'
          + (' (stacja: no restarts/builds)' if stacja else '')
          + (' (new, the old one is out)' if args.new and had else ''))
    return 0


def cmd_wise_one(args, cfg):
    """What Wise One would ask about, the triage verdicts, the lights she may switch and the scheduled starts; --ask-test, --cancel, --triage."""
    import time

    from . import wise_one
    from .collect import t3code
    sec = cfg.get('wise_one') or {}
    if args.ask_test is not None:
        wise_one.request_test(args.ask_test or 'Test dymka: klik w przycisk trafia do logu dashboardu.')
        print(f'piwnica-dashboard: asked the running character to show a test question ({wise_one.ask_path()})')
        return 0
    w = wise_one.WiseOne(sec, log=lambda s: None)
    if args.cancel is not None:
        ok = w.cancel(args.cancel)
        if w.error:
            print(w.error, file=sys.stderr)
            return 1
        print(f'{args.cancel}: ' + ('cancelled' if ok else 'nothing scheduled under this id'))
        return 0 if ok else 1
    now = time.time()
    t3 = t3code.waiting(sec.get('t3_home', '~/.t3'))
    print(f'T3 Code: {len(t3["items"])} waiting' + (f' ({t3["error"]})' if t3.get('error') else ''))
    for it in t3['items']:
        print(f'  {it["kind"]:<9} {it["project"][:24]:<24} {it["title"][:70]}')
    if not sec.get('vikunja_url'):
        print('Vikunja: off ([wise_one] vikunja_url)')
    else:
        vik = vikunja_now(sec)
        if vik.get('error'):
            print(f'Vikunja: {vik["error"]}')
        for d in vik['due']:
            print(f'  due  #{d["id"]:<5} {wise_one.fmt_when(d["due"], now):<16} {"OVERDUE " if d["overdue"] else ""}{d["title"][:60]}')
        for c in vik['candidates']:
            v = w.st['triage'].get(str(c['id']))
            if args.triage and (not v or v.get('updated') != c.get('updated')):
                v = dict(w.triager(c), updated=c.get('updated'), at=now)
                w.reload_if_changed()  # the dashboard may have saved an answer during the triage
                w.st['triage'][str(c['id'])] = v
                w.save()
            verdict = (f'{v["model"]}{"" if v.get("ready", True) else ", not ready"}: {v.get("reason") or ""}'
                       if v else 'not judged yet (--triage)')
            print(f'  task #{c["id"]:<5} {c["repo"][:20]:<20} {c["title"][:50]}\n               -> {verdict}')
    if w.lights is None:
        print('Home Assistant: off ([wise_one] ha_url)')
    else:
        w.lights.look()
        print(f'Home Assistant: {len(w.lights.items)} lights' + (f' ({w.lights.error})' if w.lights.error else ''))
        for x in w.lights.items:
            print(f'  {x["id"]:<28} {x["state"] or "unavailable":<12} {x["name"]}' + (f' ({x["area"]})' if x['area'] else ''))
    for s in w.st['scheduled']:
        print(f'scheduled {s["id"]} {wise_one.fmt_when(s["at"], now)} on {s["model"]}: {s["title"][:60]}')
    for m in sorted(w.st['reminders'], key=lambda m: m['at']):
        print(f'reminder {m["id"]} {wise_one.fmt_when(m["at"], now)}: {m["text"][:80]}')
    for x in w.st['launched'][-5:]:
        print(f'started  {x["task"]} {wise_one.fmt_when(x["at"], now)} on {x["model"]}: thread {x["thread"]}')
    for d, end in w.journal.last(now):
        print(f'action   {d.get("kind")} {wise_one.fmt_when(d["at"], now)}: {end["what"]}: {str(d.get("text"))[:60]}')
    return 0


def cmd_mascot(args, cfg):
    from . import mascot
    from .app import monitors
    if mascot.WebKit2 is None:
        print('piwnica-dashboard: webkit2gtk-4.1 is not installed')
        return 1
    mons = monitors()
    i = config_mod.pick_monitor(mons, cfg['display'].get('monitor', 'auto'))
    if i is None:
        print('piwnica-dashboard: no monitor found')
        return 1
    log = lambda s: print(s, flush=True)  # noqa: E731
    if args.cmd == 'mascot-acts':
        return mascot.write_acts(cfg, mons[i], log=log)
    return mascot.write_holdout(cfg, mons[i], args.out, log=log)


def main(argv=None):
    ap = argparse.ArgumentParser(prog='piwnica-dashboard', description='Animated PCB desktop layer with a system dashboard.')
    ap.add_argument('--version', action='version', version=__version__)
    ap.add_argument('--config', help='config file (default: ~/.config/piwnica-dashboard/config.toml)')
    sub = ap.add_subparsers(dest='cmd')
    sub.add_parser('run', help='start the desktop layer (default)')
    sub.add_parser('detect', help='show detected monitors, GPU, network, disks and sensors')
    inv = sub.add_parser('inventory', help='show Proxmox disk SMART, guest packages and Docker image tags')
    inv.add_argument('--json', action='store_true', help='print raw inventory as JSON')
    upd = sub.add_parser('updates', help='what in the homelab needs an update or an intervention (ariku.pl inventory)')
    upd.add_argument('--all', action='store_true', help='also list everything that is ok')
    upd.add_argument('--json', action='store_true', help='print the view as JSON')
    ust = sub.add_parser('updater', help='status of the ariku.pl Proxmox/LXC updater (read-only)')
    ust.add_argument('--json', action='store_true', help='print the status as JSON')
    cla = sub.add_parser('claude', help='Claude plan limits (5h session, week), as /usage shows them')
    cla.add_argument('--json', action='store_true', help='print the limits as JSON')
    bld = sub.add_parser('builds', help='Forgejo Actions build progress and versions')
    bld.add_argument('--json', action='store_true', help='print the builds view as JSON')
    mh = sub.add_parser('mascot-holdout', help='save the [mascot] character outline as a holdout PNG')
    mh.add_argument('out')
    sub.add_parser('mascot-acts', help='play every [mascot] motion once and leave out the ones the window cuts off')
    ma = sub.add_parser('mascot-act', help='the running character plays these motions/expressions now (e.g. heart_hands love)')
    ma.add_argument('names', nargs='+')
    wo = sub.add_parser('wise-one', help='what Wise One asks about: T3 Code, Vikunja due dates, tasks and their model')
    wo.add_argument('--ask-test', nargs='?', const='', metavar='TEXT', help='show a test question in the running bubble')
    wo.add_argument('--cancel', metavar='ID', help='cancel a scheduled start (the number of the Vikunja task, or the id '
                                                   'listed) or a reminder')
    wo.add_argument('--triage', action='store_true', help='judge the candidates without a verdict now (claude -p)')
    tk = sub.add_parser('talk', help='write to the character: a box on screen, or the words given here')
    tk.add_argument('words', nargs='*', help='what to say; without words a box to type in opens')
    tk.add_argument('--here', action='store_true', help='answer in this terminal instead of the bubble')
    tk.add_argument('--memory', action='store_true',
                    help='what she keeps: the remembered things and the last exchanges')
    tk.add_argument('--forget', type=int, metavar='N', help='drop remembered thing number N (see --memory)')
    ph = sub.add_parser('phone', help='let your phone talk to the character: the token as a QR code')
    ph.add_argument('--new', action='store_true', help='make a new token, the phone that has the old one is locked out')
    ph.add_argument('--stacja', action='store_true',
                    help='separate token for Wise One Stacja (revocable on its own, no server restarts or build reruns)')
    sc = sub.add_parser('screenshot', help='render one frame to a PNG (no window needed)')
    sc.add_argument('out')
    sc.add_argument('--size', default='1200x1920')
    sc.add_argument('--demo', action='store_true', help='dashboard with fake data (no real machine data)')
    sc.add_argument('--holdout')
    sc.add_argument('--wallpaper')
    sc.add_argument('--frames', type=int, default=120)
    sc.add_argument('--seed', type=int, default=1002)
    args = ap.parse_args(argv)
    cfg = config_mod.load(args.config, create=args.cmd in (None, 'run'))
    if args.cmd == 'detect':
        return cmd_detect(cfg)
    if args.cmd == 'screenshot':
        return cmd_screenshot(args, cfg)
    if args.cmd == 'inventory':
        return cmd_inventory(cfg, args.json)
    if args.cmd == 'updates':
        return cmd_updates(cfg, args.all, args.json)
    if args.cmd == 'updater':
        return cmd_updater(cfg, args.json)
    if args.cmd == 'claude':
        return cmd_claude(cfg, args.json)
    if args.cmd == 'builds':
        return cmd_builds(cfg, args.json)
    if args.cmd == 'mascot-act':
        return cmd_mascot_act(args)
    if args.cmd == 'wise-one':
        return cmd_wise_one(args, cfg)
    if args.cmd == 'phone':
        return cmd_phone(args, cfg)
    if args.cmd == 'talk':
        return cmd_talk(args, cfg)
    if args.cmd in ('mascot-holdout', 'mascot-acts'):
        return cmd_mascot(args, cfg)
    try:
        os.nice(10)
    except OSError:
        pass
    from .app import run
    return run(cfg)


if __name__ == '__main__':
    sys.exit(main())
