"""Transport: how data moves between places. This is the only code that knows about transfer methods (a local folder,
rclone or rsync over ssh) or about other machines. Connectors never import it: they read and write local folders, and
each setup decides in _meta/locations.toml how those folders are filled or emptied, and in _meta/jobs.toml which
machine runs what. Python 3.9 compatible, standard library only (rclone, rsync and ssh are called as programs).

  location.py   parse a location (`/path`, `rclone:REMOTE:PATH`, `ssh:HOST:PATH`, `@name`) and resolve names
  copy.py       one-way copy or move between two locations; never deletes anything at the destination
  store.py      list, fetch, put and move single files, for the two-way mirror (autograph/sync/mirror.py)
  serve.py      serve a location as files a reader can open (a local path as is, rclone over HTTP on a socket)
  remote.py     run an `autograph` command on another machine
  command.py    `autograph transfer ...`
"""
