"""Admin CLI (run on the machine that serves the gateway): enroll | status | revoke-client ID | revoke-all | remove-credential ID"""
from autograph.core import settings  # noqa: F401  (loads ~/.config/autograph/env)
import sys, os
from .store import db, new_enroll_code, now
c = db(); a = sys.argv[1:] or ["status"]
if a[0] == "enroll":
    print(f"{os.environ.get('AUTOGRAPH_ISSUER','https://HOST')}/enroll?code={new_enroll_code()}\n(single use, expires in 15 minutes)")
elif a[0] == "status":
    print("passkeys:", [(r['id'][:10]+'...', r['label']) for r in c.execute("SELECT * FROM credentials")])
    for r in c.execute("SELECT c.client_id, c.name, (SELECT COUNT(*) FROM tokens t WHERE t.client_id=c.client_id AND t.kind='access' AND t.revoked=0 AND t.expires>?) live FROM clients c", (now(),)): print(dict(r))
elif a[0] == "revoke-client": c.execute("UPDATE tokens SET revoked=1 WHERE client_id=?", (a[1],)); c.execute("DELETE FROM clients WHERE client_id=?", (a[1],)); c.commit(); print("revoked")
elif a[0] == "revoke-all": c.execute("UPDATE tokens SET revoked=1"); c.commit(); print("all tokens revoked")
elif a[0] == "remove-credential": c.execute("DELETE FROM credentials WHERE id LIKE ?", (a[1]+"%",)); c.commit(); print("removed")
