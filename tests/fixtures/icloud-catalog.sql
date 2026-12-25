-- A minimal iCloud Drive catalog (paths relative to the iCloud Drive root: Documents/..., Desktop/...) with the columns the apple-icloud-drive connector reads (for tests).
CREATE TABLE files(path TEXT PRIMARY KEY, name TEXT, parent TEXT, top_level TEXT, is_dir INT, size INT, extension TEXT,
                   mime_type TEXT, mod_time TEXT, first_seen TEXT, last_seen TEXT, root TEXT NOT NULL DEFAULT 'Documents');
CREATE VIRTUAL TABLE files_fts USING fts5(path, name, content='files', content_rowid='rowid');
CREATE TRIGGER files_ai AFTER INSERT ON files BEGIN INSERT INTO files_fts(rowid,path,name) VALUES(new.rowid,new.path,new.name); END;
CREATE TRIGGER files_ad AFTER DELETE ON files BEGIN INSERT INTO files_fts(files_fts,rowid,path,name) VALUES('delete',old.rowid,old.path,old.name); END;
CREATE TRIGGER files_au AFTER UPDATE ON files BEGIN
  INSERT INTO files_fts(files_fts,rowid,path,name) VALUES('delete',old.rowid,old.path,old.name);
  INSERT INTO files_fts(rowid,path,name) VALUES(new.rowid,new.path,new.name); END;
