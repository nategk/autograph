"""Admin CLI (run on the machine that serves the gateway): enroll | status | revoke-client ID | revoke-all | remove-credential ID
  job-token mint JOB --caller TOKEN_ID [--scope "read write"] [--minutes N]   prints {"token","token_id","expires"} as JSON
  job-token revoke JOB
Job tokens are for the jobs worker on this machine (client pi-jobs); see autograph/connectors/autograph/agents."""
from autograph.core import settings  # noqa: F401  (loads ~/.config/autograph/env)
import argparse, json, sys, os
from .store import db, new_enroll_code, now, mint_job_token, revoke_job_token
c = db(); a = sys.argv[1:] or ["status"]
if a[0] == "job-token":
    ap = argparse.ArgumentParser(prog="autograph gateway job-token")
    ap.add_argument("action", choices=["mint", "revoke"]); ap.add_argument("job")
    ap.add_argument("--caller", default=""); ap.add_argument("--scope", default=""); ap.add_argument("--minutes", type=int, default=30)
    o = ap.parse_args(a[1:])
    try:
        if o.action == "revoke":
            print(json.dumps({"revoked": revoke_job_token(o.job)}))
        else:
            if not 1 <= o.minutes <= 24 * 60: sys.exit("minutes must be 1 to 1440")
            tok, tid, exp = mint_job_token(o.job, o.caller, o.scope, o.minutes, os.environ.get("AUTOGRAPH_SCOPE_PREFIX", "autograph"))
            print(json.dumps({"token": tok, "token_id": tid, "expires": exp}))
    except (ValueError, PermissionError) as e:
        sys.exit(f"job-token: {e}")
elif a[0] == "enroll":
    print(f"{os.environ.get('AUTOGRAPH_ISSUER','https://HOST')}/enroll?code={new_enroll_code()}\n(single use, expires in 15 minutes)")
elif a[0] == "status":
    print("passkeys:", [(r['id'][:10]+'...', r['label']) for r in c.execute("SELECT * FROM credentials")])
    for r in c.execute("SELECT c.client_id, c.name, (SELECT COUNT(*) FROM tokens t WHERE t.client_id=c.client_id AND t.kind='access' AND t.revoked=0 AND t.expires>?) live FROM clients c", (now(),)): print(dict(r))
elif a[0] == "revoke-client": c.execute("UPDATE tokens SET revoked=1 WHERE client_id=?", (a[1],)); c.execute("DELETE FROM clients WHERE client_id=?", (a[1],)); c.commit(); print("revoked")
elif a[0] == "revoke-all": c.execute("UPDATE tokens SET revoked=1"); c.commit(); print("all tokens revoked")
elif a[0] == "remove-credential": c.execute("DELETE FROM credentials WHERE id LIKE ?", (a[1]+"%",)); c.commit(); print("removed")
