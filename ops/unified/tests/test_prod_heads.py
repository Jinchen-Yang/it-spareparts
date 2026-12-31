"""Current release heads must match exactly, independent of accepted backup versions."""

import ast
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from io import StringIO
from itertools import product
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

UNIFIED = Path(__file__).resolve().parents[1]
ROOT = UNIFIED.parents[1]
PROD = UNIFIED / "prod"
with patch.object(sys, "path", [str(PROD), str(PROD / "bin"), str(UNIFIED), *sys.path]):
    import backup
    import operations
    from release import __main__ as cli
    from release.heads import PUBLIC_HEAD, SHOP_HEAD, VERSIONS
    from release.revision import ReleaseError, Revision
    from release.stack import IMAGES, SERVICES, Stack, verify_database
    from rollback.host import Container, SwitchError


def revision_links(folder):
    """Use literal repository metadata without importing either application's dependencies."""
    for path in folder.glob("*.py"):
        if path.name == "__init__.py":
            continue
        fields = {}
        for node in ast.parse(path.read_bytes()).body:
            if not isinstance(node, (ast.Assign, ast.AnnAssign)):
                continue
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name) and target.id in {"revision", "down_revision"}:
                    fields[target.id] = ast.literal_eval(node.value)
        yield fields["revision"], fields["down_revision"]


CURRENT = f"{PUBLIC_HEAD}|{SHOP_HEAD}|1"
PREVIOUS = ("c54a04bb4419", "b871eb9298d3", "8a7ee280df36")
INVALID = (
    *(f"{head}|{SHOP_HEAD}|1" for head in PREVIOUS),
    f"ffffffffffff|{SHOP_HEAD}|1",
    f"{PUBLIC_HEAD}|0041_legacy|1",
    f"{PUBLIC_HEAD}|0043_future|1",
    f"|{SHOP_HEAD}|1",
    f"{PUBLIC_HEAD}||1",
    f"{PUBLIC_HEAD},{PUBLIC_HEAD}|{SHOP_HEAD}|1",
    f"{PUBLIC_HEAD}|{SHOP_HEAD},{SHOP_HEAD}|1",
    f"{CURRENT}\n{CURRENT}",
    f"{PUBLIC_HEAD}|{SHOP_HEAD}|2",
    "",
)


def container(name):
    return Container(f"id-{name}", name, "running", "healthy", name)


class RuntimeHeads(unittest.TestCase):
    def test_current_pair_tracks_both_migration_graphs(self):
        self.assertEqual(backup.HEADS, {"public": PUBLIC_HEAD, "shop": SHOP_HEAD})
        for directory, head in (("backend", PUBLIC_HEAD), ("shop/backend", SHOP_HEAD)):
            with self.subTest(directory=directory):
                revisions, parents = set(), set()
                for revision, previous in revision_links(ROOT / directory / "alembic/versions"):
                    self.assertNotIn(revision, revisions)
                    revisions.add(revision)
                    if previous:
                        parents.update([previous] if isinstance(previous, str) else previous)
                self.assertEqual(parents - revisions, set())
                self.assertEqual(revisions - parents, {head})

    def test_db_identity_and_exact_heads(self):
        db = {"db": container("db")}
        with patch("release.stack.run", return_value=f"{CURRENT}\n") as query:
            verify_database(db)
            self.assertEqual(query.call_args.args[:4], ("docker", "exec", "id-db", "psql"))
            self.assertEqual(query.call_args.args[-1], VERSIONS)
            self.assertIn("ON_ERROR_STOP=1", query.call_args.args)
            for row in INVALID:
                query.return_value = row + "\n"
                with self.subTest(row=row), self.assertRaises(ReleaseError):
                    verify_database(db)
            # A scalar subquery over two Alembic rows causes a psql failure.
            query.side_effect = SwitchError("docker exec failed")
            with self.assertRaises(SwitchError):
                verify_database(db)

    def test_status_rechecks_both_heads_even_after_a_successful_check(self):
        for row in INVALID:
            results = [
                subprocess.CompletedProcess([], 0),
                subprocess.CompletedProcess([], 0, stdout=f"{row}|52\n"),
            ]
            with (
                self.subTest(row=row),
                patch.object(subprocess, "run", side_effect=results),
                redirect_stdout(StringIO()) as output,
                redirect_stderr(StringIO()),
            ):
                self.assertEqual(operations.main(PROD, ["status"]), 1)
                self.assertNotIn("public_head=", output.getvalue())

    def test_old_schema_blocks_apply_check_and_task_activation(self):
        for command, head in product(("apply", "check", "activate"), PREVIOUS):
            with self.subTest(command=command, head=head), tempfile.TemporaryDirectory() as temp:
                base = Path(temp)
                state = base / "state"
                state.mkdir()
                receipt = state / "release.env"
                receipt.write_bytes(b"previous\n")
                revision = Revision("release-test", "a" * 40, "b" * 40)
                stack = Stack(base, revision)
                images = {repo: f"id-{repo}" for repo in IMAGES.values()}
                active = [container(name) for name in SERVICES]

                def inspect(*args):
                    if args[1] == "exec":
                        return f"{head}|{SHOP_HEAD}|1\n"
                    repo = IMAGES[args[-1].removeprefix("id-")]
                    return f"{repo}:{revision.sha}|{images[repo]}"

                with (
                    patch.object(cli.daily_backup, "exclusive", return_value=nullcontext()),
                    patch.object(cli, "Stack", return_value=stack),
                    patch.object(cli, "checkout", return_value=revision),
                    patch.object(cli, "recorded", return_value=(revision, images)),
                    patch.object(cli, "migrate"),
                    patch.object(cli, "frozen", return_value="id-db"),
                    patch.object(cli.Attempt, "compensate"),
                    patch.object(stack, "definitions"),
                    patch.object(stack, "images", return_value=images),
                    patch.object(stack, "start"),
                    patch.object(stack, "probe"),
                    patch.object(stack, "check_storage"),
                    patch.object(stack, "verify_live_tasks"),
                    patch.object(stack.host, "project", return_value=active),
                    patch("release.stack.run", side_effect=inspect),
                    patch.object(cli.tasks, "activate") as activate,
                    self.assertRaisesRegex(ReleaseError, "public head"),
                ):
                    cli.execute(base, SimpleNamespace(command=command, tag=revision.tag))
                activate.assert_not_called()
                self.assertEqual(receipt.read_bytes(), b"previous\n")
                self.assertFalse((state / "tasks/enabled").exists())


if __name__ == "__main__":
    unittest.main()
