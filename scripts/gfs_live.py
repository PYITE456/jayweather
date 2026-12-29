#!/usr/bin/env python3
"""Pull the newest GFS run for the Jay Peak grid point straight from NOAA (NOMADS) as each forecast hour is posted.

Writes gfs_live.json (newest run plus the one before it) into ./live, which the workflow pushes to the
`live-data` branch. The page reads it from there, so the run tracker can show a run a couple of hours
before Open-Meteo's archive has it. Field names match what the page already uses for Open-Meteo data.
"""
import json, math, os, struct, subprocess, sys, time, datetime as dt, urllib.request, urllib.error

LAT, LON = 44.924, -72.526
LEVELS = [1000, 925, 850, 700, 600, 500]
FHS = list(range(0, 121)) + list(range(123, 385, 3))
OUT = 'live/gfs_live.json'
BUDGET = float(os.environ.get('BUDGET_MIN', '150')) * 60       # how long this job may keep polling
WAIT_NEW = float(os.environ.get('WAIT_NEW_MIN', '0')) * 60     # how long to wait for a run that has not started posting
T0 = time.time()
UA = {'User-Agent': 'jayweather (github.com/PYITE456/jayweather)'}


LOG = []


def log(*a):
    line = dt.datetime.utcnow().strftime('%H:%M:%S') + ' ' + ' '.join(str(x) for x in a)
    print(line, flush=True)
    LOG.append(line)


def url(run, fh):
    d, h = run.strftime('%Y%m%d'), run.strftime('%H')
    q = ('dir=%2Fgfs.' + d + '%2F' + h + '%2Fatmos&file=gfs.t' + h + 'z.pgrb2.0p25.f' + f'{fh:03d}'
         + ''.join(f'&var_{v}=on' for v in ['APCP', 'CPOFP', 'CSNOW', 'CICEP', 'CFRZR', 'TMP', 'HGT', 'RH', 'UGRD', 'VGRD', 'TCDC'])
         + ''.join(f'&lev_{l}=on' for l in ['surface', '2_m_above_ground', '0C_isotherm', 'entire_atmosphere'] + [f'{p}_mb' for p in LEVELS])
         + '&subregion=&toplat=45.75&leftlon=-73.5&rightlon=-71.75&bottomlat=44.25')
    return 'https://nomads.ncep.noaa.gov/cgi-bin/filter_gfs_0p25.pl?' + q


def fetch(run, fh):
    """GRIB bytes for one forecast hour, or None if NOAA has not posted it yet."""
    for k in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url(run, fh), headers=UA), timeout=60) as r:
                b = r.read()
            return b if b[:4] == b'GRIB' else None
        except urllib.error.HTTPError as e:
            if e.code in (403, 404):
                return None
            time.sleep(5 + 10 * k)
        except Exception:
            time.sleep(5 + 10 * k)
    return None


def parse(buf, dump=False):
    """Value at the grid point nearest Jay Peak for every field in the file, keyed by a short name."""
    import eccodes as ec
    out, off = {}, 0
    while True:
        off = buf.find(b'GRIB', off)
        if off < 0 or off + 16 > len(buf):
            break
        n = struct.unpack('>Q', buf[off + 8:off + 16])[0]
        gid = ec.codes_new_from_message(buf[off:off + n])
        off += n
        try:
            g = lambda k: ec.codes_get(gid, k)  # noqa
            key = tuple(ec.codes_get_long(gid, k) for k in ('discipline', 'parameterCategory', 'parameterNumber'))
            sfc, lev, rng, typ = ec.codes_get_long(gid, 'typeOfFirstFixedSurface'), int(g('level')), str(g('stepRange')), str(g('stepType'))
            near = ec.codes_grib_find_nearest(gid, LAT, LON % 360)[0]
            v = float(near['value'])
            if dump:
                log('  field', key, 'surface', sfc, 'level', lev, 'range', rng, typ, 'value', round(v, 3), 'at', round(near['lat'], 2), round(near['lon'], 2))
            if not math.isfinite(v) or abs(v) > 1e15:
                continue
            name = {(0, 0, 0): 'T', (0, 3, 5): 'Z', (0, 1, 1): 'RH', (0, 2, 2): 'U', (0, 2, 3): 'V', (0, 1, 8): 'APCP', (0, 1, 39): 'CPOFP',
                    (0, 1, 36): 'CSNOW', (0, 1, 35): 'CICEP', (0, 1, 34): 'CFRZR', (0, 6, 1): 'TCDC'}.get(key)
            if not name:
                continue
            if name == 'APCP':
                if rng.split('-')[0] == '0':            # the run-total record, not the 6-hour bucket
                    out['APCP'] = v
            elif sfc == 100:
                out[f'{name}{lev}'] = v
            elif sfc == 103 and name == 'T':
                out['T2'] = v
            elif sfc == 1 and name == 'Z':
                out['OROG'] = v
            elif sfc == 4 and name == 'Z':
                out['Z0C'] = v
            elif name == 'TCDC':
                if 'TCDC' not in out or typ == 'instant':
                    out['TCDC'] = v
            elif sfc == 1 and name in ('CPOFP', 'CSNOW', 'CICEP', 'CFRZR'):
                if name not in out or typ == 'instant':
                    out[name] = v
        finally:
            ec.codes_release(gid)
    return out


def assemble(run_ms, raw):
    """Hourly series in the page's (Open-Meteo style) field names from the raw per-forecast-hour values."""
    fhs = sorted(int(k) for k in raw)
    if not fhs or fhs[0] != 0:
        return None
    last = 0
    for a, b in zip(fhs, fhs[1:]):                       # use only the unbroken stretch from hour 0
        if FHS.index(b) != FHS.index(a) + 1:
            break
        last = b
    fhs = [f for f in fhs if f <= last]
    R = {f: raw[str(f)] for f in fhs}
    n = last + 1
    h = {'time': [run_ms // 1000 + i * 3600 for i in range(n)]}
    keys = (['precipitation', 'snowfall', 'rain', 'showers', 'weather_code', 'temperature_2m', 'cloud_cover', 'freezing_level_height',
             'relative_humidity_850hPa', 'relative_humidity_700hPa', 'wind_speed_925hPa', 'wind_direction_925hPa', 'wind_speed_850hPa', 'wind_direction_850hPa']
            + [f'temperature_{p}hPa' for p in LEVELS] + [f'geopotential_height_{p}hPa' for p in LEVELS])
    for k in keys:
        h[k] = [None] * n

    def lerp(a, b, f, k):
        x, y = R[a].get(k), R[b].get(k)
        return None if x is None or y is None else x + (y - x) * f

    def put(i, a, b, f):
        r1 = lambda v, d=1: None if v is None else round(v, d)  # noqa
        t2 = lerp(a, b, f, 'T2'); h['temperature_2m'][i] = r1(None if t2 is None else t2 - 273.15)
        h['cloud_cover'][i] = r1(lerp(a, b, f, 'TCDC'), 0)
        h['freezing_level_height'][i] = r1(lerp(a, b, f, 'Z0C'), 0)
        for p in LEVELS:
            t = lerp(a, b, f, f'T{p}'); h[f'temperature_{p}hPa'][i] = r1(None if t is None else t - 273.15)
            h[f'geopotential_height_{p}hPa'][i] = r1(lerp(a, b, f, f'Z{p}'), 0)
        for p in (850, 700):
            h[f'relative_humidity_{p}hPa'][i] = r1(lerp(a, b, f, f'RH{p}'), 0)
        for p in (925, 850):
            u, v = lerp(a, b, f, f'U{p}'), lerp(a, b, f, f'V{p}')
            if u is not None and v is not None:
                h[f'wind_speed_{p}hPa'][i] = round(math.hypot(u, v) * 3.6, 1)
                h[f'wind_direction_{p}hPa'][i] = round((math.degrees(math.atan2(-u, -v)) + 360) % 360)

    put(0, 0, 0, 0)
    for a, b in zip(fhs, fhs[1:]):
        for i in range(a + 1, b + 1):
            put(i, a, b, (i - a) / (b - a))
        pa, pb = (0.0 if a == 0 else R[a].get('APCP')), R[b].get('APCP')
        if pa is None or pb is None:
            continue
        per = max(0.0, pb - pa) / (b - a)                # mm in each hour of the step
        cp = R[b].get('CPOFP')
        froz = max(0.0, min(1.0, cp / 100)) if cp is not None and cp >= 0 else (1.0 if (R[b].get('CSNOW', 0) >= 0.5 or R[b].get('CICEP', 0) >= 0.5) else 0.0)
        swe, liq, fz = per * froz, per * (1 - froz), R[b].get('CFRZR', 0) >= 0.5
        for i in range(a + 1, b + 1):
            h['precipitation'][i] = round(per, 3)
            h['snowfall'][i] = round(swe * 0.7, 3)       # same convention as Open-Meteo: 0.7 cm per mm of frozen water
            h['rain'][i] = round(liq, 3)
            h['showers'][i] = 0
            h['weather_code'][i] = 66 if fz and liq > 0.01 else 73 if swe > 0.01 else 61 if liq > 0.01 else 3
    return {'run': run_ms, 'fh': last, 'complete': last >= 384, 'elevation': round(R[0].get('OROG', 0)), 'hourly': h}


def publish(state, note):
    runs = []
    for key in sorted(state['raw'], reverse=True)[:2]:
        a = assemble(int(key), state['raw'][key])
        if a:
            runs.append(a)
    os.makedirs('live', exist_ok=True)
    json.dump({'updated': dt.datetime.utcnow().strftime('%Y-%m-%dT%H:%M:%SZ'), 'source': 'NOAA NOMADS GFS 0.25 degree, nearest grid point', 'runs': runs},
              open(OUT, 'w'), separators=(',', ':'))
    json.dump(state, open('live/state.json', 'w'), separators=(',', ':'))
    open('live/log.txt', 'w').write('\n'.join(LOG[-200:]) + '\n')
    if os.environ.get('NO_PUSH'):
        return
    for cmd in (['git', '-C', 'live', 'add', '-A'], ['git', '-C', 'live', 'commit', '-q', '--amend', '-m', note], ['git', '-C', 'live', 'push', '-q', '-f', 'origin', 'live-data']):
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode and cmd[3] == 'commit':
            r = subprocess.run(['git', '-C', 'live', 'commit', '-q', '-m', note], capture_output=True, text=True)
        if r.returncode:
            log('git step failed:', cmd[3], (r.stderr or r.stdout).strip()[:200])
    log('published:', note)


def pull(run, state, until_complete=True, dump=False):
    """Fetch every forecast hour of `run` that is posted and not yet stored. Returns True when the run is complete."""
    key = str(int(run.timestamp() * 1000))
    raw = state['raw'].setdefault(key, {})
    lastpub = time.time()
    while True:
        got = 0
        for fh in FHS:
            if str(fh) in raw:
                continue
            b = fetch(run, fh)
            if b is None:
                break
            vals = parse(b, dump and fh in (0, 7))
            if fh and 'APCP' not in vals:
                log('hour', fh, 'has no run-total precipitation; fields:', sorted(vals)[:30])
            raw[str(fh)] = {k: round(v, 4) for k, v in vals.items()}
            got += 1
            time.sleep(0.4)
            if time.time() - lastpub > 240:
                publish(state, f'GFS {run:%Y-%m-%d %HZ} through hour {fh}'); lastpub = time.time()
        done = all(str(f) in raw for f in FHS)
        if got:
            publish(state, f'GFS {run:%Y-%m-%d %HZ} ' + ('complete' if done else f'through hour {max(int(k) for k in raw)}')); lastpub = time.time()
        if done or not until_complete or time.time() - T0 > BUDGET:
            return done
        time.sleep(75)


def main():
    state = {'raw': {}}
    try:
        state = json.load(open('live/state.json'))
    except Exception:
        pass
    now = dt.datetime.now(dt.timezone.utc)
    cyc = now.replace(hour=now.hour // 6 * 6, minute=0, second=0, microsecond=0)
    cands = [cyc - dt.timedelta(hours=6 * k) for k in range(4)]
    newest = None
    while newest is None:
        for c in cands:
            if fetch(c, 0) is not None:
                newest = c
                break
        key = str(int(newest.timestamp() * 1000)) if newest else None
        fresh = newest is not None and not all(str(f) in state['raw'].get(key, {}) for f in FHS)
        if fresh or time.time() - T0 > WAIT_NEW:
            break
        newest = None if newest != cands[0] else newest    # newest posted run is already stored: wait for the next cycle
        if newest is None:
            time.sleep(90)
    if newest is None:
        log('nothing new to fetch'); return
    log('newest run on NOAA:', newest.strftime('%Y-%m-%d %HZ'))
    prev = newest - dt.timedelta(hours=6)
    pk = str(int(prev.timestamp() * 1000))
    for k in list(state['raw']):                          # keep only the newest run and the one before it
        if k not in (pk, str(int(newest.timestamp() * 1000))):
            del state['raw'][k]
    if not all(str(f) in state['raw'].get(pk, {}) for f in FHS):
        log('filling in the previous run for like-for-like comparison')
        pull(prev, state, until_complete=False)
    done = pull(newest, state, until_complete=True, dump='DUMP' in os.environ)
    log('finished; newest run complete:', done)


if __name__ == '__main__':
    main()
