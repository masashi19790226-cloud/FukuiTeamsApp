"""
3チームの選手の誕生日を集める。build_previews.py から1日1回だけ呼び、data/standings.json の "BIRTHDAYS" に入れる。

- ブローウィンズ: 公式サイトの選手一覧 → 各選手の詳細ページの「生年月日」
- 丸岡RUCK    : 女子Fリーグ公式サイトのクラブページの選手名簿(背番号・氏名・生年月日が1つの表にある)
- ユナイテッド : 公式サイトのチームページ → 各選手の詳細ページ(detail.php?id=)の「生年月日」
- ブルーサンダー: 公式サイトの選手紹介(/staff/)。1ページに全員の背番号・ローマ字・生年月日・身長/体重・出身地・球歴がある

あわせて、選手の詳細ページ・選手紹介にある身長・体重・出身地・出身校も入れる(アプリの選手タブと特集で使う)。
- ブローウィンズ: 身長/体重・出身地・出身校(大学など)。出身高校はBリーグ公式の選手ページ(roster_detail)から
- 丸岡RUCK    : 身長・出身地(公式サイトの選手紹介。体重は載っていない)
- ユナイテッド : 身長/体重・出身地。出身高校は「所属/経歴」の最初の高校・ユース

選手の詳細ページは一度読んだら30日間は読み直さない(誕生日は変わらないため)。
覚え書きは "cache" に入れる(アプリは使わない)。
"""

import hashlib
import html as htmllib
import json
import os
import re
from datetime import datetime, timedelta, timezone

JST = timezone(timedelta(hours=9))

BLOWINDS_SITE = "https://www.fukuiblowinds.com"
BLOWINDS_PLAYERS = BLOWINDS_SITE + "/team/players/"
UNITED_SITE = "https://fukuiunited.co.jp"
UNITED_TEAM = UNITED_SITE + "/team/"
WFL_SITE = "https://w-fleague.jp"
WFL_RUCK_CLUB = WFL_SITE + "/club/maruoka/"
THUNDER_STAFF = "https://www.fukuieiheijihand.co.jp/staff/"

CACHE_DAYS = 30

BLEAGUE_ROSTER = "https://www.bleague.jp/roster_detail/?PlayerID="

# 手で直すプロフィール(公式サイトに載っていない出身高校など)
MANUAL_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "manual_profiles.json")
# ユナイテッドのリーグ戦の記録(standings.json の UNITED.scorers)。背番号はリーグ戦の記録を正にするために読む
STANDINGS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "standings.json")
# ユナイテッド公式サイトの選手一覧の見出し → ポジション
UNITED_POSITIONS = (("GOAL KEEPER", "GK"), ("GOALKEEPER", "GK"), ("DEFENDER", "DF"), ("MIDFIELDER", "MF"), ("FORWARD", "FW"))
MANUAL_KEYS = ("height", "weight", "hometown", "high_school", "school", "position", "reading")


def _load_manual():
    """manual_profiles.json の中身と、その覚え書き(中身が変わったら、その日のうちに作り直すため)"""
    try:
        with open(MANUAL_PATH, encoding="utf-8") as f:
            text = f.read()
        return json.loads(text), hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]
    except FileNotFoundError:
        return {}, ""
    except Exception as e:
        print(f"[WARN] 誕生日: manual_profiles.json を読めませんでした {e!r}")
        return {}, ""

# データの形の版。身長などを足したときに上げると、その日のうちに作り直す
# 7: ブルーサンダーの選手を追加
# 8: 丸岡RUCKの選手のXのアカウント(x)を追加
# 9: ユナイテッド・ブルーサンダーの選手の経歴(career)と、選手紹介の短い項目(qa:趣味・座右の銘など)を追加
VERSION = 12  # 12: 写真がまだ無いブローウィンズの新加入選手も、見出しと「#24」から名前・背番号を入れる(2026/12/12)
# 11: 丸岡RUCKの出身地が公式の選手紹介に無いときは女子Fリーグの名簿の「出身」を使う(2026/12/11)
# 10: ユナイテッドの背番号・ポジションを公式サイトの選手一覧から入れる(2026/12/1)


def _text(fragment: str) -> str:
    t = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", fragment, flags=re.S | re.I)
    t = re.sub(r"<br\s*/?>|</p>|</li>|</div>|</h\d>|</tr>|</dt>|</dd>|</td>|</th>", "\n", t, flags=re.I)
    t = re.sub(r"<[^>]+>", " ", t)
    t = htmllib.unescape(t)
    t = re.sub(r"[ \t　]+", " ", t)
    return re.sub(r"\n\s*\n+", "\n", t).strip()


_LATIN_WORD = r"[A-Za-z][A-Za-z'’.\-]*"
_POSITION_RE = re.compile(r"^(?:PG|SG|SF|PF|C|G|F|GK|FP|FW|MF|DF)(?:/(?:PG|SG|SF|PF|C|G|F))*$")


def _romaji(text: str) -> str:
    """ローマ字の名前を「Yoshiaki Fujinaga」の形にそろえる(すべて大文字・小文字の表記も)"""
    t = re.sub(r"\s+", " ", text or "").strip()
    return t.title() if re.search(r"[A-Za-z]", t) else ""


def _reading_blowinds(body: str, name: str) -> str:
    """ブローウィンズ公式の選手ページから読み方(ローマ字)。名前の行のすぐ後の「YOSHIAKI FUJINAGA PG」のような行"""
    key = re.sub(r"[\s　#]+", "", name)
    if not key:
        return ""
    lines = [ln.strip() for ln in body.split("\n")]
    for i, ln in enumerate(lines):
        if re.sub(r"[\s　#]+", "", ln) != key:
            continue
        for nxt in lines[i + 1:i + 4]:
            # ポジションは「PF/C」のように / が入ることがある
            if re.fullmatch(rf"{_LATIN_WORD}(?: {_LATIN_WORD})+(?: [A-Z]{{1,2}}(?:/[A-Z]{{1,2}})+)?", nxt):
                words = nxt.split(" ")
                if len(words) > 2 and _POSITION_RE.match(words[-1]):
                    words = words[:-1]  # 後ろのポジション(PG など)は除く
                return _romaji(" ".join(words))
    return ""


def _reading_before_name(body: str, name: str) -> str:
    """名前のすぐ前にあるローマ字(ユナイテッド公式の「Takuya SUGIMOTO杉本 拓也」の形)"""
    chars = [c for c in re.sub(r"[\s　]+", "", name)]
    if not chars:
        return ""
    pattern = rf"({_LATIN_WORD}(?:[ ]+{_LATIN_WORD})+)\s*" + r"[\s　]*".join(re.escape(c) for c in chars)
    m = re.search(pattern, body)
    return _romaji(m.group(1)) if m else ""


def _birthday_in(text: str):
    """「生年月日 2000年3月14日」「生年月日 2000.03.14」などから 2000-03-14。無ければ None"""
    m = re.search(r"生年月日\s*[:：]?\s*(\d{4})\s*[年./-]\s*(\d{1,2})\s*[月./-]\s*(\d{1,2})", text)
    if not m:
        return None
    return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"


def _profile(text: str) -> dict:
    """選手ページの文字から 身長・体重・出身地・出身校。
    例「身長 / 体重 175cm / 75kg」「身長／体重: 179cm／75kg」「出身地 兵庫県」「出身校 東海大学」。
    読み取れないもの・ありえない数字は空にする"""
    out = {"height": "", "weight": "", "hometown": "", "school": "", "position": ""}
    m = re.search(r"ポジション\s*[:：]?\s*\n?\s*(GK|FP|DF|MF|FW|PG|SG|SF|PF|C|G|F)(?:\s*/\s*(?:PG|SG|SF|PF|C|G|F))?\b", text)
    if m:
        # 「C/PF」のような2つのポジションもそのまま(空白は取る)
        out["position"] = re.sub(r"\s+", "", text[m.start(1):m.end()])
    m = re.search(r"身長[^\d\n]{0,20}\n?[^\d\n]{0,10}(\d{3}(?:\.\d)?)\s*cm", text)
    if m and 140 <= float(m.group(1)) <= 235:
        out["height"] = m.group(1)
    m = re.search(r"体重[^\d]{0,30}?(?:\d{3}(?:\.\d)?\s*cm\s*[/／]\s*)?(\d{2,3}(?:\.\d)?)\s*kg", text)
    if m and 35 <= float(m.group(1)) <= 160:
        out["weight"] = m.group(1)
    for key, label in (("hometown", "出身地"), ("school", "出身校")):
        m = re.search(label + r"\s*[:：]?\s*\n?\s*([^\n]{1,30})", text)
        if m:
            v = m.group(1).strip()
            # 次の項目名や数字を拾ってしまったときは使わない
            if v and not re.search(r"\d|生年月日|身長|体重|血液型|出身|国籍|未記入", v):
                out[key] = v
    return out


def _high_school_bleague(text: str) -> str:
    """Bリーグ公式の選手ページの「出身校（高）北陸高等学校」から高校名。無ければ空"""
    m = re.search(r"出身校\s*[（(]\s*高\s*[）)]\s*[:：]?\s*\n?\s*([^\n]{2,30})", text)
    if not m:
        return ""
    v = m.group(1).strip()
    # 「-」(分からない)や、次の項目名を拾ったときは使わない
    return "" if re.search(r"出身校|\d|未記入", v) or re.fullmatch(r"[-−ー―－\s]+", v) else v


def _high_school_career(text: str) -> str:
    """ユナイテッドの「所属／経歴: 藤枝明誠高校→日本大学→…」から、最初の高校・ユース。無ければ空"""
    m = re.search(r"経歴\s*[:：]?\s*\n?\s*([^\n]{2,200})", text)
    if not m:
        return ""
    for part in re.split(r"[→⇒>＞/／、,]", m.group(1)):
        part = part.strip()
        if re.search(r"高校|高等学校|ユース|U-?18|U１８", part) and len(part) <= 30:
            return part
    return ""


def _career_line(text: str) -> str:
    """ユナイテッドの「所属/経歴」の1行(例「藤枝明誠高校→日本大学→ガイナーレ鳥取→藤枝MYFC」)。無ければ空"""
    m = re.search(r"経歴\s*[:：]?\s*\n?\s*([^\n]{2,200})", text)
    if not m or not re.search(r"→|⇒", m.group(1)):
        return ""
    return m.group(1).strip()


# ユナイテッドの選手紹介の項目(表示する名前, 公式サイトの項目名の書き方)。「項目名」の次の行が中身
UNITED_QA = (
    ("ニックネーム", r"ニックネーム"), ("趣味", r"趣味"), ("特技", r"特技"), ("性格", r"自分の性格|性格"),
    ("チャームポイント", r"チャームポイント"), ("プレーの特徴", r"プレーの特徴"), ("座右の銘", r"座右の銘[^\n]{0,10}"),
    ("好きな食べ物", r"好きな食べ物"), ("勝負曲", r"勝負曲"), ("マイブーム", r"マイブーム"),
    ("サッカーを始めたきっかけ", r"サッカーを始めたきっかけ"), ("福井の好きなところ", r"福井の好きなところ"),
    ("今季の目標", r"今シーズンの個人目標[^\n]{0,12}"),
)
_QA_EMPTY = re.compile(r"^[-−ー―－—\s]*$")


def _qa_items(text: str, labels) -> list:
    """選手紹介の短い項目 [[項目, 中身], …]。中身が無い(「ー」)項目と、長すぎる中身(60文字より長い)は入れない"""
    out = []
    for disp, pat in labels:
        m = re.search(rf"^\s*(?:{pat})\s*[:：]?\s*\n\s*([^\n]{{1,200}})", text, flags=re.M)
        if not m:
            continue
        v = m.group(1).strip()
        if _QA_EMPTY.match(v) or len(v) > 60 or any(re.fullmatch(p, v) for _, p in labels):
            continue
        out.append([disp, v])
    return out


def _fresh(entry, today):
    """覚え書きが30日以内のものか"""
    try:
        d = datetime.strptime(entry.get("checked", ""), "%Y-%m-%d").date()
        return (today - d).days < CACHE_DAYS
    except ValueError:
        return False


def blowinds(fetch, cache, today):
    page = fetch(BLOWINDS_PLAYERS)
    links = []
    for m in re.finditer(r"team/players/detail/id=(\d+)(?:\?|&amp;|&)PlayerID=(\d+)", page):
        if (m.group(1), m.group(2)) not in links:
            links.append((m.group(1), m.group(2)))
    out, fetched = [], 0
    for detail_id, pid in links:
        key = f"blowinds:{pid}"
        hit = cache.get(key)
        # 身長・ポジションなどを入れる前に覚えた分("position" が無い)は読み直す
        # 読み方(reading)を入れる前に覚えた分も読み直す
        # 名前・背番号・写真のどれかが無い分(写真がまだ公開されていない新加入の選手など)は、そろうまで毎回読み直す
        complete = bool(hit and hit.get("name") and hit.get("number") and hit.get("photo"))
        if not (hit and _fresh(hit, today) and "high_school" in hit and "reading" in hit and complete):
            url = f"{BLOWINDS_SITE}/team/players/detail/id={detail_id}?PlayerID={pid}"
            try:
                html = fetch(url)
                fetched += 1
            except Exception as e:
                print(f"[WARN] 誕生日: ブローウィンズの選手ページを読めませんでした {url} {e!r}")
                if hit:
                    out.append((key, hit))
                continue
            name, number, photo = "", "", ""
            # 選手の写真の代替文字が選手名。写真のファイル名の先頭が背番号(例 13_Kawashima_2026-27_HP.jpg)
            for tag in re.findall(r"<img\b[^>]*>", html, flags=re.I):
                src = re.search(r"\bsrc\s*=\s*[\"']([^\"']+)[\"']", tag)
                if src and "/files/user/common/" in src.group(1) and "/img/logo/" not in src.group(1):
                    alt = re.search(r"\balt\s*=\s*[\"']([^\"']*)[\"']", tag)
                    name = htmllib.unescape(alt.group(1)).strip() if alt else ""
                    photo = src.group(1) if src.group(1).startswith("http") else BLOWINDS_SITE + src.group(1)
                    num = re.search(r"/(\d+)_[^/]*$", src.group(1))
                    number = num.group(1) if num else ""
                    break
            body = _text(html)
            # 写真がまだ無い選手(新加入など)は、公式サイトの写真(files/user/common/)が無く、上で名前・背番号が取れない。
            # そのときは、ページの見出し(<h1>サルダール・カルフーン</h1>)と「#24」から取る(写真は空のまま。公開されたら読み直す)
            if not name:
                h1 = re.search(r"<h1\b[^>]*>(.*?)</h1>", html, flags=re.S | re.I)
                name = re.sub(r"[\s　]+", " ", _text(h1.group(1))).strip() if h1 else ""
            if not number:
                num = re.search(r"#\s*(\d{1,3})(?!\d)", body)
                number = num.group(1) if num else ""
            # 出身高校はBリーグ公式の選手ページから(公式サイトのPlayerIDとBリーグのPlayerIDは同じ)
            high_school = ""
            try:
                high_school = _high_school_bleague(_text(fetch(BLEAGUE_ROSTER + pid)))
                fetched += 1
            except Exception as e:
                print(f"[WARN] 誕生日: Bリーグ公式の選手ページを読めませんでした PlayerID={pid} {e!r}")
            hit = {"team": "BLOWINDS", "name": name, "reading": _reading_blowinds(body, name), "number": number, "photo": photo,
                   "birthday": _birthday_in(body), **_profile(body), "high_school": high_school,
                   "checked": today.isoformat()}
        out.append((key, hit))
    print(f"[誕生日] ブローウィンズ: {len(out)}人(詳細ページ{fetched}件を読み込み)")
    return out


def _united_league_numbers():
    """リーグ戦の記録(試合の先発・控え)にある背番号 {名前(空白なし): 背番号}。読めなければ {}"""
    try:
        with open(STANDINGS_PATH, "r", encoding="utf-8") as f:
            rows = ((json.load(f).get("UNITED") or {}).get("scorers") or {}).get("rows") or []
    except (OSError, ValueError):
        return {}
    return {re.sub(r"[\s　]+", "", r.get("name", "")): str(r.get("number", "")).strip()
            for r in rows if r.get("name") and str(r.get("number", "")).strip()}


def united(fetch, cache, today):
    page = fetch(UNITED_TEAM)
    # 選手一覧の見出し(GOAL KEEPER など)の位置。選手のリンクより前にある、いちばん近い見出しがその選手のポジション
    headings = []
    for m in re.finditer(r">\s*(GOAL\s*KEEPER|DEFENDER|MIDFIELDER|FORWARD)\s*<", page, flags=re.I):
        word = re.sub(r"\s+", " ", m.group(1).upper())
        headings.append((m.start(), next(pos for w, pos in UNITED_POSITIONS if w == word or w == word.replace(" ", ""))))
    links = []
    for m in re.finditer(r"<a\b[^>]*href=[\"']([^\"']*detail\.php\?id=(\d+))[\"'][^>]*>(.*?)</a>", page, flags=re.S | re.I):
        pid = m.group(2)
        if any(x[0] == pid for x in links):
            continue
        num = re.match(r"\s*(\d+)", _text(m.group(3)))
        number = num.group(1) if num else ""
        if not number:
            # 背番号は数字の画像(21番なら alt="2" と alt="1" の2枚)。2026/12/1 追加
            number = "".join(re.findall(r"<img\b[^>]*\balt=[\"'](\d)[\"']", m.group(3), flags=re.I))
        position = ""
        for at, pos in headings:
            if at < m.start():
                position = pos
        links.append((pid, number, position))
    league_numbers = _united_league_numbers()
    photos = {}
    for tag in re.findall(r"<img[^>]+teammate__photo[^>]*>", page):
        src = re.search(r'src="([^"]+)"', tag)
        alt = re.search(r'alt="([^"]*)"', tag)
        if src and alt and alt.group(1).strip():
            photos[re.sub(r"[\s　]+", "", htmllib.unescape(alt.group(1)))] = src.group(1)
    out, fetched = [], 0
    for pid, number, position in links:
        key = f"united:{pid}"
        hit = cache.get(key)
        # 経歴(career)・選手紹介の項目(qa)を入れる前に覚えた分も読み直す
        if not (hit and _fresh(hit, today) and "high_school" in hit and "reading" in hit and "career" in hit):
            url = f"{UNITED_SITE}/team/detail.php?id={pid}"
            try:
                html = fetch(url)
                fetched += 1
            except Exception as e:
                print(f"[WARN] 誕生日: ユナイテッドの選手ページを読めませんでした {url} {e!r}")
                if hit:
                    out.append((key, hit))
                continue
            title = re.search(r"<title>(.*?)</title>", html, flags=re.S | re.I)
            name = htmllib.unescape(title.group(1)).split(" - ")[0].strip() if title else ""
            body = _text(html)
            profile = _profile(body)
            # ユナイテッドの選手ページには出身校の欄が無い(「出身校」の文字が別の場所にあっても使わない)
            profile["school"] = ""
            hit = {"team": "UNITED", "name": name, "reading": _reading_before_name(body, name), "number": number,
                   "photo": photos.get(re.sub(r"[\s　]+", "", name), ""),
                   "birthday": _birthday_in(body), **profile, "high_school": _high_school_career(body),
                   "career": _career_line(body), "qa": _qa_items(body, UNITED_QA),
                   "checked": today.isoformat()}
        # 背番号・ポジションは、覚えていた分でも毎回選手一覧の今の値にする(選手ページには載っていないため)
        # 背番号はリーグ戦の記録にあればそちらを正にする(試合に出ていない選手は選手一覧の値)
        hit = dict(hit)
        hit["number"] = league_numbers.get(re.sub(r"[\s　]+", "", hit.get("name", ""))) or number or hit.get("number", "")
        if position:
            hit["position"] = position
        out.append((key, hit))
    print(f"[誕生日] ユナイテッド: {len(out)}人(詳細ページ{fetched}件を読み込み。背番号あり"
          f"{sum(1 for _, h in out if h.get('number'))}人・ポジションあり{sum(1 for _, h in out if h.get('position'))}人)")
    return out


def _ruck_photo(info):
    """丸岡RUCK公式の選手紹介(standings.ruck_members)の1人分から写真のURL"""
    if isinstance(info, dict):
        return info.get("photo", "")
    return info or ""


def _ruck_info(info, key):
    """丸岡RUCK公式の選手紹介の1人分から、身長・出身地などの1項目"""
    return info.get(key, "") if isinstance(info, dict) else ""


def _ruck_key(name: str) -> str:
    """丸岡RUCKの選手名を比べるための形(空白を取り、﨑→崎 などの字の違いをそろえる)。
    女子Fリーグの名簿は「嶋﨑」、丸岡RUCK公式は「嶋崎」のように字が違うことがあるため"""
    t = re.sub(r"[\s　]+", "", name or "")
    for a, b in (("﨑", "崎"), ("髙", "高"), ("濵", "浜"), ("邉", "邊"), ("𠮷", "吉")):
        t = t.replace(a, b)
    return t


def ruck(fetch, ruck_photos):
    """女子Fリーグ公式のクラブページから、今季の選手名簿(背番号・氏名・生年月日)。毎回1〜2ページだけ読む。
    読み方(ローマ字)は丸岡RUCK公式の選手紹介を先に使い、載っていなければ女子Fリーグの名簿の表記を使う。
    丸岡RUCK公式にいて女子Fリーグの名簿にいない選手も、丸岡RUCK公式の生年月日などで加える"""
    # 丸岡RUCK公式の選手紹介を、字の違いをそろえた名前で引けるようにする
    club_info = {_ruck_key(k): v for k, v in (ruck_photos or {}).items() if isinstance(v, dict)}
    club = fetch(WFL_RUCK_CLUB)
    m = re.search(r"var\s+team\s*=\s*(\d+)", club)
    if not m:
        print("[WARN] 誕生日: 女子Fリーグのクラブページで丸岡RUCKの番号が見つかりません")
        return []
    body = fetch(f"{WFL_SITE}/modules/php/FlPlayer.php?team={m.group(1)}", {"Referer": WFL_RUCK_CLUB})
    out = []
    for tr in re.findall(r"<tr\b[^>]*>(.*?)</tr>", body, flags=re.S | re.I):
        tds = [_text(x) for x in re.findall(r"<td\b[^>]*>(.*?)</td>", tr, flags=re.S | re.I)]
        if len(tds) < 5:
            continue
        # 列は ポジション・背番号・氏名・ローマ字・生年月日・出身 の順
        bd = re.match(r"(\d{4})\.(\d{1,2})\.(\d{1,2})", tds[4])
        name = re.sub(r"[\s　]+", " ", tds[2]).strip()
        if not bd or not name:
            continue
        key = re.sub(r"\s+", "", name)
        info = (ruck_photos or {}).get(key) or club_info.get(_ruck_key(name))
        out.append((f"ruck:{key}", {
            "team": "RAC", "name": name,
            "reading": _romaji(_ruck_info(info, "reading")) or _romaji(tds[3]),
            "number": tds[1].strip(),
            "position": tds[0].strip() or _ruck_info(info, "position"),
            "photo": _ruck_photo(info),
            # 身長・出身地は丸岡RUCK公式の選手紹介から(体重・出身校は載っていない)。
            # 出身地が丸岡RUCK公式に無い選手(公式の選手紹介にまだ載っていない新加入など)は、女子Fリーグの名簿の「出身」を使う
            "height": _ruck_info(info, "height"), "weight": "",
            "hometown": _ruck_info(info, "hometown") or (tds[5].strip() if len(tds) > 5 else ""),
            "school": "", "high_school": "",
            # 選手本人のXのアカウント(丸岡RUCK公式の選手紹介から。無ければ空)
            "x": _ruck_info(info, "x"),
            "birthday": f"{int(bd.group(1)):04d}-{int(bd.group(2)):02d}-{int(bd.group(3)):02d}",
        }))
    # 丸岡RUCK公式にいて、女子Fリーグの名簿にいない選手(登録が後からの選手など)
    listed = {_ruck_key(v["name"]) for _, v in out}
    added = 0
    for k, info in club_info.items():
        # 名前を読み取れなかった選手(かっこなどが残っている)は加えない(同じ選手が2人並ばないように)
        if k in listed or not info.get("name") or not info.get("birthday") or re.search(r"[（()）0-9]", info["name"]):
            continue
        name = re.sub(r"[\s　]+", " ", info["name"]).strip()
        nkey = re.sub(r"[\s　]+", "", name)
        out.append((f"ruck:{nkey}", {
            "team": "RAC", "name": name, "reading": _romaji(info.get("reading", "")),
            "number": info.get("number", ""), "position": info.get("position", ""),
            "photo": _ruck_photo(info), "height": info.get("height", ""), "weight": "",
            "hometown": info.get("hometown", ""), "school": "", "high_school": "",
            "x": info.get("x", ""),
            "birthday": info["birthday"],
        }))
        added += 1
    print(f"[誕生日] 丸岡RUCK: {len(out)}人(うち丸岡RUCK公式だけに載っている選手{added}人)")
    return out


def _thunder_dd(block: str) -> dict:
    """選手紹介の1人分の「項目名 → 中身」(項目名の中の改行や空白は取る)"""
    out = {}
    for dt, dd in re.findall(r"<dt>(.*?)</dt>\s*<dd>(.*?)</dd>", block, flags=re.S | re.I):
        key = re.sub(r"[\s　]+", "", _text(dt))
        if key and key not in out:
            out[key] = re.sub(r"\s+", " ", _text(dd)).strip()
    return out


def _thunder_birthday(text: str) -> str:
    """「2000.10.17」「2000/6/6」「2003年7月29日」→ 2000-10-17。読めなければ空"""
    m = re.search(r"(\d{4})\s*[年./-]\s*(\d{1,2})\s*[月./-]\s*(\d{1,2})", text or "")
    if not m:
        return ""
    try:
        return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3))).strftime("%Y-%m-%d")
    except ValueError:
        return ""


def _thunder_schools(career: str):
    """球歴(例「岐大HC→ヴァルト岐阜→岐阜東高→愛知大学」)から 出身高校・出身大学。分からなければ空"""
    parts = [p.strip() for p in re.split(r"[→⇒]|->|＞", career or "") if p.strip()]
    hs_i = next((i for i, p in enumerate(parts) if re.search(r"(高|高校|高等学校)$", p) and len(p) <= 30), None)
    rest = parts[hs_i + 1:] if hs_i is not None else parts
    univ = next((p for p in rest if re.search(r"大(学)?$", p) and len(p) <= 30), "")
    return (parts[hs_i] if hs_i is not None else ""), univ


def thunder(fetch):
    """ブルーサンダー公式の選手紹介(1ページ)から全選手。毎回このページだけを読む"""
    from urllib.parse import quote
    page = fetch(THUNDER_STAFF)
    page = re.sub(r"<!--.*?-->", " ", page, flags=re.S)
    start = page.find('id="playerList"')
    end = page.find('id="staffList"', start)
    if start < 0:
        print("[WARN] 誕生日: ブルーサンダーの選手紹介(playerList)が見つかりません")
        return []
    section = page[start:end if end > start else len(page)]
    out = []
    # 1人分は <a class="js-modal-open" ... data-target="背番号"> で始まる(一覧の写真+くわしい紹介)
    for block in re.split(r"<li\b[^>]*>\s*<a\b[^>]*class=[\"']js-modal-open[\"']", section)[1:]:
        thumb = re.search(r"<img\b[^>]*src=[\"']([^\"']+)[\"'][^>]*class=[\"'][^\"']*thumbnailImg", block)
        txt = block.split('class="txt"', 1)[-1]
        nm = re.search(r"<dl\b[^>]*class=[\"']name[\"'][^>]*>\s*<dt>(.*?)</dt>\s*<dd>(.*?)<span>(.*?)</span>", txt, flags=re.S | re.I)
        if not nm:
            continue
        number = _text(nm.group(1)).strip()
        name = re.sub(r"[\s　]+", " ", _text(nm.group(2))).strip()
        reading = re.sub(r"[\s　]+", " ", _text(nm.group(3))).strip()
        pos = re.search(r"class=[\"']position[\"'][^>]*>(.*?)</div>", txt, flags=re.S | re.I)
        info = _thunder_dd(txt)
        birthday = _thunder_birthday(info.get("生年月日", ""))
        hw = info.get("身長/体重/利き腕", "")
        h = re.search(r"(\d{3}(?:\.\d)?)\s*(?:cm|㎝|ｃｍ|センチ)", hw, flags=re.I)
        w = re.search(r"(\d{2,3}(?:\.\d)?)\s*(?:kg|㎏|ｋｇ|キロ)", hw, flags=re.I)
        height = h.group(1) if h and 140 <= float(h.group(1)) <= 235 else ""
        weight = w.group(1) if w and 35 <= float(w.group(1)) <= 160 else ""
        high_school, school = _thunder_schools(info.get("球歴", ""))
        photo = thumb.group(1).strip() if thumb else ""
        if photo:
            # 写真のファイル名に日本語が入っているので、アプリで読めるように%で書き直す
            photo = quote(htmllib.unescape(photo), safe=":/%?=&~#+@,;")
        if not name:
            continue
        out.append((f"thunder:{number or re.sub(r'[\s　]+', '', name)}", {
            "team": "THUNDER", "name": name, "reading": _romaji(reading), "number": number,
            "position": _text(pos.group(1)) if pos else "",
            "photo": photo, "height": height, "weight": weight,
            "hometown": info.get("出身地", ""), "school": school, "high_school": high_school,
            "birthday": birthday,
            # 球歴(経歴)と、選手紹介のそのほかの短い項目(趣味など)
            "career": info.get("球歴", ""),
            "qa": [[k, v] for k, v in info.items()
                   if k not in ("生年月日", "身長/体重/利き腕", "出身地", "球歴") and v and not _QA_EMPTY.match(v) and len(v) <= 60][:8],
        }))
    print(f"[誕生日] ブルーサンダー: {len(out)}人(生年月日が読めなかった選手 {sum(1 for _, v in out if not v['birthday'])}人)")
    return out


def build(fetch, old, ruck_photos=None):
    """誕生日のデータを作る。old は前回の分(無ければ {})。
    今日すでに作っていれば None(書き直さない)。チームごとに失敗しても、前回の分を残す。"""
    today = datetime.now(JST).date()
    manual, manual_sig = _load_manual()
    if old.get("date") == today.isoformat() and old.get("v") == VERSION and old.get("manual", "") == manual_sig:
        return None
    cache = old.get("cache") or {}
    prev = {p.get("_key"): p for p in old.get("players") or [] if p.get("_key")}
    entries = []
    for label, team, func in (("ブローウィンズ", "BLOWINDS", lambda: blowinds(fetch, cache, today)),
                              ("丸岡RUCK", "RAC", lambda: ruck(fetch, ruck_photos)),
                              ("ユナイテッド", "UNITED", lambda: united(fetch, cache, today)),
                              ("ブルーサンダー", "THUNDER", lambda: thunder(fetch))):
        try:
            got = func()
            if not got:
                raise ValueError("選手が見つかりません")
            entries += got
        except Exception as e:
            print(f"[WARN] 誕生日: {label}の取得に失敗。前回の分を使います {e!r}")
            entries += [(k, p) for k, p in prev.items() if p.get("team") == team]
    # 丸岡RUCKの選手紹介(写真・身長・出身地)を読めなかったときは、前回の分の写真などを引き継ぐ
    if not ruck_photos:
        for k, v in entries:
            old = prev.get(k)
            if k.startswith("ruck:") and old:
                for kk in ("photo", "height", "hometown"):
                    if not v.get(kk) and old.get(kk):
                        v[kk] = old[kk]
    new_cache = {k: v for k, v in entries if not k.startswith(("ruck:", "thunder:"))}
    players = []
    for k, v in entries:
        if not v.get("birthday") or not v.get("name"):
            continue
        p = {kk: vv for kk, vv in v.items() if kk != "checked"}
        p["_key"] = k
        # 手で直した項目で上書きする
        fix = (manual.get(p.get("team", "")) or {}).get(re.sub(r"[\s　]+", "", p["name"]))
        if isinstance(fix, dict):
            for kk in MANUAL_KEYS:
                if fix.get(kk):
                    p[kk] = str(fix[kk])
        players.append(p)
    players.sort(key=lambda p: (p["birthday"][5:], p["team"], p["name"]))
    return {"date": today.isoformat(), "v": VERSION, "manual": manual_sig, "updated_at": datetime.now(timezone.utc).isoformat(),
            "players": players, "cache": new_cache}
