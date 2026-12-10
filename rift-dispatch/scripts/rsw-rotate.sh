#!/usr/bin/env bash
# 免费池撞限额时，自动切到下一个可用的 rsw 账号槽并探活。
# 默认 dry-run；--apply 才真的 rsw use。
# 用法: bash rsw-rotate.sh [--apply] [--agent codebuddy] [--model hy4flash-free]
set -euo pipefail
APPLY=0; AGENT=codebuddy; MODEL=hy4flash-free
while [ $# -gt 0 ]; do
  case "$1" in
    --apply) APPLY=1; shift;;
    --agent) AGENT="${2:?}"; shift 2;;
    --model) MODEL="${2:?}"; shift 2;;
    *) echo "unknown arg: $1" >&2; exit 64;;
  esac
done
command -v rsw >/dev/null || { echo '{"ok":false,"error":"rsw not found"}' >&2; exit 2; }
command -v codebuddy >/dev/null || { echo '{"ok":false,"error":"codebuddy not found"}' >&2; exit 2; }
TMP="$(mktemp "${TMPDIR:-/tmp}/rsw-status.XXXXXX.json")"
trap 'rm -f "$TMP"' EXIT
rsw status "$AGENT" --json >"$TMP"
python3 - "$TMP" "$APPLY" "$AGENT" "$MODEL" <<'PY'
import json, os, subprocess, sys, datetime
status = json.load(open(sys.argv[1]))
apply = sys.argv[2] == "1"
agent = sys.argv[3]
model = sys.argv[4]
a = next((x for x in status.get("agents", []) if x.get("id") == agent), None)
if not a or not a.get("installed"):
    print(json.dumps({"ok": False, "error": f"{agent} not installed"}, ensure_ascii=False)); sys.exit(2)
now = datetime.datetime.now(datetime.timezone.utc)
slots = []
for s in a.get("slots", []):
    exp = s.get("expires_at")
    try:
        e = datetime.datetime.fromisoformat(exp)
    except Exception:
        continue
    if e <= now:
        continue
    slots.append(s["name"])
# 先按最近使用倒序：刚用过的槽通常仍活
slots.sort(key=lambda n: next((s.get("last_used_at","") for s in a["slots"] if s["name"]==n), ""), reverse=True)
orig = a.get("effective") or ""
def probe():
    cmd = ["codebuddy","-p","--output-format","json","--model",model,"--tools","","只回复:OK"]
    try:
        p = subprocess.run(cmd, input="", capture_output=True, text=True, timeout=60)
    except Exception as e:
        return False, f"probe exception: {e}"
    if p.returncode != 0:
        return False, (p.stderr or p.stdout or f"rc={p.returncode}")[:300]
    try:
        d = json.loads(p.stdout)
    except Exception:
        return False, (p.stdout or p.stderr)[:300]
    # codebuddy -p --output-format json 输出的是事件数组；最终结果在 type=result。
    if isinstance(d, list):
        res = next((x for x in d if isinstance(x, dict) and x.get("type") == "result"), None)
        if res is None:
            return False, "no result event in codebuddy JSON"
        if res.get("is_error") or res.get("subtype") not in (None, "success"):
            return False, json.dumps(res.get("result") or res, ensure_ascii=False)[:300]
        if not str(res.get("result") or "").strip():
            return False, "empty result"
        return True, ""
    if d.get("is_error") or d.get("subtype") == "error":
        return False, json.dumps(d.get("error") or d, ensure_ascii=False)[:300]
    return True, ""
results = []
winner = None
for slot in slots:
    if not apply and orig == slot:
        results.append({"slot": slot, "ok": True, "note": "current effective"}); winner = slot; break
    if not apply:
        results.append({"slot": slot, "ok": None, "note": "dry-run; not switched"}); continue
    sw = subprocess.run(["rsw","use",agent,slot,"--force","--json"], capture_output=True, text=True, timeout=30)
    ok, msg = probe()
    results.append({"slot": slot, "switch_rc": sw.returncode, "ok": ok, "error": msg})
    if ok:
        winner = slot; break
if apply and not winner and orig:
    subprocess.run(["rsw","use",agent,orig,"--force","--json"], capture_output=True, text=True, timeout=30)
if apply and not winner:
    print(json.dumps({"ok": False, "agent": agent, "model": model, "effective": orig, "results": results}, ensure_ascii=False, indent=2)); sys.exit(1)
print(json.dumps({"ok": True, "apply": apply, "agent": agent, "model": model, "effective": winner or orig,
                  "candidates": slots, "results": results}, ensure_ascii=False, indent=2))
PY
