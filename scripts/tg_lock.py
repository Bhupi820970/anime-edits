"""Cross-repo Telegram lock: only one Telegram job across BiBi's channel repos at a time.
Same account session in two places at once can kill the session, so every TG job waits here first.
Public repo: coded logs only."""
import json, os, sys, time, urllib.request
REPOS = [os.environ.get("GITHUB_REPOSITORY", "x/x").split("/")[1]]  # each repo has its OWN Telegram session since Dec 15: only wait for this repo's own TG jobs
TG_WF = {"tg-source", "tpl-demo", "tg-setup", "fetch", "family-fetch", "source", "family", "tg-songs-setup", "tg-songs-add", "anime-render", "love-render", "family-render"}
OWNER = "Bhupi820970"
def api(path):
    req = urllib.request.Request(f"https://api.github.com{path}", headers={
        "Authorization": f"Bearer {os.environ['CROSS_TOKEN']}", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as r: return json.loads(r.read())
def busy(me_repo, me_id, me_created):
    for repo in REPOS:
        for st in ("in_progress", "queued"):
            try: runs = api(f"/repos/{OWNER}/{repo}/actions/runs?status={st}&per_page=50")["workflow_runs"]
            except Exception: print("L:e"); continue
            for r in runs:
                if r["name"] not in TG_WF or (repo == me_repo and r["id"] == me_id): continue
                if st == "queued": continue
                # older running job holds the lock; on exact tie, lower id wins
                if (r["run_started_at"] or r["created_at"], r["id"]) < (me_created, me_id): return True
    return False
def main():
    me_repo = os.environ["GITHUB_REPOSITORY"].split("/")[1]; me_id = int(os.environ["GITHUB_RUN_ID"])
    me = api(f"/repos/{OWNER}/{me_repo}/actions/runs/{me_id}")
    created = me.get("run_started_at") or me["created_at"]
    limit = time.time() + float(os.environ.get("LOCK_WAIT_MIN", "300")) * 60
    while busy(me_repo, me_id, created):
        if time.time() > limit: print("L:timeout"); sys.exit(1)
        print("L:wait", flush=True); time.sleep(120)
    print("L:ok")
if __name__ == "__main__": main()
