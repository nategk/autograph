// JXA: list all Apple Notes (metadata only, fast bulk reads). Prints JSON.  Run: osascript -l JavaScript notes_list.js
function run(argv) {
  const Notes = Application('Notes'); const out = [];
  Notes.accounts().forEach(acc => {
    const an = acc.name();
    const walk = (folder, path) => {
      if (folder.name() === 'Recently Deleted') return;
      const n = folder.notes;
      const ids = n.id(), names = n.name(), mod = n.modificationDate(), cre = n.creationDate(), lock = n.passwordProtected();
      for (let i = 0; i < ids.length; i++)
        out.push({id: ids[i], account: an, folder: path, name: names[i], created: cre[i].toISOString(), modified: mod[i].toISOString(), locked: !!lock[i]});
      try { folder.folders().forEach(f => walk(f, path + '/' + f.name())); } catch (e) {}
    };
    acc.folders().forEach(f => walk(f, f.name()));
  });
  return JSON.stringify(out);
}
