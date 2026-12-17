import os
from conftest import ag


def test_index_lists_notes_by_summary(env):
    d = os.path.join(env["AUTOGRAPH_DIR"], "notes"); os.makedirs(d)
    open(os.path.join(d, "one.md"), "w").write("---\ntitle: One\nsummary: The first note.\n---\nBody\n")
    os.makedirs(os.path.join(env["AUTOGRAPH_DIR"], "archive"))
    open(os.path.join(env["AUTOGRAPH_DIR"], "archive", "raw.md"), "w").write("raw")
    ag(env, "index")
    idx = open(os.path.join(d, "_index.md")).read()
    assert "[[one]]" in idx and "The first note." in idx
    assert not os.path.exists(os.path.join(env["AUTOGRAPH_DIR"], "archive", "_index.md"))   # bulk stores are skipped
