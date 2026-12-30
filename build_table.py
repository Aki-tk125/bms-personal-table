#!/usr/bin/env python3
"""bmz-player のスコア/ライブラリと BMS-IR のリコメンド推定難易度から、個人用難易度表(header.json/data.json)を作る。
使い方: python3 -I build_table.py <01_Playerのパス> <BMS-IRのdata.json> <出力フォルダ>
BMS-IR のデータは「リコメンド推定 発狂BMS難易度表」の data.json(月1回更新)。
"""
import sqlite3, json, sys, shutil, tempfile, os, collections, datetime, re, random

# ランプの重み(得意レベルの判定用)。FAILED は 0、NOPLAY は数えない
WEIGHT = {"Failed": 0, "LightAssistEasy": 0.25, "Easy": 0.5, "Normal": 0.75, "Hard": 1, "ExHard": 1, "FullCombo": 1, "Perfect": 1, "Max": 1}
MIN_AVG = 0.3        # 平均点がこの値以上の最も高い★を「得意レベル」とする
MAX_PER_LEVEL = 100  # 各レベルの最大曲数
EXCLUDE_CONFIDENCE = {"低"}   # 除外する信頼度
TARGET_TABLES = (7, 2, 3)     # 対象の難易度表: Satellite / 発狂BMS / NEW GENERATION 発狂
EXCLUDE_TABLES = (10, 13)     # LN難易度 / Luminous に載っている譜面は除外(推定が LN の難しさを反映しないため)
# 得意レベル a に対する★の範囲
WARM = (-3.0, -0.5); FIT = (-0.5, 0.5); CHAL = (0.5, 1.5)

# 表示順。up_* は「今のクリアランプから、1段階上を狙える曲」
LAB = {"warm": "0 ウォーミングアップ", "fit": "1 適正", "chal": "2 挑戦",
       "up_lae": "3 ASSIST EASY→EASY", "up_easy": "4 EASY→NORMAL", "up_normal": "5 NORMAL→HARD"}
UP = {"LightAssistEasy": "up_lae", "Easy": "up_easy", "Normal": "up_normal"}
LAMP_NAME = {None: "未プレイ", "NoPlay": "未プレイ", "Failed": "FAILED", "LightAssistEasy": "ASSIST EASY", "Easy": "EASY", "Normal": "NORMAL"}
# 100件に絞るときの優先順: 未プレイ → FAILED → ASSIST EASY → EASY → NORMAL
LAMP_ORDER = {None: 0, "NoPlay": 0, "Failed": 1, "LightAssistEasy": 2, "Easy": 3, "Normal": 4}

PLAYER, IRFILE, OUT = sys.argv[1], sys.argv[2], sys.argv[3]
PAT = re.compile(r"精密推定 ★(-?[\d.]+) / (.+?) / 信頼度 (.+?) / (表内|表外)")

# --- BMS-IR の推定難易度を読む: md5 -> (★, 信頼度) ---
est, skipped = {}, collections.Counter()
for e in json.load(open(IRFILE, encoding="utf-8")):
    m = PAT.search(e.get("comment", ""))
    if m:
        conf = m.group(3)
        if conf in EXCLUDE_CONFIDENCE: skipped["信頼度低"] += 1; continue
        est[e["md5"]] = (float(m.group(1)), conf, e.get("title", ""), e.get("artist", ""))
    else:   # 元の発狂BMS難易度表の譜面: 元のレベルをそのまま★として使う
        try: est[e["md5"]] = (float(e["level"]), "元表", e.get("title", ""), e.get("artist", ""))
        except (ValueError, KeyError): skipped["レベル不明"] += 1

# --- ライブラリとスコアを読む(一時コピーは必ず削除) ---
DATA = os.path.join(PLAYER, "data"); tmp = tempfile.mkdtemp()
try:
    shutil.copy(os.path.join(DATA, "library.db"), tmp)
    sd = os.path.join(DATA, "profiles", "default")
    for f in ("score.db", "score.db-wal", "score.db-shm"):
        if os.path.exists(os.path.join(sd, f)): shutil.copy(os.path.join(sd, f), tmp)
    l = sqlite3.connect(os.path.join(tmp, "library.db")); s = sqlite3.connect(os.path.join(tmp, "score.db"))
    best = dict(s.execute("select chart_sha256, clear_type from score_best"))
    lamps = collections.defaultdict(list)   # 同じ譜面に複数の記録があるときのため
    for sh, c in s.execute("select chart_sha256, clear_type from score_best"): lamps[sh].append(c)
    chart = {}   # md5 -> (sha256, title, artist)
    for sh, m, t, a in l.execute("select sha256, md5, title, artist from charts"): chart.setdefault(m, (sh, t, a))
    tbl_entries = list(l.execute("select table_id, level, md5 from difficulty_table_entries where table_id in (7,2,3,10,13)"))
    l.close(); s.close()
finally:
    shutil.rmtree(tmp, ignore_errors=True)

# 対象の難易度表(Satellite / 発狂BMS / NG発狂)に載っている譜面だけを使う
target_md5 = {m for t_id, _, m in tbl_entries if t_id in TARGET_TABLES}
for m in [m for m in est if m not in target_md5]: del est[m]; skipped["対象表外"] += 1

# LN系の難易度表に載っている譜面は、推定★が実態とずれるので除外する
ln_md5 = {m for t_id, _, m in tbl_entries if t_id in EXCLUDE_TABLES}
for m in [m for m in est if m in ln_md5]: del est[m]; skipped["LN表掲載"] += 1

# 推定が低すぎる譜面の補正: 難易度表に載っている譜面は、その表の同レベルの★中央値を下限にする(難しい譜面が易しいレベルに混ざるのを防ぐ)
def level_medians(tid):
    g = collections.defaultdict(list)
    for t_id, lv, m in tbl_entries:
        if t_id == tid and m in est and lv.isdigit(): g[lv].append(est[m][0])
    return {lv: sorted(v)[len(v) // 2] for lv, v in g.items() if len(v) >= 3}
floor = collections.defaultdict(float)
for tid in (7, 3):   # 発狂BMS(2)は元のレベルがそのまま★なので補正不要
    med = level_medians(tid)
    for t_id, lv, m in tbl_entries:
        if t_id == tid and m in est and lv in med: floor[m] = max(floor[m], med[lv])
fixed = 0
for m, f in floor.items():
    if est[m][0] < f: est[m] = (f,) + est[m][1:]; fixed += 1
skipped["下限で補正"] = fixed

# --- 得意レベル: 平均点(重み付きクリアランプ)を★に対して単調減少の曲線(等張回帰)で当てはめ、MIN_AVG を下回る手前の★ ---
def isotonic_decreasing(points):
    pts = sorted(points); xs = [x for x, _ in pts]; blocks = []
    for i, (_, y) in enumerate(pts):
        blocks.append([y, 1, [i]])
        while len(blocks) > 1 and blocks[-2][0] < blocks[-1][0]:
            a, b = blocks[-2], blocks[-1]; n = a[1] + b[1]
            blocks[-2:] = [[(a[0] * a[1] + b[0] * b[1]) / n, n, a[2] + b[2]]]
    fit = [0.0] * len(pts)
    for v, _, ix in blocks:
        for i in ix: fit[i] = v
    return xs, fit
def ability(points):
    """曲線が MIN_AVG を下回る境目の★(条件を満たす最後の点と、次の点の中間)"""
    xs, fit = isotonic_decreasing(points)
    last = max((i for i, f in enumerate(fit) if f >= MIN_AVG), default=None)
    if last is None: return None
    return (xs[last] + xs[last + 1]) / 2 if last + 1 < len(xs) else xs[last]
played = [(est[m][0], WEIGHT[best[chart[m][0]]]) for m in est if m in chart and best.get(chart[m][0]) in WEIGHT]
a = ability(played)
random.seed(1); boots = sorted(r for r in (ability([random.choice(played) for _ in played]) for _ in range(300)) if r is not None)
lo, hi = boots[int(len(boots) * .05)], boots[int(len(boots) * .95)]

# --- 譜面の傾向(Claude_Skin の trend_cache.tsv): md5 -> [鍵数, ノーツ数, 密度, 同時押し, 縦連, ディレイ, 軸, ガチ押し, 皿, LN, ギミック] ---
TREND = os.path.join(PLAYER, "data", "skins", "Claude_Skin", "_tools", "trend_cache.tsv")
trend = {}
if os.path.exists(TREND):
    for l in open(TREND, encoding="utf-8"):
        v = l.rstrip("\n").split("\t")
        if len(v) == 12: trend[v[0]] = [float(x) for x in v[2:]]
# 苦手な項目: (trend内の位置, ★の補正量)。苦手: 皿・軸 / やや苦手: 密度・縦連。補正の合計は ADJ_CAP まで
WEAK = {"皿": (7, 0.3), "軸": (5, 0.3), "密度": (1, 0.2), "縦連": (3, 0.2)}
ADJ_CAP = 0.6
PRAC = {"sara": "6 皿・軸練習", "dens": "7 密度・縦連練習"}
PRAC_GROUP = {"sara": ("皿", "軸"), "dens": ("密度", "縦連")}
PRAC_RANGE = (-1.5, 0.0)   # 練習は得意レベルより易しい譜面で行う
# 同じ★(整数に丸めた帯)の中で、その項目が上位1/3(0より大きい)なら「多い」とみなす
bins = collections.defaultdict(list)
for m, (star, *_r) in est.items():
    if m in trend: bins[round(star)].append(m)
thr = {}
for bn, ms in bins.items():
    for name, (ix, _w) in WEAK.items():
        vals = sorted(trend[m][ix] for m in ms)
        thr[(bn, name)] = vals[len(vals) * 2 // 3] if len(vals) >= 9 else None
def pct(m, name):
    """同じ★帯の中でその項目の上位1/3に入っていれば、帯内の順位(0〜1)。入っていなければ None"""
    if m not in trend: return None
    ix = WEAK[name][0]; v = trend[m][ix]; th = thr.get((round(est[m][0]), name))
    if th is None or v <= 0 or v <= th: return None
    return sum(1 for x in bins[round(est[m][0])] if trend[x][ix] <= v) / len(bins[round(est[m][0])])
def weak_tags(m): return [n for n in WEAK if pct(m, n) is not None]
def adjust(m): return min(ADJ_CAP, sum(WEAK[n][1] for n in weak_tags(m)))

# --- 譜面の振り分け(★に苦手の補正を足して判定する) ---
by_level = collections.defaultdict(list); n_owned = 0; cand = []
for m, (star, conf, t0, a0) in est.items():
    if m not in chart: continue
    n_owned += 1
    sha, t1, a1 = chart[m]; ct = best.get(sha); adj = adjust(m); d = star + adj - a
    cand.append((m, star, t0, a0, sha, t1, a1, ct, adj, d))
    if ct in (None, "NoPlay", "Failed"):
        kind = "warm" if WARM[0] <= d < WARM[1] else "fit" if FIT[0] <= d < FIT[1] else "chal" if CHAL[0] <= d < CHAL[1] else None
    elif ct in UP:
        kind = UP[ct] if d < FIT[1] else None   # クリア済み: 適正の上限までなら、ランプ更新を狙える
    else: kind = None
    if not kind: continue
    note = f" / 苦手補正+{adj:.1f}({'・'.join(weak_tags(m))})" if adj else ""
    e = {"md5": m, "sha256": sha, "title": t0 or t1, "artist": a0 or a1, "level": LAB[kind],
         "comment": f"推定★{star:.1f} / 現在:{LAMP_NAME[ct]}{note}", "url": ""}
    by_level[LAB[kind]].append(((LAMP_ORDER.get(ct, 9), abs(d), e["title"]), e))

data, counts, chosen = [], {}, set()
for lab in LAB.values():
    items = sorted(by_level[lab], key=lambda x: x[0])
    counts[lab] = f"{min(len(items), MAX_PER_LEVEL)}/{len(items)}"
    for _, e in items[:MAX_PER_LEVEL]: data.append(e); chosen.add(e["md5"])

# --- 苦手練習レベル: 得意レベルより少し易しい、苦手な項目の多い譜面(上のレベルに載った譜面は除く) ---
prac = collections.defaultdict(list)
for m, star, t0, a0, sha, t1, a1, ct, adj, d in cand:
    if m in chosen or ct not in (None, "NoPlay", "Failed", "LightAssistEasy", "Easy"): continue
    if not (a + PRAC_RANGE[0] <= star < a + PRAC_RANGE[1]): continue
    sc = {g: max([pct(m, n) or 0 for n in names]) for g, names in PRAC_GROUP.items()}
    g = max(sc, key=sc.get)
    if sc[g] == 0: continue
    tags = [n for n in PRAC_GROUP[g] if pct(m, n)]
    e = {"md5": m, "sha256": sha, "title": t0 or t1, "artist": a0 or a1, "level": PRAC[g],
         "comment": f"推定★{star:.1f} / 現在:{LAMP_NAME[ct]} / 練習:{'・'.join(tags)}", "url": ""}
    prac[PRAC[g]].append(((LAMP_ORDER.get(ct, 9), -sc[g], e["title"]), e))
for lab in PRAC.values():
    items = sorted(prac[lab], key=lambda x: x[0])
    counts[lab] = f"{min(len(items), MAX_PER_LEVEL)}/{len(items)}"
    data += [e for _, e in items[:MAX_PER_LEVEL]]
# --- マイルストーン: 現在の段階で、まだ目標ランプに届いていない譜面(他のレベルと重複してよい) ---
# (表の id, レベル, 目標ランプ, 名前, [第1段階, 第2段階, 第3段階の目標曲数])
GOALS = [(2, "2", "Normal", "発狂★2 NORMAL", [30, 40, None]), (2, "3", "Normal", "発狂★3 NORMAL", [None, 20, 30]),
         (2, "4", "Easy", "発狂★4 EASY", [46, 50, None]), (2, "5", "Easy", "発狂★5 EASY", [35, 45, 50]),
         (2, "6", "Easy", "発狂★6 EASY", [None, 15, 25]), (7, "3", "Easy", "sl3 EASY", [120, 150, None]),
         (7, "4", "Easy", "sl4 EASY", [90, 120, 150]), (7, "5", "Easy", "sl5 EASY", [None, 50, 80])]
# 段階ごとの技術練習: (名前, 傾向の項目, ★の範囲)
DRILL = [("縦連練習", "縦連", (0.0, 3.5)), ("皿練習", "皿", (3.5, 4.5)), ("密度練習", "密度", (3.5, 5.0))]
DRILL_MAX = 30
RANK = {"Failed": 1, "AssistEasy": 2, "LightAssistEasy": 2, "Easy": 3, "Normal": 4, "Hard": 5, "ExHard": 6, "FullCombo": 7, "Perfect": 8, "Max": 9}
def lamp(sh):
    return max(lamps.get(sh, []), key=lambda c: RANK.get(c, 0), default=None)
status = []
for tid, lv, target, name, goals in GOALS:
    ms = {m for t_id, v, m in tbl_entries if t_id == tid and v == lv}
    done = sum(1 for m in ms if m in chart and RANK.get(lamp(chart[m][0]), 0) >= RANK[target])
    status.append((ms, target, name, goals, done))
stage = next((i for i in range(3) if any(g[i] and done < g[i] for _, _, _, g, done in status)), 2)
mile = []
def add_level(label, items):
    if not items: return
    mile.append(label)
    counts[label] = f"{min(len(items), MAX_PER_LEVEL)}/{len(items)}"
    data.extend(dict(e, level=label) for _, e in sorted(items, key=lambda x: x[0])[:MAX_PER_LEVEL])
def entry(m, note):
    sh, t, ar = chart[m]; star = est.get(m)
    head = f"推定★{star[0]:.1f} / " if star else ""
    return {"md5": m, "sha256": sh, "title": t, "artist": ar, "comment": f"{head}現在:{LAMP_NAME.get(lamp(sh), lamp(sh))} / {note}", "url": ""}
for ms, target, name, goals, done in status:
    goal = goals[stage]
    print(f"第{stage + 1}段階 {name}: {done}/{goal or '-'}")
    if not goal or done >= goal: continue
    items = []
    for m in ms:
        if m not in chart or RANK.get(lamp(chart[m][0]), 0) >= RANK[target]: continue
        e = entry(m, f"目標:{name} {done}/{goal}")
        items.append(((min(RANK.get(lamp(chart[m][0]), 0), 4), est.get(m, (99,))[0], e["title"]), e))
    add_level(f"M{stage + 1} {name}", items)
dname, key, (dlo, dhi) = DRILL[stage]
drill = [((-pct(m, key), m), entry(m, f"練習:{key}")) for m, v in est.items() if m in chart and dlo <= v[0] <= dhi and pct(m, key)]
add_level(f"M{stage + 1} {dname}", sorted(drill, key=lambda x: x[0])[:DRILL_MAX])

os.makedirs(OUT, exist_ok=True)
json.dump(data, open(os.path.join(OUT, "data.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
json.dump({"name": "個人用難易度表", "symbol": "me", "data_url": "data.json", "level_order": list(LAB.values()) + list(PRAC.values()) + mile},
          open(os.path.join(OUT, "header.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
# 各難易度表で、得意レベルに相当するレベル帯(その表のレベルごとの★中央値が a±0.5 に入るレベル。なければ最も近いレベル)
SYMBOL = {7: ("Satellite", "sl"), 2: ("発狂BMS", "★"), 3: ("NG発狂", "▼")}
def band(tid):
    g = collections.defaultdict(list)
    for t_id, lv, m in tbl_entries:
        if t_id == tid and m in est and lv.isdigit(): g[int(lv)].append(est[m][0])
    med = {lv: sorted(v)[len(v) // 2] for lv, v in g.items() if len(v) >= 3}
    if not med: return "-"
    near = sorted(lv for lv, v in med.items() if abs(v - a) <= 0.5) or [min(med, key=lambda lv: abs(med[lv] - a))]
    sym = SYMBOL[tid][1]
    return f"{sym}{near[0]}" if near[0] == near[-1] else f"{sym}{near[0]}〜{near[-1]}"
levels = {"★尺度": f"★{a:.1f}"}
for tid in (7, 2, 3): levels[SYMBOL[tid][0]] = band(tid)
# README の「得意レベルの履歴」に追記するための記録(update_readme.py が読む)
jst = datetime.timezone(datetime.timedelta(hours=9))
json.dump({"date": datetime.datetime.now(jst).strftime("%Y-%m-%d"), "levels": levels,
           "note": f"90%区間 ★{lo:.1f}〜{hi:.1f}", "total": len(data)},
          open(os.path.join(OUT, "history.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
print(f"推定付き {len(est)} 譜面(除外 {dict(skipped)})、所持 {n_owned}、プレイ済み {len(played)}")
print(f"得意レベル ★{a:.2f}(90%区間 ★{lo:.2f}〜{hi:.2f})")
print("掲載件数/候補件数:", counts, "計", len(data))
