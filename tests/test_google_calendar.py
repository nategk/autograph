"""Google Calendar tools against JSON fixtures (GOOGLE_FAKE_DIR, see autograph/connectors/google/auth.py): one calendar only,
strict validation, no duplicates, attendees only added, nobody emailed unless notify, vault values refused and masked."""
import json
import pytest
from autograph.core import mcp
from autograph.connectors.google import auth as G
from autograph.connectors.google.calendar import cal as C, tools as T

CAL = "me@example.test"
BASE = "calendar__v3__calendars__me%40example.test__events"


def ev(i, title, start, end, **kw):
    return dict(id=i, status="confirmed", summary=title, start=start, end=end, **kw)


@pytest.fixture
def fake(tmp_path, monkeypatch):
    d = tmp_path / "google"; d.mkdir()
    monkeypatch.setattr(G, "FAKE", str(d)); monkeypatch.setenv("AUTOGRAPH_GCAL_ID", CAL)
    monkeypatch.setattr(C, "STATE_DIR", str(tmp_path / "state")); monkeypatch.setattr(C, "_refresh_mirror", lambda: None)
    items = [ev("a1", "Dentist", {"dateTime": "2027-01-05T09:00:00Z"}, {"dateTime": "2027-01-05T10:00:00Z"}, location="Main St",
                description="door code 4821 then upstairs", attendees=[{"email": "x@example.test", "responseStatus": "accepted"}]),
             ev("a2", "Trip", {"date": "2027-01-10"}, {"date": "2027-01-13"}),
             dict(id="gone", status="cancelled")]
    (d / f"{BASE}.json").write_text(json.dumps({"items": items}))
    for e in items[:2]:
        (d / f"{BASE}__{e['id']}.json").write_text(json.dumps(e))
    (d / f"{BASE}__POST.json").write_text(json.dumps(ev("new1", "Lunch", {"dateTime": "2027-01-06T12:00:00Z"}, {"dateTime": "2027-01-06T13:00:00Z"})))
    return d


def writes(d):
    p = d / "_writes.jsonl"
    return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []


def test_tools_are_read_or_write_and_have_no_calendar_argument():
    perms = {t["name"]: mcp.permission(t) for t in T.TOOLS}
    assert perms == {"calendar_events": "read", "calendar_get": "read", "calendar_add": "write", "calendar_update": "write"}
    assert sorted(T.HANDLERS) == sorted(perms)
    assert not any("calendar" in t["inputSchema"]["properties"] for t in T.TOOLS)
    assert not any("delete" in t["name"] for t in T.TOOLS)


def test_list_reads_only_the_one_calendar_and_masks_vault_values(fake):
    out = T.HANDLERS["calendar_events"]({"start": "2027-01-01", "end": "2027-01-31"})
    assert out["calendar"] == CAL and [e["id"] for e in out["events"]] == ["a1", "a2"]
    assert "4821" not in json.dumps(out) and "[REDACTED" in out["events"][0]["description"]
    assert out["events"][1] == {"id": "a2", "title": "Trip", "start": "2027-01-10", "end": "2027-01-12", "all_day": True}
    full = T.HANDLERS["calendar_get"]({"id": "a1"})
    assert full["attendees"] == [{"email": "x@example.test", "response": "accepted"}]
    assert T.HANDLERS["calendar_get"]({"id": "nope"})["status"] == "not_found"


def test_add_validates_and_sends_no_invites_by_default(fake):
    bad = T.HANDLERS["calendar_add"]({"title": "x", "start": "tomorrow", "colour": "red"})
    assert bad["status"] == "rejected" and len(bad["errors"]) == 2
    assert T.HANDLERS["calendar_add"]({"title": "Bank", "start": "2027-01-07", "description": "card 4111 1111 1111 1111"})["status"] == "rejected"
    assert writes(fake) == []
    ok = T.HANDLERS["calendar_add"]({"title": "Lunch", "start": "2027-01-06 12:00", "attendees": ["Y@Example.test"]})
    assert ok["status"] == "created" and ok["invitations_sent"] is False
    (w,) = writes(fake)
    assert w["method"] == "POST" and CAL.replace("@", "%40") in w["url"] and w["params"] == {"sendUpdates": "none"}
    assert w["body"]["end"]["dateTime"].startswith("2027-01-06T13:00") and w["body"]["attendees"] == [{"email": "y@example.test"}]


def test_add_refuses_a_duplicate_unless_confirmed(fake):
    dup = T.HANDLERS["calendar_add"]({"title": "dentist", "start": "2027-01-05T09:00:00Z"})
    assert dup["status"] == "possible_duplicate" and writes(fake) == []
    assert T.HANDLERS["calendar_add"]({"title": "dentist", "start": "2027-01-05T09:00:00Z", "confirm_duplicate": True})["ok"]


def test_update_changes_only_what_is_given_and_only_adds_guests(fake):
    r = T.HANDLERS["calendar_update"]({"id": "a1", "start": "2027-01-05T11:00:00Z", "attendees": ["x@example.test", "z@example.test"]})
    assert r["status"] == "updated" and r["changed"] == ["attendees", "time"]
    (w,) = writes(fake)
    assert w["method"] == "PATCH" and w["url"].endswith("/events/a1") and w["params"] == {"sendUpdates": "none"}
    assert set(w["body"]) == {"start", "end", "attendees"}
    assert w["body"]["end"]["dateTime"].startswith("2027-01-05T12:00")          # keeps its one-hour length
    assert [a["email"] for a in w["body"]["attendees"]] == ["x@example.test", "z@example.test"]
    assert T.HANDLERS["calendar_update"]({"id": "a1", "title": "Dentist"})["status"] == "no_change"
    assert T.HANDLERS["calendar_update"]({"id": "a2", "end": "2027-01-14"})["changed"] == ["time"]
    assert writes(fake)[-1]["body"]["end"] == {"date": "2027-01-15"}            # last day inclusive -> Google's exclusive end


def test_writes_need_the_write_grant(fake, monkeypatch):
    monkeypatch.setattr(G, "granted", lambda: {G.SCOPE["calendar"]})
    assert T.HANDLERS["calendar_events"]({})["calendar"] == CAL
    with pytest.raises(G.NotReady):
        T.HANDLERS["calendar_add"]({"title": "x", "start": "2027-01-01"})
