"""
データの健康診断(2026/11/29 追加)。GitHub Actions で、各スクリプトの後・保存(push)の前に動かす。

1. 保存前の点検(案3)
   この実行で変わった data/*.json を点検し、壊れている・急に大きく減ったなど、おかしいファイルは
   前回の版(HEAD)に戻す。おかしなデータを Web版・アプリに出さないため。
2. 取得状況のまとめ(案1)
   各スクリプトが health.py で残した「どこから何件取れたか・失敗したか」と、
   データそのものの確認(結果が入らない試合・新しいニュースが来ないチーム)を data/health.json に書く。
   同じ項目が何回続けて失敗しているか(streak)も数える。
3. 通知(案2)
   同じ項目が STREAK_ALERT 回続けて失敗したら、GitHub の Issue を立てる(GitHub からメールが届く)。
   直ったら Issue を閉じる。1回だけの失敗では知らせない。
   --watchdog を付けて動かすと、data/status.json が古いまま(自動更新が止まっている)かを確かめて、
   止まっていれば別の Issue を立てる(watchdog.yml から2時間おきに動かす)。

data/status.json の形は変えない(アプリが読んでいるため)。詳しい状況は data/health.json に入れる。
通知は GITHUB_TOKEN・GITHUB_REPOSITORY が無いとき(手元で試すとき)は、内容を表示するだけ。
"""

import json
import os
import re
import subprocess
import sys
import urllib.request
from datetime import datetime, timedelta, timezone

import health

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DATA_DIR = os.path.join(ROOT, "data")
HEALTH_PATH = os.path.join(DATA_DIR, "health.json")
STATUS_PATH = os.path.join(DATA_DIR, "status.json")
JST = timezone(timedelta(hours=9))

# 何回続けて失敗したら知らせるか(20分おきなので、3回=約1時間)
STREAK_ALERT = 3
# data/status.json が何時間更新されなければ「止まっている」とみなすか
# (GitHub の定期実行は混むと1時間ほど遅れることがあるので、余裕をみて3時間)
STALE_HOURS = 3

ISSUE_TITLE = "【ふくスポ自動】データの取得がうまくいっていません"
STALE_TITLE = "【ふくスポ自動】データの自動更新が止まっています"

# 0件のときも失敗とみなす項目(ページは読めたのに何も読み取れない = サイトの作りが変わった可能性)。
# 0件があり得るもの(シーズン前のヴェルコスタの日程、Googleアラートの新着など)は入れない
ZERO_IS_FAIL = {
    "schedule:BW", "schedule:RUCK", "schedule:UNITED", "schedule:THUNDER",
    "official:BLOWINDS", "official:UNITED", "official:THUNDER", "official:RAC",
    "bing:BLOWINDS", "bing:RAC", "bing:UNITED", "bing:THUNDER",
    "vercosta_news:HJL",
}

# 新しいニュースが何日来なければ知らせるか(news_raw.json の4チーム)。
# ヴェルコスタはもともとニュースが少ない(2026/11 時点で0件)ので対象にしない
NEWS_STALE_DAYS = {"BLOWINDS": 3, "UNITED": 7, "RAC": 14, "THUNDER": 14}

# 試合の何日後まで「結果が入らない」を確かめるか(それより古い試合は確かめない)
RESULT_CHECK_DAYS = 14
# 結果が無くてよい試合(チーム, 日付)。01_共通ルール.md の「無視してよいもの」
RESULT_IGNORE = {("united", "2026-10-25")}

# 表示用の名前
KIND_LABEL = {
    "step": "処理", "schedule": "日程", "results": "結果", "alert_news": "ニュース(Googleアラート)",
    "alert_invite": "無料招待(Googleアラート)", "bing": "ニュース(Bing)", "vercosta_news": "ヴェルコスタのニュース",
    "official": "公式サイト", "news": "ニュース", "player_news": "選手のニュース",
    "missing": "公式サイトから消えた試合", "result_missing": "結果が入らない試合",
    "fresh": "新しいニュースが来ない", "validate": "保存前の点検で前回の版に戻したファイル",
}
NAME_LABEL = {
    "BW": "ブローウィンズ", "BLOWINDS": "ブローウィンズ", "BLEAGUE": "B.LEAGUE公式", "RUCK": "丸岡RUCK", "RAC": "丸岡RUCK",
    "UNITED": "ユナイテッド", "THUNDER": "ブルーサンダー", "VERCOSTA": "ヴェルコスタ", "MANUAL": "手動の日程",
    "HJL": "ホッケージャパンリーグ公式", "GOOGLE": "Googleアラート", "BING": "Bing", "GNEWS": "Googleニュース", "ALL": "全体",
    "CITY": "福井市", "MANABI": "ふくい生涯学習ネット", "UNITED_STORE": "ユナイテッド公式ストア",
    "BLOWINDS_TOP": "ブローウィンズ公式トップ", "archive": "過去のニュースの保管",
}
STEP_LABEL = {"alerts": "ニュース・招待", "official": "公式サイトの招待", "schedule": "日程", "results": "結果",
              "previews": "次の試合の展望", "gamelp": "ブローウィンズ試合情報ページ"}


def now_utc():
    return datetime.now(timezone.utc)


def label_of(key):
    kind, _, name = key.partition(":")
    if kind == "step":
        return f"処理「{STEP_LABEL.get(name, name)}」"
    if kind in ("missing", "result_missing", "validate"):
        return f"{KIND_LABEL.get(kind, kind)}: {name}"
    return f"{KIND_LABEL.get(kind, kind)} / {NAME_LABEL.get(name, name)}"


def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


# ---------- 1. 保存前の点検(案3) ----------

def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")


def changed_data_files():
    """この実行で変わった(または新しくできた)data/*.json。git が使えなければ None"""
    try:
        r = git("status", "--porcelain", "--untracked-files=all", "--", "data")
    except OSError:
        return None
    if r.returncode != 0:
        return None
    files = []
    for line in r.stdout.splitlines():
        path = line[3:].strip().strip('"')
        if path.endswith(".json") and os.path.basename(path) not in ("status.json", "health.json"):
            files.append(path)
    return files


def head_version(rel):
    """前回の版(HEAD)の中身。無ければ None"""
    r = git("show", f"HEAD:{rel}")
    if r.returncode != 0:
        return None
    try:
        return json.loads(r.stdout)
    except ValueError:
        return None


def size_of(data):
    return len(data) if isinstance(data, (list, dict)) else 0


def big_drop(old_n, new_n, min_old, ratio):
    """前回 min_old 件以上あったのに、ratio より下まで減ったか"""
    return old_n >= min_old and new_n < old_n * ratio


DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def check_games(new, old):
    if not isinstance(new, list) or not all(isinstance(g, dict) for g in new):
        return "試合の一覧の形が違います"
    ids, keys = set(), set()
    for g in new:
        gid = g.get("id")
        if not isinstance(gid, str) or not gid:
            return f"id が無い試合があります: {g}"
        if gid in ids:
            return f"同じ id の試合が2つあります: {gid}"
        ids.add(gid)
        if g.get("team") not in ("blowinds", "rac", "united", "thunder", "vercosta"):
            return f"{gid}: チームの名前が違います({g.get('team')})"
        try:
            if not DATE_RE.fullmatch(str(g.get("date"))):
                raise ValueError
            datetime.strptime(g["date"], "%Y-%m-%d")
        except ValueError:
            return f"{gid}: 日付の形が違います({g.get('date')})"
        t = g.get("time")
        if not isinstance(t, str) or not t:
            return f"{gid}: 開始時刻がありません"
        if re.fullmatch(r"\d{1,2}:\d{2}", t) and not (0 <= int(t.split(":")[0]) <= 23 and 0 <= int(t.split(":")[1]) <= 59):
            return f"{gid}: 開始時刻の形が違います({t})"
        if not g.get("category") and not g.get("placeholder_until"):
            # slot:大会で同じ日に何試合もするときの順番(1, 2, …)。番号が違えば別の試合
            k = (g["team"], g["date"], g.get("slot"))
            if k in keys:
                return f"{gid}: 同じチーム・同じ日の試合が2つあります({g['date']})"
            keys.add(k)
    if isinstance(old, list):
        # 自動更新で試合が消えるのは「仮の行」が本当の試合に置き換わるときだけ(1〜2件)。3件以上減るのはおかしい
        drop = len(old) - len(new)
        if drop >= 3:
            return f"試合の数が {len(old)} → {len(new)} に急に減りました"
    return None


def check_results(new, old):
    if not isinstance(new, dict):
        return "結果の形が違います"
    for gid, r in new.items():
        if not isinstance(r, dict):
            return f"{gid}: 結果の形が違います"
        for k in ("my_score", "opponent_score"):
            v = r.get(k)
            if v is not None and (not isinstance(v, int) or isinstance(v, bool) or v < 0):
                return f"{gid}: 点数の形が違います({k}={v})"
    if isinstance(old, dict) and len(old) - len(new) > 3:
        return f"結果の数が {len(old)} → {len(new)} に減りました"
    return None


def check_item_list(new, old):
    """ニュース・招待の一覧(news_raw / invitations_raw / news_vercosta / news_archive)"""
    if not isinstance(new, list) or not all(isinstance(x, dict) and x.get("id") for x in new):
        return "一覧の形が違います(id の無い行があります)"
    if isinstance(old, list) and big_drop(len(old), len(new), 20, 0.5):
        return f"件数が {len(old)} → {len(new)} に急に減りました"
    return None


ITEM_LISTS = {"news_raw.json", "invitations_raw.json", "news_vercosta.json", "news_archive.json"}


def validate_file(rel):
    """おかしければ理由を返す。問題なければ None"""
    path = os.path.join(ROOT, rel)
    try:
        with open(path, "r", encoding="utf-8") as f:
            new = json.load(f)
    except ValueError as e:
        return f"JSON として読めません({e})"
    except OSError:
        return None  # ファイルが消えた(git の操作に任せる)
    old = head_version(rel)
    if old is not None and type(old) is not type(new):
        return f"中身の形が前回と違います({type(old).__name__} → {type(new).__name__})"
    name = os.path.basename(rel)
    if name == "games.json":
        return check_games(new, old)
    if name == "results.json":
        return check_results(new, old)
    if name in ITEM_LISTS:
        return check_item_list(new, old)
    if old is not None and big_drop(size_of(old), size_of(new), 10, 0.5):
        return f"中身の数が {size_of(old)} → {size_of(new)} に急に減りました"
    return None


def restore(rel):
    """前回の版に戻す(前回の版が無いファイルは消す)"""
    if head_version(rel) is not None or git("cat-file", "-e", f"HEAD:{rel}").returncode == 0:
        git("checkout", "HEAD", "--", rel)
    else:
        try:
            os.remove(os.path.join(ROOT, rel))
        except OSError:
            pass


def validate_changed():
    """変わった data/*.json を点検し、おかしいものは戻す。戻したファイルの一覧を返す"""
    files = changed_data_files()
    if files is None:
        print("[点検] git が使えないので、保存前の点検はしません")
        return []
    restored = []
    for rel in files:
        try:
            reason = validate_file(rel)
        except Exception as e:
            reason = f"点検中にエラー {e!r}"
        name = os.path.basename(rel)
        if reason:
            print(f"[点検] {rel}: {reason} → 前回の版に戻します")
            restore(rel)
            restored.append(rel)
            health.fail(f"validate:{name}", reason)
        else:
            print(f"[点検] {rel}: 問題なし")
    return restored


# ---------- 2. データそのものの確認 ----------

def check_result_missing():
    """終わった試合(前日以前・最近 RESULT_CHECK_DAYS 日)で、結果が入っていないもの"""
    games = load_json(os.path.join(DATA_DIR, "games.json"), [])
    results = load_json(os.path.join(DATA_DIR, "results.json"), {})
    today = datetime.now(JST).date()
    oldest = today - timedelta(days=RESULT_CHECK_DAYS)
    for g in games if isinstance(games, list) else []:
        try:
            d = datetime.strptime(g.get("date", ""), "%Y-%m-%d").date()
        except ValueError:
            continue
        if not (oldest <= d < today) or g.get("category") or g.get("placeholder_until"):
            continue
        if (g.get("team"), g.get("date")) in RESULT_IGNORE or g.get("id") in results:
            continue
        health.record(f"result_missing:{g.get('id')}", ok=False,
                      note=f"{g.get('date')} vs {g.get('opponent', '')} の結果がまだ入っていません")


def check_news_fresh():
    """チームごとに、いちばん新しいニュースが何日前か"""
    news = load_json(os.path.join(DATA_DIR, "news_raw.json"), [])
    newest = {}
    for item in news if isinstance(news, list) else []:
        s = str(item.get("published") or item.get("detected_at") or "")
        try:
            when = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            continue
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        team = item.get("team")
        if team and (team not in newest or when > newest[team]):
            newest[team] = when
    for team, days in NEWS_STALE_DAYS.items():
        last = newest.get(team)
        age = (now_utc() - last).days if last else None
        ok = age is not None and age < days
        note = f"いちばん新しいニュースは{age}日前" if age is not None else "ニュースが1件もありません"
        health.record(f"fresh:{team}", count=age, ok=ok, note=note if not ok else "")


def check_steps():
    """yml から渡された各処理の結果(success / failure)"""
    for step in STEP_LABEL:
        outcome = os.environ.get("S_" + step.upper(), "")
        if outcome:
            health.record(f"step:{step}", ok=(outcome == "success"),
                          note="" if outcome == "success" else f"処理が {outcome} で終わりました")


# ---------- まとめて data/health.json に書く ----------

def build_health(restored):
    prev = load_json(HEALTH_PATH, {})
    prev_checks = prev.get("checks", {}) if isinstance(prev, dict) else {}
    run = health.read_run()
    now = now_utc().isoformat()
    checks = {}
    for key, cur in sorted(run.items()):
        ok = cur["ok"]
        notes = cur["notes"]
        if ok and cur["count"] == 0 and key in ZERO_IS_FAIL:
            ok = False
            notes = notes + ["ページは読めたのに、1件も読み取れませんでした(サイトの作りが変わった可能性)"]
        old = prev_checks.get(key, {})
        streak = (old.get("streak", 0) + 1) if not ok else 0
        checks[key] = {
            "label": label_of(key),
            "ok": ok,
            "count": cur["count"],
            "note": " / ".join(notes)[:300],
            "streak": streak,
            # 失敗が始まった時刻(続いている間は最初の時刻のまま)
            "failing_since": (old.get("failing_since") or now) if not ok else None,
            "last_ok_at": now if ok else old.get("last_ok_at"),
        }
    # この実行で出てこなかった項目(結果を確かめる試合が無かった・消えた試合が直った など)は残さない
    problems = [{"key": k, "label": c["label"], "streak": c["streak"], "note": c["note"],
                 "failing_since": c["failing_since"]}
                for k, c in checks.items() if not c["ok"] and c["streak"] >= STREAK_ALERT]
    data = {
        "updated_at": now,
        "streak_alert": STREAK_ALERT,
        "problems": problems,
        "restored": restored,
        "checks": checks,
        "issue_keys": prev.get("issue_keys", []) if isinstance(prev, dict) else [],
    }
    return data


def save_health(data):
    with open(HEALTH_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


# ---------- 3. 通知(GitHub Issue) ----------

def gh(method, path, body=None):
    token = os.environ.get("GITHUB_TOKEN")
    repo = os.environ.get("GITHUB_REPOSITORY")
    if not token or not repo:
        return None
    url = f"https://api.github.com/repos/{repo}{path}"
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "FukuiTeamsAppBot/1.0",
    })
    with urllib.request.urlopen(req, timeout=20) as res:
        raw = res.read()
    return json.loads(raw) if raw else {}


def open_issues():
    """開いている Issue({題名: 番号})。通知が使えないときは None"""
    items = gh("GET", "/issues?state=open&per_page=100")
    if items is None:
        return None
    return {i["title"]: i["number"] for i in items if "pull_request" not in i}


def mention():
    owner = os.environ.get("GITHUB_REPOSITORY_OWNER")
    return f"@{owner} " if owner else ""


def jst(iso):
    try:
        return datetime.fromisoformat(iso).astimezone(JST).strftime("%m/%d %H:%M")
    except (TypeError, ValueError):
        return "-"


def problems_body(problems, restored):
    lines = [f"{mention()}自動更新で、次の項目が{STREAK_ALERT}回以上続けてうまくいっていません。", ""]
    for p in problems:
        lines.append(f"- **{p['label']}**({p['streak']}回連続、{jst(p['failing_since'])}から)")
        if p["note"]:
            lines.append(f"  - {p['note']}")
    if restored:
        lines += ["", "保存前の点検で、前回の版に戻したファイル: " + "、".join(restored)]
    lines += ["", "詳しくは `data/health.json` と、GitHub Actions の「Check Alerts」のログを見てください。",
              "直ると、このIssueは自動で閉じます。"]
    return "\n".join(lines)


def notify(data):
    try:
        issues = open_issues()
    except Exception as e:
        print(f"[通知] GitHub の Issue を読めませんでした: {e!r}")
        return
    problems = data["problems"]
    keys = sorted(p["key"] for p in problems)
    if issues is None:
        print("[通知] GITHUB_TOKEN が無いので、通知はしません(内容の表示だけ)")
        if problems:
            print(problems_body(problems, data["restored"]))
        return
    try:
        # 自動更新が動いたので、「止まっています」の Issue があれば閉じる
        if STALE_TITLE in issues:
            n = issues[STALE_TITLE]
            gh("POST", f"/issues/{n}/comments", {"body": "自動更新がまた動きました。このIssueを閉じます。"})
            gh("PATCH", f"/issues/{n}", {"state": "closed"})
            print(f"[通知] 「止まっています」のIssue #{n} を閉じました")
        number = issues.get(ISSUE_TITLE)
        if problems:
            body = problems_body(problems, data["restored"])
            if number is None:
                created = gh("POST", "/issues", {"title": ISSUE_TITLE, "body": body})
                print(f"[通知] Issue #{created.get('number')} を立てました")
            elif keys != data.get("issue_keys"):
                # 項目が変わったときだけ書き足す(毎回書くと、メールが20分おきに届くため)
                gh("PATCH", f"/issues/{number}", {"body": body})
                gh("POST", f"/issues/{number}/comments", {"body": "うまくいっていない項目が変わりました。\n\n" + body})
                print(f"[通知] Issue #{number} を更新しました")
        elif number is not None:
            gh("POST", f"/issues/{number}/comments", {"body": "すべての項目が直りました。このIssueを閉じます。"})
            gh("PATCH", f"/issues/{number}", {"state": "closed"})
            print(f"[通知] Issue #{number} を閉じました")
        data["issue_keys"] = keys
    except Exception as e:
        print(f"[通知] GitHub の Issue の操作に失敗しました: {e!r}")


def watchdog():
    """data/status.json が STALE_HOURS 時間より古ければ「止まっています」の Issue を立てる"""
    status = load_json(STATUS_PATH, {})
    try:
        updated = datetime.fromisoformat(str(status.get("updated_at")))
        age_h = (now_utc() - updated).total_seconds() / 3600
    except (TypeError, ValueError):
        updated, age_h = None, None
    stale = age_h is None or age_h >= STALE_HOURS
    print(f"[見張り] データの最終更新: {jst(status.get('updated_at'))}(" +
          (f"{age_h:.1f}時間前" if age_h is not None else "不明") + ")" + (" → 止まっています" if stale else " → 動いています"))
    try:
        issues = open_issues()
    except Exception as e:
        print(f"[見張り] GitHub の Issue を読めませんでした: {e!r}")
        return 1 if stale else 0
    if issues is None:
        return 1 if stale else 0
    try:
        number = issues.get(STALE_TITLE)
        if stale and number is None:
            body = (f"{mention()}データの自動更新が{STALE_HOURS}時間以上止まっています"
                    f"(最終更新: {jst(status.get('updated_at'))})。\n\n"
                    "Cloudflare Worker「fukuspo-cron」と、GitHub Actions の「Check Alerts」の実行履歴を確認してください。\n"
                    "自動更新がまた動くと、このIssueは自動で閉じます。")
            created = gh("POST", "/issues", {"title": STALE_TITLE, "body": body})
            print(f"[見張り] Issue #{created.get('number')} を立てました")
        elif not stale and number is not None:
            gh("POST", f"/issues/{number}/comments", {"body": "自動更新がまた動いています。このIssueを閉じます。"})
            gh("PATCH", f"/issues/{number}", {"state": "closed"})
            print(f"[見張り] Issue #{number} を閉じました")
    except Exception as e:
        print(f"[見張り] GitHub の Issue の操作に失敗しました: {e!r}")
    return 0


def main():
    if "--watchdog" in sys.argv:
        return watchdog()
    restored = validate_changed()
    for name, fn in [("結果が入らない試合", check_result_missing), ("ニュースの新しさ", check_news_fresh),
                     ("各処理の結果", check_steps)]:
        try:
            fn()
        except Exception as e:
            print(f"[WARN] {name}の確認に失敗しました: {e!r}")
    data = build_health(restored)
    bad = [c for c in data["checks"].values() if not c["ok"]]
    print(f"[健康診断] 確認 {len(data['checks'])} 項目 / うまくいかなかった {len(bad)} 項目 / 通知する {len(data['problems'])} 項目")
    for c in bad:
        print(f"  - {c['label']}({c['streak']}回連続) {c['note']}")
    notify(data)
    save_health(data)
    return 0


if __name__ == "__main__":
    sys.exit(main())
