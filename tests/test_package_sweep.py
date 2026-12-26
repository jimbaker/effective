"""The package gate: what a tree could install without review, read from its files alone."""

import json
import subprocess
import venv
from pathlib import Path

import pytest

from effective.sweeps import packages

PROJECT = """
[project]
name = "app"
version = "1"
requires-python = ">=3.14"
dependencies = ["iniconfig>=2"]

[project.optional-dependencies]
extra = []

[dependency-groups]
dev = []

[tool.uv]
exclude-newer = "7 days ago"
constraint-dependencies = ["litellm<0"]
"""

LOCK = """
version = 1
revision = 3
requires-python = ">=3.14"

[options]
exclude-newer = "0001-01-01T00:00:00Z"
exclude-newer-span = "-P7D"

[manifest]
constraints = [{ name = "litellm", specifier = "<0" }]

[[package]]
name = "app"
version = "1"
source = { virtual = "." }
dependencies = [
    { name = "iniconfig" },
]

[package.metadata]
requires-dist = [{ name = "iniconfig", specifier = ">=2" }]
provides-extras = ["extra"]

[package.metadata.requires-dev]
dev = []

[[package]]
name = "iniconfig"
version = "2.3.1"
source = { registry = "https://pypi.org/simple" }
sdist = { url = "FILES/01/iniconfig-2.3.1.tar.gz", hash = "sha256:SDIST", UPLOADED }
wheels = [
    { url = "FILES/56/iniconfig-2.3.1-py3-none-any.whl", hash = "sha256:WHEEL", UPLOADED },
]
"""
for word, spelled in {
    "FILES": "https://files.pythonhosted.org/packages",
    "SDIST": "a" * 64,
    "WHEEL": "b" * 64,
    "UPLOADED": 'size = 7552, upload-time = "2026-10-06T22:48:36.959Z"',
}.items():
    LOCK = LOCK.replace(word, spelled)

NPM_LOCK = """
{"lockfileVersion": 3, "packages": {
  "": {"name": "tools"},
  "node_modules/elkjs": {
    "resolved": "https://registry.npmjs.org/elkjs/-/elkjs-0.10.0.tgz",
    "integrity": "sha512-HASH=="
  }
}}
""".replace("HASH", "c" * 86)

HASHED = "pluggy==1.7.0 --hash=sha256:" + "d" * 64


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    root = tmp_path / "tree"
    root.mkdir()
    subprocess.run(("git", "init", "-q"), cwd=root, check=True)
    (root / "pyproject.toml").write_text(PROJECT)
    (root / "uv.lock").write_text(LOCK)
    (root / ".gitignore").write_text(".venv\n")
    (root / "package.json").write_text("{}")
    (root / "package-lock.json").write_text(NPM_LOCK)
    (root / "requirements.txt").write_text(HASHED)
    return root


def _found(tree: Path) -> list[tuple[str, str]]:
    return [(one.where, one.what) for one in packages.findings(tree)]


def _installs(tree: Path, name: str, version: str) -> None:
    """Puts a package's record in the tree's `.venv`."""
    if not (tree / ".venv").exists():
        venv.create(tree / ".venv", symlinks=True)
    [site] = tree.glob(".venv/lib/python*/site-packages")
    info = site / f"{name}-{version}.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(f"Name: {name}\nVersion: {version}\n")


def test_a_reviewed_tree_passes(tree: Path):
    _installs(tree, "iniconfig", "2.3.1")
    assert _found(tree) == []


ALTERED = {
    "no hold": ("pyproject.toml", '"7 days ago"', '""', "exclude-newer"),
    "a hold of six days": ("pyproject.toml", "7 days", "6 days", "exclude-newer"),
    "a hold until a date": ("pyproject.toml", "7 days ago", "2026-01-01", "exclude-newer"),
    "one package let in sooner": (
        "pyproject.toml",
        "constraint-",
        "exclude-newer-package = { ty = false }\nconstraint-",
        "ty",
    ),
    "another index": (
        "pyproject.toml",
        "constraint-",
        'index = [{ url = "https://pypi.org/simple", exclude-newer = false }]\nconstraint-',
        "index",
    ),
    "a source archive preferred": (
        "pyproject.toml",
        "constraint-",
        'no-binary-package = ["iniconfig"]\nconstraint-',
        "no-binary-package",
    ),
    "another index for uv pip": (
        "pyproject.toml",
        "[tool.uv]",
        '[tool.uv.pip]\nindex-url = "https://example.org/simple"\n[tool.uv]',
        "index-url",
    ),
    "a shorter hold for uv pip": (
        "pyproject.toml",
        "[tool.uv]",
        '[tool.uv.pip]\nexclude-newer = "1 day ago"\n[tool.uv]',
        "exclude-newer",
    ),
    "a shorter hold for one package of uv pip": (
        "pyproject.toml",
        "[tool.uv]",
        '[tool.uv.pip]\nexclude-newer-package = { iniconfig = "1 day ago" }\n[tool.uv]',
        "iniconfig",
    ),
    "a refused extra that a group's name hides": (
        "pyproject.toml",
        "extra = []",
        'dev = ["litellm"]',
        "litellm",
    ),
    "a refused build backend": (
        "pyproject.toml",
        "[tool.uv]",
        '[build-system]\nrequires = ["litellm"]\n[tool.uv]',
        "litellm",
    ),
    "a refused development dependency": (
        "pyproject.toml",
        "constraint-",
        'dev-dependencies = ["litellm"]\nconstraint-',
        "litellm",
    ),
    "no constraint": ("pyproject.toml", "litellm<0", "", "litellm"),
    "a refused dependency": ("pyproject.toml", "iniconfig>=2", "LiteLLM", "LiteLLM"),
    "a refused extra": ("pyproject.toml", "extra = []", 'extra = ["litellm"]', "litellm"),
    "a refused group": ("pyproject.toml", "dev = []", 'dev = ["litellm"]', "litellm"),
    "another version asked for": ("pyproject.toml", ">=2", ">=2.1", "uv lock --check"),
    "another extra asked for": (
        "pyproject.toml",
        "extra = []",
        'extra = ["blue"]',
        "uv lock --check",
    ),
    "a source asked for": (
        "pyproject.toml",
        "[tool.uv]",
        '[tool.uv.sources]\niniconfig = { url = "https://example.org/i.whl" }\n[tool.uv]',
        "uv lock --check",
    ),
    "a lock with no hold": ("uv.lock", "-P7D", "-P1D", "exclude-newer"),
    "a refused release": ("uv.lock", '"iniconfig"', '"litellm"', "litellm"),
    "a git source": (
        "uv.lock",
        'registry = "https://pypi.org/simple"',
        'git = "https://github.com/x/y"',
        "iniconfig",
    ),
    "a package beside the tree": ("uv.lock", 'virtual = "."', 'editable = "../blue"', "app"),
    "another registry": ("uv.lock", "pypi.org", "example.org", "iniconfig"),
    "a wheel from elsewhere": (
        "uv.lock",
        "https://files.pythonhosted.org/packages/56",
        "https://example.org/packages/56",
        "iniconfig",
    ),
    "a wheel with half a hash": ("uv.lock", "b" * 64, "b" * 32, "iniconfig"),
    "a source archive with no hash": ("uv.lock", "sha256:" + "a" * 64, "", "iniconfig"),
    "no wheel": ("uv.lock", "wheels = ", "none = ", "iniconfig"),
    "npm from elsewhere": ("package-lock.json", "registry.npmjs.org", "example.org", "elkjs"),
    "npm with half a hash": ("package-lock.json", "c" * 86, "c" * 40, "elkjs"),
    "a refused npm package": (
        "package-lock.json",
        "node_modules/elkjs",
        "x/node_modules/litellm",
        "litellm",
    ),
    "a refused npm package under an alias": (
        "package-lock.json",
        '"resolved"',
        '"name": "litellm", "resolved"',
        "litellm",
    ),
    "a linked npm package": ("package-lock.json", '"resolved"', '"link": true, "from"', "elkjs"),
    "an old npm lock": ("package-lock.json", ": 3", ": 1", "lockfileVersion"),
    "a requirement with no hash": ("requirements.txt", HASHED, "pluggy==1.7.0", "pluggy==1.7.0"),
    "a requirement in a range": ("requirements.txt", "==", ">=", HASHED.replace("==", ">=")),
    "a refused requirement": (
        "requirements.txt",
        "pluggy",
        "litellm",
        HASHED.replace("pluggy", "litellm"),
    ),
}


@pytest.mark.parametrize(("file", "old", "new", "what"), ALTERED.values(), ids=[*ALTERED])
def test_a_file_that_admits_an_unreviewed_package_is_named(
    tree: Path, file: str, old: str, new: str, what: str
):
    before = (tree / file).read_text()
    assert old in before
    (tree / file).write_text(before.replace(old, new))
    assert (
        file.replace("pyproject.toml", "uv.lock") if what == "uv lock --check" else file,
        what,
    ) in _found(tree)


@pytest.mark.parametrize(
    ("name", "text", "what"),
    [
        ("uv.toml", 'exclude-newer = "1 day ago"', "uv.toml"),
        ("web/npm-shrinkwrap.json", "{}", "npm-shrinkwrap.json"),
        ("tool/pyproject.toml", '[dependency-groups]\ndev = ["rich"]\n', "uv.lock"),
        (
            "tool",
            "#!/usr/bin/env -S uv run --script\n# /// script\n# dependencies = ['rich']\n# ///\n",
            "rich",
        ),
        ("package.json", '{"scripts": {"build": "npx cowsay"}}', "npx cowsay"),
        ("web/yarn.lock", "", "yarn.lock"),
        ("web/uv.lock", LOCK.replace('virtual = "."', 'editable = ".."'), "pyproject.toml"),
        ("web/package-lock.json", NPM_LOCK, "package.json"),
        ("package.json", '{"devDependencies": {"litellm": "1"}}', "litellm"),
        ("package.json", '{"dependencies": {"blue": "1"}}', "dependencies"),
        ("demo", "\n# /// script\n# dependencies = ['rich']\n# ///\n", "rich"),
        ("web/package.json", "{}", "package-lock.json"),
        ("tool/pyproject.toml", '[project]\nname = "tool"\n', "uv.lock"),
    ],
)
def test_a_project_with_no_lock_the_gate_reads_is_named(tree: Path, name, text, what):
    (tree / name).parent.mkdir(exist_ok=True)
    (tree / name).write_text(text)
    assert (name, what) in _found(tree)


def test_a_member_of_a_locked_workspace_needs_no_lock_of_its_own(tree: Path):
    lock = LOCK + '\n[[package]]\nname = "blue"\nversion = "1"\nsource = { editable = "blue" }\n'
    (tree / "uv.lock").write_text(lock)
    (tree / "blue").mkdir()
    (tree / "blue/pyproject.toml").write_text('[project]\nname = "blue"\n')
    assert ("blue/pyproject.toml", "uv.lock") not in _found(tree)


@pytest.mark.parametrize("leads", ["", "[not a lock", None], ids=["empty", "unread", "nowhere"])
def test_a_link_out_of_the_tree_is_named_whatever_it_leads_to(tree: Path, tmp_path: Path, leads):
    if leads is not None:
        (tmp_path / "outside").write_text(leads)
    (tree / "web").mkdir()
    (tree / "web/uv.lock").symlink_to(tmp_path / "outside")
    assert _found(tree) == [("web/uv.lock", "a link")]


@pytest.mark.parametrize("outside", ['[tool.effective.lint]\npackage_siblings = [".."]\n', None])
def test_a_tree_whose_own_project_file_lies_outside_it_is_named(tree: Path, outside: str | None):
    if outside is not None:
        (tree.parent / "outside").write_text(outside)
    (tree / "pyproject.toml").unlink()
    (tree / "pyproject.toml").symlink_to("../outside")
    assert ("pyproject.toml", "a link") in _found(tree)


def test_a_lock_that_is_a_link_to_nothing_is_missing(tree: Path):
    (tree / "package-lock.json").unlink()
    (tree / "package-lock.json").symlink_to("nowhere")
    assert _found(tree) == [("package.json", "package-lock.json")]


def test_a_setting_that_changes_nothing_passes(tree: Path):
    off = "no-binary = false\nindex = []\nconstraint-"
    (tree / "pyproject.toml").write_text(PROJECT.replace("constraint-", off))
    assert _found(tree) == []


def test_a_name_is_compared_as_pypi_compares_it(tree: Path):
    _installs(tree, "Typing_Extensions", "1")
    [site] = tree.glob(".venv/lib/python*/site-packages")
    lock = {"package": [{"name": "typing-extensions", "version": "1"}]}
    assert list(packages.environment_findings(lock, site, "venv")) == []


def test_an_environment_behind_its_lock_is_left_to_uv_before_an_install(tree: Path):
    _installs(tree, "iniconfig", "2.3.0")
    assert _found(tree) != []
    assert list(packages.findings(tree, installed=False)) == []


def test_a_windows_environment_is_read(tree: Path):
    info = tree / ".venv/Lib/site-packages/cowsay-1.dist-info"
    _installs(tree, "iniconfig", "2.3.1")
    info.mkdir(parents=True)
    (info / "METADATA").write_text("Name: cowsay\nVersion: 1\n")
    assert _found(tree) == [(".venv/Lib/site-packages", "cowsay")]


def test_every_record_of_a_package_is_read(tree: Path):
    _installs(tree, "iniconfig", "2.3.1")
    _installs(tree, "iniconfig", "1.0")
    assert {what for _, what in _found(tree)} == {"iniconfig"}


def test_a_refused_package_is_named_though_its_lock_holds_it(tree: Path):
    _installs(tree, "litellm", "1")
    [site] = tree.glob(".venv/lib/python*/site-packages")
    lock = {"package": [{"name": "litellm", "version": "1"}]}
    assert [one.what for one in packages.environment_findings(lock, site, "venv")] == ["litellm"]


def test_a_tree_named_as_a_sibling_may_hold_a_local_package(tree: Path):
    (tree / "uv.lock").write_text(LOCK.replace('virtual = "."', 'editable = "../blue"'))
    assert ("uv.lock", "app") in _found(tree)
    allowed = PROJECT + '\n[tool.effective.lint]\npackage_siblings = ["../blue"]\n'
    (tree / "pyproject.toml").write_text(allowed)
    assert ("uv.lock", "app") not in _found(tree)


@pytest.mark.parametrize(
    ("name", "version"),
    [("iniconfig", "2.3.2"), ("cowsay", "1.0"), ("app", "2"), ("litellm", "1")],
)
def test_an_environment_that_left_its_lock_is_named(tree: Path, name: str, version: str):
    _installs(tree, "iniconfig", "2.3.1")
    _installs(tree, name, version)
    assert {what for _, what in _found(tree)} == {name}


REFUSED = [
    "uvx cowsay moo",
    "uvx cowsay@1 moo",
    "uvx --from cowsay moo",
    "uvx --from cowsay==1.0 --with rich moo",
    "uvx --with rich==13.0.0 cowsay",
    "uvx litellm@1.60.0",
    "uv tool --quiet install cowsay",
    "uv tool install ruff==0.17.0 --with rich",
    "uv run -wrich python",
    "uv run python -m pip install rich",
    "uv sync --no-binary-package rich",
    "uv tool run cowsay",
    "uv --quiet tool install cowsay",
    "uv tool upgrade ruff",
    'cd app && uv run --with "litellm==1.60.0" python',
    "uv run --no-sync --with=rich app.py",
    "uv run --project app -w rich app.py",
    "uv sync --index https://example.org/simple",
    "uv add rich",
    "UV_EXCLUDE_NEWER=2099-01-01 uv sync",
    "/usr/bin/npx prettier@3.0.0",
    "pipx run cowsay",
    "pip install rich==13.0.0",
    "python -m pip3 install rich==13.0.0",
    "pip install rich # --require-hashes",
    "uv pip sync requirements.txt",
    "uv pip install rich",
    "pip install --require-hashes -r deps.in",
    "npm install",
    "npm ci",
    "npm ci --ignore-scripts=false",
    "npm --prefix web exec prettier",
    "npm isntall prettier",
    "npm audit fix",
    "npm ci --ignore-scripts --registry=https://example.org",
    'bash -lc "cd app && npx prettier"',
    'echo "at $(uvx cowsay)"',
]

PASSED = [
    "uvx ruff@0.17.0 check litellm",
    "uvx --from ruff==0.17.0 ruff check",
    "uvx $TOOL",
    "uvx --version",
    "uv run pytest --with-coverage -w 4",
    "uv sync --frozen",
    "uv pip install --require-hashes -r requirements.txt",
    "pip --version",
    "npm ci --ignore-scripts --no-audit",
    "npm run build",
    'echo "then run npm ci"',
    "command -v npm >/dev/null 2>&1",
    "uv run --no-project python -i hello.py",
    "uv run npm --version",
    "git add yarn",
]


@pytest.mark.parametrize("line", REFUSED)
def test_a_command_that_installs_outside_a_lock_is_refused(line: str):
    assert list(packages.line_findings(line, "justfile:1"))


@pytest.mark.parametrize("line", PASSED)
def test_a_command_the_lock_or_a_pin_governs_passes(line: str):
    assert list(packages.line_findings(line, "justfile:1")) == []


UNPINNED = "uvx cowsay\n"

READ = {
    "a justfile, past its comments": ("Justfile", "# " + UNPINNED + "moo:\n    @" + UNPINNED, 3),
    "a shell script": ("moo.sh", UNPINNED, 1),
    "a script known by its first line": ("moo", "#!/usr/bin/env bash\n" + UNPINNED, 2),
    "a workflow": (".github/workflows/ci.yml", "steps:\n  - run: " + UNPINNED, 2),
    "after a command on two lines": (
        "Dockerfile",
        "RUN pip install \\\n  --require-hashes -r requirements.txt\nRUN " + UNPINNED,
        3,
    ),
    "a list in a container file": ("Dockerfile", 'RUN ["pip", "install", "rich"]\n', 1),
    "a quoted line of a workflow": (".github/w.yml", 'steps:\n  - run: "npx cowsay"\n', 2),
    "a list in Python": ("moo.py", 'run(["uvx", "cowsay", "moo"])\n', 1),
    "a tuple in Python": ("moo.py", 'run(("uvx", "cowsay", "moo"))\n', 1),
    "a shell string in Python": ("moo.py", 'run("uvx cowsay", shell=True)\n', 1),
    "a named shell string in Python": ("moo.py", 'run(args="npx a", shell=True)\n', 1),
    "names in Python": ("moo.py", 'names = ["yarn", "npm"]\n', None),
    "a word computed in Python": ("moo.py", 'run(["uvx", f"ty@{V}"])\nrun(["uvx", TY])\n', None),
    "a sentence in Python": ("moo.py", 'cases = ("run", "then uvx cowsay")\n', None),
    "a page of prose": ("moo.md", UNPINNED, None),
}


@pytest.mark.parametrize(("name", "text", "line"), READ.values(), ids=[*READ])
def test_commands_are_read_where_they_run(tree: Path, name: str, text: str, line: int | None):
    (tree / name).parent.mkdir(parents=True, exist_ok=True)
    (tree / name).write_text(text)
    assert [where for where, _ in _found(tree)] == ([] if line is None else [f"{name}:{line}"])


@pytest.mark.parametrize(("asked", "what"), [([], []), (["rich==13.0.0"], ["rich==13.0.0"])])
def test_a_script_that_asks_for_packages_is_named(asked: list[str], what: list[str]):
    source = f"# /// script\n# dependencies = {json.dumps(asked)}\n# ///\n"
    assert [one.what for one in packages.python_findings(source, "moo.py")] == what


def test_a_persons_own_settings_change_nothing(tree: Path, tmp_path: Path, monkeypatch):
    (tree / "moo.sh").write_text(UNPINNED)
    (tree / "tracked.sh").write_text(UNPINNED)
    (tree / ".gitignore").write_text(".venv\ntracked.sh\n")
    subprocess.run(("git", "add", "--force", "tracked.sh"), cwd=tree, check=True)
    before = _found(tree)
    ignored = tmp_path / "ignored"
    ignored.write_text("*.sh\n")
    (tmp_path / "gitconfig").write_text(f"[core]\nexcludesFile = {ignored}\n")
    (tmp_path / "uv").mkdir()
    (tmp_path / "uv/uv.toml").write_text('index-url = "https://example.org/simple"\n')
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("UV_EXCLUDE_NEWER", "2020-01-01")
    monkeypatch.setenv("GIT_INDEX_FILE", str(tmp_path / "no-index"))
    assert [where for where, _ in before] == ["moo.sh:1", "tracked.sh:1"]
    assert _found(tree) == before


@pytest.mark.parametrize(("hold", "verdict"), [("7 days ago", 0), ("1 day ago", 1)])
def test_the_gate_fails_on_a_finding(tree: Path, monkeypatch, hold: str, verdict: int):
    (tree / "pyproject.toml").write_text(PROJECT.replace("7 days ago", hold))
    monkeypatch.setattr("sys.argv", ["packages", str(tree)])
    assert packages.main() == verdict


@pytest.mark.parametrize(("options", "verdict"), [([], 1), (["--files"], 0)])
def test_files_leaves_the_environment_unread(tree: Path, monkeypatch, options, verdict: int):
    _installs(tree, "iniconfig", "2.3.0")
    monkeypatch.setattr("sys.argv", ["packages", *options, str(tree)])
    assert packages.main() == verdict


def test_the_gate_runs_on_the_standard_library_alone(tree: Path):
    ran = subprocess.run(
        (
            "uv",
            "run",
            "--no-project",
            "--offline",
            "python",
            "-IS",
            packages.__file__,
            "--files",
            tree,
        ),
        capture_output=True,
        text=True,
    )
    assert (ran.returncode, ran.stdout) == (0, "package-sweep: 0 found\n")
