"""Pure lifecycle doubles. No network, managed installs, browser, Docker or credentials."""
from contextlib import nullcontext
import json
from pathlib import Path
import sys
from threading import Lock
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.personal import browser, control, package, progress, runtime


REVISION = "2" * 64
OK = (200, REVISION, dict(success=True, data=dict(accounted="0", reserved="1",
                                                  uncertain="3", currency="USD", operations=[])))


def failure(status, code, revision=REVISION):
    return status, revision, dict(success=False, error=dict(code=code))


class ServiceOrder(unittest.TestCase):
    def test_overlap_broker_imports_but_gate_backend_on_both_listeners(self):
        for failed in (None, "graph", "transfer"):
            instance = object.__new__(runtime.Runtime)
            instance.backend, instance.knowledge, instance.app = "web", "graph", Path("app")
            order = []

            def begin(role, args, env, port):
                order.append(("begin", role))
                return role, port, env

            def wait(*children):
                for role, port, env in children:
                    order.append(("wait", role))
                    self.assertEqual(port, env["port"])
                    if role == failed:
                        raise RuntimeError("not ready")

            instance._begin_launch, instance._await_listeners = begin, wait
            with self.assertRaisesRegex(RuntimeError, "not ready") if failed else nullcontext():
                instance._services(*[(port, {"port": port}) for port in (1, 2, 3)])
            all_events = [("begin", "graph"), ("begin", "transfer"), ("wait", "graph"),
                          ("wait", "transfer"), ("begin", "backend"), ("wait", "backend")]
            self.assertEqual(order, all_events[:{"graph": 3, "transfer": 4, None: 6}[failed]])


    def test_notice_failed_transfer_while_graph_is_starting(self):
        instance = object.__new__(runtime.Runtime)
        graph, transfer = Mock(), Mock()
        graph.poll.return_value = None
        transfer.poll.return_value = 1
        with patch.object(runtime, "_listener", return_value=False), patch.object(runtime.time, "sleep") as sleep, \
                self.assertRaisesRegex(ValueError, "transfer_exited"):
            end = runtime.time.monotonic() + 120
            instance._await_listeners(("graph", Mock(), graph, 1, end), ("transfer", Mock(), transfer, 2, end))
        sleep.assert_not_called()


class Readiness(unittest.TestCase):
    def setUp(self):
        self.revalidate = Mock()
        self.events = []
        self.enterContext(progress.tracing(lambda _, raw: self.events.append(json.loads(raw))))
        self.wait = self.enterContext(patch.object(runtime.time, "sleep"))

    def probe(self, *outcomes):
        self.read = Mock(side_effect=outcomes)
        return runtime._allowance(self.read, "graph_a", REVISION, self.revalidate)

    def test_transient_access_requires_revalidation_and_only_retries_the_read(self):
        transient = failure(503, "evidence_unavailable", None)
        self.assertTrue(self.probe(transient, OK))
        self.assertEqual(self.events[0]["reason"], "evidence_unavailable")
        self.revalidate.assert_called_once()
        self.assertEqual(self.read.call_count, 2)
        for call in self.read.call_args_list:
            self.assertEqual(call.args, ("/api/operations/graph_a/allowance",))
            self.assertEqual(call.kwargs["payload"], {})
            self.assertEqual(call.kwargs["revision"], REVISION)
        self.revalidate.side_effect = ValueError("binding_changed")
        with self.assertRaisesRegex(ValueError, "binding_changed"):
            self.probe(transient, OK)
        self.read.assert_called_once()

    def test_persistent_access_loss_transport_or_wrong_delivery_never_admits(self):
        transient = failure(503, "evidence_unavailable", None)
        for outcomes, reason in (((transient, transient), "evidence_unavailable"),
                                 ((TimeoutError(), TimeoutError()), "transport_timeout"),
                                 ((failure(403, "source_denied"),), "access_denied_project"),
                                 ((failure(503, "unavailable", None),), "binding_changed"),
                                 (((200, "foreign", OK[2]),), "binding_changed"),
                                 (((200, REVISION, {"success": True, "data": {}}),), "allowance_invalid")):
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                self.probe(*outcomes)
            self.assertEqual(self.read.call_count, len(outcomes))

    def test_only_authorized_ledger_failure_can_degrade(self):
        self.assertFalse(self.probe(failure(409, "conflict")))
        with self.assertRaisesRegex(ValueError, "binding_changed"):
            self.probe(failure(409, "conflict", None))
        self.assertFalse(self.probe(failure(503, "unavailable")))
        self.read.assert_called_once()
        self.revalidate.assert_not_called()
        busy = failure(409, "busy")
        self.assertFalse(self.probe(busy, busy))
        self.assertTrue(self.probe(busy, OK))

    def test_never_send_to_an_unverified_listener(self):
        with patch.object(runtime.http.client, "HTTPConnection") as connection, \
                patch.object(runtime, "_listener", return_value=False):
            owner = Mock()
            owner.process.poll.return_value = None
            with self.assertRaisesRegex(ValueError, "listener_owner"):
                runtime._http(34210, "/api/projects/binding", token="test", owner=owner)
            connection.return_value.request.assert_not_called()
            connection.return_value.close.assert_called_once()

    def test_diagnostics_redact_failures_and_never_conflate_html_and_pairing(self):
        with progress.stage("binding"):
            pass
        with self.assertRaises(RuntimeError), progress.stage("allowance"):
            raise RuntimeError("private data")
        self.assertEqual(self.events[-1]["last_success"], "binding")
        self.assertGreaterEqual(self.events[-1]["duration_ms"], 0)
        self.assertGreaterEqual(self.events[-3]["duration_ms"], 0)
        self.assertNotIn("private", json.dumps(self.events))
        site = browser.Browser.__new__(browser.Browser)
        site.lock = Lock()
        site.trace = progress.current()
        site.first_page = False
        site.notify = Mock()
        site.session = {"token": "private"}
        site.page_sent()
        self.assertEqual(self.events[-1]["stage"], "first_page")
        with patch.object(browser.secrets, "randbelow", side_effect=[11111111, 22222222, 33333333, 44444444]):
            site._rotate()
            site.deadline = 0
            site.service_actions()
            self.assertIsNone(site.exchange(b"11111111"))
            self.assertEqual(site.exchange(b"22222222"), site.session)
            self.assertIsNone(site.exchange(b"22222222"))
            self.assertEqual(self.events[-1]["stage"], "paired")
            site.verify_pair = Mock(side_effect=ValueError("denied"))
            self.assertIsNone(site.exchange(b"33333333"))
            self.assertEqual(self.events[-1]["state"], "failed")
        self.assertNotIn("22222222", json.dumps(self.events))
        self.assertNotIn("private", json.dumps(self.events))


class Inventory(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(package.native, "boundary", return_value=[(1, 2)]))
        self.wait = self.enterContext(patch.object(package.time, "sleep"))
        self.identity = (1, 2, 3, 4, 5, 6, 7)
        self.stable = ({"": self.identity}, {})
        self.drift = ({"": (1, 2, 3, 10, 5, 6, 7)}, {})

    def inventory(self, *passes):
        with patch.object(package.native, "snapshot", side_effect=passes) as snapshot:
            self.snapshot = snapshot
            return package._inventory(Path("."))

    def test_complete_retry_with_identified_metadata_and_stable_identity(self):
        events = []
        with progress.tracing(lambda _, raw: events.append(json.loads(raw))):
            self.assertEqual(self.inventory(self.stable, self.drift, self.drift, self.drift), ({}, [""]))
        retries = [event for event in events if event["state"] == "retry"]
        self.assertEqual(len(retries), 1)
        self.assertEqual(retries[0]["reason"], "directory_changed")
        self.assertEqual(retries[0]["fields"], ["mtime_ns"])
        self.assertEqual([event["state"] for event in events],
                         ["enumerating", "hashing", "rechecking", "changed", "retry",
                          "enumerating", "changed", "hashing", "rechecking"])
        # The second pass identifies the same directory before validating stability.
        changes = [event for event in events if event["state"] == "changed"]
        for change in changes:
            self.assertEqual(change["directory_ref"], "e3b0c44298fc1c14")
            self.assertEqual(change["fields"], ["mtime_ns"])
            self.assertNotIn("path", change)
        self.wait.assert_called_once()
        self.assertEqual(self.snapshot.call_count, 4)

    def test_persistent_change_or_replacement_during_wait_is_fatal(self):
        for changed in (self.stable, ({"": (1, 10, 3, 4, 5, 6, 7)}, {}), ({"": self.identity}, {"extra": self.identity})):
            with self.subTest(changed=changed), self.assertRaises(package.native.InventoryError):
                self.inventory(self.stable, self.drift, self.drift, changed)
            self.assertEqual(self.snapshot.call_count, 4)
        with self.assertRaisesRegex(package.native.InventoryError, "directory_identity_changed"):
            self.inventory(self.stable, self.drift, ({"": (1, 10, 3, 4, 5, 6, 7)}, {}))
        self.assertEqual(self.snapshot.call_count, 3)

    def test_changed_file_beats_directory_retry(self):
        first = (self.stable[0], {"file": self.identity})
        second = (self.drift[0], {"file": (1, 2, 5, 6, 7, 8, 9)})
        with patch.object(package.native, "read_stable", return_value=("hash",)), \
                self.assertRaisesRegex(package.native.InventoryError, "installation_changed"):
            self.inventory(first, second)
        self.wait.assert_not_called()


class Shutdown(unittest.TestCase):
    def setUp(self):
        self.slot = "a" * 16
        self.manager = control.Controller(Path("root"), dict(active=self.slot, live=False, pending=None))
        self.manager._locked = True
        self.manager.active = Mock(return_value=Path(self.slot))
        self.enterContext(patch.object(control, "record"))
        self.enterContext(patch.object(control, "clean", return_value=Mock(
            read_bytes=Mock(return_value=b'{"manifest_sha256":"pin"}'))))
        self.enterContext(patch.object(control.authority, "writer", side_effect=lambda *args: nullcontext({})))
        self.enterContext(patch.object(control.authority, "invalidate"))
        self.enterContext(patch.object(control.authority, "binding", return_value="project"))
        self.enterContext(patch.object(control, "application", return_value=(Path("app"), "revision")))
        self.enterContext(patch.object(control, "files"))
        self.enterContext(patch.object(control, "inventory"))
        self.store = self.enterContext(patch.object(control, "Stores")).return_value
        self.factory = self.enterContext(patch.object(runtime, "Runtime"))
        self.runtime = self.factory.return_value
        self.runtime.start.return_value = dict(allowance_ready=True, generation_enabled=False)
        self.released = self.enterContext(patch.object(runtime, "confirm_released"))
        self.browser = Mock(server_port=40123)

    def test_ledger_failure_retires_hosted_tree_before_yield(self):
        hosted = Mock()
        hosted.start.return_value = dict(allowance_ready=False, generation_enabled=True)
        self.factory.side_effect = [hosted, self.runtime]
        with self.manager.running({"profile": "hosted"}, browser=self.browser) as (_, connection):
            hosted.stop.assert_called_once()
            self.assertEqual(self.factory.call_args.args[2]["profile"], "confined")
            self.assertFalse(connection["generation_enabled"])
        self.assertFalse(self.manager.state["live"])

    def test_failures_leave_marker_and_all_independent_stops_run(self):
        sequence = []
        self.runtime.close_admissions.side_effect = lambda: sequence.append("admissions")
        self.runtime.stop.side_effect = lambda: sequence.append("drained")
        self.browser.close.side_effect = RuntimeError()
        self.store.down.side_effect = RuntimeError()
        with self.assertRaisesRegex(RuntimeError, "cleanup_unconfirmed_stop_browser_stop_stores"):
            with self.manager.running({}, browser=self.browser):
                self.runtime.reserve_ports([40124])
        self.runtime.stop.assert_called_once()
        self.assertEqual(sequence, ["admissions", "drained"])
        self.released.assert_called_once_with([40123, 40124])
        self.assertTrue(self.manager.state["live"])
        with self.assertRaisesRegex(ValueError, "shutdown_unconfirmed"):
            with self.manager.running({}):
                self.fail("second writer admitted")

    def test_interruption_requires_both_locks_matching_slot_and_ports_gone(self):
        self.released.side_effect = ValueError("listener_busy")
        self.runtime.start.side_effect = RuntimeError("interrupted")
        with self.assertRaisesRegex(RuntimeError, "cleanup_unconfirmed_listeners"):
            with self.manager.running({}, browser=self.browser):
                self.fail("interrupted boot entered")
        self.manager._locked = False
        with self.assertRaisesRegex(ValueError, "shutdown_unconfirmed"):
            self.manager.reconcile_shutdown()
        self.manager._locked = True
        with patch.dict(self.manager.state["session"], slot="b" * 16), self.assertRaises(ValueError):
            self.manager.reconcile_shutdown()
        with self.assertRaisesRegex(ValueError, "listener_busy"):
            self.manager.reconcile_shutdown()
        self.assertTrue(self.manager.state["live"])
        self.released.side_effect = None
        self.manager.reconcile_shutdown()
        self.assertFalse(self.manager.state["live"])
        self.assertIsNone(self.manager.state["session"])


class ListenerChecks(unittest.TestCase):
    def test_capture_pins_membership_and_skips_reused_pid_only_after_job_recheck(self):
        manager = control.Controller(Path("root"), {"session": {"children": []}})
        job = Mock(handle=222)
        kernel = Mock()
        kernel.OpenProcess.return_value = 111
        kernel.WaitForSingleObject.return_value = 258
        kernel.IsProcessInJob.return_value = 1  # output BOOL remains false

        def absent(deadline):
            kernel.CloseHandle.assert_not_called()
            return ()

        with patch.object(runtime.ctypes, "WinDLL", return_value=kernel, create=True), \
                patch.object(control, "record") as save:
            job._process_ids.side_effect = absent
            manager._track_children(job, [1234])
            job._process_ids.assert_called_once()
            kernel.CloseHandle.assert_called_once_with(111)
            job._process_ids.side_effect = None
            job._process_ids.return_value = (1234,)
            with self.assertRaisesRegex(ValueError, "process_inventory"):
                manager._track_children(job, [1234])
            kernel.IsProcessInJob.return_value = 0
            with self.assertRaisesRegex(ValueError, "process_inventory"):
                manager._track_children(job, [1234])
            kernel.GetProcessTimes.assert_not_called()
            save.assert_not_called()
            self.assertEqual(kernel.CloseHandle.call_count, 3)

            def member(handle, job_handle, flag):
                self.assertEqual((handle, job_handle), (111, 222))
                flag._obj.value = 1
                return 1

            def times(handle, created, *unused):
                self.assertEqual(handle, 111)
                created._obj.dwLowDateTime = 987654321
                return 1

            kernel.IsProcessInJob.side_effect = member
            kernel.GetProcessTimes.side_effect = times
            manager._track_children(job, [1234])
            self.assertEqual(manager.state["session"]["children"], [[1234, 987654321]])
            self.assertEqual(kernel.CloseHandle.call_count, 4)

    def test_process_inventory_ambiguity_and_malformed_birth_never_count_as_exit(self):
        with patch.object(runtime, "_process_birth", side_effect=ValueError("process_inventory")) as inspect:
            for invalid in (None, [[True, 1]], [[1, 0]], [[2**32, 1]], [[1, 2**64]], [[1]]):
                with self.assertRaisesRegex(ValueError, "process_inventory"):
                    runtime.confirm_children(invalid)
            inspect.assert_not_called()
            with self.assertRaisesRegex(ValueError, "process_inventory"):
                runtime.confirm_children([[1234, 87654321]])
            inspect.assert_called_once_with(1234)

    def test_unrelated_listener_is_never_signalled(self):
        with patch.object(runtime, "_listeners", return_value=[(40000, 0, 123)]), \
                patch.object(runtime.time, "monotonic", side_effect=[0, 6]), \
                patch.object(runtime.os, "kill") as kill:
            with self.assertRaisesRegex(ValueError, "listener_busy"):
                runtime.confirm_released([40000])
            kill.assert_not_called()

    def test_unrelated_port_is_ignored_and_transient_listener_is_checked_again(self):
        with patch.object(runtime, "_listeners", side_effect=[[(40000, 0, 123)], [(40001, 0, 456)]]) as read, \
                patch.object(runtime.time, "sleep") as wait:
            runtime.confirm_released([40000])
            self.assertEqual(read.call_count, 2)
            wait.assert_called_once()
