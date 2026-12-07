import csv
import hashlib
import io
import json
import sqlite3
import tempfile
from contextlib import closing, contextmanager
from pathlib import Path

from models.transaction import Transaction, utc_now
from services.portfolio import replay

SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_version(version INTEGER NOT NULL);
INSERT INTO schema_version SELECT 1 WHERE NOT EXISTS(SELECT 1 FROM schema_version);
CREATE TABLE IF NOT EXISTS transactions(
 id TEXT PRIMARY KEY, ticker TEXT, executed_at TEXT NOT NULL, payload TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS tx_ticker_time ON transactions(ticker, executed_at);
CREATE TABLE IF NOT EXISTS audit(
 id INTEGER PRIMARY KEY, at TEXT NOT NULL, action TEXT NOT NULL,
 transaction_id TEXT, before_json TEXT, after_json TEXT);
CREATE TABLE IF NOT EXISTS batches(token TEXT PRIMARY KEY, digest TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS cache(namespace TEXT NOT NULL, key TEXT NOT NULL,
 payload TEXT NOT NULL, PRIMARY KEY(namespace,key));
"""


class Repository:
    def __init__(self, path="data/portfolio.sqlite3"):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as con:
            con.executescript(SCHEMA)
            if con.execute("SELECT version FROM schema_version").fetchone()[0] != 1:
                raise ValueError("Unsupported database schema version")

    @contextmanager
    def connect(self):
        con = sqlite3.connect(self.path, timeout=20)
        try:
            con.execute("PRAGMA foreign_keys=ON")
            yield con
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()

    @staticmethod
    def _list(con):
        return [Transaction.model_validate_json(row[0]) for row in con.execute("SELECT payload FROM transactions ORDER BY executed_at, rowid")]

    def list_transactions(self):
        with self.connect() as con:
            return self._list(con)

    @staticmethod
    def _audit(con, action, tx_id, before=None, after=None):
        con.execute("INSERT INTO audit(at,action,transaction_id,before_json,after_json) VALUES(?,?,?,?,?)",
                    (utc_now().isoformat(), action, tx_id, before, after))

    def insert_batch(self, transactions, token):
        if not transactions:
            raise ValueError("No transactions to save")
        txs = [Transaction.model_validate(t.model_dump()) for t in transactions]
        digest = hashlib.sha256("".join(t.model_dump_json() for t in txs).encode()).hexdigest()
        with self.connect() as con:
            con.execute("BEGIN IMMEDIATE")
            prior = con.execute("SELECT digest FROM batches WHERE token=?", (token,)).fetchone()
            if prior:
                if prior[0] != digest:
                    raise ValueError("This batch token was already used for different content")
                return False
            replay(self._list(con) + txs)
            for tx in txs:
                con.execute("INSERT INTO transactions VALUES(?,?,?,?)", (tx.id, tx.ticker, tx.executed_at.isoformat(), tx.model_dump_json()))
                self._audit(con, "INSERT", tx.id, after=tx.model_dump_json())
            con.execute("INSERT INTO batches VALUES(?,?)", (token, digest))
        return True

    def replace(self, tx, expected_modified_at):
        tx = Transaction.model_validate(tx.model_dump())
        with self.connect() as con:
            con.execute("BEGIN IMMEDIATE")
            existing = {t.id: t for t in self._list(con)}
            old = existing.get(tx.id)
            if old is None or old.modified_at != expected_modified_at:
                raise ValueError("Record changed or was deleted; reload before editing")
            updated = Transaction.model_validate({**tx.model_dump(), "created_at": old.created_at, "modified_at": utc_now()})
            replay([t for t in existing.values() if t.id != tx.id] + [updated])
            con.execute("UPDATE transactions SET ticker=?,executed_at=?,payload=? WHERE id=?",
                        (updated.ticker, updated.executed_at.isoformat(), updated.model_dump_json(), tx.id))
            self._audit(con, "UPDATE", tx.id, old.model_dump_json(), updated.model_dump_json())

    def delete(self, tx_id, expected_modified_at):
        with self.connect() as con:
            con.execute("BEGIN IMMEDIATE")
            txs = self._list(con)
            old = next((t for t in txs if t.id == tx_id), None)
            if old is None or old.modified_at != expected_modified_at:
                raise ValueError("Record changed or was deleted; reload before deleting")
            replay([t for t in txs if t.id != tx_id])
            con.execute("DELETE FROM transactions WHERE id=?", (tx_id,))
            self._audit(con, "DELETE", tx_id, old.model_dump_json())

    def audit_history(self):
        with self.connect() as con:
            con.row_factory = sqlite3.Row
            return [dict(row) for row in con.execute("SELECT * FROM audit ORDER BY id DESC")]

    def cache_get(self, namespace, key):
        with self.connect() as con:
            row = con.execute("SELECT payload FROM cache WHERE namespace=? AND key=?", (namespace, key)).fetchone()
            return json.loads(row[0]) if row else None

    def cache_set(self, namespace, key, payload):
        with self.connect() as con:
            con.execute("INSERT INTO cache VALUES(?,?,?) ON CONFLICT(namespace,key) DO UPDATE SET payload=excluded.payload",
                        (namespace, key, json.dumps(payload)))

    def backup_bytes(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "backup.sqlite3"
            with self.connect() as source, closing(sqlite3.connect(target)) as dest:
                source.backup(dest)
            return target.read_bytes()

    def restore_bytes(self, content):
        # Validate before touching the active database. SQLite backup gives an atomic restore.
        with tempfile.TemporaryDirectory() as folder:
            candidate = Path(folder) / "restore.sqlite3"
            candidate.write_bytes(content)
            with closing(sqlite3.connect(candidate)) as source:
                if source.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise ValueError("Backup integrity check failed")
                if source.execute("SELECT version FROM schema_version").fetchone()[0] != 1:
                    raise ValueError("Unsupported backup schema")
                # Read/validate all application tables before copying an untrusted file.
                replay(self._list(source))
                for table in ("audit", "batches", "cache"):
                    source.execute(f"SELECT * FROM {table} LIMIT 1")
                with self.connect() as dest:
                    source.backup(dest)
            with self.connect() as con:
                self._audit(con, "RESTORE", None)

    def export_csv(self):
        out = io.StringIO(newline="")
        fields = list(Transaction.model_fields)
        writer = csv.DictWriter(out, fieldnames=fields)
        writer.writeheader()
        for tx in self.list_transactions():
            row = tx.model_dump(mode="json")
            # Neutralize spreadsheet formulas in text without changing numeric negatives.
            for key in ("company_name", "exchange", "broker", "broker_reference", "original_input", "notes"):
                if row[key].startswith(("=", "+", "-", "@", "\t", "\r")):
                    row[key] = "'" + row[key]
            writer.writerow(row)
        return out.getvalue()


def read_csv(content: str):
    rows = list(csv.DictReader(io.StringIO(content.lstrip("\ufeff"))))
    for row in rows:
        for key in ("ticker", "quantity", "price", "split_ratio"):
            if not row.get(key):
                row[key] = None
        for key in ("company_name", "exchange", "broker", "broker_reference", "original_input", "notes"):
            value = row.get(key, "")
            if len(value) > 1 and value[0] == "'" and value[1] in "=+-@\t\r":
                row[key] = value[1:]
        # Preserve IDs for roundtrip exports; manual minimal CSV may omit them.
    return rows
