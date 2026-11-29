"""
取得状況の記録(2026/11/29 追加)。

各スクリプトが「どの情報元から何件取れたか・失敗したか」をここに書き残し、
最後に data_health.py がまとめて data/health.json と通知(GitHub Issue)に使う。

- 1回の実行の記録は、一時ファイル(環境変数 FUKUSPO_HEALTH_RUN の場所)に1行ずつ足していく。
  GitHub Actions では yml でこの場所を決める。手元で試すときは一時フォルダに書く。
- 記録に失敗しても、本来の処理(日程・結果・ニュースの更新)は止めない。

key は「項目:情報元」の形(例「schedule:BW」「news:THUNDER」)。
"""

import json
import os
import tempfile
from datetime import datetime, timezone

RUN_PATH = os.environ.get("FUKUSPO_HEALTH_RUN") or os.path.join(tempfile.gettempdir(), "fukuspo_health_run.jsonl")


def record(key, count=None, ok=True, note=""):
    """key の取得結果を1件残す。count は取れた件数(分からなければ None)"""
    try:
        line = {"key": key, "ok": bool(ok), "count": count, "note": str(note)[:300],
                "at": datetime.now(timezone.utc).isoformat()}
        with open(RUN_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")
    except Exception as e:
        print(f"[WARN] 取得状況の記録に失敗しました: {e!r}")


def fail(key, note=""):
    """key の取得に失敗したことを残す"""
    record(key, ok=False, note=note)


def read_run():
    """この実行で残した記録を key ごとにまとめる。
    同じ key が何回も出たときは、件数を足し、1回でも失敗があれば失敗にする。"""
    out = {}
    if not os.path.exists(RUN_PATH):
        return out
    with open(RUN_PATH, "r", encoding="utf-8") as f:
        for raw in f:
            try:
                line = json.loads(raw)
            except ValueError:
                continue
            cur = out.setdefault(line["key"], {"ok": True, "count": None, "notes": []})
            if not line.get("ok", True):
                cur["ok"] = False
            if line.get("count") is not None:
                cur["count"] = (cur["count"] or 0) + int(line["count"])
            if line.get("note") and line["note"] not in cur["notes"]:
                cur["notes"].append(line["note"])
    return out


def reset_run():
    """実行の始めに、前の記録を消す(手元で何度も試すとき用。GitHub Actions では毎回まっさら)"""
    try:
        if os.path.exists(RUN_PATH):
            os.remove(RUN_PATH)
    except OSError:
        pass
