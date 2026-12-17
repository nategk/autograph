// JXA: export all Apple Reminders lists as JSON (bulk reads).
function run(argv) {
  const R = Application('Reminders'); const out = [];
  R.lists().forEach(l => {
    const r = l.reminders, ln = l.name();
    const ids = r.id(), names = r.name(), bodies = r.body(), done = r.completed(), due = r.dueDate(), cdate = r.completionDate(), prio = r.priority(), flag = r.flagged();
    for (let i = 0; i < ids.length; i++)
      out.push({list: ln, id: ids[i], name: names[i], body: bodies[i] || '', completed: !!done[i], due: due[i] ? due[i].toISOString() : null,
                completed_on: cdate[i] ? cdate[i].toISOString() : null, priority: prio[i], flagged: !!flag[i]});
  });
  return JSON.stringify(out);
}
