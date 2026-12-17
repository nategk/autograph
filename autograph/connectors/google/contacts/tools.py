"""MCP tools for Google Contacts: search the local mirror (read) and add or update contacts (write). Served by the hub,
which asks for the write permission for contact_add and contact_update (see autograph/core/mcp.py). Apps that can only
write notes can use the inbox instead (`autograph run google-contacts inbox`)."""
from autograph.core import settings, mcp
from . import write as W
S, A, I = "string", "array", "integer"
obj = mcp.schema
ITEM = {"description": "Text, an object {value, type} (type: home|work|mobile|other), or a list of those.", "anyOf": [{"type": S}, {"type": "object"}, {"type": A}]}
FIELDS = {"name": {"type": S, "description": "Full name, e.g. 'Jane Doe'."}, "given": {"type": S}, "family": {"type": S}, "nicknames": ITEM, "emails": ITEM, "phones": ITEM, "addresses": ITEM, "urls": ITEM,
          "org": {"type": S, "description": "Company."}, "title": {"type": S}, "department": {"type": S}, "birthday": {"type": S, "description": "YYYY-MM-DD, or --MM-DD when the year is unknown."},
          "note": {"type": S, "description": "Free text. On update it is APPENDED with today's date, never overwritten. Never put passwords, card or account numbers here."}}
def ro(t): return {"title": t, "readOnlyHint": True, "openWorldHint": False}
def wr(t): return {"title": t, "readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False}
def _update(a): ref = a.pop("contact"); return W.update(ref, a)
_SPEC = {
 "contact_search": ("contacts:read", ro("Search contacts"), f"Search {settings.OWNER_S} Google Contacts (local mirror) by name, company, email, phone digits or nickname. Search BEFORE adding to avoid duplicates.", obj({"query": {"type": S}, "limit": {"type": I, "description": "1-25, default 10."}}, ("query",)), lambda a: {"matches": W.search(a["query"], a.get("limit", 10))}),
 "contact_add": ("contacts:write", wr("Add a contact"), f"Create a new Google Contact. Strictly validated: unknown fields, bad emails/phones/birthdays, and anything resembling a password or card/account number are rejected with reasons (nothing is guessed). Refuses to create a duplicate (same email/phone) and asks for confirm_duplicate when only the name matches. Confirm the details with {settings.OWNER} before calling unless they were clearly given.",
                  obj(dict(FIELDS, confirm_duplicate={"type": "boolean", "description": "Only after a possible_duplicate answer, when it really is a different person."})), W.add),
 "contact_update": ("contacts:write", wr("Update a contact"), "Add details to an existing contact: new emails/phones/addresses/urls/nicknames are ADDED (never replacing or removing existing ones), org/title/department/birthday/name are set, note is appended. There is no delete. 'contact' is the id (people/c123...), or an exact name or email.",
                    obj(dict(FIELDS, contact={"type": S, "description": "id (people/c123...), exact name, or exact email."}), ("contact",)), _update),
}

TOOLS = [dict(name=n, title=a["title"], description=d, inputSchema=sch, annotations=mcp.annotations(a["title"], a.get("readOnlyHint") is True))
         for n, (_scope, a, d, sch, _h) in _SPEC.items()]
HANDLERS = {n: spec[4] for n, spec in _SPEC.items()}
