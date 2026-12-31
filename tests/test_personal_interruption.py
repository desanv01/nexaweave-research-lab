"""Interrupted Windows sessions. Temporary leases only, no services or provider."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
from queue import SimpleQueue
import sys
import tempfile
from threading import Event
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.personal import actions, authority, control, desktop, inventory, recovery, runtime


class InventoryBoundary(unittest.TestCase):
    def test_pending_requires_graph_success_and_never_returns_backup_data(self):
        for error, status in ((None, 3), (ValueError("operations_pending"), 2)):
            out = StringIO()
            with patch.object(inventory, "tables", return_value=({}, True)), \
                    patch.object(inventory, "graph", side_effect=error) as graph, \
                    patch.object(sys, "stdin", StringIO("{}")), redirect_stdout(out):
                self.assertEqual(inventory.main(), status)
            graph.assert_called_once()
            with patch.object(recovery.subprocess, "run", return_value=Mock(
                    returncode=status, stdout=out.getvalue().encode())):
                with self.assertRaises(recovery.OperationsPending if status == 3 else ValueError) as raised:
                    recovery.inventory(Path("app"), {})
                self.assertEqual(str(raised.exception), "operations_pending" if status == 3 else "inventory_failed")

    def test_exit_code_alone_or_truncated_output_cannot_authorize_recovery(self):
        for status, data in ((3, b""), (3, b"unknown"), (0, b"{}")):
            with patch.object(recovery.subprocess, "run", return_value=Mock(returncode=status, stdout=data)), \
                    self.assertRaisesRegex(ValueError, "inventory_failed"):
                recovery.inventory(Path("app"), {})


class InterruptedOwner(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, LOCALAPPDATA=str(self.root)))
        project = uuid4()
        (self.root / "NexaWeave-owners" / project.hex).mkdir(parents=True)
        self.slot = self.root / ("a" * 16)
        (self.slot / "data").mkdir(parents=True)
        self.identity = dict(slot=self.slot.name, project=project.hex, manifest="b" * 64)
        recovery.record(self.slot / "data/binding.json", {"project": str(project)})
        recovery.record(self.slot / "installed.json", dict(manifest_sha256=self.identity["manifest"], revision="r"))
        recovery.record(self.slot / "settings.json", {})
        with authority.writer(self.root, self.slot, activate=True):
            pass
        self.pointer = self.root / "active.json"
        recovery.record(self.pointer, dict(format=1, active=self.slot.name, live=True, pending=None,
                                           session=dict(self.identity, ports=[41001], store_ports=[41002])))
        self.enterContext(patch.object(control, "application", return_value=(self.slot / "app", "r")))
        self.store = self.enterContext(patch.object(control, "Stores")).return_value
        self.factory = self.enterContext(patch.object(runtime, "Runtime"))
        self.service = self.factory.return_value
        self.service.start.return_value = dict(generation_enabled=False, allowance_ready=True)
        self.listeners = self.enterContext(patch.object(runtime, "confirm_released"))
        self.probe = self.enterContext(patch.object(control, "inventory", side_effect=recovery.OperationsPending()))
        self.fields = dict(source=str(self.root), root=str(self.root), hosted=True,
                           flash_file="unused", flash_policy="must never be opened")

    def state(self):
        return json.loads(self.pointer.read_bytes())

    def reconcile(self):
        events = SimpleQueue()
        desktop._worker("reconcile", self.fields, events, Event())
        while not events.empty():
            last = events.get_nowait()
        self.assertEqual(last, ("done", "recovery_only"))
        self.assertFalse(self.state()["live"])
        self.assertIsNone(self.state()["session"])
        self.assertEqual(self.state()["recovery_only"], self.identity)

    def test_restart_forces_local_only_and_blocks_maintenance_until_quiescent(self):
        self.reconcile()
        with control.installation(self.root) as manager:
            for operation in (lambda: manager.backup(self.root / "backup"), manager.rollback,
                              lambda: manager.stage(self.root, "revision", {})):
                with self.assertRaisesRegex(ValueError, "recovery_required"):
                    operation()
            with manager.running(dict(profile="hosted", flash_file="unused", flash_policy={}, origin="local")):
                self.assertEqual(self.factory.call_args.args[2], dict(profile="confined", origin="local"))
                with self.assertRaisesRegex(ValueError, "already_running"), authority.writer(self.root, self.slot):
                    self.fail("another writer acquired the project")
                with self.assertRaisesRegex(ValueError, "shutdown_unconfirmed"), manager.running({}):
                    self.fail("nested launch")
        self.assertEqual(self.state()["recovery_only"], self.identity)
        self.assertFalse(self.state()["live"])
        order = []
        self.service.stop.side_effect = lambda: order.append("drain")
        self.probe.side_effect = lambda *args: order.append("inventory")
        self.store.down.side_effect = lambda: order.append("down")
        self.listeners.side_effect = lambda ports: order.append("ports")
        stop = Event()
        stop.set()
        notify = Mock()
        with patch.object(actions, "settings", return_value={}), patch.object(actions, "Browser") as server:
            server.return_value.__enter__.return_value.server_port = 41003
            self.assertEqual(actions.perform("open", self.fields, notify, stop), {})
        notify.assert_any_call("recovery_only")
        self.assertEqual(order, ["drain", "inventory", "down", "ports"])
        self.assertIsNone(self.state()["recovery_only"])

    def test_ordinary_errors_and_final_listener_failure_keep_live(self):
        with control.installation(self.root) as manager:
            self.probe.side_effect = ValueError("operations_pending")
            with self.assertRaisesRegex(ValueError, "operations_pending"):
                manager.reconcile_shutdown()
            self.assertTrue(self.state()["live"])
            self.probe.side_effect = recovery.OperationsPending()
            self.listeners.side_effect = [None, None, ValueError("listener_busy")]
            with self.assertRaisesRegex(ValueError, "listener_busy"):
                manager.reconcile_shutdown()
            self.assertTrue(self.state()["live"])
            with self.assertRaisesRegex(ValueError, "shutdown_unconfirmed"), manager.running({}):
                self.fail("unconfirmed shutdown admitted")
        self.factory.assert_not_called()

    def test_identity_change_or_unexpected_hosted_runtime_never_yields(self):
        self.reconcile()
        with control.installation(self.root) as manager:
            for key in self.identity:
                with patch.dict(manager.state["recovery_only"], {key: "foreign"}), \
                        self.assertRaisesRegex(ValueError, "shutdown_unconfirmed"), manager.running({}):
                    self.fail("mismatched recovery identity")
            self.factory.assert_not_called()
            self.service.start.return_value["generation_enabled"] = True
            with self.assertRaisesRegex(ValueError, "shutdown_unconfirmed"), manager.running({}):
                self.fail("unexpected hosted connection")
        self.assertEqual(self.state()["recovery_only"], self.identity)
        self.service.stop.assert_called_once()

    def test_failed_recheck_keeps_both_fences_and_stops_stores(self):
        self.reconcile()
        self.store.down.reset_mock()
        self.probe.side_effect = ValueError("inventory_failed")
        with control.installation(self.root) as manager:
            with self.assertRaisesRegex(RuntimeError, "cleanup_unconfirmed_reconcile"), manager.running({}):
                pass
        self.store.down.assert_called_once()
        self.assertTrue(self.state()["live"])
        self.assertEqual(self.state()["recovery_only"], self.identity)

    def test_live_child_blocks_even_without_a_listener_and_pid_reuse_is_safe(self):
        state = self.state()
        state["session"]["children"] = [[4321, 987654321]]
        recovery.record(self.pointer, state)
        with patch.object(runtime, "_process_birth", return_value=987654321) as born, \
                patch.object(runtime.os, "kill") as kill:
            with control.installation(self.root) as manager, self.assertRaisesRegex(ValueError, "child_running"):
                manager.reconcile_shutdown()
            self.assertEqual(self.state()["session"]["phases"]["children"]["state"], "failed")
            self.store.down.assert_not_called()
            self.listeners.assert_not_called()
            self.probe.assert_not_called()
            born.return_value = 987654322
            self.reconcile()
            kill.assert_not_called()

    def test_missing_final_pointer_write_preserves_phases_and_requires_full_recheck(self):
        self.reconcile()
        self.probe.side_effect = None

        def interrupt(path, value):
            if value.get("live") is False:
                raise OSError("lost final write")
            recovery.record(path, value)

        with control.installation(self.root) as manager, patch.object(control, "record", side_effect=interrupt), \
                self.assertRaisesRegex(OSError, "lost final write"), manager.running({}):
            pass
        state = self.state()
        self.assertTrue(state["live"])
        for phase in ("stop_admissions", "stop_services", "stop_stores", "children", "listeners"):
            row = state["session"]["phases"][phase]
            self.assertEqual(row["state"], "ok")
            self.assertGreaterEqual(row["updated_ns"], row["started_ns"])
        notify = Mock()
        with patch.object(actions, "Browser") as server, patch.object(actions, "settings") as settings, \
                self.assertRaisesRegex(ValueError, "shutdown_unconfirmed"):
            actions.perform("open", self.fields, notify, Event())
        server.assert_not_called()
        settings.assert_not_called()
        notify.assert_any_call("native_slot", self.slot.name)
        notify.assert_any_call("interrupted_phase", "listeners")
        self.probe.reset_mock()
        with control.installation(self.root) as manager:
            manager.reconcile_shutdown()
        self.probe.assert_called_once()
        self.assertFalse(self.state()["live"])
        self.assertEqual(self.state()["last_shutdown"]["slot"], self.slot.name)

    def test_journal_error_cannot_skip_cleanup_or_approve_a_stop(self):
        self.reconcile()
        self.store.down.reset_mock()
        self.listeners.reset_mock()
        with control.installation(self.root) as manager, \
                patch.object(manager, "_shutdown_phase", side_effect=OSError()), \
                self.assertRaisesRegex(RuntimeError, "cleanup_unconfirmed_journal"), manager.running({}):
            pass
        self.service.stop.assert_called_once()
        self.store.down.assert_called_once()
        self.listeners.assert_called_once()
        self.assertTrue(self.state()["live"])
