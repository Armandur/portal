"""Stoppråd för testservrar med egna och delade systemd-enheter."""

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app import stadning_process as process
from app import supervisor


class StoppTest(unittest.TestCase):
    def setUp(self):
        rot = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.proc = rot / "proc"
        self.cgroupfs = rot / "cgroups"
        self.enterContext(patch.object(process, "PROC", self.proc))
        self.enterContext(patch.object(process, "CGROUP", self.cgroupfs))
        self.post = {"id": 1, "pid": 100, "port": 6110, "unit": None}
        self.portar = {6110: {"pids": [200]}}
        self.enhetsnamn = "provserver.service"
        self.cgroup = f"/user.slice/user@{os.getuid()}.service/app.slice/{self.enhetsnamn}"
        self.stoppberoenden = {"RequiredBy": "", "BoundBy": "", "ConsistsOf": ""}
        self.manager = self.enterContext(patch.object(supervisor.subprocess, "run", side_effect=self._visa_enhet))
        self._cgroup("self", self.cgroup + "-annan.scope")
        self._process(100, 1)
        self._process(200, 100, port=6110, under="/barn")
        self._medlemmar(self.cgroup, "100\n")
        self._medlemmar(self.cgroup + "/barn", "200\n")

    def _visa_enhet(self, kommando, **kwargs):
        self.assertEqual(kommando[:4], ["systemctl", "--user", "show", "--all"])
        self.assertEqual(kommando[-2:], ["--", self.enhetsnamn])
        egenskaper = {
            "LoadState": "loaded", "ActiveState": "active", "ControlGroup": self.cgroup,
            "ExecStop": "/bin/prov", "WantedBy": "default.target", **self.stoppberoenden,
        }
        valda = kommando[4].removeprefix("--property=").split(",")
        stdout = "\n".join(f"{fält}={egenskaper[fält]}" for fält in valda if fält in egenskaper)
        return SimpleNamespace(returncode=0, stdout=stdout)

    def _cgroup(self, pid, cgroup):
        katalog = self.proc / str(pid)
        katalog.mkdir(parents=True, exist_ok=True)
        (katalog / "cgroup").write_text(f"0::{cgroup}\n")
        return katalog

    def _process(self, pid, ppid, port=None, under=""):
        katalog = self._cgroup(pid, self.cgroup + under)
        falt = ["S", str(ppid)] + ["0"] * 18
        (katalog / "stat").write_text(f"{pid} (server) " + " ".join(falt))
        (katalog / "cmdline").write_bytes(b"/bin/server\0--hemligt=argument\0")
        (katalog / "fd").mkdir()
        (katalog / "net").mkdir()
        for protokoll in ("tcp", "tcp6", "udp", "udp6"):
            (katalog / "net" / protokoll).write_text(" rubrik\n")
        if port is not None:
            self._socket(pid, port, 5)

    def _socket(self, pid, port, fd, protokoll="tcp"):
        katalog = self.proc / str(pid)
        inode = 1045 + fd
        (katalog / "fd" / str(fd)).symlink_to(f"socket:[{inode}]")
        with (katalog / "net" / protokoll).open("a") as fil:
            fil.write(f"0: 00000000:{port:04X} 00000000:0000 0A 0:0 00:0 0 1000 0 {inode}\n")

    def _medlemmar(self, cgroup, pids):
        katalog = self.cgroupfs / cgroup.lstrip("/")
        katalog.mkdir(parents=True, exist_ok=True)
        fil = katalog / "cgroup.procs"
        fil.write_text(pids)
        return fil

    def _stopp(self, andra=(), enheter=None):
        return process.stoppuppgifter(self.post, [self.post, *andra], self.portar, enheter or {})

    def _bara_pid(self, andra=(), enheter=None):
        self.assertEqual(self._stopp(andra, enheter), [{"pid": 200, "program": "server"}])

    def test_egen_enhet_med_skal_lyssnare_och_attling_far_kommando(self):
        self._process(300, 200, under="/barn")
        self._medlemmar(self.cgroup + "/barn", "200\n300\n")
        self.assertEqual(self._stopp(), [{"kommando": "systemctl --user stop -- provserver.service"}])
        self.manager.assert_called_once()

    def test_stoppberoenden_stoppar_kommandot(self):
        for egenskap in self.stoppberoenden:
            with self.subTest(egenskap=egenskap):
                self.stoppberoenden[egenskap] = "annan.service"
                try:
                    self._bara_pid()
                finally:
                    self.stoppberoenden[egenskap] = ""

    def test_oläsbara_stoppberoenden_stoppar_kommandot(self):
        for egenskap in tuple(self.stoppberoenden):
            with self.subTest(egenskap=egenskap):
                del self.stoppberoenden[egenskap]
                try:
                    self._bara_pid()
                finally:
                    self.stoppberoenden[egenskap] = ""
        self.manager.side_effect = None
        self.manager.return_value = SimpleNamespace(returncode=1, stdout="")
        self._bara_pid()

    def test_syskon_i_undergrupp_stoppar_kommandot(self):
        self._cgroup(200, self.cgroup)
        self._medlemmar(self.cgroup, "100\n200\n")
        self._medlemmar(self.cgroup + "/barn", "")
        self._process(300, 100, under="/syskon")
        self._medlemmar(self.cgroup + "/syskon", "300\n")
        self._bara_pid()

    def test_annan_port_i_ss_stoppar_kommandot(self):
        self.portar[6111] = {"pids": [100]}
        self._bara_pid()

    def test_annan_port_i_procfs_stoppar_kommandot_aven_utan_pid_i_ss(self):
        self._socket(100, 6111, 6, "udp6")
        self.portar[6111] = {"pids": [], "has_unidentified_listener": True}
        self._bara_pid()

    def test_annan_post_med_samma_enhet_alias_pid_eller_port_stoppar_kommandot(self):
        for relation in (
            {"unit": "provserver.service"}, {"unit": "alias.service"}, {"pid": 100}, {"port": 6110},
        ):
            with self.subTest(relation=relation):
                annan = {"id": 2, "unit": None, "pid": None, "port": None, **relation}
                self._bara_pid([annan], {"alias.service": {"Id": "provserver.service"}})

    def test_portalens_cgroup_stoppar_kommandot(self):
        for cgroup in (self.cgroup, self.cgroup + "/portalens-arbetare"):
            with self.subTest(cgroup=cgroup):
                self._cgroup("self", cgroup)
                self._bara_pid()

    def test_portalens_enhetsnamn_stoppar_kommandot(self):
        self.cgroup = self.cgroup.replace("provserver.service", "portal.service")
        self._cgroup(200, self.cgroup)
        self._medlemmar(self.cgroup, "100\n200\n")
        self._bara_pid()

    def test_oläsbar_undergrupp_stoppar_kommandot(self):
        (self.cgroupfs / self.cgroup.lstrip("/") / "oläsbar").mkdir()
        self._bara_pid()

    def test_oläsbar_processinformation_stoppar_kommandot(self):
        for fil in (self.proc / "self/cgroup", self.proc / "200/cgroup", self.proc / "100/net/tcp"):
            with self.subTest(fil=fil):
                dold = fil.with_suffix(".dold")
                fil.rename(dold)
                try:
                    self._bara_pid()
                finally:
                    dold.rename(fil)

    def test_avvikande_cgroup_fran_systemd_stoppar_kommandot(self):
        self.stoppberoenden["ControlGroup"] = self.cgroup + "-annan"
        self._bara_pid()
