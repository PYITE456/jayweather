#!/usr/bin/env python3
"""Pull the home weather station (Ambient Weather) into foothills.json for the Foothills Weather tab.

Reads AMBIENT_API_KEY and AMBIENT_APP_KEY from the environment (GitHub Actions secrets).
Publishes weather numbers only: no keys, device address, station name or coordinates are written or logged.
"""
import json, math, os, sys, time, datetime as dt, urllib.request, urllib.parse, urllib.error
from zoneinfo import ZoneInfo

API, APP = os.environ.get('AMBIENT_API_KEY', '').strip(), os.environ.get('AMBIENT_APP_KEY', '').strip()
BASE = 'https://rt.ambientweather.net/v1'
OUT, LOGF = 'foothills.json', 'foothills_log.txt'
LOG = []


def log(*a):
    s = ' '.join(str(x) for x in a)
    print(s, flush=True)
    LOG.append(s)


def api(path, **params):
    """GET with both keys. Errors are reduced to a status code so the URL (which carries the keys) is never logged."""
    q = urllib.parse.urlencode({'apiKey': API, 'applicationKey': APP, **params})
    code = None
    for k in range(5):
        try:
            with urllib.request.urlopen(urllib.request.Request(f'{BASE}{path}?{q}', headers={'User-Agent': 'jayweather'}), timeout=60) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            code = e.code
            if code in (401, 403):
                break
        except Exception as e:  # noqa
            code = type(e).__name__
        time.sleep(2 + 3 * k)
    raise RuntimeError(f'Ambient API request failed ({code})')


def num(v):
    return v if isinstance(v, (int, float)) and math.isfinite(v) else None


def dew(t, h):
    if t is None or h is None or h <= 0:
        return None
    c = (t - 32) / 1.8
    g = math.log(h / 100) + 17.625 * c / (243.04 + c)
    return round(243.04 * g / (17.625 - g) * 1.8 + 32, 1)


def main():
    if not API or not APP:
        raise RuntimeError('AMBIENT_API_KEY / AMBIENT_APP_KEY secrets are not set')
    devs = api('/devices')
    devs = [d for d in devs if num((d.get('lastData') or {}).get('tempf')) is not None] or devs
    if not devs:
        raise RuntimeError('no station returned')
    dev = devs[0]
    mac, last = dev['macAddress'], dev.get('lastData') or {}
    tz = ZoneInfo(last.get('tz') or 'America/New_York')
    log('stations on account:', len(devs), '| fields in latest reading:', len(last))

    old = {}
    try:
        old = {d['d']: d for d in json.load(open(OUT)).get('days', [])}
    except Exception:
        pass
    # how far back to read: everything on the first run, otherwise back to two days before the newest stored day
    stop = None
    if old:
        newest = max(old)
        stop = (dt.datetime.strptime(newest, '%Y-%m-%d').replace(tzinfo=tz) - dt.timedelta(days=2)).timestamp() * 1000
    recs, end, pages = [], None, 0
    while pages < (400 if not old else 30):
        time.sleep(1.1)  # the API allows one request a second
        batch = api(f'/devices/{mac}', limit=288, **({'endDate': int(end)} if end else {}))
        pages += 1
        if not batch:
            break
        recs.extend(batch)
        oldest = min(r['dateutc'] for r in batch)
        if end is not None and oldest >= end:
            break
        end = oldest - 1
        if stop and oldest < stop:
            break
    log('history pages read:', pages, '| readings:', len(recs))

    by = {}
    for r in recs:
        if num(r.get('dateutc')) is None:
            continue
        by.setdefault(dt.datetime.fromtimestamp(r['dateutc'] / 1000, tz).strftime('%Y-%m-%d'), []).append(r)
    today = dt.datetime.now(tz).strftime('%Y-%m-%d')
    for d, rows in by.items():
        g = lambda k: [num(x.get(k)) for x in rows if num(x.get(k)) is not None]  # noqa
        t = g('tempf')
        if not t:
            continue
        avg = lambda v, n=1: round(sum(v) / len(v), n) if v else None  # noqa
        day = {'d': d, 'n': len(rows), 'hi': max(t), 'lo': min(t), 'avg': avg(t), 'rain': round(max(g('dailyrainin') or [0]), 2),
               'gust': max(g('windgustmph') + g('maxdailygust') or [0]), 'wind': avg(g('windspeedmph')), 'hum': avg(g('humidity'), 0),
               'pres': avg(g('baromrelin'), 2), 'sun': max(g('solarradiation') or [0])}
        if d == today:
            day['p'] = 1  # partial day
        if d not in old or day['n'] >= old[d].get('n', 0) or d == today:
            old[d] = day
    for d in old.values():
        if d['d'] != today:
            d.pop('p', None)
    days = [old[d] for d in sorted(old)][-400:]

    now_ms = num(last.get('dateutc')) or time.time() * 1000
    rec = sorted((r for r in recs if r['dateutc'] >= now_ms - 48 * 3600e3), key=lambda r: r['dateutc'])
    recent = [[r['dateutc'], num(r.get('tempf')), num(r.get('windgustmph')), num(r.get('dailyrainin')), num(r.get('baromrelin'))]
              for r in rec if dt.datetime.fromtimestamp(r['dateutc'] / 1000, tz).minute % 30 == 0]
    last4 = [[r['dateutc'], num(r.get('tempf')), num(r.get('windgustmph'))] for r in rec if r['dateutc'] >= now_ms - 4.1 * 3600e3]  # every reading, last 4 hours
    p3 = [r for r in rec if abs(r['dateutc'] - (now_ms - 3 * 3600e3)) <= 10 * 60e3 and num(r.get('baromrelin')) is not None]
    keys = ['dateutc', 'tempf', 'feelsLike', 'humidity', 'windspeedmph', 'windgustmph', 'winddir', 'maxdailygust', 'baromrelin', 'hourlyrainin',
            'dailyrainin', 'eventrainin', 'weeklyrainin', 'monthlyrainin', 'yearlyrainin', 'solarradiation', 'uv', 'lastRain']
    cur = {k: last.get(k) for k in keys if last.get(k) is not None}
    if isinstance(cur.get('lastRain'), str):
        try:
            cur['lastRain'] = int(dt.datetime.fromisoformat(cur['lastRain'].replace('Z', '+00:00')).timestamp() * 1000)
        except Exception:
            cur.pop('lastRain', None)
    cur['dewPoint'] = num(last.get('dewPoint')) if num(last.get('dewPoint')) is not None else dew(num(last.get('tempf')), num(last.get('humidity')))
    if p3 and num(last.get('baromrelin')) is not None:
        cur['pres3h'] = round(last['baromrelin'] - p3[0]['baromrelin'], 3)
    json.dump({'updated': dt.datetime.utcnow().strftime('%Y-%m-%dT%H:%M:%SZ'), 'tz': str(tz), 'current': cur, 'last4': last4, 'recent': recent, 'days': days},
              open(OUT, 'w'), separators=(',', ':'))
    log('days stored:', len(days), '| first', days[0]['d'] if days else None, '| last', days[-1]['d'] if days else None, '| recent points:', len(recent))


if __name__ == '__main__':
    try:
        main()
    except Exception as e:  # noqa
        log('ERROR', str(e)[:200])
        open(LOGF, 'w').write(dt.datetime.utcnow().strftime('%Y-%m-%dT%H:%M:%SZ') + '\n' + '\n'.join(LOG) + '\n')
        sys.exit(1)
    open(LOGF, 'w').write(dt.datetime.utcnow().strftime('%Y-%m-%dT%H:%M:%SZ') + '\n' + '\n'.join(LOG) + '\n')
