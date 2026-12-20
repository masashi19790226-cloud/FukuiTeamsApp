"""
来季の契約(契約更新・退団・新加入)を data/contracts.json にまとめる。
Web版は、このファイルがあれば選手一覧・選手ページに「✓ 2027も契約」「移籍で退団」「2027はまだ発表なし」の印を出す。

いまはユナイテッドだけ。
- ユナイテッド公式のお知らせ(https://fukuiunited.co.jp/news/detail.php?id=番号)を、前に読んだ番号の次から順に読む。
  (お知らせの一覧はページを開いた後に読み込まれる作りで、そのままでは読めないため、番号を1つずつ見る)
- 「トップチーム」のお知らせのうち、見出しで次のように分ける。
    新加入・加入            → new
    契約更新                → renew
    移籍・退団・引退・満了  → leave(note に「移籍」「期限付き移籍満了」「引退」「契約満了」。分からなければ無し=Webで「退団」)
- 選手の名前は本文の「1）山口 哲平（Teppei YAMAGUCHI）」「廣岡 睦樹（Mutsuki HIROOKA）」の行から読む。
- 自動で読めなかった分や直したい分は scripts/manual_contracts.json に書く(同じ名前なら手書きのほうを使う)。
  形:{"UNITED": {"until": "2027-03-01", "players": [{"name": "山口 哲平", "status": "renew", "date": "2026-12-18", "url": "…"}]}}
  "remove": ["名前", …] を書くと、その選手を自動の分から外す。
"""
import html as htmllib
import json
import os
import re
import urllib.request
from datetime import datetime, timedelta, timezone

BASE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data")
CONTRACTS_PATH = os.path.join(BASE_DIR, "contracts.json")
MANUAL_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "manual_contracts.json")

JST = timezone(timedelta(hours=9))
NOW = datetime.now(JST)
# 来季 = 10月以降は翌年(サッカーの北信越リーグは春〜秋)
NEXT_SEASON = str(NOW.year + 1 if NOW.month >= 10 else NOW.year)
# この日から Web は印を出さない(来季の開幕のころ。決まったら manual_contracts.json の until で変える)
DEFAULT_UNTIL = f"{NEXT_SEASON}-03-01"
# この日より前のお知らせは、来季の契約の発表として扱わない
SEASON_FROM = f"{int(NEXT_SEASON) - 1}-10-01"

UNITED_NEWS = "https://fukuiunited.co.jp/news/detail.php?id={id}"
# 初めて動かすとき、この番号から読む(2026/12/02 の監督続投のお知らせの次あたり)
UNITED_START_ID = 7140
# 前に見つけたいちばん新しい番号の、いくつ先まで見るか(番号は他の種類のお知らせとも共通で、飛ぶことがある)
UNITED_LOOKAHEAD = 6
# 1回の実行で読むページの数の上限(初回にまとめて読むとき用)
MAX_FETCH = 60


def fetch_html(url: str) -> str:
    req = urllib.request.Request(url, headers={
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/120.0 Safari/537.36 FukuiTeamsAppBot/1.0")})
    with urllib.request.urlopen(req, timeout=20) as res:
        return res.read().decode("utf-8", errors="ignore")


def html_to_lines(page: str):
    page = re.sub(r"(?is)<(script|style).*?</\1>", "\n", page)
    text = re.sub(r"<[^>]+>", "\n", page)
    text = htmllib.unescape(text).replace("\u3000", " ")
    return [re.sub(r"\s+", " ", ln).strip() for ln in text.splitlines() if ln.strip()]


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def classify(title: str):
    """見出しから (status, note) を決める。契約の話でなければ (None, None)"""
    if "加入" in title and "満了" not in title:
        return "new", None
    if "契約更新" in title:
        return "renew", None
    if "期限付き移籍期間満了" in title or "期限付き移籍満了" in title:
        return "leave", "期限付き移籍満了"
    if "移籍" in title:
        return "leave", "移籍"
    if "引退" in title:
        return "leave", "引退"
    if "契約満了" in title:
        return "leave", "契約満了"
    if "退団" in title:
        return "leave", None
    return None, None


# 「1）山口 哲平（Teppei YAMAGUCHI）」「２）和田 俊星（Shunsei WADA）」「廣岡 睦樹（Mutsuki HIROOKA）」
NAME_LINE = re.compile(r"^(?:[0-9０-９]+\s*[）)]\s*)?([^\s（()）]+ [^\s（()）]+)\s*[（(]\s*[A-Za-z][^）)]*[）)]$")


def parse_united_news(page: str):
    """お知らせのページ → {"title", "date", "topteam", "names"}。お知らせのページでなければ None"""
    m = re.search(r"<title>\s*(.*?)\s*\|\s*お知らせ", page, flags=re.S)
    if not m:
        return None
    title = re.sub(r"\s+", " ", htmllib.unescape(m.group(1))).strip()
    if not title or "見つかりません" in title:
        return None  # まだ無い番号・消えたお知らせ(「ページが見つかりませんでした。」)
    lines = html_to_lines(page)
    joined = " ".join(lines)
    d = re.search(r"(\d{4})\.(\d{2})\.(\d{2}) (\S+)", joined)
    date = f"{d.group(1)}-{d.group(2)}-{d.group(3)}" if d else ""
    topteam = bool(d and d.group(4) == "トップチーム")
    names = []
    for ln in lines:
        nm = NAME_LINE.match(ln)
        if nm and nm.group(1) not in names:
            names.append(nm.group(1))
    return {"title": title, "date": date, "topteam": topteam, "names": names}


def united(team_obj: dict):
    """ユナイテッドのお知らせを、前に読んだ番号の次から読む。見つかった選手を team_obj["auto"] に足す"""
    auto = {p["name"]: p for p in team_obj.get("auto", [])}
    last = int(team_obj.get("last_news_id") or (UNITED_START_ID - 1))
    nid, fetched, newest = last + 1, 0, last
    while nid <= newest + UNITED_LOOKAHEAD and fetched < MAX_FETCH:
        url = UNITED_NEWS.format(id=nid)
        fetched += 1
        try:
            info = parse_united_news(fetch_html(url))
        except Exception as e:
            print(f"[WARN] 契約: {url} の取得に失敗 {e}")
            break  # つながらないときは、次の実行でここから読み直す
        if info:
            newest = nid
            status, note = classify(info["title"])
            if status and info["topteam"] and info["date"] >= SEASON_FROM:
                for name in info["names"]:
                    p = {"name": name, "status": status, "date": info["date"], "url": url}
                    if note:
                        p["note"] = note
                    old = auto.get(name)
                    if not old or old.get("date", "") <= p["date"]:
                        auto[name] = p
                    print(f"[INFO] 契約: {name} {status}{'(' + note + ')' if note else ''} {info['date']} 「{info['title']}」")
                if not info["names"]:
                    print(f"[WARN] 契約: 「{info['title']}」から選手の名前を読めませんでした {url}")
        nid += 1
    team_obj["last_news_id"] = newest
    team_obj["auto"] = sorted(auto.values(), key=lambda p: (p["date"], p["name"]))
    print(f"[INFO] 契約: ユナイテッドのお知らせを {fetched} 件確認(いちばん新しい番号 {newest})")


def build_team(team_obj: dict, manual: dict, source_url: str):
    """自動の分と手書きの分を合わせて、Web が読む形にする"""
    players = {p["name"]: dict(p) for p in team_obj.get("auto", [])}
    for name in manual.get("remove", []):
        players.pop(name, None)
    for p in manual.get("players", []):
        if p.get("name") and p.get("status") in ("renew", "leave", "new"):
            players[p["name"]] = dict(p)
    return {
        "next_season": manual.get("next_season", NEXT_SEASON),
        "until": manual.get("until", team_obj.get("until") or DEFAULT_UNTIL),
        "updated_at": NOW.isoformat(timespec="seconds"),
        "source_url": source_url,
        "players": sorted(players.values(), key=lambda p: (p.get("date", ""), p["name"])),
        # ここから下は自動で読むためのメモ(Web は使わない)
        "last_news_id": team_obj.get("last_news_id"),
        "auto": team_obj.get("auto", []),
    }


def main():
    old = load_json(CONTRACTS_PATH, {})
    manual = load_json(MANUAL_PATH, {})
    out = {}
    team = dict(old.get("UNITED", {}))
    united(team)
    out["UNITED"] = build_team(team, manual.get("UNITED", {}), "https://fukuiunited.co.jp/news/")
    # 選手が1人もいないチームは出さない(Web はファイル・チームが無ければ何も出さない)
    out = {k: v for k, v in out.items() if v["players"]}
    for k, v in old.items():
        if k not in out and k != "UNITED":
            out[k] = v  # ほかのチームを手で足したときのために残す
    # 中身が変わっていなければ書かない(updated_at だけ変わるのを避ける)
    def strip(d):
        return {k: {kk: vv for kk, vv in v.items() if kk != "updated_at"} for k, v in d.items()}
    if strip(out) == strip(old):
        print("[INFO] 契約: 変更なし")
        return
    with open(CONTRACTS_PATH, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(f"[INFO] 契約: {CONTRACTS_PATH} を保存({sum(len(v['players']) for v in out.values())} 人)")


if __name__ == "__main__":
    main()
