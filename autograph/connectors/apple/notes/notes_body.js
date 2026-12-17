// JXA: print {id: html} for the note ids given as arguments. Locked/unreadable notes are skipped.
function run(argv) {
  const Notes = Application('Notes'); const out = {};
  argv.forEach(id => { try { out[id] = Notes.notes.byId(id).body(); } catch (e) {} });
  return JSON.stringify(out);
}
