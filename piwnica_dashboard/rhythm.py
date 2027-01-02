"""Wise One's daily rhythm: a morning plan and an evening wrap-up from the data the dashboard already has.

Pure logic, no GTK. Built from T3 Code threads, Vikunja deadlines, the companion "co teraz" calendar points,
reminders, today's launched threads and homelab / build alerts. Once each morning and once each evening, when
the owner has clicked it; wise_one.py keeps the dates in its state file so a restart never repeats a summary.
"""
import time

from .collect.afterlife import iso

DEFAULT_MORNING = [8, 12]
DEFAULT_EVENING = [20, 23]
PANELS = {'now': 'kalendarz', 'builds': 'buildy', 'updates': 'aktualizacje'}  # what of the panels a plan is made from


def _clean(value, limit=80):
    s = ' '.join(str(value if value is not None else '').split())
    return s if len(s) <= limit else s[:limit - 1].rstrip() + '…'


def _day(ts):
    return time.strftime('%Y-%m-%d', time.localtime(ts))


def _hhmm(ts):
    return time.strftime('%H:%M', time.localtime(ts))


def _is_today(ts, now):
    return isinstance(ts, (int, float)) and not isinstance(ts, bool) and _day(ts) == _day(now)


def _form(n, one, few, many):
    return one if n == 1 else few if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else many


def _plural(n, one, few, many):
    return f'{n} {_form(n, one, few, many)}'


def in_window(now, window):
    """True when the local hour of `now` is inside [start, end); [] or equal hours = off."""
    try:
        a, b = (int(v) for v in window)
    except (TypeError, ValueError):
        return False
    h = time.localtime(now).tm_hour
    return (a <= h < b) if a < b else (h >= a or h < b) if a > b else False


def day_of(now, window):
    """The day a window belongs to: after midnight, one that began in the evening is still yesterday's."""
    a, b = (int(v) for v in window)
    return _day(now - 86400) if a > b and time.localtime(now).tm_hour < b else _day(now)


def due_part(now, sec, done):
    """('morning' or 'evening', its day), or None when rhythm is off, outside its hours, or already answered."""
    if not sec.get('rhythm', False):
        return None
    done = done if isinstance(done, dict) else {}
    for part, key, default in (('morning', 'rhythm_morning', DEFAULT_MORNING),
                               ('evening', 'rhythm_evening', DEFAULT_EVENING)):
        window = sec.get(key, default)
        if in_window(now, window) and done.get(part) != day_of(now, window):
            return part, day_of(now, window)
    return None


def _unique_projects(items):
    seen, out = set(), []
    for it in items:
        name = _clean(it.get('project') or 'T3', 40)
        if name and name not in seen:
            seen.add(name)
            out.append(name)
    return out


def _calendar_points(panels, now):
    """(today's upcoming fixed calendar points [(title, ts)], top 'now' title or '')."""
    n = (panels or {}).get('now') or {}
    if not isinstance(n, dict) or n.get('error'):
        return [], ''
    fixed = []
    for f in n.get('fixedSoon') or ():
        if not isinstance(f, dict) or not f.get('title'):
            continue
        ts = iso(f.get('startAt'))
        if ts is not None and _is_today(ts, now) and ts >= now - 900:
            fixed.append((_clean(f['title'], 60), ts))
    fixed.sort(key=lambda x: x[1])
    top = ''
    for q in n.get('now') or ():
        if isinstance(q, dict) and isinstance(q.get('quest'), dict) and q['quest'].get('title'):
            top = _clean(q['quest']['title'], 60)
            break
    return fixed, top


def _homelab_alerts(panels):
    """(urgent updates list, failed builds list)."""
    d = panels if isinstance(panels, dict) else {}
    updates = [i for i in ((d.get('updates') or {}).get('items') or ())
               if isinstance(i, dict) and i.get('status') in ('critical', 'attention')]
    builds = [b for b in ((d.get('builds') or {}).get('items') or ())
              if isinstance(b, dict) and b.get('status') == 'failure']
    return updates, builds


def _blind(panel):
    """A panel that is set up and could not look: its server is away. What it had before stays in it, so that
    proves nothing; the builds say it in each repository's row."""
    return isinstance(panel, dict) and (panel.get('error') not in (None, '', 'no token') or any(
        isinstance(i, dict) and i.get('status') == 'error' for i in panel.get('items') or ()))


def loading(panels):
    """Is one of the panels a plan is made from still waiting for its first answer?"""
    return any((panels.get(key) or {}).get('error') == 'connecting…' for key in PANELS) if isinstance(panels, dict) else False


def build(part, now, t3=None, vik=None, panels=None, reminders=(), launched=()):
    """Morning plan or evening wrap-up: {'head', 'text', 'say', 'mood'}."""
    t3 = t3 if isinstance(t3, dict) else {}
    vik = vik if isinstance(vik, dict) else {}
    waiting = [it for it in (t3.get('items') or ()) if isinstance(it, dict)]
    working = int(t3.get('working') or 0)
    due = [d for d in (vik.get('due') or ()) if isinstance(d, dict)]
    put_off = int(vik.get('put_off') or 0)  # left out of `due`, and no reason to say that nothing is open
    overdue = [d for d in due if d.get('overdue')]
    due_today = [d for d in due if not d.get('overdue') and _is_today(d.get('due'), now)]
    rem_today = sorted((r for r in (reminders or ()) if isinstance(r, dict) and _is_today(r.get('at'), now)
                        and float(r.get('at') or 0) >= now - 60), key=lambda r: float(r['at']))
    fixed_today, top_now = _calendar_points(panels, now)
    updates, builds = _homelab_alerts(panels)
    unknown = [name for name, src, known in (('T3', t3, waiting or working), ('Vikunja', vik, due))
               if src.get('error') and (not known or name == 'Vikunja')]  # old dates are shown, and said to be old
    unknown += [name for key, name in PANELS.items() if _blind((panels or {}).get(key))]

    if part == 'evening':
        return _evening(now, waiting, working, overdue, due_today, rem_today, launched, updates, builds, unknown, put_off)
    return _morning(waiting, working, overdue, due_today, rem_today, fixed_today, top_now, updates, builds, unknown, put_off)


def _but_put_off(n):
    return f'Poza tym, co odłożone ({_plural(n, "termin", "terminy", "terminów")}), nic pilnego'


def _morning(waiting, working, overdue, due_today, rem_today, fixed_today, top_now, updates, builds, unknown=(), put_off=0):
    lines, spoken = [], []

    if fixed_today:
        shown = '; '.join(f'{_hhmm(ts)} {title}' for title, ts in fixed_today[:3])
        lines.append(f'Kalendarz: {shown}.')
        first_title, first_ts = fixed_today[0]
        if len(fixed_today) == 1:
            spoken.append(f'W kalendarzu o {_hhmm(first_ts)}: {first_title}.')
        else:
            spoken.append(f'W kalendarzu {_plural(len(fixed_today), "punkt", "punkty", "punktów")}, '
                          f'najbliższy o {_hhmm(first_ts)}: {first_title}.')
    elif top_now:
        lines.append(f'Na teraz: {top_now}.')
        spoken.append(f'Na teraz: {top_now}.')

    if overdue or due_today:
        parts, sp = [], []
        if overdue:
            parts.append(f'{len(overdue)} po terminie (' + ', '.join(f'#{d["id"]} {_clean(d.get("title"), 45)}'
                                                                     for d in overdue[:2]) + ')')
            sp.append(f'{_plural(len(overdue), "zadanie", "zadania", "zadań")} po terminie')
        if due_today:
            parts.append(f'{len(due_today)} na dziś (' + ', '.join(f'#{d["id"]} {_clean(d.get("title"), 45)}'
                                                                   for d in due_today[:2]) + ')')
            sp.append(f'{_plural(len(due_today), "termin", "terminy", "terminów")} na dziś')
        lines.append('Vikunja: ' + '; '.join(parts) + '.')
        spoken.append('W Vikunji ' + ' i '.join(sp) + '.')

    if rem_today:
        first = rem_today[0]
        lines.append(f'Przypomnienia: {len(rem_today)} (najbliższe {_hhmm(first["at"])}: {_clean(first.get("text"), 50)}).')
        spoken.append(f'Masz dziś {_plural(len(rem_today), "przypomnienie", "przypomnienia", "przypomnień")}, '
                      f'najbliższe o {_hhmm(first["at"])}.')

    if waiting:
        projs = _unique_projects(waiting)
        lines.append(f'T3: {_plural(len(waiting), "wątek czeka", "wątki czekają", "wątków czeka")} '
                     f'({", ".join(projs[:3])}).')
        spoken.append(f'W T3 {_plural(len(waiting), "wątek czeka", "wątki czekają", "wątków czeka")} '
                      f'w projektach {", ".join(projs[:3])}.' if len(projs) > 1
                      else f'W T3 {_plural(len(waiting), "wątek czeka", "wątki czekają", "wątków czeka")} '
                           f'w projekcie {projs[0]}.')
    elif working:
        lines.append(f'T3: w tle {_form(working, "działa", "działają", "działa")} {_plural(working, "wątek", "wątki", "wątków")}.')

    if updates or builds:
        parts, sp = [], []
        if updates:
            names = ', '.join(_clean(u.get('name') or u.get('id'), 30) for u in updates[:2])
            parts.append(f'{_plural(len(updates), "alert", "alerty", "alertów")} ({names})')
            sp.append(_plural(len(updates), 'alert', 'alerty', 'alertów'))
        if builds:
            names = ', '.join(_clean(b.get('name') or b.get('repo'), 30) for b in builds[:2])
            parts.append(f'padnięte buildy: {names}')
            bnames = ', '.join(_clean(b.get('repo') or b.get('name'), 30) for b in builds[:2])
            sp.append(('nie przeszedł build ' if len(builds) == 1 else 'nie przeszły buildy ') + bnames)
        lines.append('Homelab: ' + '; '.join(parts) + '.')
        spoken.append('W homelabie: ' + ', '.join(sp) + '.')

    if unknown:  # what nobody could look at is not "all clear"
        lines.append(f'{", ".join(unknown)}: brak świeżych danych.')
        spoken.append(f'Nie mam teraz świeżych danych z: {", ".join(unknown)}.')
    if not lines:
        text = (f'Dzień dobry! {_but_put_off(put_off)}: żaden wątek nie czeka i nie ma alertów.' if put_off else
                'Dzień dobry! Dziś czysto — bez zaległych terminów, czekających wątków ani alertów.')
        return {'head': 'Plan na dziś', 'text': text, 'say': text, 'mood': 'happy'}

    mood = 'worried' if overdue or any(u.get('status') == 'critical' for u in updates) or builds else 'happy'
    return {'head': 'Plan na dziś', 'text': '\n'.join(lines),
            'say': 'Dzień dobry! Plan na dziś. ' + ' '.join(spoken[:6]), 'mood': mood}


def _started(n):
    if n == 1:
        return 'ruszył 1 wątek'
    return f'ruszyły {n} wątki' if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else f'ruszyło {n} wątków'


def _evening(now, waiting, working, overdue, due_today, rem_today, launched, updates, builds, unknown=(), put_off=0):
    lines, spoken = [], []
    done_today = [x for x in (launched or ()) if isinstance(x, dict) and _is_today(x.get('at'), now)]
    if done_today:
        verb = _started(len(done_today))
        lines.append(f'Dziś {verb} w T3.')
        spoken.append(f'Dziś {verb}.')

    hanging_lines, hanging_say = [], []
    if waiting:
        projs = _unique_projects(waiting)
        hanging_lines.append(f'T3 czeka: {_plural(len(waiting), "wątek", "wątki", "wątków")} ({", ".join(projs[:3])})')
        hanging_say.append(f'{_plural(len(waiting), "wątek", "wątki", "wątków")} w T3')
    if overdue or due_today:
        total = len(overdue) + len(due_today)
        hanging_lines.append(f'Vikunja: {_plural(total, "pilny termin", "pilne terminy", "pilnych terminów")}')
        hanging_say.append(f'{_plural(total, "termin", "terminy", "terminów")} w Vikunji')
    if rem_today:
        hanging_lines.append(f'Przypomnienia: {len(rem_today)}')
        hanging_say.append(_plural(len(rem_today), 'przypomnienie', 'przypomnienia', 'przypomnień'))
    if updates or builds:
        total = len(updates) + len(builds)
        hanging_lines.append(f'Homelab: {_plural(total, "sprawa", "sprawy", "spraw")}')
        hanging_say.append(f'{_plural(total, "alert", "alerty", "alertów")} w homelabie')

    if hanging_lines:
        lines.append('Wisi jeszcze: ' + '; '.join(hanging_lines) + '.')
        spoken.append('Wisi jeszcze: ' + ', '.join(hanging_say) + '.')
    elif working:
        threads = _plural(working, 'wątek', 'wątki', 'wątków')
        lines.append(f'W T3 nadal {_form(working, "działa", "działają", "działa")} {threads}.')
        spoken.append(f'W T3 {_form(working, "pracuje", "pracują", "pracuje")} jeszcze {threads}.')
    elif not unknown:
        calm = f'{_but_put_off(put_off)} nie wisi.' if put_off else 'Wszystko pilne na dziś wygląda na domknięte.'
        lines.append(calm)
        spoken.append(calm)

    if unknown:
        lines.append(f'{", ".join(unknown)}: brak świeżych danych.')
        spoken.append(f'Nie mam teraz świeżych danych z: {", ".join(unknown)}.')
    closing = 'Co dziś domykamy, a co przerzucamy na jutro?'
    lines.append(closing)
    spoken.append(closing)
    return {'head': 'Domknięcie dnia', 'text': '\n'.join(lines),
            'say': 'Wieczorne domknięcie. ' + ' '.join(spoken[:5]), 'mood': 'curious'}
