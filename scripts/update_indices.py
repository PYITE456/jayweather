#!/usr/bin/env python3
"""Daily update of indices.json for the Long-term outlook view.

Sources: NOAA CPC (AO, NAO, PNA with GEFS forecasts), Open-Meteo GFS (EPO and WPO estimated from
500 hPa heights against the NCEP/NCAR 1991-2020 normal; polar-vortex wind at 10 hPa, 60N),
Australian Bureau of Meteorology (MJO). Each index is independent: one failing leaves the others intact.
"""
import csv, io, json, math, os, time, datetime as dt, urllib.request

UA = {'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126 Safari/537.36'}
LOG = []
CLIM = 'clim_z500_v2.json'
# Sample points (all on the 2.5 degree reanalysis grid). Index = south box mean minus north box mean.
BOX = {'epo': {'lon': [-160, -155, -150, -145, -140, -135, -130, -125], 's': [20, 25, 30, 35], 'n': [55, 60, 65]},
       'wpo': {'lon': [140, 150, 160, 170, 180, -170, -160, -150], 's': [25, 30, 35, 40], 'n': [60, 65, 70]},
       # Greenland Blocking Index: mean 500 hPa height over 60-80N, 80-20W (no north box), reported as metres above normal
       'gbi': {'lon': [-80, -70, -60, -50, -40, -30, -20], 's': [60, 65, 70, 75, 80], 'n': []}}


def log(*a):
    s = ' '.join(str(x) for x in a)
    print(s, flush=True)
    LOG.append(s)


def get(url, timeout=180, tries=3):
    err = None
    for k in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
                return r.read()
        except Exception as e:  # noqa
            err = e
            time.sleep(8 + 25 * k)
    raise err


def num(x):
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except Exception:
        return None


def cpc(name, level):
    txt = get(f'https://ftp.cpc.ncep.noaa.gov/cwlinks/norm.daily.{name}.gefs.{level}.120days.csv').decode()
    rows = list(csv.DictReader(io.StringIO(txt)))
    col = name + '_index'
    last = max(r['time'] for r in rows)
    obs, fc = {}, {}
    for r in rows:
        v = num(r[col])
        if v is None:
            continue
        if r['lead'] == '0' and r['member'] == '0':
            obs[r['time']] = v
        if r['time'] == last and r['lead'] != '0':
            fc.setdefault(r['valid_time'], []).append(v)
    o = [[d, round(v, 2)] for d, v in sorted(obs.items())][-45:]
    f = [[d, round(sum(v) / len(v), 2), round(min(v), 2), round(max(v), 2)] for d, v in sorted(fc.items())]
    log(name, 'obs', len(o), 'last', o[-1] if o else None, 'fc', len(f), 'members', len(next(iter(fc.values()))) if fc else 0)
    return {'obs': o, 'fc': f, 'src': 'NOAA CPC; forecast is the GEFS ensemble mean'}


def om(lats, lons, variables, past=40, fc=16, host='api.open-meteo.com/v1/gfs', model='gfs_seamless'):
    url = (f'https://{host}?latitude=' + ','.join(str(x) for x in lats) + '&longitude=' + ','.join(str(x) for x in lons)
           + '&hourly=' + ','.join(variables) + f'&past_days={past}&forecast_days={fc}&timeformat=unixtime&models={model}')
    d = json.loads(get(url))
    if isinstance(d, dict):
        if d.get('error'):
            raise RuntimeError('Open-Meteo: ' + str(d.get('reason')))
        d = [d]
    return d


def daily(times, values):
    """Hourly -> {date: mean}, keeping days with at least 18 hours of data."""
    acc = {}
    for t, v in zip(times, values):
        if v is None:
            continue
        acc.setdefault(dt.datetime.utcfromtimestamp(t).strftime('%Y-%m-%d'), []).append(v)
    return {d: sum(v) / len(v) for d, v in acc.items() if len(v) >= 18}


def split(series):
    today = dt.datetime.utcnow().strftime('%Y-%m-%d')
    items = sorted(series.items())
    return [[d, v] for d, v in items if d < today][-45:], [[d, v] for d, v in items if d >= today]


def build_clim():
    """One-time: daily normal of each box difference from the NCEP/NCAR 1991-2020 long-term mean, and the
    spread of NOAA PSL's own daily EPO/WPO series by calendar month (used to express values in standard deviations)."""
    import numpy as np
    import netCDF4
    base = 'https://downloads.psl.noaa.gov/Datasets/ncep.reanalysis.derived/pressure/'
    path, used = '/tmp/ltm.nc', None
    for name in ['hgt.day.1991-2020.ltm.nc', 'hgt.day.ltm.1991-2020.nc', 'hgt.day.1981-2010.ltm.nc', 'hgt.day.ltm.nc']:
        try:
            data = get(base + name, timeout=600, tries=1)
            if len(data) > 1_000_000:
                open(path, 'wb').write(data)
                used = name
                break
        except Exception as e:  # noqa
            log('ltm candidate failed', name, repr(e)[:120])
    if not used:
        try:
            import re
            page = get(base, tries=1).decode('utf-8', 'replace')
            log('ltm dir hgt files:', sorted(set(re.findall(r'href="(hgt[^"]*)"', page)))[:40])
        except Exception as e:  # noqa
            log('ltm dir listing failed', repr(e)[:120])
        raise RuntimeError('no long-term-mean file found')
    ds = netCDF4.Dataset(path)
    lev = [float(x) for x in ds['level'][:]]
    lat = [float(x) for x in ds['lat'][:]]
    lon = [float(x) for x in ds['lon'][:]]
    hgt = np.ma.filled(ds['hgt'][:, lev.index(500.0), :, :].astype('float64'), np.nan)
    log('ltm', used, 'shape', hgt.shape, 'lat0', lat[0], 'lon0', lon[0])
    out = {'src': used, 'std': {}}
    for k, b in BOX.items():
        def box(lats):
            num_, den = 0, 0
            for la in lats:
                w = math.cos(math.radians(la))
                for lo in b['lon']:
                    num_ = num_ + w * hgt[:, lat.index(float(la)), lon.index(float(lo % 360))]
                    den += w
            return num_ / den
        diff = box(b['s']) - (box(b['n']) if b['n'] else 0)
        n = len(diff)
        sm = [float(np.mean([diff[(i + j) % n] for j in range(-10, 11)])) for i in range(n)]  # 21-day smoothing
        out[k] = [round(x, 1) for x in sm[:365]]
        log(k, 'clim Jan1', out[k][0], 'Jul1', out[k][181], 'days', n)
    for k in ('epo', 'wpo'):
        try:
            txt = get(f'https://downloads.psl.noaa.gov/Public/map/teleconnections/{k}.reanalysis.t10trunc.1948-present.txt', timeout=300).decode()
            by = {m: [] for m in range(1, 13)}
            for line in txt.splitlines():
                p = line.split()
                if len(p) >= 4 and p[0].isdigit() and 1991 <= int(p[0]) <= 2020:
                    v = num(p[3])
                    if v is not None and abs(v) < 2000:
                        by[int(p[1])].append(v)
            out['std'][k] = [round((sum(x * x for x in v) / len(v) - (sum(v) / len(v)) ** 2) ** 0.5, 1) for m, v in sorted(by.items())]
            log(k, 'monthly std', out['std'][k])
        except Exception as e:  # noqa
            log(k, 'std failed', repr(e)[:160])
    json.dump(out, open(CLIM, 'w'))
    return out


def box_series(tag, locs, clim):
    """Daily index per box set from a list of Open-Meteo locations."""
    acc = {}
    for (k, part, la), loc in zip(tag, locs):
        w = math.cos(math.radians(la))
        for d, v in daily(loc['hourly']['time'], loc['hourly']['geopotential_height_500hPa']).items():
            a = acc.setdefault((k, part, d), [0.0, 0.0, 0])
            a[0] += w * v; a[1] += w; a[2] += 1
    out = {}
    for k, b in BOX.items():
        std = clim.get('std', {}).get(k)
        if k not in clim or (k != 'gbi' and not std):
            continue
        need = {p: len(b[p]) * len(b['lon']) for p in ('s', 'n')}
        ser = {}
        for d in sorted({x[2] for x in acc if x[0] == k}):
            s_, n_ = acc.get((k, 's', d)), acc.get((k, 'n', d))
            if not s_ or s_[2] != need['s'] or (need['n'] and (not n_ or n_[2] != need['n'])):
                continue
            day = dt.datetime.strptime(d, '%Y-%m-%d')
            raw = s_[0] / s_[1] - (n_[0] / n_[1] if need['n'] else 0)
            anom = raw - clim[k][min(364, day.timetuple().tm_yday - 1)]
            ser[d] = round(anom) if k == 'gbi' else round(anom / std[day.month - 1], 2)
        out[k] = ser
    return out


def epo_wpo():
    clim = json.load(open(CLIM)) if os.path.exists(CLIM) else build_clim()
    lats, lons, tag = [], [], []
    for k, b in BOX.items():
        for part in ('s', 'n'):
            for la in b[part]:
                for lo in b['lon']:
                    lats.append(la); lons.append(lo); tag.append((k, part, la))
    today = dt.datetime.utcnow().strftime('%Y-%m-%d')
    locs = om(lats, lons, ['geopotential_height_500hPa'], past=40, fc=16)
    if len(locs) != len(tag):
        raise RuntimeError(f'Open-Meteo returned {len(locs)} of {len(tag)} points')
    gfs = box_series(tag, locs, clim)
    ens = {}
    try:  # GEFS ensemble mean reaches about 34 days; preferred for the forecast part
        time.sleep(70)
        elocs = om(lats, lons, ['geopotential_height_500hPa'], past=0, fc=35, host='ensemble-api.open-meteo.com/v1/ensemble', model='ncep_gefs05_ensemble_mean')
        if len(elocs) == len(tag):
            ens = box_series(tag, elocs, clim)
    except Exception as e:  # noqa
        log('GEFS mean failed, using the GFS run for the forecast:', repr(e)[:200])
    res = {}
    for k in BOX:
        if k not in gfs:
            log(k, 'skipped: no normal or spread available')
            continue
        o = [[d, v] for d, v in sorted(gfs[k].items()) if d < today][-45:]
        ef = [[d, v] for d, v in sorted(ens.get(k, {}).items()) if d >= today]
        gf = [[d, v] for d, v in sorted(gfs[k].items()) if d >= today]
        f = ef if len(ef) >= 20 else gf
        log(k, 'obs', len(o), 'last', o[-1] if o else None, 'fc', len(f), 'from', 'GEFS mean' if f is ef else 'GFS run', 'day7', f[7] if len(f) > 7 else None, 'gfs day7', gf[7] if len(gf) > 7 else None, 'last', f[-1] if f else None)
        res[k] = {'obs': o, 'fc': f, 'src': 'Estimated from 500 hPa heights (GFS for recent days, ' + ('GEFS ensemble mean' if f is ef else 'a single GFS run') + ' for the forecast, via Open-Meteo) against the NCEP/NCAR 1991-2020 normal'}
    return res


def strat():
    lons = list(range(-180, 180, 15))
    locs = om([60] * len(lons), lons, ['wind_speed_10hPa', 'wind_direction_10hPa'])
    acc = {}
    for loc in locs:
        h = loc['hourly']
        u = [None if s is None or d is None else -s / 3.6 * math.sin(math.radians(d)) for s, d in zip(h['wind_speed_10hPa'], h['wind_direction_10hPa'])]
        for d, v in daily(h['time'], u).items():
            acc.setdefault(d, []).append(v)
    ser = {d: round(sum(v) / len(v), 1) for d, v in acc.items() if len(v) == len(lons)}
    o, f = split(ser)
    log('strat obs', len(o), 'last', o[-1] if o else None, 'fc', len(f), 'fc last', f[-1] if f else None)
    return {'obs': o, 'fc': f, 'src': 'Zonal-mean wind at 10 hPa, 60N, from the GFS via Open-Meteo'}


def phase_of(r1, r2):
    ang = (math.degrees(math.atan2(r2, r1)) + 360) % 360
    return [5, 6, 7, 8, 1, 2, 3, 4][int(ang // 45) % 8]


def mjo_bom():
    txt = None
    for url in ['http://www.bom.gov.au/climate/mjo/graphics/rmm.74toRealtime.txt', 'https://www.bom.gov.au/climate/mjo/graphics/rmm.74toRealtime.txt']:
        try:
            txt = get(url, tries=2).decode('utf-8', 'replace')
            break
        except Exception as e:  # noqa
            log('bom failed', repr(e)[:120])
    if not txt:
        return [], None
    log('bom tail:', ' || '.join(x[:90] for x in txt.strip().splitlines()[-3:]))
    obs = []
    for line in txt.splitlines():
        p = line.split()
        if len(p) >= 7 and p[0].isdigit() and len(p[0]) == 4:
            r1, r2, ph, am = num(p[3]), num(p[4]), num(p[5]), num(p[6])
            if None in (r1, r2, ph, am) or abs(r1) > 50 or abs(r2) > 50 or am > 50:
                continue
            obs.append([f'{int(p[0]):04d}-{int(p[1]):02d}-{int(p[2]):02d}', round(r1, 2), round(r2, 2), int(ph), round(am, 2)])
    return obs[-45:], 'Australian Bureau of Meteorology RMM index (observed only)'


def mjo_omi():
    """NOAA PSL's OLR-based MJO index. Converted to the usual phase diagram with RMM1 = PC2 and RMM2 = -PC1."""
    best = ([], None)
    for name in ['romi.cpcolr.1x.txt', 'omi.1x.txt']:
        try:
            txt = get('https://psl.noaa.gov/mjo/mjoindex/' + name, timeout=240, tries=2).decode('utf-8', 'replace')
        except Exception as e:  # noqa
            log(name, 'failed', repr(e)[:120])
            continue
        lines = txt.strip().splitlines()
        log(name, 'lines', len(lines), 'head:', lines[0][:90], '| tail:', lines[-1][:90])
        obs = []
        for line in lines:
            p = line.split()
            if len(p) < 6 or not (p[0].isdigit() and len(p[0]) == 4):
                continue
            pc1, pc2 = num(p[-3]), num(p[-2])
            if pc1 is None or pc2 is None or abs(pc1) > 50 or abs(pc2) > 50:
                continue
            r1, r2 = pc2, -pc1
            obs.append([f'{int(p[0]):04d}-{int(p[1]):02d}-{int(p[2]):02d}', round(r1, 2), round(r2, 2), phase_of(r1, r2), round(math.hypot(r1, r2), 2)])
        if obs and (not best[0] or obs[-1][0] > best[0][-1][0]):
            best = (obs[-45:], "NOAA PSL OLR-based MJO index, shown on the usual 8-phase diagram (observed only)")
    return best


def mjo():
    fresh = (dt.datetime.utcnow() - dt.timedelta(days=10)).strftime('%Y-%m-%d')
    cands = []
    for fn in (mjo_bom, mjo_omi):
        try:
            obs, src = fn()
            if obs:
                log(fn.__name__, 'last', obs[-1])
                cands.append((obs, src))
                if obs[-1][0] >= fresh:
                    break
        except Exception as e:  # noqa
            log(fn.__name__, 'error', repr(e)[:160])
    cands = [c for c in cands if c[0][-1][0] >= fresh]
    if not cands:
        raise RuntimeError('no MJO source is current (newest data older than 10 days)')
    obs, src = max(cands, key=lambda c: c[0][-1][0])
    return {'obs': obs, 'fc': [], 'src': src}


def main():
    out = {'updated': dt.datetime.utcnow().strftime('%Y-%m-%dT%H:%M:%SZ'), 'idx': {}, 'errors': {}}
    old = {}
    try:
        old = json.load(open('indices.json')).get('idx', {})
    except Exception:
        pass

    def run(key, fn):
        try:
            r = fn()
            if not r or not r.get('obs'):
                raise RuntimeError('no data returned')
            out['idx'][key] = r
        except Exception as e:  # noqa
            out['errors'][key] = repr(e)[:300]
            log('ERROR', key, repr(e)[:300])
            if key in old and key != 'mjo':  # keep yesterday's values rather than dropping the card
                out['idx'][key] = old[key]

    run('ao', lambda: cpc('ao', 'z1000'))
    run('nao', lambda: cpc('nao', 'z500'))
    run('pna', lambda: cpc('pna', 'z500'))
    run('mjo', mjo)
    run('strat', strat)
    time.sleep(70)  # stay under Open-Meteo's per-minute allowance
    try:
        ew = epo_wpo()
    except Exception as e:  # noqa
        ew = {}
        out['errors']['epo_wpo'] = repr(e)[:300]
        log('ERROR epo_wpo', repr(e)[:300])
    for k in ('epo', 'wpo', 'gbi'):
        if ew.get(k, {}).get('obs'):
            out['idx'][k] = ew[k]
        elif k in old:
            out['idx'][k] = old[k]
    json.dump(out, open('indices.json', 'w'), separators=(',', ':'))
    open('indices_log.txt', 'w').write(out['updated'] + '\n' + '\n'.join(LOG) + '\n')
    log('done:', sorted(out['idx']), 'errors:', out['errors'])


if __name__ == '__main__':
    main()
