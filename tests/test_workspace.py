"""The workspace: one folder for projects, patches, assets and host files.

Every path here is a temporary directory, and every resolve names its own host
settings file: no test reads or writes the checkout's own bopos.host.json.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "dashboard"))
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tests"))
import workspace  # noqa: E402
from workspace import WorkspaceError, resolve  # noqa: E402
import server  # noqa: E402
from dashboard_process import launch_dashboard  # noqa: E402
import migrate_project  # noqa: E402

FOLDERS = ("projects", "patches", "assets", "host")
FLAG_KEYS = {"projects": "projects_dir", "patches": "patches_dir", "assets": "assets_dir",
             "host": "data_dir"}


class Temp(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = self.root / "repo"
        (self.repo / "dashboard").mkdir(parents=True)
        self.settings = self.root / "settings" / "bopos.host.json"
        self.settings.parent.mkdir()

    def choose(self, folder, chosen="2026-12-15"):
        self.settings.write_text(json.dumps({"workspace": str(folder), "chosen": chosen}))

    def resolve(self, **kwargs):
        kwargs.setdefault("host_settings", str(self.settings))
        return resolve(repo_dir=str(self.repo), **kwargs)

    def folders(self, paths):
        return {name: paths.folder(name) for name in FOLDERS}


class PrecedenceTests(Temp):
    def setUp(self):
        super().setUp()
        self.chosen = self.root / "chosen"
        self.given = self.root / "given"
        for folder in (self.chosen, self.given):
            folder.mkdir()

    def test_nothing_set_is_the_workspace_folder_in_the_checkout(self):
        paths = self.resolve()
        default = self.repo / "workspace"
        self.assertEqual(self.folders(paths), {name: str(default / name) for name in FOLDERS})
        self.assertEqual((paths.workspace, paths.source, paths.root),
                         (str(default), "default", str(default)))
        self.assertEqual(set(paths.flags.values()), {None})

    def test_every_folder_from_its_own_flag_uses_no_workspace(self):
        paths = self.resolve(data_dir=str(self.root / "d"), patches_dir=str(self.root / "p"),
                             assets_dir=str(self.root / "a"))
        self.assertIsNone(paths.workspace)
        self.assertIsNone(workspace.prepare(paths))
        self.assertFalse((self.repo / "workspace").exists())

    def test_the_default_workspace_override_applies_only_to_this_checkout(self):
        elsewhere = self.root / "under-test"
        with mock.patch.dict(os.environ, {workspace.DEFAULT_WORKSPACE_ENV: str(elsewhere)}):
            self.assertEqual(workspace.default_workspace(workspace.REPO_DIR), str(elsewhere))
            self.assertEqual(self.resolve().workspace, str(self.repo / "workspace"))
        with mock.patch.dict(os.environ, {workspace.DEFAULT_WORKSPACE_ENV: ""}):
            self.assertEqual(workspace.default_workspace(workspace.REPO_DIR),
                             os.path.join(workspace.REPO_DIR, "workspace"))

    def test_the_settings_choice_beats_the_checkout_and_uses_host(self):
        self.choose(self.chosen)
        paths = self.resolve()
        self.assertEqual(self.folders(paths), {name: str(self.chosen / name) for name in FOLDERS})
        self.assertEqual((paths.workspace, paths.source, paths.chosen),
                         (str(self.chosen), "settings", "2026-12-15"))

    def test_workspace_flag_beats_the_settings_choice(self):
        self.choose(self.chosen)
        paths = self.resolve(workspace=str(self.given))
        self.assertEqual(self.folders(paths), {name: str(self.given / name) for name in FOLDERS})
        self.assertEqual((paths.source, paths.chosen), ("flag", None))

    def test_each_folders_own_flag_beats_the_workspace(self):
        self.choose(self.chosen)
        for name in FOLDERS:
            for workspace_flag in (None, str(self.chosen)):
                with self.subTest(folder=name, workspace=workspace_flag):
                    own = self.root / f"own-{name}"
                    paths = self.resolve(workspace=workspace_flag, **{FLAG_KEYS[name]: str(own)})
                    expected = {other: str(self.chosen / other) for other in FOLDERS}
                    expected[name] = str(own)
                    if name == "host":  # --data-dir alone carries projects too, as before
                        expected["projects"] = str(own / "projects")
                    self.assertEqual(self.folders(paths), expected)
                    self.assertEqual(paths.flags[name], workspace.FLAGS[name])

    def test_projects_dir_beats_data_dir(self):
        paths = self.resolve(data_dir=str(self.root / "host"), projects_dir=str(self.root / "p"))
        self.assertEqual((paths.projects_dir, paths.flags["projects"]),
                         (str(self.root / "p"), "--projects-dir"))

    def test_host_folder_in_every_workspace(self):
        self.assertEqual(self.resolve().data_dir, str(self.repo / "workspace" / "host"))
        self.assertEqual(self.resolve(workspace=str(self.given)).data_dir, str(self.given / "host"))
        self.choose(self.chosen)
        self.assertEqual(self.resolve().data_dir, str(self.chosen / "host"))

    def test_resolving_creates_nothing(self):
        self.choose(self.chosen)
        self.resolve()
        self.assertEqual(list(self.chosen.iterdir()), [])
        self.assertEqual(sorted(p.name for p in self.repo.iterdir()), ["dashboard"])

    def test_the_default_host_settings_file_sits_in_the_checkout(self):
        with mock.patch.dict(os.environ, {workspace.HOST_SETTINGS_ENV: ""}):
            self.assertEqual(workspace.default_host_settings(str(self.repo)),
                             str(self.repo / "bopos.host.json"))
        with mock.patch.dict(os.environ, {workspace.HOST_SETTINGS_ENV: str(self.settings)}):
            self.assertEqual(workspace.default_host_settings(str(self.repo)), str(self.settings))


class MissingWorkspaceTests(Temp):
    def test_a_missing_chosen_folder_refuses_rather_than_falling_back(self):
        missing = self.root / "Volumes" / "Show SSD" / "workspace"
        self.choose(missing)
        with self.assertRaises(WorkspaceError) as caught:
            self.resolve()
        message = str(caught.exception)
        self.assertIn(str(missing), message)
        self.assertIn("plug the drive in", message)
        self.assertIn("./run.sh --workspace <folder>", message)
        self.assertIn(str(self.settings), message)
        with self.assertRaises(WorkspaceError) as caught:
            self.resolve(workspace=str(missing))
        self.assertIn("given with --workspace", str(caught.exception))
        self.assertFalse((self.root / "Volumes").exists())

    def test_the_checkout_itself_is_not_a_workspace(self):
        # Its pd/ is the framework, not a link to it, and host/ there would sit
        # in the tracked tree.
        (self.repo / "pd").mkdir()
        for spelling in (str(self.repo), str(self.repo / "dashboard" / "..")):
            with self.subTest(spelling=spelling):
                with self.assertRaises(WorkspaceError) as caught:
                    self.resolve(workspace=spelling)
                self.assertIn("is the bopOS folder itself", str(caught.exception))
                self.assertIn("given with --workspace", str(caught.exception))
        self.choose(self.repo)
        with self.assertRaises(WorkspaceError) as caught:
            self.resolve()
        self.assertIn(str(self.settings), str(caught.exception))
        self.assertEqual(sorted(p.name for p in self.repo.iterdir()), ["dashboard", "pd"])

    def test_a_file_is_not_a_workspace(self):
        (self.root / "file").write_text("")
        self.choose(self.root / "file")
        with self.assertRaises(WorkspaceError):
            self.resolve()

    def test_folders_set_by_their_own_flags_dont_need_the_workspace(self):
        self.choose(self.root / "missing")
        paths = self.resolve(patches_dir="p", assets_dir="a", need=("patches", "assets"))
        self.assertEqual((paths.patches_dir, paths.assets_dir), ("p", "a"))
        self.settings.write_text("not json")
        self.resolve(data_dir=str(self.root / "d"), patches_dir="p", assets_dir="a")

    def test_unreadable_or_relative_host_settings_refuse(self):
        for text in ("not json", "[]", json.dumps({"workspace": "relative/path"}),
                     json.dumps({"workspace": 3})):
            with self.subTest(text=text):
                self.settings.write_text(text)
                with self.assertRaises(WorkspaceError) as caught:
                    self.resolve()
                self.assertIn(str(self.settings), str(caught.exception))

    def test_dashboard_exits_before_creating_anything(self):
        missing = self.root / "drive" / "workspace"
        self.choose(missing)
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        env.pop(workspace.HOST_SETTINGS_ENV, None)
        for extra in ((), ("--workspace", str(missing))):
            with self.subTest(extra=extra):
                process = launch_dashboard(
                    [sys.executable, str(ROOT / "dashboard" / "server.py"),
                     "--host-settings", str(self.settings), "--send-port", "0", *extra],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
                    cwd=str(self.root))
                try:
                    _out, stderr = process.communicate(timeout=60)
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.wait()
                self.assertEqual(process.returncode, 1, stderr)
                self.assertIn(f"The workspace folder {missing}", stderr)
                self.assertNotIn("Traceback", stderr)
                self.assertFalse((self.root / "drive").exists())


class DashboardWorkspaceTests(Temp):
    def parse(self, *argv):
        with mock.patch.object(sys, "argv", ["server.py", "--host-settings", str(self.settings), *argv]):
            return server.parse_args()

    def test_parse_args_resolves_every_folder(self):
        chosen = self.root / "chosen"
        chosen.mkdir()
        self.choose(chosen)
        options = self.parse("--assets-dir", str(self.root / "media"))
        self.assertEqual((options.data_dir, options.projects_dir, options.patches_dir, options.assets_dir),
                         (str(chosen / "host"), str(chosen / "projects"), str(chosen / "patches"),
                          str(self.root / "media")))
        self.assertEqual(options.workspace_paths.flags["assets"], "--assets-dir")

    def test_nothing_set_uses_the_default_workspace(self):
        default = self.root / "default-workspace"
        with mock.patch.dict(os.environ, {workspace.DEFAULT_WORKSPACE_ENV: str(default)}):
            options = self.parse()
        self.assertEqual((options.patches_dir, options.assets_dir, options.data_dir),
                         tuple(str(default / name) for name in ("patches", "assets", "host")))
        self.assertFalse(default.exists())

    def test_a_fresh_default_workspace_gets_folders_and_the_pd_link(self):
        default = self.root / "default-workspace"
        with mock.patch.dict(os.environ, {workspace.DEFAULT_WORKSPACE_ENV: str(default)}):
            options = self.parse("--listen-port", "0", "--send-port", "0",
                                 "--osc-target", "127.0.0.1")
            dash = server.Dashboard(options)
        self.assertEqual(sorted(p.name for p in default.iterdir()), sorted([*FOLDERS, "pd"]))
        self.assertEqual(os.readlink(default / "pd"), os.path.join(server.REPO_DIR, "pd"))
        self.assertEqual(dash.pd_link["state"], "made")

    def test_a_chosen_workspace_gets_its_missing_subfolders(self):
        chosen = self.root / "chosen"
        chosen.mkdir()
        options = self.parse("--workspace", str(chosen), "--listen-port", "0", "--send-port", "0",
                             "--osc-target", "127.0.0.1")
        dash = server.Dashboard(options)
        self.assertEqual(sorted(p.name for p in chosen.iterdir()), sorted([*FOLDERS, "pd"]))
        self.assertEqual(dash.state.current_path, str(chosen / "host" / "current-project"))
        self.assertEqual(dash.wifi_secrets.path, str(chosen / "host" / "state" / "wifi-secrets.json"))

    def test_simulation_gets_the_dashboards_assets_folder(self):
        source = Path(server.__file__).read_text()
        self.assertEqual(source.count('"--patches-dir", self.patches_dir, "--assets-dir", self.assets_dir]'), 2)


class ToolDefaultsTests(Temp):
    def setUp(self):
        super().setUp()
        self.chosen = self.root / "chosen"
        self.chosen.mkdir()
        self.choose(self.chosen)

    def test_simfleet_and_audition_follow_the_workspace(self):
        import simfleet
        import audition
        argv = ["--host-settings", str(self.settings)]
        with mock.patch.object(sys, "argv", ["simfleet.py", *argv]):
            args = simfleet.parse_args()
        self.assertEqual((args.patches_dir, args.assets_dir),
                         (str(self.chosen / "patches"), str(self.chosen / "assets")))
        args = audition.parse_args(argv)
        self.assertEqual((args.patches_dir, args.assets_dir),
                         (str(self.chosen / "patches"), str(self.chosen / "assets")))
        args = audition.parse_args([*argv, "--patches-dir", "p", "--assets-dir", "a"])
        self.assertEqual((args.patches_dir, args.assets_dir), ("p", "a"))
        self.assertEqual(audition.AuditionRig.assets_dir(SimpleNamespace(args=args)), "a")

    def test_tools_refuse_a_missing_workspace(self):
        import simfleet
        import audition
        self.choose(self.root / "missing")
        argv = ["--host-settings", str(self.settings)]
        with mock.patch.object(sys, "argv", ["simfleet.py", *argv]), \
                mock.patch("sys.stderr"), self.assertRaises(SystemExit) as caught:
            simfleet.parse_args()
        self.assertEqual(caught.exception.code, 1)
        with mock.patch("sys.stderr"), self.assertRaises(SystemExit) as caught:
            audition.parse_args(argv)
        self.assertEqual(caught.exception.code, 1)

    def test_migrate_project_writes_into_the_workspace(self):
        source = self.root / "installation.json"
        source.write_text(json.dumps({"schema": 1, "name": "Choir", "seats": {}}))
        with mock.patch.object(sys, "argv", ["migrate_project.py", str(source),
                                             "--host-settings", str(self.settings)]), \
                mock.patch("sys.stdout"):
            migrate_project.main()
        self.assertTrue((self.chosen / "projects" / "Choir" / "project.json").is_file())
        self.assertTrue((self.chosen / "host" / "devices.json").is_file())


class CheckoutFixture(Temp):
    """A fixture checkout with the tracked demos, a template folder and pd/."""

    def setUp(self):
        super().setUp()
        for demo in workspace.DEMOS:
            (self.repo / "patches" / demo).mkdir(parents=True)
            (self.repo / "patches" / demo / "main.pd").write_text(demo)
        (self.repo / "patches" / ".templates").mkdir()
        (self.repo / "assets").mkdir()
        (self.repo / "pd").mkdir()

    def old_files(self):
        (self.repo / "projects" / "Choir").mkdir(parents=True)
        (self.repo / "projects" / "Choir" / "project.json").write_text("{}")
        (self.repo / "patches" / "fire button").mkdir()
        (self.repo / "patches" / "fire button" / "main.pd").write_text("mine")
        (self.repo / "assets" / "birds").mkdir()
        (self.repo / "dashboard" / "devices.json").write_text("{}")
        (self.repo / "dashboard" / "current-project").write_text("Choir\n")
        (self.repo / "dashboard" / "state").mkdir()
        (self.repo / "dashboard" / "state" / "wifi-secrets.json").write_text('{"net": "pass"}')

    def assert_old_layout(self, paths):
        self.assertEqual((paths.workspace, paths.source), (None, "old-layout"))
        self.assertEqual((paths.patches_dir, paths.assets_dir, paths.data_dir),
                         (str(self.repo / "patches"), str(self.repo / "assets"),
                          str(self.repo / "dashboard")))
        self.assertIn("mv ", paths.note)



class TransitionTests(CheckoutFixture):
    """An install from before the workspace keeps its folders until Bob moves them."""

    def test_each_kind_of_old_file_keeps_the_old_layout(self):
        makers = {
            "project": lambda: (self.repo / "projects" / "A").mkdir(parents=True)
            or (self.repo / "projects" / "A" / "project.json").write_text("{}"),
            "older project": lambda: (self.repo / "dashboard" / "projects" / "A").mkdir(parents=True)
            or (self.repo / "dashboard" / "projects" / "A" / "project.json").write_text("{}"),
            "patch": lambda: (self.repo / "patches" / "mine").mkdir(),
            "slot": lambda: (self.repo / "assets" / "birds").mkdir(),
            "devices": lambda: (self.repo / "dashboard" / "devices.json").write_text("{}"),
        }
        for kind, make in makers.items():
            with self.subTest(kind=kind):
                make()
                paths = self.resolve()
                self.assert_old_layout(paths)
                self.assertIsNone(workspace.prepare(paths))
                self.assertFalse((self.repo / "workspace").exists())
                for extra in ("projects", "dashboard/projects", "patches/mine", "assets/birds",
                              "dashboard/devices.json"):
                    target = self.repo / extra
                    if target.is_dir():
                        shutil.rmtree(target)
                    elif target.exists():
                        target.unlink()

    def test_the_demos_templates_and_empty_folders_are_not_old_files(self):
        (self.repo / "projects" / "scratch").mkdir(parents=True)  # no project.json
        (self.repo / "assets" / ".hidden").mkdir()
        self.assertEqual(self.resolve().source, "default")

    def test_the_older_projects_folder_is_used_and_moved(self):
        (self.repo / "dashboard" / "projects" / "A").mkdir(parents=True)
        (self.repo / "dashboard" / "projects" / "A" / "project.json").write_text("{}")
        paths = self.resolve()
        self.assertEqual(paths.projects_dir, str(self.repo / "dashboard" / "projects"))
        self.assertIn(f"mv {self.repo / 'dashboard' / 'projects' / 'A'} "
                      f"{self.repo / 'workspace' / 'projects'}/", paths.note)

    def test_the_note_lists_every_move_and_moves_nothing(self):
        self.old_files()
        before = sorted(str(p) for p in self.repo.rglob("*"))
        paths = self.resolve()
        self.assert_old_layout(paths)
        self.assertEqual(paths.projects_dir, str(self.repo / "projects"))
        ws = self.repo / "workspace"
        for line in (f"mv {self.repo / 'projects' / 'Choir'} {ws / 'projects'}/",
                     f"mv {self.repo / 'dashboard' / 'state'} {ws / 'host'}/",
                     f"mv '{self.repo / 'patches' / 'fire button'}' {ws / 'patches'}/",
                     f"mv {self.repo / 'assets' / 'birds'} {ws / 'assets'}/",
                     f"mv {self.repo / 'dashboard' / 'devices.json'} {ws / 'host'}/",
                     f"mv {self.repo / 'dashboard' / 'current-project'} {ws / 'host'}/"):
            self.assertIn(line, paths.note)
        # Every line after the first is chained, so one failure stops the rest.
        moves = paths.note.splitlines()[1:]
        self.assertTrue(all(line.endswith(" &&") for line in moves[:-1]), moves)
        self.assertFalse(moves[-1].endswith("&&"))
        for demo in workspace.DEMOS:
            self.assertNotIn(demo, paths.note)
        self.assertEqual(sorted(str(p) for p in self.repo.rglob("*")), before)

    def test_running_the_printed_lines_moves_the_install_into_the_workspace(self):
        self.old_files()
        note = self.resolve().note
        script = "set -e\n" + "\n".join(line.strip() for line in note.splitlines()[1:])
        subprocess.run(["bash", "-c", script], check=True, cwd=str(self.root))
        paths = self.resolve()
        ws = self.repo / "workspace"
        self.assertEqual((paths.workspace, paths.source, paths.note), (str(ws), "default", None))
        self.assertTrue((ws / "projects" / "Choir" / "project.json").is_file())
        self.assertTrue((ws / "patches" / "fire button" / "main.pd").is_file())
        self.assertTrue((ws / "assets" / "birds").is_dir())
        self.assertEqual((ws / "host" / "current-project").read_text(), "Choir\n")
        self.assertEqual((ws / "host" / "state" / "wifi-secrets.json").read_text(), '{"net": "pass"}')
        self.assertIsNone(paths.leftover)
        report = workspace.prepare(paths)
        self.assertEqual((report["state"], report["seeded"]), ("made", list(workspace.DEMOS)))
        self.assertIsNone(self.resolve().note)

    def test_an_existing_workspace_wins_over_old_files_and_warns_of_them(self):
        self.old_files()
        (self.repo / "workspace").mkdir()
        paths = self.resolve()
        self.assertEqual((paths.workspace, paths.source, paths.note),
                         (str(self.repo / "workspace"), "default", None))
        self.assertIn("doesn't see them", paths.leftover)
        self.assertIn(f"mv {self.repo / 'projects' / 'Choir'} {self.repo / 'workspace' / 'projects'}/",
                      paths.leftover)

    def test_a_move_that_stopped_part_way_warns_with_the_remaining_lines(self):
        self.old_files()
        note = self.resolve().note
        lines = [line.strip().removesuffix(" &&") for line in note.splitlines()[1:]]
        # The mkdir and the first two moves ran; the rest didn't.
        subprocess.run(["bash", "-c", " && ".join(lines[:3])], check=True, cwd=str(self.root))
        paths = self.resolve()
        self.assertEqual(paths.source, "default")
        remaining = paths.leftover.splitlines()[1:]
        self.assertEqual([line.strip().removesuffix(" &&") for line in remaining[1:]], lines[3:])
        script = " &&\n".join(line.strip().removesuffix(" &&") for line in remaining)
        subprocess.run(["bash", "-c", script], check=True, cwd=str(self.root))
        self.assertIsNone(self.resolve().leftover)
        self.assertTrue((self.repo / "workspace" / "host" / "devices.json").is_file())

    def test_a_fresh_workspace_with_no_old_files_has_no_warning(self):
        (self.repo / "workspace").mkdir()
        self.assertIsNone(self.resolve().leftover)

    def test_a_failed_line_stops_the_rest(self):
        self.old_files()
        note = self.resolve().note
        (self.repo / "projects" / "Choir").rename(self.repo / "projects" / "gone")
        (self.repo / "projects" / "gone" / "project.json").unlink()
        script = "\n".join(line.strip() for line in note.splitlines()[1:])
        self.assertNotEqual(subprocess.run(["bash", "-c", script], cwd=str(self.root),
                                           capture_output=True).returncode, 0)
        self.assertTrue((self.repo / "dashboard" / "devices.json").is_file())

    def test_a_chosen_workspace_ignores_old_files(self):
        self.old_files()
        chosen = self.root / "chosen"
        chosen.mkdir()
        self.assertEqual(self.resolve(workspace=str(chosen)).note, None)
        self.choose(chosen)
        self.assertEqual(self.resolve().source, "settings")


class SeedingTests(CheckoutFixture):
    def test_a_fresh_install_gets_folders_demos_and_the_link(self):
        paths = self.resolve()
        report = workspace.prepare(paths)
        ws = self.repo / "workspace"
        self.assertEqual(sorted(p.name for p in ws.iterdir()), sorted([*FOLDERS, "pd"]))
        self.assertEqual(sorted(p.name for p in (ws / "patches").iterdir()), sorted(workspace.DEMOS))
        self.assertEqual((ws / "patches" / "demo-pd" / "main.pd").read_text(), "demo-pd")
        self.assertEqual(os.readlink(ws / "pd"), "../pd")
        self.assertEqual(report["seeded"], list(workspace.DEMOS))
        self.assertEqual(workspace.prepare(paths)["seeded"], [])

    def test_an_existing_demo_is_not_overwritten(self):
        ws = self.repo / "workspace"
        (ws / "patches" / "demo-pd").mkdir(parents=True)
        (ws / "patches" / "demo-pd" / "main.pd").write_text("edited")
        report = workspace.prepare(self.resolve())
        self.assertEqual((ws / "patches" / "demo-pd" / "main.pd").read_text(), "edited")
        self.assertEqual(report["seeded"], ["demo-sc"])

    def test_patches_from_their_own_flag_get_no_demos(self):
        elsewhere = self.root / "patches"
        elsewhere.mkdir()
        workspace.prepare(self.resolve(patches_dir=str(elsewhere)))
        self.assertEqual(list(elsewhere.iterdir()), [])


class NewPatchTemplateTests(Temp):
    def test_new_patch_copies_the_checkouts_template(self):
        import asyncio
        chosen = self.root / "chosen"
        chosen.mkdir()
        with mock.patch.object(sys, "argv", ["server.py", "--host-settings", str(self.settings),
                                             "--workspace", str(chosen), "--listen-port", "0",
                                             "--send-port", "0", "--osc-target", "127.0.0.1"]):
            dash = server.Dashboard(server.parse_args())
        self.assertFalse((chosen / "patches" / ".templates").exists())
        sent = []
        socket = SimpleNamespace(send_json=mock.AsyncMock(side_effect=sent.append))
        asyncio.run(dash.create_patch({"name": "fresh"}, socket))
        created = [m for m in sent if m["type"] == "patch_created"]
        self.assertTrue(created and created[0]["data"]["template_copied"], sent)
        self.assertEqual((chosen / "patches" / "fresh" / "main.pd").read_bytes(),
                         (ROOT / "patches" / ".templates" / "bopos-template.pd").read_bytes())


class PdLinkTests(Temp):
    def setUp(self):
        super().setUp()
        (self.repo / "pd").mkdir()
        self.real_repo = Path(os.path.realpath(self.repo))

    def make(self, folder):
        folder.mkdir(parents=True, exist_ok=True)
        return workspace.ensure_pd_link(str(folder), str(self.repo))

    def test_the_checkouts_own_workspace_links_relatively(self):
        report = self.make(self.repo / "workspace")
        link = self.repo / "workspace" / "pd"
        self.assertEqual((report["state"], os.readlink(link)), ("made", "../pd"))
        self.assertEqual(os.path.realpath(link), str(self.real_repo / "pd"))
        self.assertEqual(workspace.pd_link_state(str(self.repo / "workspace"), str(self.repo)),
                         "linked")

    def test_an_external_workspace_links_absolutely(self):
        report = self.make(self.root / "Show SSD" / "workspace")
        link = self.root / "Show SSD" / "workspace" / "pd"
        self.assertEqual((report["state"], os.readlink(link)), ("made", str(self.real_repo / "pd")))

    def test_a_workspace_reached_through_a_link_links_absolutely(self):
        # Pd's .. follows the real folder (design T7), so ../pd would miss.
        real = self.root / "real-ws"
        real.mkdir()
        os.symlink(real, self.repo / "workspace")
        workspace.ensure_pd_link(str(self.repo / "workspace"), str(self.repo))
        self.assertEqual(os.readlink(real / "pd"), str(self.real_repo / "pd"))

    def test_a_correct_link_is_kept(self):
        self.make(self.repo / "workspace")
        self.assertEqual(self.make(self.repo / "workspace")["state"], "kept")

    def test_dangling_and_foreign_links_are_repaired(self):
        other = self.root / "other-checkout" / "pd"
        other.mkdir(parents=True)
        folder = self.root / "ws"
        folder.mkdir()
        for target, state in ((str(self.root / "gone" / "pd"), "missing"),
                              (str(other), "elsewhere"), ("../pd", "missing")):
            with self.subTest(target=target):
                if os.path.lexists(folder / "pd"):
                    os.unlink(folder / "pd")
                os.symlink(target, folder / "pd")
                self.assertEqual(workspace.pd_link_state(str(folder), str(self.repo)), state)
                report = self.make(folder)
                self.assertEqual(report["state"], "repaired")
                self.assertIn(target, report["message"])
                self.assertEqual(os.readlink(folder / "pd"), str(self.real_repo / "pd"))
                self.assertEqual(sorted(p.name for p in folder.iterdir()), ["pd"])

    def test_a_real_pd_folder_or_file_is_left_alone_and_reported(self):
        for make_real in (lambda p: (p.mkdir(), (p / "mine.pd").write_text("x")),
                          lambda p: p.write_text("x")):
            with self.subTest(make_real=make_real):
                folder = Path(tempfile.mkdtemp(dir=self.root))
                make_real(folder / "pd")
                before = sorted(str(p) for p in folder.rglob("*"))
                self.assertEqual(workspace.pd_link_state(str(folder), str(self.repo)), "blocked")
                report = self.make(folder)
                self.assertEqual(report["state"], "blocked")
                self.assertIn("left alone", report["message"])
                self.assertFalse(os.path.islink(folder / "pd"))
                self.assertEqual(sorted(str(p) for p in folder.rglob("*")), before)

    def test_a_volume_that_refuses_links_is_reported_not_raised(self):
        import errno
        folder = self.root / "exfat"
        folder.mkdir()
        refused = OSError(errno.EPERM, "Operation not permitted")
        with mock.patch.object(workspace.os, "symlink", side_effect=refused):
            report = self.make(folder)
        self.assertEqual(report["state"], "unsupported")
        self.assertIn("doesn't allow links", report["message"])
        self.assertEqual(list(folder.iterdir()), [])
        self.assertEqual(workspace.pd_link_state(str(folder), str(self.repo)), "missing")


class HostSettingsTests(Temp):
    def test_write_then_read_through_the_given_file(self):
        target = self.root / "Show SSD" / "workspace"
        import datetime
        workspace.write_host_settings(str(self.settings), str(target), today=datetime.date(2026, 12, 15))
        self.assertEqual(json.loads(self.settings.read_text()),
                         {"workspace": str(target), "chosen": "2026-12-15"})
        self.assertEqual(workspace.read_host_settings(str(self.settings))["workspace"], str(target))
        self.assertEqual([p.name for p in self.settings.parent.iterdir()], ["bopos.host.json"])

    def test_write_keeps_other_keys_and_none_goes_back_to_the_checkout(self):
        self.settings.write_text(json.dumps({"later": 1, "workspace": "/old", "chosen": "x"}))
        workspace.write_host_settings(str(self.settings), None)
        self.assertEqual(json.loads(self.settings.read_text()), {"later": 1})
        self.assertEqual(self.resolve().source, "default")

    def test_the_workspace_and_another_setting_written_together_both_survive(self):
        # Review L3: both writers read, change and rewrite the whole file.
        import threading
        self.settings.write_text(json.dumps({"later": 1}))
        target = str(self.root / "Show SSD" / "workspace")
        real_read = workspace.read_host_settings

        def slow_read(path):
            document = real_read(path)
            time.sleep(0.1)                      # both writers inside the read-modify-write
            return document
        with mock.patch.object(workspace, "read_host_settings", slow_read):
            writers = [threading.Thread(target=workspace.write_host_settings, args=(str(self.settings), target)),
                       threading.Thread(target=workspace.write_host_setting,
                                        args=(str(self.settings), "time_server", {"serve": True}))]
            for writer in writers:
                writer.start()
            for writer in writers:
                writer.join()
        document = json.loads(self.settings.read_text())
        self.assertEqual((document.get("workspace"), document.get("time_server"), document.get("later")),
                         (target, {"serve": True}, 1))

    def test_write_refuses_a_relative_path_and_leaves_the_file(self):
        self.settings.write_text(json.dumps({"workspace": "/old"}))
        with self.assertRaises(ValueError):
            workspace.write_host_settings(str(self.settings), "relative")
        self.assertEqual(json.loads(self.settings.read_text()), {"workspace": "/old"})

    def test_a_missing_file_means_nothing_chosen(self):
        self.assertEqual(workspace.read_host_settings(str(self.root / "none.json")), {})

    def test_the_checkout_pointer_is_gitignored(self):
        import fixture_git
        self.assertEqual(subprocess.run(["git", "check-ignore", "-q", "bopos.host.json"], cwd=ROOT,
                                        env=fixture_git.environment()).returncode, 0)
        self.assertIn("/bopos.host.json\n", (ROOT / ".gitignore").read_text())

    def test_the_checkouts_workspace_is_gitignored(self):
        import fixture_git
        for name in ("workspace/x", "workspace/patches/mine/main.pd", "workspace/pd"):
            with self.subTest(name=name):
                self.assertEqual(subprocess.run(["git", "check-ignore", "-q", name], cwd=ROOT,
                                                env=fixture_git.environment()).returncode, 0)


class SettingsDescriptionTests(Temp):
    def test_describe_shows_folders_relative_to_the_location_and_flags(self):
        chosen = self.root / "chosen"
        chosen.mkdir()
        self.choose(chosen)
        info = workspace.describe(self.resolve(assets_dir=str(self.root / "media")))
        self.assertEqual((info["location"], info["source"], info["chosen"]),
                         (str(chosen), "settings", "2026-12-15"))
        self.assertEqual({name: (folder["shown"], folder["flag"]) for name, folder in info["folders"].items()},
                         {"projects": ("projects/", None), "patches": ("patches/", None),
                          "assets": (str(self.root / "media"), "--assets-dir"), "host": ("host/", None)})

    def test_the_default_shows_the_workspace_folder(self):
        info = workspace.describe(self.resolve())
        self.assertEqual((info["location"], info["source"]),
                         (str(self.repo / "workspace"), "default"))
        self.assertEqual(info["folders"]["host"]["shown"], "host/")

    def test_the_pd_link_row_follows_the_link(self):
        (self.repo / "pd").mkdir()
        chosen = self.root / "chosen"
        chosen.mkdir()
        paths = self.resolve(workspace=str(chosen))
        self.assertEqual(workspace.describe(paths)["pd_link"], {"state": "missing", "target": None})
        report = workspace.prepare(paths)
        target = os.path.join(os.path.realpath(self.repo), "pd")
        self.assertEqual(workspace.describe(paths, report)["pd_link"],
                         {"state": "linked", "target": target})
        os.unlink(chosen / "pd")
        (self.root / "other" / "pd").mkdir(parents=True)
        os.symlink(self.root / "other" / "pd", chosen / "pd")
        self.assertEqual(workspace.describe(paths)["pd_link"]["state"], "elsewhere")
        os.unlink(chosen / "pd")
        self.assertEqual(workspace.describe(paths, {"state": "unsupported"})["pd_link"],
                         {"state": "unsupported", "target": None})
        (chosen / "pd").mkdir()
        self.assertEqual(workspace.describe(paths)["pd_link"]["state"], "blocked")

    def test_no_pd_link_row_without_a_workspace(self):
        (self.repo / "dashboard" / "devices.json").write_text("{}")
        paths = self.resolve()
        self.assertEqual(paths.source, "old-layout")
        self.assertIsNone(workspace.describe(paths)["pd_link"])
        flagged = self.resolve(data_dir="d", patches_dir="p", assets_dir="a")
        self.assertIsNone(workspace.describe(flagged)["pd_link"])

    def test_summary_counts_and_sizes(self):
        chosen = self.root / "chosen"
        for project in ("a", "b"):
            (chosen / "projects" / project).mkdir(parents=True)
            (chosen / "projects" / project / "project.json").write_text("x" * 10)
        (chosen / "projects" / "stray").mkdir()
        (chosen / "patches" / ".templates").mkdir(parents=True)
        (chosen / "patches" / "demo-pd").mkdir()
        (chosen / "patches" / "demo-pd" / "main.pd").write_text("x" * 5)
        (chosen / "patches" / "active_patch.txt").write_text("demo-pd")
        (chosen / "host").mkdir()
        os.symlink(chosen / "patches", chosen / "projects" / "link")
        result = workspace.summary(self.resolve(workspace=str(chosen)))
        self.assertEqual(result["projects"], {"exists": True, "count": 2, "bytes": 20})
        self.assertEqual(result["patches"], {"exists": True, "count": 1, "bytes": 5 + 7})
        self.assertEqual(result["assets"], {"exists": False, "count": None, "bytes": None})
        self.assertEqual(result["host"], {"exists": True, "count": None, "bytes": None})


class DashboardSettingsTests(Temp):
    def dashboard(self, *argv):
        with mock.patch.object(sys, "argv", ["server.py", "--host-settings", str(self.settings),
                                             "--listen-port", "0", "--send-port", "0", *argv]):
            return server.Dashboard(server.parse_args())

    def test_public_state_carries_the_workspace_and_the_summary_answers_one_page(self):
        import asyncio
        chosen = self.root / "chosen"
        chosen.mkdir()
        self.choose(chosen)
        dash = self.dashboard()
        description = workspace.describe(dash.workspace_paths)
        self.assertEqual(description["location"], str(chosen))
        sent = []
        socket = SimpleNamespace(send_json=mock.AsyncMock(side_effect=sent.append))
        asyncio.run(dash.handle_ws({"type": "workspace_summary", "data": {}}, socket))
        self.assertEqual(sent[0]["type"], "workspace_summary")
        self.assertEqual(sent[0]["data"]["projects"]["count"], 0)

    def test_public_state_includes_it(self):
        import asyncio
        dash = self.dashboard("--workspace", str(self.root))
        public = asyncio.run(dash.public_state())
        self.assertEqual((public["workspace"]["location"], public["workspace"]["source"]),
                         (str(self.root), "flag"))
        self.assertEqual(public["workspace"]["pd_link"]["state"], "linked")


class OpenFolderTests(Temp):
    """Settings → Workspace → Open in Finder (workspace.open_folder)."""

    def test_a_page_on_the_host_opens_the_folder(self):
        with mock.patch.object(workspace, "opener", return_value="open"), \
                mock.patch.object(workspace.subprocess, "Popen") as popen:
            workspace.open_folder(self.root, "127.0.0.1")
        self.assertEqual(popen.call_args.args[0], ["open", self.root])

    def test_a_page_on_another_device_is_refused(self):
        with mock.patch.object(workspace, "opener", return_value="open"), \
                mock.patch.object(workspace.subprocess, "Popen") as popen:
            with self.assertRaisesRegex(WorkspaceError, "only from a browser on this computer"):
                workspace.open_folder(self.root, "192.168.1.20")
            with self.assertRaises(WorkspaceError):
                workspace.open_folder(self.root, None)
        popen.assert_not_called()

    def test_no_opener_or_no_folder_is_refused(self):
        with mock.patch.object(workspace, "opener", return_value=None), \
                mock.patch.object(workspace.subprocess, "Popen") as popen:
            with self.assertRaisesRegex(WorkspaceError, "no file browser"):
                workspace.open_folder(self.root, "::1")
        with mock.patch.object(workspace, "opener", return_value="open"), \
                mock.patch.object(workspace.subprocess, "Popen") as popen:
            with self.assertRaisesRegex(WorkspaceError, "isn't there"):
                workspace.open_folder(os.path.join(self.root, "gone"), "::1")
        popen.assert_not_called()

    def test_opener_by_platform(self):
        with mock.patch.object(workspace.sys, "platform", "darwin"):
            self.assertEqual(workspace.opener(), "open")
        with mock.patch.object(workspace.sys, "platform", "linux"), \
                mock.patch.object(workspace.shutil, "which", return_value="/usr/bin/xdg-open"):
            self.assertEqual(workspace.opener(), "xdg-open")
        with mock.patch.object(workspace.sys, "platform", "linux"), \
                mock.patch.object(workspace.shutil, "which", return_value=None):
            self.assertIsNone(workspace.opener())
        with mock.patch.object(workspace.sys, "platform", "win32"):
            self.assertIsNone(workspace.opener())


class InstallStepTests(CheckoutFixture):
    """`install-dashboard.sh` makes the workspace by running `workspace.py prepare`.

    The installer itself builds a venv and runs pip, so no test runs it; these
    run the entry point it calls, as a script inside a fixture checkout (a copy
    of workspace.py there, so the script's own folder is the checkout), and
    check that the installer does call it."""

    def setUp(self):
        super().setUp()
        shutil.copy(workspace.__file__, self.repo / "dashboard" / "workspace.py")

    def prepare(self):
        # No BOPOS_* overrides (the test runner sets them for this checkout) and
        # no GIT_* variables: the fixture's own bopos.host.json and workspace/ apply.
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(("GIT_", "BOPOS_"))}
        return subprocess.run([sys.executable, "-I", str(self.repo / "dashboard" / "workspace.py"),
                               "prepare"], cwd=self.root, env=env, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def test_the_installer_calls_the_entry_point_through_the_venv(self):
        installer = (Path(workspace.REPO_DIR) / "install-dashboard.sh").read_text()
        self.assertIn('"$VENV/bin/python" "$SCRIPT_DIR/dashboard/workspace.py" prepare', installer)

    def test_a_fresh_install_gets_the_four_folders_demos_link_and_says_where(self):
        done = self.prepare()
        ws = self.repo / "workspace"
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(sorted(p.name for p in ws.iterdir()), sorted([*FOLDERS, "pd"]))
        self.assertEqual(sorted(p.name for p in (ws / "patches").iterdir()), sorted(workspace.DEMOS))
        self.assertEqual(os.readlink(ws / "pd"), "../pd")
        self.assertIn(f"Your workspace is {os.path.realpath(ws)}", done.stdout)
        self.assertIn("Open in Finder", done.stdout.splitlines()[-1])

    def test_running_it_again_changes_nothing(self):
        self.prepare()
        mine = self.repo / "workspace" / "patches" / "mine"
        mine.mkdir()
        done = self.prepare()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn("Copied", done.stdout)
        self.assertTrue(mine.is_dir())

    def test_a_workspace_chosen_in_settings_is_used_and_named(self):
        chosen = self.root / "elsewhere"
        chosen.mkdir()
        (self.repo / "bopos.host.json").write_text(json.dumps({"workspace": str(chosen)}))
        done = self.prepare()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse((self.repo / "workspace").exists())
        self.assertEqual(sorted(p.name for p in chosen.iterdir()), sorted([*FOLDERS, "pd"]))
        self.assertIn("chosen in Settings", done.stdout)
        self.assertIn(f"Your workspace is {chosen}", done.stdout)

    def test_a_chosen_workspace_that_is_missing_is_reported_and_nothing_is_made(self):
        gone = self.root / "unplugged"
        (self.repo / "bopos.host.json").write_text(json.dumps({"workspace": str(gone)}))
        done = self.prepare()
        self.assertEqual(done.returncode, 1)
        self.assertIn(str(gone), done.stdout)
        self.assertFalse(gone.exists())
        self.assertFalse((self.repo / "workspace").exists())

    def test_an_old_layout_install_gets_the_move_note_and_no_empty_workspace(self):
        self.old_files()
        done = self.prepare()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("Using the old layout", done.stdout)
        self.assertIn("mv ", done.stdout)
        self.assertFalse((self.repo / "workspace").exists())

    def test_any_other_argument_is_a_usage_error(self):
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        done = subprocess.run([sys.executable, "-I", workspace.__file__, "nonsense"], cwd=self.root,
                              env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(done.returncode, 2)
        self.assertIn("usage", done.stderr)


if __name__ == "__main__":
    unittest.main()
