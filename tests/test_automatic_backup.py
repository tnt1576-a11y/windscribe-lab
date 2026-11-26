from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch

import pytest
from PySide6.QtWidgets import QPushButton

from windscribe_lab.anticensorship import RECOVERY_FILE, SettingsController
from windscribe_lab.antischema import AntiCensorship, EngineDocument, SettingsError, encrypt
from windscribe_lab.engine import Runner
from windscribe_lab.models import Location, Result, RunConfig, make_plan
from windscribe_lab.storage import Store
from windscribe_lab.ui import MainWindow
from test_anticensorship import controller, fake_protector, fixture_stream, FakeClient


@pytest.mark.parametrize("old_backup", [b"unreadable old backup", b"", b'{"format":99}'])
def test_unreadable_backup_does_not_require_review(tmp_path, old_backup):
    ctrl, registry, host, client = controller(tmp_path)
    ctrl.path.write_bytes(old_backup)
    ctrl.begin({"state": "disconnected"})
    assert [p.read_bytes() for p in (tmp_path / "recovery-archives").glob("*.dpapi")] == [old_backup]
    assert ctrl.journal["original"] == asdict(EngineDocument.from_registry(registry.read()).current)
    assert registry.writes == 0 and host.stops == 0 and client.disconnects == 0


def test_new_run_restores_current_settings_instead_of_previous_run_baseline(tmp_path):
    ctrl, registry, host, client = controller(tmp_path)
    ctrl.begin({})
    old_backup = ctrl.path.read_bytes()
    current = AntiCensorship("Auto", "", "Regular", True)
    registry.value = encrypt(fixture_stream(anti=current, language="de"))
    baseline = EngineDocument.from_registry(registry.read()).plain
    ctrl.begin({"state": "disconnected"})
    assert registry.writes == 0 and host.stops == 0
    assert ctrl.journal["original"] == asdict(current)
    ctrl.apply(AntiCensorship("Disabled", "", "Alternate", False))
    ctrl.restore()
    assert EngineDocument.from_registry(registry.read()).plain == baseline
    assert [p.read_bytes() for p in (tmp_path / "recovery-archives").glob("*.dpapi")] == [old_backup]


def test_failed_preflight_keeps_existing_backup(tmp_path):
    ctrl, registry, host, client = controller(tmp_path)
    ctrl.path.write_bytes(b"prior backup")
    host.version = lambda: (99, 0, 0)
    with pytest.raises(SettingsError, match="not been verified"):
        ctrl.begin({})
    assert ctrl.path.read_bytes() == b"prior backup"
    assert not (tmp_path / "recovery-archives").exists()
    assert registry.writes == 0 and host.stops == 0


def test_repeated_stop_on_success_runs_start_without_manual_recovery(tmp_path, qapp):
    _, registry, host, _ = controller(tmp_path)
    class Client(FakeClient):
        def __init__(self, *args):
            super().__init__()
        def ports(self):
            return {"tcp": [443]}
    def settings(client, directory, logger):
        return SettingsController(client, directory, logger, registry=registry, host=host, protector=fake_protector)
    store = Store(tmp_path)
    profiles = [asdict(AntiCensorship("Auto", "", "Alternate", True))]
    cfg = RunConfig(stop_on_success=True, anti_profiles=profiles)
    plan = make_plan([Location("1", "Germany", "DE", "Frankfurt", "Castle")], {"tcp": [443]}, anti_profiles=profiles)
    with patch("windscribe_lab.engine.Client", Client), patch("windscribe_lab.engine.SettingsController", settings), \
         patch.object(Runner, "measure", return_value=Result("verified", https_ok=2, tunnel_verified=True)) as measure:
        for _ in range(3):
            run = store.create_run(cfg, plan, "live")
            Runner(store, run).run()
            assert store.run(run)["state"] == "connected"
            assert store.tasks(run)[0][2].working
    assert measure.call_count == 3
    assert len(list((tmp_path / "recovery-archives").glob("*.dpapi"))) == 2


def test_existing_backup_has_no_review_button_or_startup_prompt(tmp_path, qapp):
    (tmp_path / RECOVERY_FILE).write_bytes(b"old backup")
    with patch("windscribe_lab.ui.QTimer.singleShot"):
        window = MainWindow(tmp_path, Path(__file__).resolve().parents[1] / "assets")
    try:
        assert not any("recovery" in b.text().lower() for b in window.findChildren(QPushButton))
        assert "recovery" not in window.notice.text().lower()
        window.set_busy(False)
        assert window.setup_start.isEnabled()
    finally:
        window.close()
