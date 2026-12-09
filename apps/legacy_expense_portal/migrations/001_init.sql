-- Initial SQLite schema migration for Legacy Expense & Reimbursement Portal (v1998-SSR)
CREATE TABLE IF NOT EXISTS expense_tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_no TEXT NOT NULL UNIQUE,
    vendor_name TEXT NOT NULL,
    expense_amount REAL NOT NULL,
    cost_center TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'POSTED',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS expense_sessions (
    token TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_expense_tickets_created_at ON expense_tickets (id DESC);
