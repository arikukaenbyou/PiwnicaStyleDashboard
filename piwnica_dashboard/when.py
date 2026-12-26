"""Local times in words and out of words: what Wise One says ('dziś 21:00') and what a slot of hers, or the
model behind her answers, names ('jutro 9:00', '+20m', '2027-01-15 18:30')."""
import re
import time

WEEKDAYS = ('pon', 'wt', 'śr', 'czw', 'pt', 'sob', 'nd')


def fmt_when(ts, now):
    """'dziś 21:00', 'jutro 9:00', 'wczoraj 18:00' or 'pon 15.12 18:00' in local time."""
    t, n = time.localtime(ts), time.localtime(now)
    days = (time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 12, 0, 0, 0, 0, -1))
            - time.mktime((n.tm_year, n.tm_mon, n.tm_mday, 12, 0, 0, 0, 0, -1))) // 86400
    hm = f'{t.tm_hour}:{t.tm_min:02d}'
    word = {0: 'dziś', 1: 'jutro', -1: 'wczoraj'}.get(int(days))
    return f'{word} {hm}' if word else f'{WEEKDAYS[t.tm_wday]} {t.tm_mday}.{t.tm_mon:02d} {hm}'


def at_clock(now, hh, mm, day_offset=0):
    n = time.localtime(now)
    return time.mktime((n.tm_year, n.tm_mon, n.tm_mday + day_offset, hh, mm, 0, 0, 0, -1))


def slot_time(slot, now):
    """Unix time of a [wise_one] slot: 'teraz' / 'now', 'HH:MM' (today, or tomorrow once past),
    'jutro HH:MM', '+2h' / '+30m'. None for one that cannot be read."""
    s = str(slot).strip().lower()
    if s in ('teraz', 'now'):
        return now
    m = re.fullmatch(r'\+(\d+)\s*([hm])', s)
    if m:
        return now + int(m.group(1)) * (3600 if m.group(2) == 'h' else 60)
    m = re.fullmatch(r'(jutro\s+|tomorrow\s+)?(\d{1,2}):(\d{2})', s)
    if not m:
        return None
    hh, mm = int(m.group(2)), int(m.group(3))
    if hh > 23 or mm > 59:
        return None
    if m.group(1):
        return at_clock(now, hh, mm, 1)
    t = at_clock(now, hh, mm)
    return t if t > now else at_clock(now, hh, mm, 1)


def read_time(text, now):
    """Unix time of a full local date ('2027-01-15 18:30', a T between them, seconds or not) or of anything
    slot_time() reads. None for neither, and for a day the calendar does not have."""
    s = ' '.join(str(text).split())[:40]
    m = re.fullmatch(r'(\d{4}-\d{1,2}-\d{1,2})[ T](\d{1,2}:\d{2})(?::\d{2})?', s)
    try:
        return time.mktime(time.strptime(f'{m.group(1)} {m.group(2)}', '%Y-%m-%d %H:%M')[:8] + (-1,)) if m else slot_time(s, now)
    except (ValueError, OverflowError):
        return None
