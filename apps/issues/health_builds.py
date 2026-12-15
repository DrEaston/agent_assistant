"""Read-only production probes for build and notification paths."""
import time
from apps.issues import merges
from core.notify.store import NotifyStore

def _result(ok, summary):
    from apps.issues.health import ProbeResult
    return ProbeResult(ok, summary)

def held_callback(db, request=merges._request):
    notify, checked = NotifyStore(db), 0
    rows = db.connect().execute("SELECT user_id,pull_request FROM dieter_chat_builds WHERE status='replied' AND pull_request IS NOT NULL AND updated_at>=? ORDER BY id DESC LIMIT 20", (time.time()-7200,)).fetchall()
    for row in rows:
        pr = merges.pull(row['pull_request'], request)
        if not pr or pr.get('state')!='open' or not any(x.get('name')=='hold' for x in pr.get('labels') or []): continue
        checked += 1; item = notify.item(row['user_id'], merges.key(row['pull_request']))
        if not item or item.get('done_at') or item.get('dismissed_at'): return _result(False, f"Held PR {row['pull_request']} has no open merge notification")
    return _result(True, f"{checked} recent held callback(s) have merge notifications")

def closed_pr_cleanup(db, request=merges._request):
    notify, checked = NotifyStore(db), 0
    for user in db.connect().execute("SELECT DISTINCT user_id FROM dieter_notifications").fetchall():
        for item in notify.posted(user['user_id']):
            if item.get('kind')!='merge': continue
            checked += 1; parts=item['key'].split(':'); repo,number=((parts[1],parts[2]) if len(parts)==3 else (merges.REPO,parts[-1])); pr=merges.pull(number,request,repo)
            if pr is None: return _result(False, f"Could not evaluate merge item for PR {number}")
            state='merged' if pr.get('merged') else pr.get('state')
            if state!='open' or pr.get('mergeable_state')=='dirty': return _result(False, f"Open merge item points to {state or 'conflicted'} PR {number}")
    return _result(True, f"{checked} merge notification(s) point to open pull requests")

def restart_loop(db, now=None):
    rows=db.connect().execute("SELECT report_id,project_id,count(*) attempts,max(COALESCE(w.pull_request,b.pull_request)) pr,max(CASE WHEN COALESCE(w.branch,'')!='' THEN 1 ELSE 0 END) has_branch FROM dieter_chat_builds b LEFT JOIN dieter_build_work w ON w.id=b.work_id WHERE b.created_at>=? AND b.status IN ('replied','failed','stopped') AND b.idle=1 AND (b.report_id IS NOT NULL OR b.project_id IS NOT NULL) GROUP BY report_id,project_id HAVING count(*)>2",((now or time.time())-3600,)).fetchall(); bad=[r for r in rows if not r['pr'] and not r['has_branch']]
    projects=sum(1 for r in bad if r['project_id'] is not None)
    detail=f" ({projects} project(s))" if projects else ""
    return _result(not bad, f"{len(bad)} item(s){detail} started more than twice without a branch or PR" if bad else "No report or project is restarting without recorded work")

def codex_worker(db, now=None):
    conn = db.connect(); now = now or time.time()
    identities = {r['worker_id'] for r in conn.execute(
        "SELECT worker_id FROM dieter_codex_workers WHERE seen_at>=?", (now-300,))}
    running = conn.execute(
        "SELECT claimed_by_worker FROM dieter_chat_builds WHERE model='codex' "
        "AND status IN ('starting','working')").fetchall()
    offline = {r['claimed_by_worker'] for r in running if r['claimed_by_worker'] and r['claimed_by_worker'] not in identities}
    if offline or (running and not identities):
        return _result(False, "A Codex build is running but its owning worker is offline")
    return _result(True, f"{len(identities)} live Codex worker(s); {len(running)} running build(s)")
