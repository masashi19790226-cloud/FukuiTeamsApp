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
- 自動で読めなかった分や直したい分は scripts/manual_contracts.json に書く(同じ名前なら手書きのほうを使う。
  ただし、手書きの date より後に公式の発表が出たら、新しい発表のほうを使う)。
  形:{"UNITED": {"until": "2027-03-01", "players": [{"name": "山口 哲平", "status": "renew", "date": "2026-12-18", "url": "…"}]}}
  "remove": ["名前", …] を書くと、その選手を自動の分から外す。
"""
import html as htmllib
import json
import os
import re
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

import health  # 取得状況の記録(scripts/health.py)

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
# 見つけたいちばん新しい番号の、いくつ先まで見るか。番号は他の種類のお知らせや下書きとも共通で、
# 続けて飛ぶことがある(2026/12 は 7154 の次のトップチームのお知らせが 7172 だった)
UNITED_LOOKAHEAD = 20
# いちばん新しい番号より前も、この数だけ見直す(先に番号だけ取って、後から公開されるお知らせのため)
UNITED_LOOKBACK = 15
# 1回の実行で読むページの数の上限
MAX_FETCH = 60
# 続けてこの回数つながらなければ、その回はやめる
MAX_ERRORS = 3
# 読み方を変えたら上げる(次の実行ですぐ読み直す)
SCAN_VERSION = 2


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


def fetch_news(nid: int):
    """お知らせのページ。その番号のお知らせが無ければ None(公式サイトは 404 を返す)。つながらないときは例外"""
    try:
        return fetch_html(UNITED_NEWS.format(id=nid))
    except urllib.error.HTTPError as e:
        if e.code in (404, 410):
            return None
        raise


def should_scan(team_obj: dict) -> bool:
    """公式サイトに負担をかけないよう、読みに行くのは1時間に1回だけ(自動更新は20分おき)。読み方を変えた直後と、
    前の回にうまく読めなかったときはすぐ読む(続けて失敗すると data_health.py が Issue で知らせる)"""
    return team_obj.get("scan_version") != SCAN_VERSION or bool(team_obj.get("last_error")) or NOW.minute < 20


def united(team_obj: dict):
    """ユナイテッドのお知らせのうち、まだ読んでいない番号を読む。見つかった選手を team_obj["auto"] に足す"""
    auto = {p["name"]: p for p in team_obj.get("auto", [])}
    seen = set(team_obj.get("seen_ids", []))
    newest = int(team_obj.get("last_news_id") or (UNITED_START_ID - 1))
    nid = max(UNITED_START_ID, newest - UNITED_LOOKBACK)
    fetched = errors = 0
    problems = []
    while nid <= newest + UNITED_LOOKAHEAD and fetched < MAX_FETCH:
        if nid in seen:
            nid += 1
            continue
        url = UNITED_NEWS.format(id=nid)
        fetched += 1
        try:
            page = fetch_news(nid)
            errors = 0
        except Exception as e:
            print(f"[WARN] 契約: {url} の取得に失敗 {e!r}")
            errors += 1
            if errors >= MAX_ERRORS:
                problems.append(f"{url} の取得に失敗 {e!r}")
                break
            nid += 1  # この番号は「読んだ」にしないので、次の回に読み直す
            continue
        info = parse_united_news(page) if page else None
        if info:
            newest = max(newest, nid)
            status, note = classify(info["title"])
            readable = True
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
                    readable = False
                    problems.append(f"「{info['title']}」から選手の名前を読めませんでした {url}")
                    print(f"[WARN] 契約: {problems[-1]}")
            if readable:
                seen.add(nid)
        nid += 1
    team_obj["last_news_id"] = newest
    team_obj["seen_ids"] = sorted(i for i in seen if i >= newest - UNITED_LOOKBACK)
    team_obj["scan_version"] = SCAN_VERSION
    team_obj["auto"] = sorted(auto.values(), key=lambda p: (p["date"], p["name"]))
    team_obj["last_error"] = " / ".join(problems)
    if problems:
        health.fail("contracts:UNITED", " / ".join(problems))
    else:
        health.record("contracts:UNITED", count=len(auto))
    print(f"[INFO] 契約: ユナイテッドのお知らせを {fetched} 件確認(いちばん新しい番号 {newest}・自動で読めた選手 {len(auto)} 人)")


def build_team(team_obj: dict, manual: dict, source_url: str):
    """自動の分と手書きの分を合わせて、Web が読む形にする"""
    players = {p["name"]: dict(p) for p in team_obj.get("auto", [])}
    for name in manual.get("remove", []):
        players.pop(name, None)
    for p in manual.get("players", []):
        if p.get("name") and p.get("status") in ("renew", "leave", "new"):
            a = players.get(p["name"])
            if a and p.get("date") and a.get("date", "") > p["date"]:
                continue  # 手書きより後に出た公式の発表を使う
            players[p["name"]] = dict(p)
    return {
        "next_season": manual.get("next_season", NEXT_SEASON),
        "until": manual.get("until", team_obj.get("until") or DEFAULT_UNTIL),
        "updated_at": NOW.isoformat(timespec="seconds"),
        "source_url": source_url,
        "players": sorted(players.values(), key=lambda p: (p.get("date", ""), p["name"])),
        # ここから下は自動で読むためのメモ(Web は使わない)
        "last_news_id": team_obj.get("last_news_id"),
        "seen_ids": team_obj.get("seen_ids", []),
        "scan_version": team_obj.get("scan_version"),
        "last_error": team_obj.get("last_error", ""),
        "auto": team_obj.get("auto", []),
    }


def main():
    old = load_json(CONTRACTS_PATH, {})
    manual = load_json(MANUAL_PATH, {})
    out = {}
    team = dict(old.get("UNITED", {}))
    if should_scan(team):
        united(team)
    else:
        print("[INFO] 契約: 公式のお知らせは1時間に1回だけ確認(今回は手書きの分だけ反映)")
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
