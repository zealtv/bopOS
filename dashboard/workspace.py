"""Where the dashboard host's folders live: the workspace and its resolver.

A workspace is one folder holding `projects/`, `patches/`, `assets/` and a
`host/` folder for this host's own files (device names, performance mode,
current project, saved Wi-Fi passphrases), plus a `pd` link to the checkout's
`pd/` folder so that patches' `../../pd` declares find the framework. The
default workspace is `workspace/` inside the checkout, which git ignores.

For each folder the first of these that applies wins:

1. its own flag (`--projects-dir`, `--patches-dir`, `--assets-dir`,
   `--data-dir`; `--data-dir` covers projects too when given alone),
2. `--workspace DIR`,
3. the folder chosen in Settings, kept in `bopos.host.json` at the checkout root,
4. `<checkout>/workspace/`.

Standard library only, so the tools can import it without the server.
"""
import datetime
import errno
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading

REPO_DIR = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
HOST_SETTINGS_NAME = "bopos.host.json"
# Points the default host settings file elsewhere; the test runner sets it so
# that no test reads or writes the checkout's own file.
HOST_SETTINGS_ENV = "BOPOS_HOST_SETTINGS"
# Points the checkout's default workspace elsewhere, for the same reason: the
# test runner sets it so that no test makes or reads <checkout>/workspace/.
DEFAULT_WORKSPACE_ENV = "BOPOS_DEFAULT_WORKSPACE"
WORKSPACE_NAME = "workspace"
PD_LINK = "pd"
FOLDERS = ("projects", "patches", "assets", "host")
# The tracked demos: copied into a workspace when absent, never counted as
# the user's own patches in the old layout.
DEMOS = ("demo-pd", "demo-sc")
# Host files the old layout kept in dashboard/.
OLD_HOST_FILES = ("devices.json", "performance.json", "current-project", "state")
# Both host-settings writers read, change and rewrite the whole file; one
# lock keeps a write of the workspace and of another setting from losing
# each other's change.
HOST_SETTINGS_LOCK = threading.Lock()
FLAGS = {"projects": "--projects-dir", "patches": "--patches-dir",
         "assets": "--assets-dir", "host": "--data-dir"}


class WorkspaceError(Exception):
    """The chosen workspace can't be used; the message says what to do."""


def has_project(folder):
    """True when `folder` holds at least one project (a subfolder with project.json)."""
    try:
        return any(os.path.isfile(os.path.join(folder, name, "project.json"))
                   for name in os.listdir(folder))
    except OSError:
        return False


def default_host_settings(repo_dir=REPO_DIR):
    return os.environ.get(HOST_SETTINGS_ENV) or os.path.join(repo_dir, HOST_SETTINGS_NAME)


def default_workspace(repo_dir=REPO_DIR):
    """The workspace used when none is chosen: `<checkout>/workspace`. The
    environment override applies only to this checkout, never to a fixture."""
    override = os.environ.get(DEFAULT_WORKSPACE_ENV)
    if override and os.path.realpath(repo_dir) == os.path.realpath(REPO_DIR):
        return os.path.abspath(override)
    return os.path.join(repo_dir, WORKSPACE_NAME)


def read_host_settings(path):
    """The host settings document, {} when the file doesn't exist."""
    try:
        with open(path, encoding="utf-8") as source:
            document = json.load(source)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise WorkspaceError(f"Can't read the host settings in {path}: {error}. "
                             f"Fix or remove that file and start again.") from error
    workspace = document.get("workspace") if isinstance(document, dict) else None
    if not isinstance(document, dict) or not (
            workspace is None or (isinstance(workspace, str) and os.path.isabs(workspace))):
        raise WorkspaceError(f"The host settings in {path} don't name a workspace as an absolute "
                             f"path. Fix or remove that file and start again.")
    return document


def write_host_settings(path, workspace, today=None):
    """Save `workspace` (an absolute path, or None for the checkout) in the host
    settings file, keeping its other keys. Atomic: a reader sees the old file or
    the new one."""
    if workspace is not None and not os.path.isabs(workspace):
        raise ValueError("The workspace must be an absolute path.")
    with HOST_SETTINGS_LOCK:
        document = read_host_settings(path)
        if workspace is None:
            document.pop("workspace", None)
            document.pop("chosen", None)
        else:
            document["workspace"] = workspace
            document["chosen"] = (today or datetime.date.today()).isoformat()
        return save_host_settings(path, document)


def write_host_setting(path, key, value):
    """Save one other host-level setting (`key` is never `workspace` or
    `chosen`) in the host settings file, keeping its other keys."""
    if key in ("workspace", "chosen"):
        raise ValueError("Use write_host_settings for the workspace.")
    with HOST_SETTINGS_LOCK:
        document = read_host_settings(path)
        document[key] = value
        return save_host_settings(path, document)


def save_host_settings(path, document):
    """Write the whole host settings document. Atomic: a reader sees the old
    file or the new one."""
    directory = os.path.dirname(os.path.abspath(path))
    handle, temp = tempfile.mkstemp(prefix=".bopos.host.", suffix=".json", dir=directory)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as target:
            json.dump(document, target, indent=2)
            target.write("\n")
        os.replace(temp, path)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise
    return document


def usable(folder):
    return os.path.isdir(folder) and os.access(folder, os.R_OK | os.X_OK)


class WorkspacePaths:
    """The resolved folders and where each came from.

    `workspace` is the workspace folder in use, or None when every folder
    comes from its own flag; its `source` is "flag" (--workspace), "settings"
    (bopos.host.json), "default" (`<checkout>/workspace`) or "old-layout"
    (an install that hasn't moved its files into the workspace yet: the
    checkout's own folders, with host files in `dashboard/`).
    `flags[folder]` names the flag that set that folder, or None."""

    def __init__(self, *, repo_dir, host_settings, workspace, source, chosen,
                 data_dir, projects_dir, patches_dir, assets_dir, flags, note, leftover=None):
        self.repo_dir = repo_dir
        self.host_settings = host_settings
        self.workspace = workspace
        self.source = source
        self.chosen = chosen
        self.data_dir = data_dir
        self.projects_dir = projects_dir
        self.patches_dir = patches_dir
        self.assets_dir = assets_dir
        self.flags = flags
        self.note = note
        # Start-up's warning when the default workspace is in use while files
        # remain in the old places, with the lines that move them; else None.
        self.leftover = leftover

    @property
    def root(self):
        """The workspace folder, the checkout when no workspace is in use."""
        return self.workspace or self.repo_dir

    def folder(self, name):
        return {"projects": self.projects_dir, "patches": self.patches_dir,
                "assets": self.assets_dir, "host": self.data_dir}[name]


def checkout_message(workspace, source, host_settings):
    where = ("given with --workspace" if source == "flag"
             else f"chosen in Settings and saved in {host_settings}")
    return (f"The workspace folder {workspace}, {where}, is the bopOS folder itself. Use its "
            f"workspace/ folder (the default) or a folder outside it.")


def missing_message(workspace, source, host_settings):
    if source == "flag":
        return (f"The workspace folder {workspace}, given with --workspace, is missing or "
                f"can't be read. Check the path, or plug in the drive it is on.")
    return (f"The workspace folder {workspace} is missing or can't be read. It was chosen in "
            f"Settings and is saved in {host_settings}. If it is on a drive, plug the drive in "
            f"and start the dashboard again; or start with ./run.sh --workspace <folder> to use "
            f"another folder for this run.")


def resolve(*, data_dir=None, projects_dir=None, patches_dir=None, assets_dir=None,
            workspace=None, host_settings=None, repo_dir=REPO_DIR, need=FOLDERS):
    """Settle every folder -> WorkspacePaths. Creates nothing.

    `need` names the folders the caller uses: the chosen workspace is checked,
    and the host settings read, only when one of them comes from it. A chosen
    workspace that is missing or unreadable raises WorkspaceError rather than
    falling back to the checkout or creating it."""
    host_settings = host_settings or default_host_settings(repo_dir)
    given = {"projects": projects_dir or data_dir, "patches": patches_dir,
             "assets": assets_dir, "host": data_dir}
    chosen, source, when = None, "default", None
    if workspace:
        chosen, source = os.path.abspath(workspace), "flag"
    elif any(not given[name] for name in need):
        document = read_host_settings(host_settings)
        if document.get("workspace"):
            chosen, source = document["workspace"], "settings"
            when = document.get("chosen") if isinstance(document.get("chosen"), str) else None
    if chosen and any(not given[name] for name in need):
        if not usable(chosen):
            raise WorkspaceError(missing_message(chosen, source, host_settings))
        if os.path.realpath(chosen) == os.path.realpath(repo_dir):
            raise WorkspaceError(checkout_message(chosen, source, host_settings))

    note = leftover = None
    old = None
    if not chosen and any(not given[name] for name in need):
        chosen = default_workspace(repo_dir)
        if chosen == os.path.join(repo_dir, WORKSPACE_NAME):
            found = old_layout(repo_dir)
            if found and not os.path.lexists(chosen):
                old, chosen, source = found, None, "old-layout"
            elif found:
                # A move that stopped part way: this run uses the workspace and
                # can't see what is still in the old places, so say so.
                leftover = leftover_note(repo_dir, chosen, found)
    if old:
        base = {"host": os.path.join(repo_dir, "dashboard"),
                "patches": os.path.join(repo_dir, "patches"),
                "assets": os.path.join(repo_dir, "assets"), "projects": old["projects_dir"]}
        note = transition_note(repo_dir, os.path.join(repo_dir, WORKSPACE_NAME), old)
    else:
        base = {name: os.path.join(chosen or repo_dir, name) for name in FOLDERS}

    flags = {name: None for name in FOLDERS}
    if projects_dir:
        projects, flags["projects"] = os.path.abspath(projects_dir), "--projects-dir"
    elif data_dir:
        projects, flags["projects"] = os.path.join(os.path.abspath(data_dir), "projects"), "--data-dir"
    else:
        projects = base["projects"]
    for name, value in (("patches", patches_dir), ("assets", assets_dir), ("host", data_dir)):
        if value:
            flags[name] = FLAGS[name]
    return WorkspacePaths(
        repo_dir=repo_dir, host_settings=host_settings, workspace=chosen, source=source,
        chosen=when, data_dir=data_dir or base["host"], projects_dir=projects,
        patches_dir=patches_dir or base["patches"], assets_dir=assets_dir or base["assets"],
        flags=flags, note=note, leftover=leftover)


def old_layout(repo_dir):
    """The user's files still where the checkout kept them before the workspace, or
    None when there are none: projects in `projects/` (or the older
    `dashboard/projects/`), patches in `patches/` other than the demos, asset
    slots in `assets/`, host files in `dashboard/`."""
    new = os.path.join(repo_dir, "projects")
    older = os.path.join(repo_dir, "dashboard", "projects")
    projects = new if has_project(new) else older if has_project(older) else None
    entries = []
    if projects:
        entries = sorted(name for name in os.listdir(projects) if not name.startswith("."))
    patches = [name for name in visible_folders(os.path.join(repo_dir, "patches"))
               if name not in DEMOS]
    assets = visible_folders(os.path.join(repo_dir, "assets"))
    host = [name for name in OLD_HOST_FILES
            if os.path.lexists(os.path.join(repo_dir, "dashboard", name))]
    if not (projects or patches or assets or "devices.json" in host):
        return None
    return {"projects": projects, "projects_dir": projects or new, "project_entries": entries,
            "patches": patches, "assets": assets, "host": host}


def move_lines(repo_dir, target, old):
    """The shell lines that move the old layout's files into `target`, joined
    with && so that one failure stops the rest. Each item moves into a folder
    that the first line makes, so a rerun never nests a folder in itself."""
    q = shlex.quote
    lines = ["mkdir -p " + " ".join(q(os.path.join(target, name))
                                    for name in ("projects", "patches", "assets", "host"))]
    for name in old["project_entries"]:
        lines.append(f"mv {q(os.path.join(old['projects'], name))} "
                     f"{q(os.path.join(target, 'projects'))}/")
    for name in old["patches"]:
        lines.append(f"mv {q(os.path.join(repo_dir, 'patches', name))} "
                     f"{q(os.path.join(target, 'patches'))}/")
    for name in old["assets"]:
        lines.append(f"mv {q(os.path.join(repo_dir, 'assets', name))} "
                     f"{q(os.path.join(target, 'assets'))}/")
    for name in old["host"]:
        lines.append(f"mv {q(os.path.join(repo_dir, 'dashboard', name))} "
                     f"{q(os.path.join(target, 'host'))}/")
    return " &&\n".join("  " + line for line in lines)


def transition_note(repo_dir, target, old):
    """What start-up prints for an install in the old layout: the commands that
    move its files into the workspace. Nothing moves by itself."""
    return ("Using the old layout: your projects, patches, assets and host files are still in "
            f"{repo_dir}. To move them into the workspace, stop the dashboard, run these "
            "lines, then start it again:\n" + move_lines(repo_dir, target, old))


def leftover_note(repo_dir, target, old):
    """Start-up's warning when the workspace exists but files remain in the
    old places, which this run doesn't see."""
    return (f"Some of your files are still in the old places in {repo_dir}, and this run "
            f"doesn't see them: it uses the workspace {target}. To move them in, stop the "
            "dashboard, run these lines, then start it again:\n"
            + move_lines(repo_dir, target, old))


def relative_name(path, root):
    """`path` as Settings shows it: relative with a trailing slash inside `root`,
    else in full."""
    path, root = os.path.abspath(path), os.path.abspath(root)
    if path.startswith(root + os.sep):
        return os.path.relpath(path, root) + "/"
    return path


def describe_pd_link(paths, report=None):
    """The pd link row in Settings: {"state", "target"}, or None when no
    workspace is in use. `report` is ensure_pd_link's answer at start, which
    alone can say that the drive refused the link."""
    if not paths.workspace:
        return None
    state = pd_link_state(paths.workspace, paths.repo_dir)
    if state == "missing" and report and report.get("state") == "unsupported":
        state = "unsupported"
    try:
        target = os.readlink(os.path.join(paths.workspace, PD_LINK))
    except OSError:
        target = None
    return {"state": state, "target": target}


LOOPBACK = {"127.0.0.1", "::1", "localhost"}


def opener():
    """The command that shows a folder in the host's file browser (Finder on
    macOS), or None when this host has none."""
    if sys.platform == "darwin":
        return "open"
    if sys.platform.startswith("linux") and shutil.which("xdg-open"):
        return "xdg-open"
    return None


def open_folder(folder, client_host):
    """Show `folder` in the host's file browser. Only a page on the host itself
    may ask: the window opens on the host's screen, not the asking device's."""
    if client_host not in LOOPBACK:
        raise WorkspaceError("Open in Finder works only from a browser on this computer.")
    command = opener()
    if not command:
        raise WorkspaceError("This computer has no file browser the dashboard can open.")
    if not os.path.isdir(folder):
        raise WorkspaceError(f"{folder} isn't there.")
    subprocess.Popen([command, folder], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)


def describe(paths, pd_link_report=None):
    """The workspace as the Settings tab shows it: no counts, which cost a walk."""
    return {
        "pd_link": describe_pd_link(paths, pd_link_report),
        "location": paths.root,
        "source": paths.source,
        "chosen": paths.chosen,
        "checkout": paths.repo_dir,
        "can_open": opener() is not None,
        "folders": {name: {"path": paths.folder(name),
                           "shown": relative_name(paths.folder(name), paths.root),
                           "flag": paths.flags[name]}
                    for name in FOLDERS},
    }


def folder_bytes(folder):
    """Total size of the regular files under `folder`, links not followed."""
    total = 0
    for directory, folders, files in os.walk(folder):
        for name in files:
            try:
                info = os.lstat(os.path.join(directory, name))
            except OSError:
                continue
            if not os.path.islink(os.path.join(directory, name)):
                total += info.st_size
    return total


def visible_folders(folder):
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    return sorted(name for name in names if not name.startswith(".")
                  and not os.path.islink(os.path.join(folder, name))
                  and os.path.isdir(os.path.join(folder, name)))


def count_items(name, folder):
    """How many projects, patches or asset slots `folder` holds."""
    if name == "projects":
        return sum(1 for item in visible_folders(folder)
                   if os.path.isfile(os.path.join(folder, item, "project.json")))
    return len(visible_folders(folder))


def summary(paths):
    """Counts and sizes of the four folders; walks them, so run it off the loop."""
    result = {}
    for name in FOLDERS:
        folder = paths.folder(name)
        exists = os.path.isdir(folder)
        result[name] = {"exists": exists,
                        "count": count_items(name, folder) if exists and name != "host" else None,
                        "bytes": folder_bytes(folder) if exists and name != "host" else None}
    return result


def pd_link_target(workspace, repo_dir=REPO_DIR):
    """What `<workspace>/pd` should point at: `../pd` for the checkout's own
    `workspace/` folder, else the checkout's `pd/` in full. Judged on real
    paths, because Pd's `..` follows the real folder, not a link to it."""
    real_repo = os.path.realpath(repo_dir)
    if os.path.realpath(workspace) == os.path.join(real_repo, WORKSPACE_NAME):
        return os.path.join(os.pardir, PD_LINK)
    return os.path.join(real_repo, PD_LINK)


def pd_link_state(workspace, repo_dir=REPO_DIR):
    """The `pd` link as Settings shows it: "linked" (to this checkout's pd/),
    "missing" (absent or dangling), "elsewhere" (a link to another folder) or
    "blocked" (a real file or folder named pd)."""
    link = os.path.join(workspace, PD_LINK)
    if not os.path.islink(link):
        return "blocked" if os.path.lexists(link) else "missing"
    if not os.path.exists(link):
        return "missing"
    if os.path.realpath(link) == os.path.realpath(os.path.join(repo_dir, PD_LINK)):
        return "linked"
    return "elsewhere"


def ensure_pd_link(workspace, repo_dir=REPO_DIR):
    """Make `<workspace>/pd` point at this checkout's pd/ folder.

    Repairs a link that dangles or points elsewhere; never touches a real file
    or folder named pd; reports rather than raises when the volume refuses
    links. Returns {"state": made|kept|repaired|blocked|unsupported,
    "target": ..., "message": text or None}."""
    link = os.path.join(workspace, PD_LINK)
    target = pd_link_target(workspace, repo_dir)
    if os.path.islink(link):
        current = os.readlink(link)
        if current == target:
            return {"state": "kept", "target": target, "message": None}
        state = "repaired"
        message = f"Repaired the pd link in {workspace}: it pointed at {current}, now {target}."
    elif os.path.lexists(link):
        return {"state": "blocked", "target": target,
                "message": (f"{link} is a real file or folder, not a link, so it was left alone. "
                            f"Patches in this workspace may not find the bopOS framework; "
                            f"move it aside and start the dashboard again to make the link.")}
    else:
        state, message = "made", None
    temp = os.path.join(workspace, f".{PD_LINK}.{os.getpid()}.tmp")
    try:
        if os.path.lexists(temp):
            os.unlink(temp)
        os.symlink(target, temp)
        os.replace(temp, link)
    except OSError as error:
        try:
            if os.path.lexists(temp):
                os.unlink(temp)
        except OSError:
            pass
        refused = error.errno in (errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EACCES,
                                  errno.EROFS)
        reason = ("the drive it is on doesn't allow links" if refused else str(error))
        return {"state": "unsupported", "target": target,
                "message": (f"Couldn't make the pd link in {workspace}: {reason}. The dashboard's "
                            f"editor and Simulation still find the framework, but a patch opened "
                            f"by hand in Pd won't.")}
    return {"state": state, "target": target, "message": message}


def seed_demos(patches_dir, repo_dir=REPO_DIR):
    """Copy each tracked demo into `patches_dir` when it has none by that name.
    Returns the names copied. The checkout's copies stay the source."""
    seeded = []
    for name in DEMOS:
        source = os.path.join(repo_dir, "patches", name)
        target = os.path.join(patches_dir, name)
        if os.path.isdir(source) and not os.path.lexists(target):
            shutil.copytree(source, target, symlinks=True)
            seeded.append(name)
    return seeded


def prepare(paths):
    """Make the workspace's folders, copy the demos in when absent, and make
    its pd link. Returns ensure_pd_link's report with "seeded" (the demos
    copied) added, or None when no workspace is in use."""
    if not paths.workspace:
        return None
    os.makedirs(paths.workspace, exist_ok=True)
    for name in FOLDERS:
        if not paths.flags[name]:
            os.makedirs(paths.folder(name), exist_ok=True)
    seeded = [] if paths.flags["patches"] else seed_demos(paths.patches_dir, paths.repo_dir)
    report = ensure_pd_link(paths.workspace, paths.repo_dir)
    report["seeded"] = seeded
    return report


def install_report(host_settings=None, repo_dir=REPO_DIR):
    """What `install-dashboard.sh` shows for the workspace step: (exit status,
    lines). It calls the same `resolve` and `prepare` the dashboard runs at
    start-up, so the folders, the demos and the pd link match. An install in
    the old layout gets the move note and nothing is made beside its files; a
    chosen workspace that can't be used is reported, and nothing is made."""
    try:
        paths = resolve(host_settings=host_settings, repo_dir=repo_dir)
    except WorkspaceError as error:
        return 1, [str(error)]
    if not paths.workspace:
        return 0, [paths.note,
                   "No workspace was made: your files are still in the old places. "
                   "Once you have moved them, run this again (or start the dashboard) "
                   "and it makes the workspace."]
    report = prepare(paths)
    lines = []
    if paths.source == "settings":
        lines.append(f"Using the workspace chosen in Settings, saved in {paths.host_settings}.")
    if report["seeded"]:
        lines.append("Copied into patches/: " + ", ".join(report["seeded"]) + ".")
    if report["message"]:
        lines.append(report["message"])
    if paths.leftover:
        lines.append(paths.leftover)
    lines.append(f"Your workspace is {paths.workspace}")
    lines.append("It holds your projects, patches, assets and this host's own files. "
                 "Settings -> Workspace -> Open in Finder opens it.")
    return 0, lines


def main(argv=None):
    """`python dashboard/workspace.py prepare`: make the default workspace, or
    say why not. Used by install-dashboard.sh."""
    argv = sys.argv[1:] if argv is None else argv
    if argv != ["prepare"]:
        print("usage: workspace.py prepare", file=sys.stderr)
        return 2
    status, lines = install_report()
    print("\n".join(lines))
    return status


if __name__ == "__main__":
    sys.exit(main())
