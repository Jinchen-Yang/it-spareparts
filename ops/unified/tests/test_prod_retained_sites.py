"""Only individually reviewed unrelated services may coexist with the legacy writer stop."""
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "prod"), *sys.path]):
    from rollback.host import Host, SwitchError
    from rollback.legacy import verify_instances


OLD, SITE, DB, OTHER = (c * 64 for c in "abcd")
ARCHIVE = "shop-xgj-0123456789ab"


def runtime(identifier, name, net, entry=None, cmd=None, mounts=None):
    return {
        "id": identifier, "name": "/" + name, "state": "running", "image": "sha256:" + "1" * 64,
        "started": "2026-01-01T01:02:03Z", "health": "", "privileged": False,
        "entry": entry, "cmd": cmd, "mounts": mounts or [], "networks": {net: {"NetworkID": net * 64}},
        "ports": {}, "project": "", "service": "", "oneoff": "",
    }


def entry_for(item, kind):
    return {
        "id": item["id"], "name": item["name"][1:], "image": item["image"], "kind": kind,
        "networks": sorted(net["NetworkID"] for net in item["networks"].values()),
        "fingerprint": hashlib.sha256(json.dumps(
            item, sort_keys=True, separators=(",", ":"),
        ).encode()).hexdigest(),
    }


class RetainedSites(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.host = Host(Path(tmp.name))
        self.host.state.mkdir()
        self.file = self.host.state / "retained-sites.json"
        self.old = runtime(OLD, "itsp-release-old-app", "a")
        self.old["state"] = "exited"
        self.db = runtime(DB, "itsp-unified-prod-db-1", "b")
        self.db.update(project="itsp-unified-prod", service="db")
        self.static = runtime(SITE, "itsp-release-old-frontend", "a", ["/docker-entrypoint.sh"],
                              ["nginx", "-g", "daemon off;"])
        self.isolated = runtime(OTHER, "it-shop-drill7-20260101T0000Z-db", "d", ["docker-entrypoint.sh"],
                                ["postgres"])
        self.rows = [self.old, self.db, self.static, self.isolated]
        if os.name != "posix" or os.getuid() != 0:
            # Use a synthetic root-owned file for the inventory scenarios.
            self._patch(patch("rollback.retained._private", return_value=True))
        for flag in ("O_NOFOLLOW", "O_NONBLOCK"):
            if not hasattr(os, flag):
                self._patch(patch.object(os, flag, 0, create=True))

    def _patch(self, mock):
        mock.start()
        self.addCleanup(mock.stop)

    def approve(self):
        sites = [entry_for(self.static, "static"), entry_for(self.isolated, "isolated")]
        self.file.write_text(json.dumps({"version": 1, "sites": sites}), encoding="utf-8")
        self.file.chmod(0o600)

    def verify(self, *, executable="/usr/sbin/nginx", process="nginx", pid_mode=""):
        def docker(*args):
            self.assertEqual(args[:2], ("docker", "inspect"))
            if ".State.Pid" in args[-2]:
                self.assertEqual(args[-1], SITE)
                return f'{SITE}|300|{self.static["started"]}|{pid_mode}\n'
            return "".join(json.dumps(row) + "\n" for row in self.rows if row["id"] in args)

        inventory = "\n".join(
            "|".join([r["id"], r["name"][1:], r["state"], r["project"], r["service"]])
            for r in self.rows
        )
        with (
            patch.object(self.host, "legacy_inventory", return_value=inventory),
            patch("rollback.host.run", side_effect=docker),
            patch("rollback.retained.os.readlink", return_value=executable),
            patch.object(Path, "read_text", return_value=process + "\n"),
        ):
            verify_instances(self.host, {OLD: self.old["name"][1:]}, {}, active=False)

    def test_only_explicitly_reviewed_instances_can_coexist(self):
        with self.assertRaisesRegex(SwitchError, "Unlisted"):
            self.verify()
        self.approve()
        self.verify()
        self.rows.append(runtime("e" * 64, "it-shop-new-web", "e"))
        with self.assertRaises(SwitchError):
            self.verify()

    def test_replacement_restart_or_manifest_mismatch_fails(self):
        self.approve()
        for fields in ({"name": "/itsp-release-new-frontend"}, {"id": "f"*64}, {"state": "exited"},
                       {"state": "paused"}, {"image": "sha256:" + "3"*64}, {"started": "later"},
                       {"networks": {"x": {"NetworkID": "1"*64}}}, {"mounts": [{"RW": True}]}):
            with self.subTest(fields=fields), patch.dict(self.static, fields), self.assertRaises(SwitchError):
                self.verify()
        self.rows.remove(self.isolated)
        with self.assertRaises(SwitchError):
            self.verify()

    def configure_archive(self):
        self.old.update(project=ARCHIVE, service="backend")
        self.static.update(oneoff="True", name="/" + ARCHIVE + "-frontend", project=ARCHIVE, service="frontend",
                           mounts=[{"Destination": "/etc/nginx/conf.d/default.conf", "RW": False}])

    def test_reviewed_archive_oneoff_frontend_remains_bound_to_its_fingerprint(self):
        self.configure_archive()
        with self.assertRaises(SwitchError):
            self.verify()
        self.approve()
        self.verify()
        for change in ({"executable": "/usr/local/bin/worker"}, {"process": "worker"}, {"pid_mode": "host"}):
            with self.subTest(change=change), self.assertRaises(SwitchError):
                self.verify(**change)
        self.static["oneoff"] = "False"
        with self.assertRaises(SwitchError):
            self.verify()

    def test_oneoff_approval_does_not_extend_to_jobs_or_production_projects(self):
        self.configure_archive()
        for fields in ({"project": "itsp-unified-prod"}, {"project": "it-shop-next"},
                       {"project": "legacy-business"}, {"project": ""}, {"service": "web"},
                       {"project": "shop-xgj-abcdef012345"}, {"name": "/shop-xgj-abcdef012345-frontend"},
                       {"project": "it-shop-next", "name": "/it-shop-next-frontend"}, {"mounts": []},
                       {"service": "worker"}, {"name": "/itsp-release-old-web"}, {"oneoff": "unknown"},
                       {"cmd": ["python", "-m", "worker"]}, {"entry": ["/job.sh"]},
                       {"mounts": [{"Destination": "/etc/nginx/nginx.conf", "RW": True}]}):
            with self.subTest(fields=fields), patch.dict(self.static, fields), self.assertRaises(SwitchError):
                self.approve()
                self.verify()

    def test_archive_oneoff_does_not_cover_a_worker_in_the_same_project(self):
        self.configure_archive()
        self.approve()
        self.verify()
        worker = runtime("f"*64, "renamed-job", "a", ["python"], ["-m", "worker"])
        worker.update(project=ARCHIVE, service="worker", oneoff="True")
        self.rows.append(worker)
        with self.assertRaises(SwitchError):
            self.verify()

    def test_compose_drill_requires_review_and_stays_isolated(self):
        self.isolated.update(project="independent-drill", service="db")
        self.approve()
        self.verify()
        self.isolated["networks"] = self.db["networks"]
        self.approve()
        with self.assertRaises(SwitchError):
            self.verify()

    def test_renamed_replica_of_an_isolated_site_is_not_covered_by_review(self):
        self.isolated.update(name="/it-shop-nocodb-sandbox-nocodb-1",
                             project="it-shop-nocodb-sandbox", service="nocodb")
        self.approve()
        self.verify()
        replica = {**self.isolated, "name": "/renamed", "id": "f"*64}
        self.rows.append(replica)
        with self.assertRaises(SwitchError):
            self.verify()

    def test_manifest_cannot_reclassify_a_writer_or_a_connected_drill(self):
        for item, fields in [
            (self.static, {"cmd": ["python", "-m", "worker"]}),
            (self.static, {"name": "/it-shop-nocodb-nocodb-bridge-1"}),
            (self.static, {"mounts": [{"Destination": "/etc/nginx/nginx.conf", "RW": True}]}),
            (self.isolated, {"name": "/it-shop-next-worker"}),
            (self.isolated, {"project": "it-shop-next"}),
            (self.isolated, {"privileged": True}),
            (self.isolated, {"oneoff": "True"}),
            (self.isolated, {"networks": self.old["networks"]}),
            (self.isolated, {"networks": self.db["networks"]}),
            (self.isolated, {"ports": {"80/tcp": [{"HostIp": "0.0.0.0"}]}}),
        ]:
            with self.subTest(fields=fields), patch.dict(item, fields), self.assertRaises(SwitchError):
                self.approve()
                self.verify()

    def test_live_production_network_and_mount_changes_are_rechecked(self):
        self.isolated["mounts"] = [{"Source": "/data/fixture", "Destination": "/db", "RW": True}]
        self.isolated["ports"] = {"80/tcp": [{"HostIp": "127.0.0.1"}]}
        self.static["mounts"] = [{"Destination": "/etc/nginx/nginx.conf", "RW": False}]
        self.approve()
        self.verify()
        for change in (
            {"networks": {"d": {"NetworkID": ""}}},
            {"networks": {"renamed": {"NetworkID": "d"*64}}},
            {"mounts": [{"Source": "/data", "Destination": "/data"}]},
            {"mounts": [{"Source": "/data/fixture/pg", "Destination": "/data"}]},
        ):
            with self.subTest(change=change), patch.dict(self.db, change), self.assertRaises(SwitchError):
                self.verify()

    def test_malformed_duplicate_and_unknown_entries_fail_closed(self):
        self.approve()
        unsigned = self.file.read_text(encoding="utf-8")
        docs = json.loads(unsigned)
        for content in ("", "[]", unsigned.replace('"version":', '"version":1,"version":'),
                        json.dumps({"version": 1, "sites": docs["sites"] * 2}),
                        json.dumps({**docs, "ignore": True}), unsigned.replace('"static"', '"other"')):
            self.file.write_text(content, encoding="utf-8")
            with self.subTest(content=content[:10]), self.assertRaises(SwitchError):
                self.verify()

    def test_review_is_read_only_and_requires_exact_ids(self):
        from rollback.retained import review_rows
        with patch("rollback.host.run", return_value=json.dumps(self.static)) as read:
            self.assertEqual(review_rows([SITE], "static"), [entry_for(self.static, "static")])
            for ids in ([], [SITE, SITE], [SITE[:12]], [OTHER]):
                with self.assertRaises(SwitchError):
                    review_rows(ids, "static")
            self.assertTrue(all(call.args[:2] == ("docker", "inspect") for call in read.call_args_list))
            self.assertFalse(self.file.exists())


class PrivateFile(unittest.TestCase):
    def test_root_owned_single_link_regular_file_only(self):
        from rollback.retained import _private
        info = dict(st_mode=0o100600, st_uid=0, st_gid=0, st_nlink=1)
        self.assertTrue(_private(SimpleNamespace(**info)))
        for fields in ({"st_mode": 0o120600}, {"st_mode": 0o100640}, {"st_mode": 0o040600},
                       {"st_uid": 1001}, {"st_gid": 1001}, {"st_nlink": 2}):
            self.assertFalse(_private(SimpleNamespace(**{**info, **fields})))
