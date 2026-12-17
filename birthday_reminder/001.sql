BEGIN IMMEDIATE;
CREATE TABLE settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    enabled INTEGER NOT NULL DEFAULT 1,
    version INTEGER NOT NULL DEFAULT 0,
    imported REAL,
    owner INTEGER,
    bot INTEGER,
    last_sync REAL,
    trust_after REAL NOT NULL DEFAULT 0
);
INSERT INTO settings(id) VALUES (1);

CREATE TABLE birthdays (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    month INTEGER NOT NULL,
    day INTEGER NOT NULL,
    active INTEGER NOT NULL
);
CREATE TABLE groups (
    chat_id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('authorized','inactive','unverified','blocked')),
    added_by INTEGER,
    added_at REAL,
    next_send REAL NOT NULL DEFAULT 0
);
CREATE TABLE membership_updates (
    update_id INTEGER PRIMARY KEY,
    received REAL NOT NULL
);
CREATE TABLE daily_runs (
    chat_id INTEGER NOT NULL REFERENCES groups ON UPDATE CASCADE,
    local_date TEXT NOT NULL,
    version INTEGER NOT NULL,
    completed REAL,
    PRIMARY KEY (chat_id, local_date)
);
CREATE TABLE deliveries (
    id INTEGER PRIMARY KEY,
    chat_id INTEGER NOT NULL,
    local_date TEXT NOT NULL,
    birthday_id TEXT NOT NULL REFERENCES birthdays,
    name TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending'
        CHECK (state IN ('pending','sending','sent','unknown','failed')),
    attempts INTEGER NOT NULL DEFAULT 0,
    last_try REAL,
    retry_at REAL NOT NULL DEFAULT 0,
    message_id INTEGER,
    error TEXT,
    UNIQUE (chat_id, local_date, birthday_id),
    FOREIGN KEY (chat_id, local_date) REFERENCES daily_runs ON UPDATE CASCADE
);
CREATE INDEX delivery_queue ON deliveries(local_date, state, retry_at);
PRAGMA user_version = 1;
COMMIT;
