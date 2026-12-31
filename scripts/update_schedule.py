"""
5チームの公式サイトから試合日程を読み取り、data/games.json を自動で更新する。

- ブローウィンズ : 公式サイトの試合日程一覧(月ごと)
- 丸岡RUCK       : 公式サイトの「対戦スケジュール / 試合結果」の表
- ユナイテッド   : 公式サイトの月間スケジュール(「◯◯KO vs.相手@会場」の行)
- ブルーサンダー : 公式サイトの試合スケジュールの表(見出し「LEAGUE H 2026-27」の年で年を決める)
- ヴェルコスタ   : ホッケージャパンリーグ公式の日程・結果の表(福井の行)。ホーム・アウェイ・中立は会場で決める
                   (Web版だけで使う。Android版のアプリは知らないチームの試合を読み飛ばす)

動き:
- まだ games.json に無い試合 → 新しく追加
- 既にある試合(同じチーム・同じ日付) → 「時間未定」だった開始時刻や
  「調整中」だった会場が決まっていれば更新。RUCKの試合番号(gid)が
  分かれば追記。それ以外(チーム名の表記など)は手で直した内容を尊重して触らない
- サイトから消えた試合は削除しない(延期などで日付が変わった場合は、
  古い方が残るので手で消す)

サイトの構造が変わると読めなくなるので、GitHub Actionsのログを見ながら調整する。
"""

import html as htmllib
import json
import os
import re
import urllib.request
from datetime import datetime, timedelta

import health
import hjl
import leagueh

BASE_DIR = os.path.join(os.path.dirname(__file__), "..", "data")
GAMES_PATH = os.path.join(BASE_DIR, "games.json")

BLOWINDS_LIST_URL = "https://www.fukuiblowinds.com/schedule/list/?year={year}&month={month}&scheduledate=upcoming"
RUCK_URL = "https://ruck-fukui.com/schedules-results"
UNITED_URLS = ["https://fukuiunited.co.jp/team/schedule.php", "https://fukuiunited.co.jp/"]

WEEKDAY_JP = ["月", "火", "水", "木", "金", "土", "日"]
EN_WEEKDAYS = "Mon|Tue|Wed|Thu|Fri|Sat|Sun"
# thunder:福井永平寺ブルーサンダー(男子ハンドボール・リーグH)。日程は公式サイトの試合スケジュールから
# (読めなかったときは manual_schedule.json の分で補う)
# vercosta:ヴェルコスタ福井(男子ホッケー・ホッケー日本リーグ)。日程はホッケージャパンリーグ公式の日程・結果の表から
ID_PREFIX = {"blowinds": "bw", "rac": "rc", "united": "un", "thunder": "th", "vercosta": "vc"}

# ホーム判定に使う会場名のキーワード(ユナイテッド用。RUCKはセーレン・ドリームアリーナのみホーム)
FUKUI_VENUE_WORDS = ["福井", "セーレン", "テクノポート", "9.98", "９．９８", "丸岡", "坂井", "敦賀", "鯖江", "越前", "武生", "三国", "大野", "勝山", "小浜"]

NOW = datetime.utcnow() + timedelta(hours=9)  # 日本時間


# ---------- 共通 ----------

def fetch_html(url: str) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/120.0 Safari/537.36 FukuiTeamsAppBot/1.0"
            )
        },
    )
    with urllib.request.urlopen(req, timeout=20) as res:
        return res.read().decode("utf-8", errors="ignore")


# このページの読み込みに失敗したチーム(消えた試合の判定に使う。一部のページが読めなかったときは判定しない)
FETCH_FAILED = set()


def safe_fetch(name, url):
    try:
        page = fetch_html(url)
        print(f"[INFO] {name}: {url} を取得 ({len(page)} 文字)")
        return page
    except Exception as e:
        print(f"[WARN] {name}: {url} の取得に失敗 {e}")
        FETCH_FAILED.add(name)
        health.fail(f"schedule:{name}", f"{url} の取得に失敗 {e}")
        return None


def html_to_lines(page: str):
    page = re.sub(r"(?is)<(script|style).*?</\1>", "\n", page)
    text = re.sub(r"<[^>]+>", "\n", page)
    text = htmllib.unescape(text).replace("\u3000", " ")
    return [re.sub(r"\s+", " ", ln).strip() for ln in text.splitlines() if ln.strip()]


def clean(text: str) -> str:
    text = htmllib.unescape(re.sub(r"<[^>]+>", " ", text))
    return re.sub(r"\s+", " ", text).strip()


def is_fukui_venue(venue: str) -> bool:
    return any(w in venue for w in FUKUI_VENUE_WORDS)


def valid_time(t: str) -> bool:
    return bool(re.fullmatch(r"\d{1,2}:\d{2}", t or ""))


def make_game(team, y, m, d, time, opponent, venue, is_home, **extra):
    time = time.zfill(5) if valid_time(time) else (time or "時間未定")
    g = {
        "team": team,
        "date": f"{y:04d}-{m:02d}-{d:02d}",
        "time": time,
        "day_of_week": WEEKDAY_JP[datetime(y, m, d).weekday()],
        "opponent": opponent,
        "venue": venue or "調整中",
        "is_home": is_home,
    }
    g.update({k: v for k, v in extra.items() if v})
    return g


def season_start_year(start_month: int) -> int:
    """シーズンが start_month 月に始まる競技の、今シーズンの開始年。"""
    return NOW.year if NOW.month >= start_month - 2 else NOW.year - 1


# ---------- ブローウィンズ ----------

# 一覧の1試合分の並び(タグを外してつないだ文字)。
#   以前:「HOME レギュラーシーズン 福井 福井 12/19 (土) 15:05 location_on 会場 岐阜 岐阜」
#   2026年10月ごろから:「HOME レギュラーシーズン 福井 12/19 (土) 15:05 location_on 会場 岐阜 sports_basketball 試合情報」
#   2026年12月から:日付が「01/20」のように0付き(\d{1,2} で読める)。終わった試合・試合中は
#   「HOME 12/20 (日) 12:05 レギュラーシーズン 福井 81 - 59 …」の並びで、この形には合わない(もう入っている試合なので読まなくてよい)
#   2026/12/24から:アウェイの試合は左右が入れかわり「AWAY レギュラーシーズン 鹿児島 01/20 (水) 19:05 location_on 会場 福井 …」
# のどれにも対応する(チームの名前は1つでも2つでもよく、右のチームの名前の後は同じ名前か「sports_basketball」。
# 「福井」でないほうを相手にする)
BW_PATTERN = re.compile(
    r"(HOME|AWAY)\s+(\S+)\s+(\S+)\s+(?:\3\s+)?(\d{1,2})/(\d{1,2})\s*\(([月火水木金土日])\)\s*"
    r"(\S+)?\s*location_on\s+(.+?)\s+(\S+)\s+(?:\9(?=\s|$)|sports_basketball)"
)


def bw_list_year(y: int, m: int) -> int:
    """公式の試合日程の一覧の year は、シーズンが始まった年(2026-27シーズンの 2027年1月 → year=2026)。
    2026年12月ごろに公式サイトの作りが変わり、それまでの「その月の年」(year=2027&month=1)では
    「スケジュールはありません」と出るようになった(1月以降の試合時間が入らなかった原因)。7月から翌6月までが1シーズン"""
    return y if m >= 7 else y - 1


def scrape_blowinds():
    games = {}
    start = season_start_year(9)  # B.LEAGUEは9月開幕・翌5月ごろ終了
    y, m = NOW.year, NOW.month
    pages_ok = 0
    for _ in range(9):  # 今月から9か月先まで
        page = safe_fetch("BW", BLOWINDS_LIST_URL.format(year=bw_list_year(y, m), month=m))
        if page and not BW_PATTERN.search(" ".join(html_to_lines(page))):
            # 念のため、前の数え方(その月の年)でも見る
            old = safe_fetch("BW", BLOWINDS_LIST_URL.format(year=y, month=m)) if bw_list_year(y, m) != y else ""
            if old and BW_PATTERN.search(" ".join(html_to_lines(old))):
                page = old
        if page:
            pages_ok += 1
            joined = " ".join(html_to_lines(page))
            for mt in BW_PATTERN.finditer(joined):
                home_away, kind, left, mo, d, _dow, time, venue, right = mt.groups()
                if "福井" not in (left, right):
                    print(f"[WARN] BW: {mo}/{d} の試合は、どちらが福井か分からないので読み飛ばします({left} - {right})")
                    continue
                opp = right if left == "福井" else left
                if "プレシーズン" in kind:
                    continue
                mo, d = int(mo), int(d)
                year = start if mo >= 7 else start + 1
                g = make_game("blowinds", year, mo, d, time or "時間未定", opp, venue.strip(), home_away == "HOME")
                games[g["date"]] = g
        m += 1
        if m > 12:
            y, m = y + 1, 1
    print(f"[INFO] BW: {len(games)} 試合を読み取り")
    if not games and pages_ok:
        # ページは読めたのに1試合も読み取れない = サイトの作りが変わった。気づけるように失敗扱いにする
        raise RuntimeError("BW: 試合日程のページは読めたが、試合を1つも読み取れませんでした(サイトの作りが変わった可能性)")
    return list(games.values())


# ---------- 丸岡RUCK ----------

def scrape_ruck():
    page = safe_fetch("RUCK", RUCK_URL)
    if not page:
        return []
    ym = re.search(r"リーグ\s*(\d{4})-\d{2}", clean(page))
    start = int(ym.group(1)) if ym else season_start_year(6)

    games = []
    for row in re.findall(r"(?is)<tr[^>]*>(.*?)</tr>", page):
        cells = re.findall(r"(?is)<td[^>]*>(.*?)</td>", row)
        if len(cells) < 5:
            continue  # 見出し行など
        date_text = clean(cells[1])
        dm = re.search(r"(\d{1,2})月(\d{1,2})日", date_text)
        if not dm:
            continue
        mo, d = int(dm.group(1)), int(dm.group(2))
        year = start if mo >= 5 else start + 1
        time = clean(cells[2])
        opp = clean(cells[3])
        venue = clean(cells[4])
        gid_m = re.search(r"gid=(\d+)", cells[5]) if len(cells) > 5 else None
        if not opp:
            continue
        # RUCKはセーレン・ドリームアリーナ(福井県営体育館)開催だけがホーム。
        # 福井県内の別会場でも、それ以外はすべてアウェイ扱い
        is_home = "セーレン" in venue or "福井県営体育館" in venue
        games.append(make_game("rac", year, mo, d, time, opp, venue, is_home,
                               gid=gid_m.group(1) if gid_m else None))
    print(f"[INFO] RUCK: {len(games)} 試合を読み取り")
    return games


# ---------- 福井永平寺ブルーサンダー ----------

# 公式サイトの試合スケジュールを読めたか
THUNDER_OK = False


def scrape_thunder():
    """公式サイトの試合スケジュールの表。年は表の上の見出し(例「LEAGUE H 2026-27」)から決める"""
    page = safe_fetch("THUNDER", leagueh.CLUB_SCHEDULE_URL)
    if not page:
        raise RuntimeError("公式サイトの試合スケジュールを読めませんでした")
    games = []
    for r in leagueh.club_schedule(page):
        y = leagueh.season_year(r["start_year"], r["month"])
        try:
            games.append(make_game("thunder", y, r["month"], r["day"], r["time"], r["opponent"], r["venue"], r["is_home"]))
        except ValueError:
            print(f"[WARN] THUNDER: 日付を読めない行 {r}")
    print(f"[INFO] THUNDER: {len(games)} 試合を読み取り")
    if games:
        # 公式サイトから読めたときは、manual_schedule.json のブルーサンダーの行は使わない
        # (公式サイトで時刻が変わったときに、手で写した古い時刻に戻さないため)
        global THUNDER_OK
        THUNDER_OK = True
    return games


# ---------- ヴェルコスタ福井 ----------

def home_away_overrides():
    """manual_schedule.json の "home_away_overrides"(ホーム・アウェイ・中立を手で決める試合)。
    {(チーム, 日付): {"is_home": …, "neutral": …}}。会場からの自動の判定が実際と違うときに使う"""
    if not os.path.exists(MANUAL_PATH):
        return {}
    with open(MANUAL_PATH, "r", encoding="utf-8") as f:
        rows = json.load(f).get("home_away_overrides", [])
    return {(r.get("team"), r.get("date")): r for r in rows if isinstance(r, dict) and r.get("team") and r.get("date")}


def scrape_vercosta():
    """ホッケージャパンリーグ公式の日程・結果の表のうち、福井の行(終わった試合も含む今年の全試合)。
    ホーム・アウェイ・中立は会場で決める(hjl.home_away)。例外は manual_schedule.json の home_away_overrides"""
    page = safe_fetch("VERCOSTA", hjl.SCHEDULE_URL)
    if not page:
        # つながらないだけのときは、ほかのチームと同じく今の日程のままにする(「日程」全体を失敗にしない)。
        # 失敗したことは safe_fetch が data/health.json に残し、続けて3回失敗すると Issue で知らせる
        return []
    overrides = home_away_overrides()
    games = []
    for r in hjl.schedule(page):
        y, m, d = (int(x) for x in r["date"].split("-"))
        is_home, neutral = r["is_home"], r["neutral"]
        ov = overrides.get(("vercosta", r["date"]))
        if ov:
            is_home, neutral = bool(ov.get("is_home")), bool(ov.get("neutral")) and not ov.get("is_home")
            print(f"[INFO] VERCOSTA: {r['date']} のホーム・アウェイは手動の指定を使用(is_home={is_home}, neutral={neutral})")
        games.append(make_game("vercosta", y, m, d, r["time"], r["opponent"], r["venue"], is_home,
                               neutral=neutral, stage=hjl.stage_label(r), mid=r["mid"],
                               result_page_url=r["url"] if r["mid"] else None))
    print(f"[INFO] VERCOSTA: {len(games)} 試合を読み取り")
    if not games:
        # シーズンの前(新しい年の日程がまだ載っていない時期)は0試合のことがある
        print("[WARN] VERCOSTA: 日程・結果のページに福井の試合がありませんでした")
    return games


# ---------- 手動の日程(scripts/manual_schedule.json) ----------

MANUAL_PATH = os.path.join(os.path.dirname(__file__), "manual_schedule.json")


def scrape_manual():
    """ポスターなどから手で入れた日程。公式サイトの情報を優先し、足りない試合・時刻・会場だけを補う。"""
    if not os.path.exists(MANUAL_PATH):
        return []
    with open(MANUAL_PATH, "r", encoding="utf-8") as f:
        rows = json.load(f).get("games", [])
    games = []
    for r in rows:
        if r.get("team") == "thunder" and THUNDER_OK:
            continue
        y, m, d = (int(x) for x in r["date"].split("-"))
        # category:トップチーム以外(U-20・サテライトなど)の試合。同じ日に何試合あってもよい
        # neutral:中立の会場での試合(ヴェルコスタのセントラル開催など。Web版で「中立」と出す)
        extra = {"placeholder_until": r.get("placeholder_until"), "placeholder_from": r.get("placeholder_from"),
                 "category": r.get("category"), "neutral": bool(r.get("neutral")) and not r.get("is_home"),
                 # slot:大会などで、トップチームが同じ日に何試合もするときの順番(1, 2, …)
                 "slot": r.get("slot"),
                 # cancel:勝ち進めずに無くなった試合。games.json から消す
                 "cancel": bool(r.get("cancel"))}
        games.append(make_game(r["team"], y, m, d, r.get("time", ""), r["opponent"], r.get("venue", ""),
                               bool(r.get("is_home")), **extra))
    print(f"[INFO] 手動の日程: {len(games)} 件を確認")
    return games


def remove_settled_placeholders(games):
    """仮の行(placeholder_until 付き)は、その期間に本当の試合が入ったら消す。"""
    real = [g for g in games if not g.get("placeholder_until")]
    kept, removed = [], 0
    for g in games:
        until = g.get("placeholder_until")
        start = g.get("placeholder_from") or g["date"]
        if until and any(r["team"] == g["team"] and start <= r["date"] <= until for r in real):
            removed += 1
            print(f"[INFO] 仮の行を削除: {g['id']} {g['date']} {g['opponent']}")
            continue
        kept.append(g)
    games[:] = kept
    return removed


# ---------- 福井ユナイテッド ----------

def parse_united_page(page: str):
    """
    月間スケジュール:  「2026.9」→「6 (Sun)」→「…13:00KO vs.相手@会場」
    トップページ    :  「09.27 (Sun)」→「…11:00KO vs.相手@会場」
    の2種類の並びに対応する。
    """
    lines = html_to_lines(page)
    games = []
    year, month, day = NOW.year, None, None
    i = 0
    while i < len(lines):
        ln = lines[i]
        mh = re.fullmatch(r"(\d{4})\.(\d{1,2})", ln)
        md = re.fullmatch(rf"(\d{{1,2}})\s*\(({EN_WEEKDAYS})\)", ln)
        mmd = re.fullmatch(rf"(\d{{2}})\.(\d{{2}})\s*\(({EN_WEEKDAYS})\)", ln)
        if mh:
            year, month = int(mh.group(1)), int(mh.group(2))
        elif md and month:
            day = int(md.group(1))
        elif mmd:
            month, day = int(mmd.group(1)), int(mmd.group(2))
            # 年をまたぐ表示(12月に1月の予定など)への対応
            year = NOW.year + 1 if month < NOW.month - 6 else NOW.year
        elif re.search(r"\d{1,2}:\d{2}\s*KO", ln) and month and day:
            buf = ln
            j = i + 1
            # 「11:00KO」「vs.相手」「@会場」がタグで別々の行に分かれている場合があるのでつなげる
            # (「vs」が次の行にあるときも読めるようにする)
            while j < len(lines) and j <= i + 3 and (
                "vs" not in buf or "@" not in buf and "＠" not in buf or buf.rstrip().endswith(("@", "＠"))
            ):
                buf += " " + lines[j]
                j += 1
            ev = re.search(r"(\d{1,2}:\d{2})\s*KO\s*vs\.?\s*(.+?)\s*[@＠]\s*(.+)", buf)
            if ev:
                time, opp, venue = ev.group(1), ev.group(2).strip(), ev.group(3).strip()
                games.append(make_game("united", year, month, day, time, opp, venue, is_fukui_venue(venue)))
        i += 1
    return games


UNITED_ASYNC = "https://fukuiunited.co.jp/system/async/async.php"


def united_api_matches():
    """ユナイテッド公式サイトの試合一覧(試合情報ページが読み込んでいるデータ)を全部取る。
    1件ごとに kickoff(「2026/04/05 12:00」)・opponent.name・place(home_away・name)・score などが入っている。"""
    def post(body):
        req = urllib.request.Request(
            UNITED_ASYNC, data=json.dumps(body).encode("utf-8"), method="POST",
            headers={"User-Agent": "Mozilla/5.0 FukuiTeamsAppBot/1.0", "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=20) as res:
            return json.loads(res.read().decode("utf-8", errors="ignore"))

    pt = post({"className": "PostTypes", "method": "get", "slug": ["match"], "post_type_options": True})
    ptid = pt["data"][0]["post_type_id"]
    res = post({"className": "MatchInfo", "method": "get", "post_type_id": [ptid], "category": "",
                "orderby": [{"column": "kickoff", "order": "asc"}], "offset": 0, "limit": 300})
    return res.get("data", []) or []


def scrape_united_api():
    """公式サイトの試合一覧から、今年(ユナイテッドのシーズンは1月〜12月)の全試合を作る。
    すでに終わった試合(過去の試合)も含む。県選手権・天皇杯などのリーグ戦以外も入れる。"""
    games = {}
    for m in united_api_matches():
        ko = m.get("kickoff") or ""
        mk = re.match(r"(\d{4})/(\d{1,2})/(\d{1,2})\s+(\d{1,2}:\d{2})", ko)
        if not mk or int(mk.group(1)) != NOW.year:
            continue
        y, mo, d, time = int(mk.group(1)), int(mk.group(2)), int(mk.group(3)), mk.group(4)
        opp = ((m.get("opponent") or {}).get("name") or "").strip()
        place = m.get("place") or {}
        venue = (place.get("name") or "").strip()
        ha = (place.get("home_away") or "").upper()
        # HOME/AWAY が書かれていない試合(県選手権・天皇杯など)は、会場が福井県内ならホーム扱い
        is_home = True if ha == "HOME" else False if ha == "AWAY" else is_fukui_venue(venue)
        if not opp:
            continue
        g = make_game("united", y, mo, d, time, opp, venue, is_home)
        games[g["date"]] = g
    print(f"[INFO] UNITED: 公式サイトの試合一覧から {len(games)} 試合を読み取り")
    return games


def scrape_united():
    games = {}
    # まず公式サイトの試合一覧(過去の試合も含む今年の全試合)。読めなければ日程ページだけで続ける
    try:
        games.update(scrape_united_api())
    except Exception as e:
        print(f"[WARN] UNITED: 公式サイトの試合一覧の取得に失敗 {e!r}")
        FETCH_FAILED.add("UNITED")
        health.fail("schedule:UNITED", f"公式サイトの試合一覧の取得に失敗 {e!r}")
    pages = []
    first = safe_fetch("UNITED", UNITED_URLS[0])
    if first:
        pages.append(first)
        # 翌月分へのリンクがあればたどる(月送りのリンク先を最大2つ)
        links = []
        for href in re.findall(r'href="([^"]*schedule\.php\?[^"]+)"', first):
            url = htmllib.unescape(href)
            if url.startswith("/"):
                url = "https://fukuiunited.co.jp" + url
            elif not url.startswith("http"):
                url = "https://fukuiunited.co.jp/team/" + url
            if url not in links:
                links.append(url)
        for url in links[:2]:
            p = safe_fetch("UNITED", url)
            if p:
                pages.append(p)
    top = safe_fetch("UNITED", UNITED_URLS[1])
    if top:
        pages.append(top)

    for p in pages:
        for g in parse_united_page(p):
            # 試合一覧(API)で読めた日は、そちらを優先する
            games.setdefault(g["date"], g)
    print(f"[INFO] UNITED: {len(games)} 試合を読み取り")
    return list(games.values())


# ---------- 公式サイトから消えた試合(2026/11/29 追加) ----------

# 名前(ログ・記録で使う)→ games.json のチーム
TEAM_OF = {"BW": "blowinds", "RUCK": "rac", "UNITED": "united", "THUNDER": "thunder", "VERCOSTA": "vercosta"}


def check_missing(games, scraped_by_name):
    """games.json にある明日以降の試合のうち、公式サイトから消えたもの(延期・日程変更の取り残し)を記録する。
    自動では消さない(消すのは手で確認してから)。
    - そのチームのページがすべて読めて、1試合以上読み取れたときだけ判定する
    - サイトに載っている最後の日より先の試合は比べない(まだ載っていない時期のため)
    - トップチーム以外の試合(category)・大会の試合(slot)・仮の行・相手が「未定」の試合(大会の枠だけの行)は比べない
    - 手動の日程(ポスターなどから入れた試合)も比べる。公式サイトで日付が変わったのに手動の行が残る、を見つけるため"""
    tomorrow = (NOW + timedelta(days=1)).strftime("%Y-%m-%d")
    found = 0
    for name, team in TEAM_OF.items():
        scraped = scraped_by_name.get(name)
        if not scraped or name in FETCH_FAILED:
            continue
        dates = {g["date"] for g in scraped}
        last = max(dates)
        for g in games:
            if g.get("team") != team or g.get("category") or g.get("slot") or g.get("placeholder_until") or "未定" in g.get("opponent", ""):
                continue
            d = g.get("date", "")
            if d < tomorrow or d > last or d in dates:
                continue
            found += 1
            note = f"{d} vs {g.get('opponent', '')} が公式サイトの日程にありません(延期・日程変更の可能性)"
            print(f"[WARN] {name}: {g['id']} {note}")
            health.record(f"missing:{g['id']}", ok=False, note=note)
    if not found:
        print("[INFO] 公式サイトから消えた試合はありません")
    return found


# ---------- games.json への反映 ----------

def sort_key_of(g):
    t = g["time"].replace(":", "") if valid_time(g["time"]) else "0000"
    return g["date"].replace("-", "") + "-" + t.zfill(4)


def next_id(games, team):
    prefix = ID_PREFIX[team]
    nums = [int(g["id"][len(prefix):]) for g in games
            if g["id"].startswith(prefix) and g["id"][len(prefix):].isdigit()]
    return f"{prefix}{(max(nums) + 1 if nums else 1):02d}"


def merge_slot(games, s):
    """slot 付きの手動の行(大会などで同じ日に何試合もあるとき)を反映する。"added" / "updated" / None を返す。
    - 同じ日・同じ slot の試合があれば、手動の行の内容(時刻・相手・会場)に合わせる(相手が決まったら行を書き直せばよい)
    - 無ければ、その日の「相手は未定」の試合を1つ、この試合の内容に置き換える(id は変えない。登録済みの記録が切れないように)
    - それも無ければ、新しい試合として足す"""
    day = [g for g in games if g.get("team") == s["team"] and g.get("date") == s["date"] and not g.get("category")]
    g = next((x for x in day if x.get("slot") == s["slot"]), None) \
        or next((x for x in day if not x.get("slot") and "未定" in x.get("opponent", "")), None)
    if s.get("cancel"):
        if g is None or g.get("slot") != s["slot"]:
            return None
        games.remove(g)
        print(f"[INFO] 無くなった試合を削除: {g['id']} {g['date']} {g['opponent']}")
        return "updated"
    if g is None:
        new = {"id": next_id(games, s["team"]), **s, "ticket_status": "情報なし", "ticket_sale_start": "-"}
        new["sort_key"] = sort_key_of(new)
        games.append(new)
        print(f"[INFO] 追加: {new['id']} {new['date']} {new['time']} vs {new['opponent']} @{new['venue']}")
        return "added"
    changes = [k for k in ["time", "opponent", "venue", "is_home", "slot"] if g.get(k) != s.get(k)]
    if bool(g.get("neutral")) != bool(s.get("neutral")):
        changes.append("neutral")
    if not changes:
        return None
    for k in changes:
        if k == "neutral" and not s.get("neutral"):
            g.pop("neutral", None)
        else:
            g[k] = s[k]
    g["sort_key"] = sort_key_of(g)
    print(f"[INFO] 更新: {g['id']} {g['date']} {g['time']} vs {g['opponent']}({', '.join(changes)})")
    return "updated"


def merge(games, scraped, official=True):
    """official=False は手動の日程(manual_schedule.json)。手動の行で公式の会場を上書きしないために使う"""
    added, updated = 0, 0
    for s in scraped:
        if s.get("slot"):
            what = merge_slot(games, s)
            added += what == "added"
            updated += what == "updated"
            continue
        until = s.get("placeholder_until")
        # 仮の行は、その期間にもう本当の試合があれば入れない
        start = s.get("placeholder_from") or s["date"]
        if until and any(g.get("team") == s["team"] and not g.get("placeholder_until")
                         and start <= g.get("date", "") <= until for g in games):
            continue
        if s.get("category"):
            # トップチーム以外の試合は、同じ日・同じ時刻・同じ相手のときだけ同じ試合とみなす(1日に何試合もあるため)
            same = [g for g in games if g.get("team") == s["team"] and g.get("date") == s["date"]
                    and g.get("category") == s["category"] and g.get("time") == s["time"]
                    and g.get("opponent") == s["opponent"]]
        else:
            same = [g for g in games if g.get("team") == s["team"] and g.get("date") == s["date"]
                    and not g.get("category")]
        if not same:
            new = {"id": next_id(games, s["team"]), **s,
                   "ticket_status": "情報なし", "ticket_sale_start": "-"}
            new["sort_key"] = sort_key_of(new)
            games.append(new)
            added += 1
            print(f"[INFO] 追加: {new['id']} {new['date']} {new['time']} vs {new['opponent']} @{new['venue']}")
            continue

        g = same[0]
        changes = []
        # 仮の行と同じ日に本当の試合が見つかったら、仮の行を本当の試合の内容に置き換える
        if g.get("placeholder_until") and not s.get("placeholder_until"):
            for key in ["time", "day_of_week", "opponent", "venue", "is_home", "gid", "neutral", "stage", "mid", "result_page_url"]:
                if s.get(key) is not None:
                    g[key] = s[key]
            g.pop("placeholder_until", None)
            g.pop("placeholder_from", None)
            g["sort_key"] = sort_key_of(g)
            updated += 1
            print(f"[INFO] 仮の行を確定: {g['id']} {g['date']} vs {g['opponent']}")
            continue
        if not valid_time(g.get("time", "")) and valid_time(s["time"]):
            g["time"] = s["time"]
            g["sort_key"] = sort_key_of(g)
            changes.append(f"開始時刻 {s['time']}")
        elif s["team"] in ("blowinds", "thunder", "vercosta") and valid_time(g.get("time", "")) \
                and valid_time(s["time"]) and g["time"] != s["time"]:
            # ブローウィンズ・ブルーサンダー・ヴェルコスタは公式サイトの時刻が正しいので、開始時刻が変わったらそれに合わせる
            changes.append(f"開始時刻 {g['time']}→{s['time']}")
            g["time"] = s["time"]
            g["sort_key"] = sort_key_of(g)
        # 会場:もとが「調整中」「未定」なら、公式で決まった会場にする。
        # ブローウィンズ・ブルーサンダー・ヴェルコスタは公式サイトの会場が正しいので、別の会場に変わったときも合わせる
        # (2026/12/1 追加。ブルーサンダー 12/16 がフレア→セーレン・ドリームアリーナに変わったのに直らなかったため)
        new_venue = s.get("venue") or ""
        # 公式の会場名が、今の名前に「（福井県営体育館）」などを足しただけのときは変えない
        # (2026/12 の公式サイトの作り替えで「アオーレ長岡」→「シティホールプラザ アオーレ長岡」などと長くなったため)
        old_venue = (g.get("venue") or "").replace(" ", "").replace("　", "")
        same_place = bool(old_venue) and old_venue in new_venue.replace(" ", "").replace("　", "")
        if new_venue and not same_place and not any(w in new_venue for w in ["調整中", "未定"]) and new_venue != g.get("venue") \
                and (any(w in g.get("venue", "") for w in ["調整中", "未定"])
                     or (official and s["team"] in ("blowinds", "thunder", "vercosta"))):
            changes.append(f"会場 {g.get('venue', '')}→{new_venue}")
            g["venue"] = new_venue
        if s.get("gid") and not g.get("gid"):
            g["gid"] = s["gid"]
            changes.append(f"gid {s['gid']}")
        if s["team"] == "vercosta" and not s.get("placeholder_until") and not s.get("category") and s.get("mid"):
            # ヴェルコスタ:ホーム・アウェイ・中立(会場からの判定と手動の指定)と、試合の番号・ステージを公式の表に合わせる
            if bool(g.get("is_home")) != bool(s.get("is_home")) or bool(g.get("neutral")) != bool(s.get("neutral")):
                g["is_home"] = bool(s.get("is_home"))
                if s.get("neutral"):
                    g["neutral"] = True
                else:
                    g.pop("neutral", None)
                changes.append("ホーム" if g["is_home"] else "中立" if g.get("neutral") else "アウェイ")
            for key in ["stage", "mid", "result_page_url"]:
                if s.get(key) and g.get(key) != s[key]:
                    g[key] = s[key]
                    changes.append(f"{key} {s[key]}")
        if changes:
            updated += 1
            print(f"[INFO] 更新: {g['id']} {g['date']} ({', '.join(changes)})")
    return added, updated


def main():
    with open(GAMES_PATH, "r", encoding="utf-8") as f:
        games = json.load(f)

    total_added = total_updated = 0
    errors = []
    scraped_by_name = {}
    # 公式サイトを先に読み、最後に手動の日程で足りない分を補う
    for name, scraper in [("BW", scrape_blowinds), ("RUCK", scrape_ruck), ("UNITED", scrape_united),
                          ("THUNDER", scrape_thunder), ("VERCOSTA", scrape_vercosta), ("MANUAL", scrape_manual)]:
        try:
            scraped = scraper()
        except Exception as e:
            # 1チームで失敗しても他のチームの更新は続ける
            print(f"[WARN] {name}: 読み取り中にエラー {e}")
            errors.append(name)
            health.fail(f"schedule:{name}", f"読み取り中にエラー {e}")
            continue
        # 読み取れた試合の数を残す(0件のときに失敗とみなすかは data_health.py で決める)
        health.record(f"schedule:{name}", count=len(scraped))
        scraped_by_name[name] = scraped
        a, u = merge(games, scraped, official=(name != "MANUAL"))
        total_added += a
        total_updated += u

    # 公式サイトから消えた試合を記録する(games.json は変えない)
    try:
        check_missing(games, scraped_by_name)
    except Exception as e:
        print(f"[WARN] 消えた試合の確認に失敗しました: {e!r}")

    removed = remove_settled_placeholders(games)
    if total_added or total_updated or removed:
        games.sort(key=lambda g: (list(ID_PREFIX).index(g.get("team", "blowinds")), g.get("sort_key", "")))
        with open(GAMES_PATH, "w", encoding="utf-8") as f:
            f.write("[\n" + ",\n".join("  " + json.dumps(g, ensure_ascii=False) for g in games) + "\n]\n")
    print(f"[INFO] 追加 {total_added} 件 / 更新 {total_updated} 件")
    if errors:
        # 他のチームの分は保存したうえで、失敗したことを「データの更新状況」に出す
        raise SystemExit(f"[ERROR] 読み取りに失敗: {', '.join(errors)}")


if __name__ == "__main__":
    main()
