from decimal import Decimal as D

import pytest

from database.repository import Repository, read_csv
from models.transaction import Transaction
from services.portfolio import replay
from tests.test_accounting import tx


def test_persist_audit_correct_delete_and_rollback(tmp_path):
    path = tmp_path / "portfolio.db"
    repo = Repository(path)
    buy, sell = tx(), tx("SELL", price="50", day=2)
    repo.insert_batch([buy, sell], "initial")
    assert not repo.insert_batch([buy, sell], "initial")
    repo = Repository(path)
    assert replay(repo.list_transactions()).realized == -5000
    corrected = Transaction.model_validate({**buy.model_dump(), "price": D("60"), "total_value": D("6000")})
    repo.replace(corrected, buy.modified_at)
    assert replay(repo.list_transactions()).realized == -1000
    with pytest.raises(ValueError, match="exceeds"):
        repo.delete(buy.id, repo.list_transactions()[0].modified_at)
    assert len(repo.list_transactions()) == 2
    repo.delete(sell.id, sell.modified_at)
    assert [r["action"] for r in repo.audit_history()] == ["DELETE", "UPDATE", "INSERT", "INSERT"]


def test_atomic_batch_and_unique_ids(tmp_path):
    repo = Repository(tmp_path / "x.db")
    with pytest.raises(ValueError):
        repo.insert_batch([tx(), tx("SELL", quantity="101", day=2)], "bad")
    assert repo.list_transactions() == [] and repo.audit_history() == []
    buy = tx()
    with pytest.raises(Exception):
        repo.insert_batch([buy, buy], "duplicate-id")
    assert repo.list_transactions() == []


def test_backup_restore_csv_roundtrip(tmp_path):
    repo = Repository(tmp_path / "x.db")
    buy = tx(notes="=HYPERLINK(unsafe)")
    repo.insert_batch([buy], "one")
    backup = repo.backup_bytes()
    text = repo.export_csv()
    assert "'=HYPERLINK" in text
    assert Transaction.model_validate(read_csv(text)[0]) == buy
    repo.delete(buy.id, buy.modified_at)
    repo.restore_bytes(backup)
    assert repo.list_transactions() == [buy]
    assert repo.audit_history()[0]["action"] == "RESTORE"


def test_invalid_restore_preserves_live_data(tmp_path):
    repo = Repository(tmp_path / "x.db")
    repo.insert_batch([tx()], "one")
    with pytest.raises(Exception):
        repo.restore_bytes(b"not a database")
    assert len(repo.list_transactions()) == 1


def test_reinvested_dividend_survives_restart_csv_and_backup(tmp_path):
    repo = Repository(tmp_path / "dividend.db")
    dividend = Transaction(type="DIVIDEND", ticker="TEST", executed_at="2025-01-02",
        total_value="5.89", fees="0.89", quantity="0.05", price="100")
    repo.insert_batch([dividend], "reinvestment")
    repo = Repository(repo.path)
    assert replay(repo.list_transactions()).positions["TEST"].quantity == D("0.05")
    assert Transaction.model_validate(read_csv(repo.export_csv())[0]) == dividend
    backup = repo.backup_bytes()
    repo.delete(dividend.id, dividend.modified_at)
    repo.restore_bytes(backup)
    assert repo.list_transactions() == [dividend]
