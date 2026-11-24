import subprocess
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import ports, supervisor
from app.ports import service_status
from app.routes import api

_CGROUP = "/user.slice/app.slice/managed.service"


class ServiceStatusTest(unittest.TestCase):
    def _systemd(self, port=62051):
        return {
            "name": "managed",
            "project": "managed",
            "kind": "systemd",
            "unit": "managed.service",
            "port": port,
            "pid": None,
        }

    def test_systemd_status_matrix(self):
        listening = {62051: {"port": 62051, "pids": [123], "processes": ["python"]}}
        service = self._systemd()
        with (
            patch.object(ports, "systemd_active_cgroup", return_value=_CGROUP),
            patch.object(ports.Path, "read_text", return_value=f"0::{_CGROUP}\n"),
        ):
            self.assertEqual(service_status(service, listening, "active"), "up")
        self.assertEqual(service_status(service, {}, "inactive"), "down")
        self.assertEqual(service_status(service, listening, "inactive"), "drift")
        self.assertEqual(service_status(service, {}, "active"), "drift")
        self.assertEqual(service_status(service, {}, "activating"), "starting")
        self.assertEqual(service_status(service, {}, "deactivating"), "stopping")
        self.assertEqual(service_status(service, listening, "unknown"), "unknown")

    def test_pidless_systemd_requires_every_listener_in_its_cgroup(self):
        for memberships, expected in [
            ([f"0::{_CGROUP}/worker\n"], "up"),
            ([f"0::{_CGROUP}-other\n"], "drift"),
            ([f"0::{_CGROUP}\n", "0::/other.service\n"], "drift"),
            ([FileNotFoundError()], "drift"),
            ([PermissionError()], "drift"),
            (["1:name=systemd:/other.service\n"], "drift"),
            ([], "drift"),
        ]:
            with (
                self.subTest(memberships=memberships),
                patch.object(ports, "systemd_active_cgroup", return_value=_CGROUP),
                patch.object(ports.Path, "read_text", side_effect=memberships),
            ):
                listening = {62051: {"pids": list(range(123, 123 + len(memberships)))}}
                self.assertEqual(
                    service_status(self._systemd(), listening, "active"), expected
                )

    def test_unit_disappearing_after_active_status_does_not_give_up(self):
        listening = {62051: {"pids": [123]}}
        with (
            patch.object(ports, "systemd_active_cgroup", return_value=None),
            patch.object(ports.Path, "read_text") as read_membership,
        ):
            self.assertEqual(service_status(self._systemd(), listening, "active"), "drift")
        read_membership.assert_not_called()

    def test_systemd_with_fixed_pid_retains_existing_status_contract(self):
        service = {**self._systemd(), "pid": 123}
        listening = {62051: {"pids": [456]}}
        with patch.object(ports, "systemd_active_cgroup") as cgroup:
            self.assertEqual(service_status(service, listening, "active"), "up")
        cgroup.assert_not_called()

    def test_mixed_identified_and_unidentified_sockets_do_not_establish_ownership(self):
        completed = SimpleNamespace(
            returncode=0,
            stdout=(
                'LISTEN 0 5 127.0.0.1:62051 0.0.0.0:* users:(("python",pid=123,fd=3))\n'
                "LISTEN 0 5 [::1]:62051 [::]:*\n"
            ),
        )
        with (
            patch.object(ports.subprocess, "run", return_value=completed),
            patch.object(ports, "systemd_active_cgroup") as cgroup,
        ):
            listening = ports.scan_listening_ports()
            self.assertEqual(listening[62051]["pids"], [123])
            self.assertEqual(service_status(self._systemd(), listening, "active"), "drift")
        cgroup.assert_not_called()

    def test_foreign_listener_status_in_get_list_and_ports_routes(self):
        app = FastAPI()
        app.include_router(api.router)
        client = TestClient(app)
        service = self._systemd()
        listening = {62051: {"pids": [123], "processes": ["python"]}}
        with (
            patch.object(api.db, "get_service", return_value=service),
            patch.object(api.db, "list_services", return_value=[service]),
            patch.object(api, "clean_dead_ephemeral_services"),
            patch.object(api, "scan_listening_ports", return_value=listening),
            patch.object(api, "systemd_unit_states", return_value={"managed.service": "active"}),
            patch.object(ports, "systemd_active_cgroup", return_value=_CGROUP),
            patch.object(ports.Path, "read_text", return_value="0::/other.service\n"),
        ):
            self.assertEqual(client.get("/api/services/managed").json()["status"], "drift")
            self.assertEqual(client.get("/api/services").json()[0]["status"], "drift")
            self.assertEqual(client.get("/api/ports").json()["services"][0]["status"], "drift")

    def test_portless_systemd_follows_supervisor(self):
        service = self._systemd(port=None)
        self.assertEqual(service_status(service, {}, "active"), "up")
        self.assertEqual(service_status(service, {}, "inactive"), "down")
        self.assertEqual(service_status(service, {}, "unknown"), "unknown")

    def test_ephemeral_status_contract_is_unchanged(self):
        docs = {"kind": "ephemeral", "port": None}
        service = {"kind": "ephemeral", "port": 62052, "pid": 10}
        listening = {62052: {"port": 62052, "pids": [10], "processes": []}}
        conflict = {62052: {"port": 62052, "pids": [11], "processes": []}}
        self.assertEqual(service_status(docs, {}), "docs")
        self.assertEqual(service_status(service, {}), "down")
        self.assertEqual(service_status(service, listening), "up")
        self.assertEqual(service_status(service, conflict), "conflict")

    def test_duharfagel_case_is_drift(self):
        service = {
            "name": "duharfagel-dashboard",
            "kind": "systemd",
            "unit": "duharfagel.service",
            "port": 8001,
            "pid": None,
        }
        listening = {8001: {"port": 8001, "pids": [999], "processes": ["uvicorn"]}}
        self.assertEqual(service_status(service, listening, "inactive"), "drift")

    def test_api_shape_exposes_supervisor_and_drift(self):
        service = self._systemd()
        with patch("app.routes.api.portal_managed_systemd_unit", return_value=True):
            shaped = api._with_status(service, {}, {"managed.service": "active"})
        self.assertEqual(shaped["supervisor_status"], "active")
        self.assertEqual(shaped["status"], "drift")
        self.assertTrue(shaped["controllable"])

    def test_api_shape_marks_unmanaged_and_ephemeral_uncontrollable(self):
        with patch("app.routes.api.portal_managed_systemd_unit", return_value=False):
            managed = api._with_status(
                self._systemd(), {}, {"managed.service": "inactive"}
            )
        ephemeral = api._with_status(
            {"name": "temp", "kind": "ephemeral", "port": None}, {}
        )
        self.assertFalse(managed["controllable"])
        self.assertFalse(ephemeral["controllable"])


class SystemdBatchStatusTest(unittest.TestCase):
    def test_multiple_units_use_one_systemctl_call(self):
        completed = SimpleNamespace(
            returncode=3, stdout="active\ninactive\n", stderr=""
        )
        with patch("app.supervisor.subprocess.run", return_value=completed) as run:
            states = supervisor.systemd_unit_states(["a.service", "b.service", "a.service"])
        self.assertEqual(states, {"a.service": "active", "b.service": "inactive"})
        run.assert_called_once_with(
            ["systemctl", "--user", "is-active", "--", "a.service", "b.service"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )

    def test_systemctl_failure_is_unknown_not_up(self):
        with patch(
            "app.supervisor.subprocess.run",
            side_effect=subprocess.TimeoutExpired("systemctl", 10),
        ):
            states = supervisor.systemd_unit_states(["a.service", "b.service"])
        self.assertEqual(states, {"a.service": "unknown", "b.service": "unknown"})


class SystemdCgroupTest(unittest.TestCase):
    def test_cgroup_requires_a_current_loaded_active_unit(self):
        for load, state, cgroup, returncode, expected in [
            ("loaded", "active", _CGROUP, 0, _CGROUP),
            ("loaded", "inactive", _CGROUP, 0, None),
            ("not-found", "inactive", "", 0, None),
            ("loaded", "active", "", 0, None),
            ("loaded", "active", "/", 0, None),
            ("loaded", "active", _CGROUP, 1, None),
        ]:
            completed = SimpleNamespace(
                returncode=returncode,
                stdout=f"LoadState={load}\nActiveState={state}\nControlGroup={cgroup}\n",
            )
            with (
                self.subTest(load=load, state=state, cgroup=cgroup, returncode=returncode),
                patch.object(supervisor.subprocess, "run", return_value=completed),
            ):
                self.assertEqual(supervisor.systemd_active_cgroup("managed.service"), expected)


if __name__ == "__main__":
    unittest.main()
