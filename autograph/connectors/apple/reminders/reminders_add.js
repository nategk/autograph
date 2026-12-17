// JXA: add one reminder. argv[0] = JSON {title, list, due (YYYY-MM-DD, optional), note (optional)}. Prints {id, list}.
function run(argv) {
  const a = JSON.parse(argv[0]); const R = Application('Reminders'); let lst;
  try { lst = R.lists.byName(a.list); lst.name(); } catch (e) { lst = R.defaultList(); }
  const props = {name: a.title}; if (a.note) props.body = a.note;
  if (a.due) props.dueDate = new Date(a.due + 'T09:00:00');
  const r = R.Reminder(props); lst.reminders.push(r);
  return JSON.stringify({id: r.id(), list: lst.name()});
}
