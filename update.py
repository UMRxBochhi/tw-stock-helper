"""台股買賣幫手：每日更新程式。只用 Python 標準函式庫，不需要任何帳號或金鑰。
python3 update.py          抓最新收盤，重算大盤位置與名單；每月營收公布截止後自動重排名單。已經是最新就不動檔案
python3 update.py force    不管是不是最新都重抓
python3 update.py rank     強制重排名單（約 5 到 10 分鐘）
結果寫在 site/data/：list.json（每月名單）、now.json（大盤、前 100 名、交易日曆）、px.json（全市場收盤）
資料：證交所（加權指數、每日收盤、注意股、處置股、休市日）、公開資訊觀測站（月營收、掛牌日）、Yahoo Finance（個股日線、全市場收盤）。"""
import sys, os, re, json, time, zlib, threading, datetime as dt, urllib.request, urllib.parse, urllib.error
from concurrent.futures import ThreadPoolExecutor
from statistics import mean, stdev
UA = {'User-Agent': 'Mozilla/5.0'}; TPE = dt.timezone(dt.timedelta(hours=8)); T0 = time.time(); TW = 'https://www.twse.com.tw/rwd/zh'; MOPS = 'https://mopsov.twse.com.tw'
BUDGET = 1500; HERE = os.path.dirname(os.path.abspath(__file__)); DATA = f'{HERE}/site/data'; TOP, SLOTS, KEEP = 40, 20, 100; HOT_R20, HOT_VOL = 50., 4.; NAMES = {}


def get(u, data=None, n=4, wait=6, to=60):
    err = None
    for k in range(n):
        try:
            q = urllib.request.Request(u, data=urllib.parse.urlencode(data).encode() if data else None, headers=UA)
            with urllib.request.urlopen(q, timeout=to) as r: return r.read()
        except urllib.error.HTTPError as e:
            if e.code in (400, 404): return b''
            err = e
        except Exception as e: err = e
        if k < n-1: time.sleep(wait*(k+1))
    raise RuntimeError(f'{u.split("?")[0]} 抓取失敗：{err}')
def num(x):
    try: return float(str(x).replace(',', '').strip())
    except ValueError: return None
def roc(s): y, m, d = re.split(r'[./]', s.strip())[:3]; return f'{int(y)+1911}{int(m):02d}{int(d):02d}'
def day(s): return dt.date(int(s[:4]), int(s[4:6]), int(s[6:]))
def zh(s, wk=True): d = day(s); return f'{d.month} 月 {d.day} 日' + (f'（{"一二三四五六日"[d.weekday()]}）' if wk else '')
def prev(ym, k=1):
    y, m = divmod(ym, 100); t = y*12 + m-1 - k; return t//12*100 + t % 12 + 1
def load(p, d=None):
    try: return json.load(open(p, encoding='utf-8'))
    except (OSError, ValueError): return d
def save(p, o):                                               # 先寫暫存檔再換上，中途失敗不會留下壞檔
    with open(p + '.t', 'w', encoding='utf-8') as f: json.dump(o, f, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
    os.replace(p + '.t', p)


# ---------- 大盤與行事曆 ----------
def index(months=14):
    now = dt.datetime.now(TPE); ym = now.year*100 + now.month; X = {}
    try:
        for k in range(months):
            for r in json.loads(get(f'{TW}/TAIEX/MI_5MINS_HIST?date={prev(ym, k)}01&response=json', n=3)).get('data') or []: X[roc(r[0])] = num(r[4])
            time.sleep(1.1)
        if X: return dict(sorted(X.items()))
    except Exception as e: print('證交所加權指數抓不到，改用 Yahoo：', e)
    r = json.loads(get('https://query1.finance.yahoo.com/v8/finance/chart/%5ETWII?range=2y&interval=1d'))['chart']['result'][0]; X = {}
    for t, c in zip(r['timestamp'], r['indicators']['quote'][0]['close']):
        d = dt.datetime.fromtimestamp(t, TPE).strftime('%Y%m%d')
        if c and (d < now.strftime('%Y%m%d') or now.hour >= 14): X[d] = round(c, 2)      # 盤中的數字不算
    return {d: X[d] for d in sorted(X) if int(d[:6]) > prev(ym, months)}
def holidays():                                               # 今年和明年都要指定年份抓：證交所年底會把預設換成明年
    y = dt.datetime.now(TPE).year; S = set()
    try:
        for k in (y, y+1): S |= {r[0].replace('-', '') for r in json.loads(get(f'{TW}/holidaySchedule/holidaySchedule?date={k}0101&response=json')).get('data') or [] if not re.search('開始交易|最後交易', r[1])}; time.sleep(1.1)
    except Exception as e: print('休市日曆抓不到，先只排除週末：', e)
    return S
def opening(d, H):                                            # d 當天或之後第一個交易日
    while d.weekday() > 4 or d.strftime('%Y%m%d') in H: d += dt.timedelta(1)
    return d
def next_rank(D, H):                                          # 下一次換名單的日子（每月 10 日或之後第一個交易日）與隔天買進日
    d = day(D); r = opening(d.replace(day=10), H)
    if r <= d: r = opening((d.replace(day=1) + dt.timedelta(32)).replace(day=10), H)
    f = lambda x: x.strftime('%Y%m%d'); return f(r), f(opening(r + dt.timedelta(1), H))
def official(D):                                              # 證交所當日全部上市股：代號 → (收盤, 漲跌價差)
    O = {}
    try: t = get(f'{TW}/afterTrading/STOCK_DAY_ALL?response=csv').decode('utf-8', 'ignore')
    except Exception as e: print('官方每日收盤抓不到，這次全部用 Yahoo：', e); return O
    for l in t.splitlines():
        c = re.findall(r'"([^"]*)"', l)
        if len(c) >= 11 and roc(f'{c[0][:3]}/{c[0][3:5]}/{c[0][5:]}') == D and num(c[8]): O[c[1].strip()] = (num(c[8]), num(c[9])); NAMES[c[1].strip()] = c[2].strip()
    return O
def notices(D):
    a = (day(D) - dt.timedelta(7)).strftime('%Y%m%d'); N, P = {}, {}
    try:
        for r in json.loads(get(f'{TW}/announcement/notice?response=json&startDate={a}&endDate={D}')).get('data') or []: N[r[1].strip()] = N.get(r[1].strip(), 0) + 1
        time.sleep(1.5)
        for r in json.loads(get(f'{TW}/announcement/punish?response=json')).get('data') or []:
            e = re.split('[～~]', r[6])
            if len(e) == 2 and roc(e[1]) >= D: P[r[2].strip()] = roc(e[1])
    except Exception as e: print('注意股／處置股公告抓不到：', e)
    return N, P


# ---------- 個股日線：還原、清理、特徵（與回測相同的定義） ----------
def chart(sym, cache=None):
    p = f'{cache}/{sym}.json' if cache else None
    if p and os.path.exists(p): b = open(p, 'rb').read()
    else:
        b = get(f'https://query{1 + zlib.crc32(sym.encode()) % 2}.finance.yahoo.com/v8/finance/chart/{sym}?range=2y&interval=1d&events=div,splits'); time.sleep(.15)
        if p: open(p + '.t', 'wb').write(b); os.replace(p + '.t', p)
    if not b: return []
    r = (json.loads(b)['chart']['result'] or [{}])[0]; ts = r.get('timestamp')
    if not ts: return []
    q = r['indicators']['quote'][0]; ac = (r['indicators'].get('adjclose') or [{}])[0].get('adjclose') or q['close']; B = {}
    for t, h, c, v, a in zip(ts, q['high'], q['close'], q['volume'], ac):
        if c and v and a and h: B[dt.datetime.fromtimestamp(t, TPE).strftime('%Y%m%d')] = [h, c, v, a]
    B = [[d, *x] for d, x in sorted(B.items())]
    for e in ((r.get('events') or {}).get('splits') or {}).values():      # Yahoo 沒回推的股票分割：照分割比例還原舊價
        d = dt.datetime.fromtimestamp(e['date'], TPE).strftime('%Y%m%d'); i = next((k for k, b in enumerate(B) if b[0] >= d), 0); q = e['numerator']/e['denominator'] if e.get('denominator') else 0
        if i and q > 0 and not .7 < (j := B[i][4]/B[i-1][4]) < 1.4 and .885 < j*q < 1.115:
            for b in B[:i]: b[4] /= q
    return B
def settle(B, c, mk, D, O):                                   # 上市股最後一天一律用證交所官方收盤；官方漲跌為 0 可能是除權息日，不拿來比對
    if mk != 'TW' or c not in O or not B: return B, False
    p, g = O[c]; q = B[-1]; fix = q[0] < D or abs(p/q[2]-1) > .002
    if q[0] < D: B = B + [[D, p, p, 1, q[4]*(p/(p-g) if g and p != g else p/q[2])]]
    elif p != q[2]: B = B[:-1] + [[D, max(p, q[1]), p, q[3], q[4]*p/q[2]]]
    if g and len(B) > 1 and abs(g/(p-g) - (B[-1][4]/B[-2][4]-1)) > .003: B = B[:-1] + [[*B[-1][:4], B[-2][4]*p/(p-g)]]; fix = True
    return B, fix
def clean(B, pos, fresh):                                     # 短暫錯價改用前收；超過漲跌幅上限的還原錯誤，當日報酬歸零。回傳每根 K 棒的（還原收盤, 還原最高, 成交值）
    n = len(B); x = [b[4] for b in B]; bad = [False]*n; L = .10; i = 1
    while i < n:
        a = x[i]/x[i-1] - 1; hit = 0
        if abs(a) > .85*L:
            for k in range(1, 5):
                if i+k >= n: break
                c = x[i+k]/x[i+k-1] - 1
                if a*c < 0 and abs(c) > .85*L and max(abs(a), abs(c)) > L+.012 and abs(x[i+k]/x[i-1]-1) < .4*min(abs(a), abs(c)): hit = k; break
        if hit:
            for j in range(i, i+hit): x[j] = x[i-1]; bad[j] = True
            i += hit
        else: i += 1
    f = 1.; y = x[:1]; F = [1.]
    for i in range(1, n):
        hole = pos[B[i][0]] - pos[B[i-1][0]] - 1; g = 1 + (hole if hole <= 3 else 0); r = x[i]/x[i-1] - 1
        if (r > 1.1**g - 1 + .012 or r < .9**g - 1 - .012) and not (fresh and i <= 6): f /= 1 + r; bad[i] = True
        y.append(x[i]*f); F.append(f)
    return [(y[i], y[i] if bad[i] else B[i][1]*B[i][4]/B[i][2]*F[i], 0. if bad[i] else B[i][2]*B[i][3]) for i in range(n)]
def feats(B, days, fresh=False):
    pos = {d: i for i, d in enumerate(days)}; B = [b for b in B if b[0] in pos]
    if not B: return None
    T = len(days); C = clean(B, pos, fresh); ac, ah, val, ret = [None]*T, [None]*T, [0.]*T, [None]*T; p = None
    for b, (a, h, v) in zip(B, C):
        k = pos[b[0]]; ac[k], ah[k], val[k] = a, h, v; ret[k] = a/p - 1 if p else None; p = a
    for k in range(1, T): ac[k] = ac[k] if ac[k] is not None else ac[k-1]
    H = [h for h in ah[-250:] if h is not None]; R = [r for r in ret[-60:] if r is not None]; at = lambda k: ac[-1]/ac[-1-k] - 1 if T > k and ac[-1-k] else None
    return dict(last=B[-1][0], px=B[-1][2], ac=ac, hi52=ac[-1]/max(H) if len(H) >= 120 else None, r1=at(1), r20=at(20), vol60=stdev(R) if len(R) >= 40 else None, adv20=mean(val[-20:]))


# ---------- 每月重排名單 ----------
def revenue(yms, R, N, MK):                                   # 月營收彙總表：R[年月][代號] = (當月, 去年當月)
    for ym in yms:
        if ym in R: continue
        R[ym] = {}
        for mk in ('sii', 'otc'):
            for k in (0, 1):
                t = get(f'{MOPS}/nas/t21/{mk}/t21sc03_{ym//100-1911}_{ym % 100}_{k}.html', wait=15).decode('cp950', 'ignore')
                for m in re.finditer(r'<tr[^>]*>\s*<td[^>]*>\s*(\d{4})\s*</td>(.*?)</tr>', t, re.S | re.I):
                    c = [re.sub(r'<[^>]+>|&nbsp;', '', x).strip() for x in re.findall(r'<td[^>]*>(.*?)</td>', m.group(2), re.S | re.I)]
                    if len(c) >= 9 and m.group(1) not in R[ym]: R[ym][m.group(1)] = (num(c[1]), num(c[3])); N.setdefault(m.group(1), c[0]); MK.setdefault(m.group(1), mk)
                time.sleep(.8)
def rev_feats(c, ym, R):                                      # 營收驚喜、離近 24 個月高點、年增率
    M = lambda k: next((v for v in ((R.get(prev(ym, k), {}).get(c) or (None,))[0], (R.get(prev(ym, k-12), {}).get(c) or (None, None))[1] if k >= 12 else None) if v is not None), None)
    d = []
    for k in range(13): a = R.get(prev(ym, k), {}).get(c); d.append(a[0]-a[1] if a and a[0] is not None and a[1] is not None else None)
    q = [z for z in d[1:] if z is not None]; sd = stdev(q) if len(q) >= 8 else 0; h = [z for z in (M(k) for k in range(24)) if z is not None]; a = R[ym].get(c) or (None, None)
    return dict(sur=(d[0]-mean(q))/sd if d[0] is not None and sd > 0 else None, hi24=a[0]/max(h) if a[0] is not None and len(h) >= 18 and max(h) > 0 else None, yoy=a[0]/a[1]-1 if a[0] is not None and a[1] and a[1] > 0 else None)
def listed():                                                 # 公司基本資料：代號 → 正式掛牌日
    L = {}
    for mk in ('sii', 'otc'):
        t = get(f'{MOPS}/mops/web/ajax_t51sb01', dict(encodeURIComponent=1, step=1, firstin=1, TYPEK=mk, code=''), wait=15, to=120).decode('utf-8', 'ignore')
        for r in re.findall(r'<tr[^>]*>(.*?)</tr>', t, re.S | re.I):
            c = [re.sub(r'<[^>]+>|&nbsp;|\s+', '', x) for x in re.findall(r'<td[^>]*>(.*?)</td>', r, re.S | re.I)]
            if len(c) > 15 and re.fullmatch(r'\d{4}', c[0]) and re.fullmatch(r'\d{2,3}/\d+/\d+', c[14]): L[c[0]] = roc(c[14])
        time.sleep(2)
    return L
def pct(V):                                                   # 百分位（同分取平均名次），缺值不計
    s = sorted((v, c) for c, v in V.items() if v is not None); n = len(s); P = {}; i = 0
    while i < n:
        j = i
        while j < n and s[j][0] == s[i][0]: j += 1
        for k in range(i, j): P[s[k][1]] = (i+1+j)/2/n
        i = j
    return P
def rank(D, days, ym, cache, O):
    os.makedirs(cache, exist_ok=True); R, N, MK, box = {}, {}, {}, {}
    revenue([ym, prev(ym)], R, N, MK); cover, total = len(R[ym]), len(R[prev(ym)]); print(f'{ym} 營收已公布 {cover} 家（上月 {total} 家）')
    if cover < .9*total: raise RuntimeError(f'{ym} 營收公布不到九成，先不換名單')
    def rest():
        try: box['L'] = listed(); revenue([prev(ym, k) for k in range(13)], R, dict(N), dict(MK))
        except Exception as e: box['err'] = e
    th = threading.Thread(target=rest); th.start(); codes = sorted(c for c in N if c[0] != '0' and not c.startswith('91')); K = {}
    def one(c):
        if time.time() - T0 > BUDGET: return
        try: K[c] = chart(f'{c}.{"TW" if MK[c] == "sii" else "TWO"}', cache)
        except Exception: K[c] = []
    with ThreadPoolExecutor(8) as ex: list(ex.map(one, codes))
    th.join()
    if 'err' in box: raise box['err']
    if len(K) < len(codes): print(f'RERUN 已下載 {len(K)}/{len(codes)} 檔，請用同一個指令再跑一次接續'); sys.exit(3)
    U = {}; L = box['L']; none = sum(not v for v in K.values())
    for c in codes:
        s = L.get(c); B = settle([b for b in K[c] if b[0] <= D and (not s or b[0] >= s)], c, 'TW' if MK[c] == 'sii' else 'TWO', D, O)[0]
        if not B or B[-1][0] != D or (s and s > days[-251]) or (not s and len(B) < 250): continue
        f = feats(B, days)
        if f and f['px'] >= 10 and f['adv20'] >= 2e7: U[c] = {**f, **rev_feats(c, ym, R)}
    if none > .05*len(codes) or not 300 <= len(U) <= 1500: raise RuntimeError(f'股票池異常：{len(U)} 檔、{none} 檔沒有股價，先不換名單')
    P = {k: pct({c: u[k] for c, u in U.items()}) for k in ('sur', 'hi52', 'hi24')}; W = dict(sur=1., hi52=1., hi24=.5)
    S = {c: sum(P[k].get(c, .5)*w for k, w in W.items())/2.5 for c in U if sum(c in P[k] for k in W) >= 2}; o = sorted(S, key=lambda c: (-S[c], c))[:KEEP]
    print(f'股票池 {len(U)} 檔，前 5 名', [N[c] for c in o[:5]])
    return dict(ym=ym, date=D, pool=len(U), cover=cover, total=total, rows=[dict(rank=i+1, code=c, name=N[c], mk='TW' if MK[c] == 'sii' else 'TWO', yoy=None if U[c]['yoy'] is None else round(U[c]['yoy']*100, 1), sur=None if U[c]['sur'] is None else round(U[c]['sur'], 2)) for i, c in enumerate(o)])


# ---------- 全市場收盤（持股只存在使用者的瀏覽器裡，所以每一檔都要備著） ----------
def spark(codes, MK, D):                                      # 近半年收盤，一次 20 檔：代號 → {日期: 收盤}
    G = [codes[i:i+20] for i in range(0, len(codes), 20)]; K = {}
    def one(g):
        b = get(f'https://query{1 + zlib.crc32(g[0].encode()) % 2}.finance.yahoo.com/v8/finance/spark?symbols={",".join(f"{c}.{MK[c]}" for c in g)}&range=6mo&interval=1d', to=30); time.sleep(.2)
        for s, v in (json.loads(b) if b else {}).items(): K[s.split('.')[0]] = {d: round(c, 2) for t, c in zip(v.get('timestamp') or [], v.get('close') or []) if c and (d := dt.datetime.fromtimestamp(t, TPE).strftime('%Y%m%d')) <= D}
    with ThreadPoolExecutor(4) as ex: list(ex.map(one, G))
    return K
def tops(P, pos):                                             # 每檔只留「從那天到現在的最高收盤」會變的日子：[第幾天, 收盤]
    M = []; hi = 0
    for d in sorted(P, reverse=True):
        if d in pos and P[d] > hi: hi = P[d]; M.append([pos[d], hi])
    return M[::-1]
def market_px(D, days, O, st, rows, out):
    last = load(f'{out}/px.json', {}).get('px') or {}; R, N, MK = {}, {}, {}      # 股票代號與名稱：上次的檔案打底，抓得到就更新
    for c, v in last.items(): MK[c] = 'TW' if v[1] else 'TWO'; N[c] = v[0]
    try:
        A, Z = {}, {}; revenue([prev(int(D[:6]), 2)], R, A, Z)
        for c, v in Z.items(): MK[c] = 'TW' if v == 'sii' else 'TWO'; N[c] = A[c]
    except Exception as e:
        if not last: raise
        print('股票清單抓不到，沿用上次的：', e)
    for c in O:
        if re.fullmatch(r'[1-9]\d{3}', c): MK[c] = 'TW'; N[c] = NAMES[c]
    for r in st['rows']: MK[r['code']] = r['mk']; N[r['code']] = r['name']
    codes = sorted(c for c in MK if not c.startswith('91')); K = spark(codes, MK, D); W = days[-130:]; pos = {d: i for i, d in enumerate(W)}; X = {}; own = {r['code']: r for r in rows}
    for c in codes:
        P = K.get(c) or {}
        if c in O: P[D] = O[c][0]
        elif c in own and own[c]['price']: P[D] = own[c]['price']
        T = tops(P, pos)
        if not T: continue
        q = sorted(P); X[c] = [N[c], int(MK[c] == 'TW'), P[q[-1]], round((P[q[-1]]/P[q[-2]]-1)*100, 1) if len(q) > 1 else None, T, *([] if q[-1] == D else [q[-1]])]
    n = {k: sum(v[1] == k for v in X.values()) for k in (1, 0)}
    if n[1] < 900 or n[0] < 700: raise RuntimeError(f'全市場收盤不完整：上市 {n[1]}、上櫃 {n[0]}')
    print(f'全市場收盤：上市 {n[1]} 檔、上櫃 {n[0]} 檔'); return dict(date=D, days=W, px=X)


# ---------- 每日更新 ----------
def run(mode=''):
    out = DATA; force = mode == 'rank'; now = dt.datetime.now(TPE); today = now.strftime('%Y%m%d'); st = load(f'{out}/list.json'); was = load(f'{out}/now.json', {}); H = holidays() | set(was.get('off') or [])      # 休市日抓不到時沿用上次的
    if st is None and not force: raise SystemExit('找不到 site/data/list.json，請先執行 python3 update.py rank')
    if not mode and was.get('date') and not was['market']['pending']:                   # 沒有新的交易日就不用整份重抓；傍晚 5 點前抓的不算，正式收盤價還沒公布
        due = now.date() if now.hour >= 14 else now.date() - dt.timedelta(1)
        while due.weekday() > 4 or due.strftime('%Y%m%d') in H: due -= dt.timedelta(1)
        if was['date'] >= due.strftime('%Y%m%d') and was['market']['checked'] >= f'{due}T17:00': print(f'已經是最新（{was["date"]}），不用更新'); return
    X = index()
    for _ in range(3):                                        # 交易日傍晚還沒看到今天的收盤指數，就等一下再抓
        if list(X)[-1] >= today or now.hour < 14 or opening(now.date(), H) != now.date(): break
        time.sleep(60); X = {**X, **index(1)}
    days = list(X); D = days[-1]; px = list(X.values()); sig = [d for d in days if d[:6] == D[:6] and d[6:] >= '10']; ym = prev(int(D[:6])); changed = False
    if len(days) < 260: raise RuntimeError(f'大盤歷史只有 {len(days)} 天')
    O = official(D); time.sleep(1.5)
    if force or (sig and st['ym'] < ym):
        try: st = rank(D, days, ym, f'{HERE}/cache/{D}', O); changed = True
        except Exception as e:
            if force: raise
            print('警告：名單沒有換，先沿用上一份，下一個交易日會再試。原因：', e)
    N, P = notices(D); rows = []; K = {}
    def one(r):
        try: K[r['code']] = chart(f'{r["code"]}.{r["mk"]}')
        except Exception as e: K[r['code']] = []; print(r['code'], e)
    with ThreadPoolExecutor(4) as ex: list(ex.map(one, st['rows']))
    k = 0; fix = []
    for r in st['rows']:
        c = r['code']; B = [b for b in K[c] if b[0] <= D]
        B, x = settle(B, c, r['mk'], D, O); fix += [c] if x else []
        f = feats(B, days) or {}; pc = lambda v: None if v is None else round(v*100, 1); a = f.get('ac'); i0 = days.index(st['date']) if st['date'] in days else None
        since = a[-1]/a[i0]-1 if a and i0 is not None and a[i0] else None; r20, vol, adv = pc(f.get('r20')), pc(f.get('vol60')), f.get('adv20')
        hot = (r20 is not None and r20 > HOT_R20) or (vol is not None and vol > HOT_VOL); nt = []
        if c in P: nt.append(f'處置中，到 {zh(P[c], False)}')
        if r20 is not None and r20 > HOT_R20: nt.append('近 20 日漲逾 50%')
        elif hot: nt.append('波動過大')
        if since is not None and since >= .10: nt.append('入選後漲逾 10%')
        if c in N: nt.append(f'近一週列注意股 {N[c]} 次')
        if adv is not None and adv < 6e7: nt.append('成交量小')
        if f and f['last'] != D: nt.append('當日無成交')
        if f and f['r1'] is not None and abs(f['r1']) > .112: nt.append('價格待確認')
        if not f: nt.append('抓不到價格')
        rows.append(dict(seq=None, rank=r['rank'], code=c, name=r['name'], market='上市' if r['mk'] == 'TW' else '上櫃', price=f.get('px') and round(f['px'], 2), chg=pc(f.get('r1')), since=pc(since), yoy=r['yoy'], sur=r['sur'], hi52=pc(f.get('hi52')), r20=r20, vol=vol, adv=None if adv is None else round(adv/1e8, 2), buy='過熱不買' if hot else '備取', note='、'.join(nt), _ok=bool(f) and not hot))
    for r in rows:                                            # 可買：前 40 名裡沒過熱的，取前 20 檔；不足才往後補
        if r.pop('_ok') and k < SLOTS and (r['rank'] <= TOP or sum(q['buy'] != '過熱不買' for q in rows if q['rank'] <= TOP) < SLOTS): k += 1; r['seq'] = k; r['buy'] = '可買'
    lost = sum(r['price'] is None for r in rows)
    if lost > 5: raise RuntimeError(f'{lost} 檔抓不到價格，先不更新')
    ma = lambda n: mean(px[-n:]); hi = max(px[-250:]); hd = days[-250:][px[-250:].index(hi)]; nr, nb = next_rank(D, H); nx = opening(day(D) + dt.timedelta(1), H).strftime('%Y%m%d'); pend = bool(sig) and st['ym'] < ym; iso = f'{D[:4]}-{D[4:6]}-{D[6:]}'
    m = dict(key='now', date=iso, day=zh(D), close=round(px[-1]), chg=round((px[-1]/px[-2]-1)*100, 1), ma20=round(ma(20)), ma60=round(ma(60)), hi=round(hi), hiday=zh(hd, False), dd=round((px[-1]/hi-1)*100, 1), state=1 if px[-1] > ma(60) else 2 if px[-1] > ma(20) else 3, nbuy=k, fresh=int(st['date'] == D), pending=int(pend), nextday=zh(nx), listday=zh(st['date'], False), listmonth=st['ym'] % 100, pool=st['pool'], cover=st['cover'], total=st['total'], rankday=zh(nr), rankmonth=(ym if pend else prev(int(nr[:6]))) % 100, buyday=zh(nb), checked=now.isoformat(timespec='seconds'), checkedday=f'{now.month} 月 {now.day} 日 {now:%H:%M}')
    px0 = px; px = market_px(D, days, O, st, rows, out)                 # 全部算完才一起寫檔，任何一步失敗都保留上次的資料
    if changed: save(f'{out}/list.json', st)
    save(f'{out}/px.json', px); save(f'{out}/now.json', dict(date=D, market=m, picks=rows, days=days[-300:], ix=[round(v, 2) for v in px0[-300:]], off=sorted(h for h in H if h > D), list=st['date'], nextrank=nr, nextbuy=nb))
    print(f'OK 資料日 {iso}｜加權 {m["close"]:,}（{m["chg"]:+.1f}%）月線 {m["ma20"]:,} 季線 {m["ma60"]:,}｜狀態 {m["state"]}｜可買 {k} 檔，過熱 {sum(r["buy"] == "過熱不買" for r in rows if r["rank"] <= TOP)} 檔｜名單 {st["ym"]} 營收、{st["date"]} 排名{"（本次重排）" if changed else ""}｜下次 {nr}｜官方收盤 {len(O)} 檔，其中校正 {fix or "無"}｜{time.time()-T0:.0f} 秒')
    if list(X)[-1] < today and opening(now.date(), H) == now.date() and now.hour >= 14: print('注意：今天的收盤資料還沒公布，這次用的是前一個交易日')


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8', line_buffering=True); a = sys.argv[1:]
    if len(a) > 1 or (a and a[0] not in ('force', 'rank')): raise SystemExit(__doc__)
    os.makedirs(DATA, exist_ok=True); run(*a)
