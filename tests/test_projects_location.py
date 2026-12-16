"""Where projects live: <repo>/projects by default, the old place as a fallback.

Every path here is a temporary directory; nothing touches the real projects.
"""
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dashboard"))
from state import InstallationState
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import server
import migrate_project
from server import Dashboard, resolve_data_paths


def add_project(folder, name="demo"):
    (folder / name).mkdir(parents=True)
    (folder / name / "project.json").write_text("{}")


class Temp(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)


class ResolveTests(Temp):
    def setUp(self):
        super().setUp()
        self.repo = self.root / "repo"
        (self.repo / "dashboard").mkdir(parents=True)
        self.new, self.old = self.repo / "projects", self.repo / "dashboard" / "projects"

    def resolve(self, data_dir=None, projects_dir=None):
        return resolve_data_paths(data_dir, projects_dir, repo_dir=str(self.repo))

    def test_default_is_the_repo_top_level_without_creating_it(self):
        data, projects, note = self.resolve()
        self.assertEqual((data, projects, note), (str(self.repo / "dashboard"), str(self.new), None))
        self.assertFalse(self.new.exists())

    def test_old_place_alone_keeps_working_and_says_how_to_move_it(self):
        add_project(self.old)
        data, projects, note = self.resolve()
        self.assertEqual((data, projects), (str(self.repo / "dashboard"), str(self.old)))
        self.assertIn(f"mv {self.old} {self.new}", note)
        self.assertEqual(note.count("\n"), 0)

    def test_an_empty_old_folder_is_not_worth_falling_back_to(self):
        self.old.mkdir()
        self.assertEqual(self.resolve()[1:], (str(self.new), None))

    def test_an_empty_new_folder_does_not_hide_the_old_projects(self):
        add_project(self.old)
        self.new.mkdir()
        (self.new / "scratch" / "files").mkdir(parents=True)  # a folder with no project.json
        _, projects, note = self.resolve()
        self.assertEqual(projects, str(self.old))
        self.assertIn(f"move each project folder from {self.old} into {self.new}", note)
        self.assertNotIn("mv ", note)

    def test_new_place_wins_when_both_hold_projects(self):
        add_project(self.old); add_project(self.new, "other")
        self.assertEqual(self.resolve()[1:], (str(self.new), None))

    def test_explicit_data_dir_keeps_projects_under_it(self):
        add_project(self.old)
        data = self.root / "host"
        self.assertEqual(self.resolve(data_dir=str(data)), (str(data), str(data / "projects"), None))

    def test_explicit_projects_dir_wins(self):
        add_project(self.old)
        where = self.root / "mine"
        self.assertEqual(self.resolve(projects_dir=str(where)),
                         (str(self.repo / "dashboard"), str(where), None))
        data = self.root / "host"
        self.assertEqual(self.resolve(str(data), str(where)), (str(data), str(where), None))

    def test_parse_args_applies_it(self):
        where, data = self.root / "mine", self.root / "host"
        with mock.patch.object(sys, "argv", ["server.py", "--data-dir", str(data),
                                             "--projects-dir", str(where)]):
            options = server.parse_args()
        self.assertEqual((options.data_dir, options.projects_dir, options.projects_note),
                         (str(data), str(where), None))
        with mock.patch.object(sys, "argv", ["server.py", "--data-dir", str(data)]):
            self.assertEqual(server.parse_args().projects_dir, str(data / "projects"))
        with mock.patch.object(sys, "argv", ["server.py"]):
            options = server.parse_args()
        self.assertEqual(options.data_dir, str(Path(server.REPO_DIR) / "dashboard"))
        self.assertIn(Path(options.projects_dir),
                      (Path(server.REPO_DIR) / "projects", Path(server.REPO_DIR) / "dashboard" / "projects"))


class MigrateToolTests(Temp):
    def run_main(self, *argv, resolved=None):
        with mock.patch.object(sys, "argv", ["migrate_project.py", *argv]), \
                mock.patch.object(migrate_project, "resolve_data_paths",
                                  side_effect=resolved or resolve_data_paths):
            migrate_project.main()

    def test_default_data_dir_finds_projects_where_the_dashboard_does(self):
        data, projects = self.root / "dashboard", self.root / "top" / "projects"
        add_project(projects, "Choir")
        (data).mkdir()
        (data / "current-project").write_text("Choir\n")
        show = self.root / "Opening.json"
        show.write_text(json.dumps({"schema": 1, "items": []}))
        self.run_main("--show", str(show),
                      resolved=lambda *_: (str(data), str(projects), None))
        self.assertTrue((projects / "Choir" / "shows" / "Show.json").is_file())
        self.assertFalse((data / "projects").exists())

    def test_explicit_data_dir_keeps_projects_under_it(self):
        data = self.root / "host"
        add_project(data / "projects", "Choir")
        (data / "current-project").write_text("Choir\n")
        show = self.root / "Opening.json"
        show.write_text(json.dumps({"schema": 1, "items": []}))
        self.run_main("--show", str(show), "--data-dir", str(data))
        self.assertTrue((data / "projects" / "Choir" / "shows" / "Show.json").is_file())

    def test_migrate_creates_the_project_in_the_given_projects_dir(self):
        source = self.root / "installation.json"
        source.write_text(json.dumps({"schema": 1, "name": "Choir", "seats": {}}))
        data, projects = self.root / "host", self.root / "top" / "projects"
        migrate_project.migrate(source, data, projects_dir=projects)
        self.assertTrue((projects / "Choir" / "project.json").is_file())
        self.assertTrue((data / "devices.json").is_file())
        self.assertFalse((data / "projects").exists())


class SeparateProjectsDirTests(Temp):
    def setUp(self):
        super().setUp()
        self.data, self.projects = self.root / "host", self.root / "top" / "projects"
        self.data.mkdir()
        self.state = InstallationState(self.data, projects_dir=self.projects)
        self.state.save()

    def test_project_files_go_to_the_projects_dir_and_host_files_stay(self):
        self.assertEqual(Path(self.state.path), self.projects / "default" / "project.json")
        self.assertTrue((self.projects / "default" / "project.json").is_file())
        self.assertFalse((self.data / "projects").exists())
        self.assertEqual(Path(self.state.current_path), self.data / "current-project")
        self.assertEqual(Path(self.state.registry_path), self.data / "devices.json")

    def test_create_list_and_rename_with_a_files_folder_present(self):
        files = self.projects / "default" / "files"
        (files / "qtable").mkdir(parents=True)
        (files / "qtable" / "session.json").write_text("{}")
        (files / "project.json").write_text("not a project")  # a stray name inside files/
        created = self.state.create_project("Plants")
        self.assertEqual(Path(created.path), self.projects / "Plants" / "project.json")
        (self.projects / "Plants" / "files").mkdir()
        self.assertEqual(self.state.list_projects(), ["Plants", "default"])
        self.state.rename_project("Choir")
        self.assertEqual(self.state.list_projects(), ["Choir", "Plants"])
        self.assertEqual((self.projects / "Choir" / "files" / "qtable" / "session.json").read_text(), "{}")
        self.assertFalse((self.projects / "default").exists())
        self.assertEqual(Path(self.state.current_path).read_text(), "Choir\n")
        self.assertEqual(self.state.prepare_project("Plants").projects_dir, str(self.projects))

    def test_a_folder_with_only_files_is_not_a_project(self):
        (self.projects / "scratch" / "files").mkdir(parents=True)
        self.assertEqual(self.state.list_projects(), ["default"])

    def test_default_keeps_projects_beside_the_host_files(self):
        state = InstallationState(self.data)
        self.assertEqual(state.projects_dir, str(self.data / "projects"))


class DashboardProjectsDirTests(Temp):
    def test_dashboard_passes_projects_dir_to_its_state(self):
        data, projects = self.root / "host", self.root / "projects"
        args = SimpleNamespace(data_dir=str(data), projects_dir=str(projects), devices_file=None,
            listen_port=0, send_port=0, osc_target="127.0.0.1", public_url="http://localhost",
            patches_dir=str(self.root / "patches"), assets_dir=str(self.root / "assets"))
        dash = Dashboard(args)
        dash.state.save()
        self.assertTrue((projects / "default" / "project.json").is_file())
        new = dash.state.create_project("Plants")
        self.assertEqual(Path(new.path), projects / "Plants" / "project.json")
        self.assertEqual(json.loads(Path(new.path).read_text())["seats"], {})
        self.assertFalse((data / "projects").exists())


if __name__ == "__main__":
    unittest.main()
