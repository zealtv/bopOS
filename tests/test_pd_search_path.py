"""How Pd finds the framework (pd/, pd/bop, pd/bop/babs) from a patch.

The flag tests run everywhere. The Pd tests run a real Pure Data binary
headless on copies of demo-pd in temp folders, and skip when no binary
resolves or the pd/bop submodule isn't checked out.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "dashboard"))

import audition  # noqa: E402
import workspace  # noqa: E402

PD_BIN = audition.resolve_pd_bin()
HAVE_BOP = (ROOT / "pd" / "bop" / "bop.casio~.pd").is_file()
SKIP_PD = not (PD_BIN and audition._executable(PD_BIN) and HAVE_BOP)
SKIP_REASON = "needs a Pure Data binary and the pd/bop submodule"


def couldnt_create(argv, timeout=30):
    """Run Pd headless with argv after the binary; return the objects it couldn't create."""
    command = [PD_BIN, "-nogui", "-batch", "-stderr", "-noprefs", "-nosound", "-nomidi",
               *argv, "-send", "; pd quit"]
    result = subprocess.run(command, capture_output=True, text=True, timeout=timeout,
                            stdin=subprocess.DEVNULL)
    output = result.stdout + result.stderr
    return [line for line in output.splitlines() if "couldn't create" in line]


def copy_demo(patches_dir):
    target = Path(patches_dir) / "demo-pd"
    shutil.copytree(ROOT / "patches" / "demo-pd", target)
    return target


class Args:
    def __init__(self, **kwargs):
        self.pd_bin = PD_BIN or "/no/such/pd"
        self.engine_command = None
        self.engine = None
        self.audio_backend = "none"
        self.edit = False
        self.__dict__.update(kwargs)


def rig(**kwargs):
    made = audition.AuditionRig.__new__(audition.AuditionRig)
    made.args = Args(**kwargs)
    made._pd_bin = made.args.pd_bin
    return made


def context():
    return {"seed": 1, "run_id": "r", "assets": [], "version": "0",
            "patch_fingerprint": "f"}


def node():
    return types.SimpleNamespace(engine_port=16661, device_id=1, groups=[])


def path_flags(command):
    return [command[i + 1] for i, part in enumerate(command) if part == "-path"]


class EngineCommandSearchPathTests(unittest.TestCase):
    def test_pd_command_names_pd_bop_and_babs_absolutely(self):
        with tempfile.TemporaryDirectory() as patches:
            patch_dir = copy_demo(patches)
            command = rig().engine_command(node(), str(patch_dir),
                                           {"entrypoint": "main.pd", "engine": "pd"},
                                           context())
        pd_dir = os.path.join(audition.REPO_DIR, "pd")
        self.assertEqual(path_flags(command),
                         [pd_dir, os.path.join(pd_dir, "bop"),
                          os.path.join(pd_dir, "bop", "babs")])
        for folder in path_flags(command):
            self.assertTrue(os.path.isabs(folder))

    def test_flags_come_before_open(self):
        command = rig().engine_command(node(), "/x/demo-pd",
                                       {"entrypoint": "main.pd", "engine": "pd"}, context())
        last_path = max(i for i, part in enumerate(command) if part == "-path")
        self.assertLess(last_path, command.index("-open"))


@unittest.skipIf(SKIP_PD, SKIP_REASON)
class AuditionFlagsLoadDemoTests(unittest.TestCase):
    """A patch with no pd beside it loads through audition's flags alone."""

    def test_demo_pd_loads_with_no_pd_beside_it(self):
        with tempfile.TemporaryDirectory() as root:
            patches = Path(root) / "patches"
            patch_dir = copy_demo(patches)
            command = rig().engine_command(node(), str(patch_dir),
                                           {"entrypoint": "main.pd", "engine": "pd"},
                                           context())
            argv = command[1:]
            argv.remove("-nogui")
            self.assertFalse((Path(root) / "pd").exists())
            failures = couldnt_create(argv)
        self.assertEqual(failures, [])

    def test_without_flags_the_same_copy_fails(self):
        # The control: proves the copy really has no pd beside it.
        with tempfile.TemporaryDirectory() as root:
            patch_dir = copy_demo(Path(root) / "patches")
            failures = couldnt_create(["-open", str(patch_dir / "main.pd")])
        self.assertGreaterEqual(len(failures), 6, failures)



@unittest.skipIf(SKIP_PD, SKIP_REASON)
class PdLinkLoadsDemoTests(unittest.TestCase):
    """Plain `pd -open`, no -path: what Bob opening a patch by hand gets."""

    def check(self, workspace_dir, repo_dir):
        patch = copy_demo(workspace_dir / "patches") / "main.pd"
        before = couldnt_create(["-open", str(patch)])
        self.assertGreaterEqual(len(before), 6, "the copy found pd without the link")
        report = workspace.ensure_pd_link(str(workspace_dir), str(repo_dir))
        self.assertEqual(report["state"], "made")
        self.assertEqual(couldnt_create(["-open", str(patch)]), [])
        return report

    def test_an_external_workspace_loads_demo_pd_through_its_link(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root) / "ws"
            folder.mkdir()
            report = self.check(folder, ROOT)
        self.assertTrue(os.path.isabs(report["target"]))

    def test_the_checkouts_own_workspace_loads_demo_pd_through_a_relative_link(self):
        # A stand-in checkout whose pd/ leads to the real one, so the relative
        # ../pd form is exercised without touching this checkout's workspace/.
        with tempfile.TemporaryDirectory() as root:
            checkout = Path(root) / "checkout"
            checkout.mkdir()
            os.symlink(ROOT / "pd", checkout / "pd")
            folder = checkout / "workspace"
            folder.mkdir()
            report = self.check(folder, checkout)
        self.assertEqual(report["target"], "../pd")


if __name__ == "__main__":
    unittest.main()
