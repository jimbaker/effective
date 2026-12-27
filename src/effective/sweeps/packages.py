"""Check a tree's locks, settings, environments, and commands for a package no one has reviewed.

For the files below, it accepts a few forms and refuses every other. It asks no server, so a tree
gives the same answer every time. Whether a locked release has a published advisory is a question
for a server, and `uv audit` asks it.

| file                                | accepted                                                 |
|-------------------------------------|----------------------------------------------------------|
| `pyproject.toml`                    | a `uv.lock` beside it, or a place in another's; new      |
|                                     | releases held for `HOLD` days; a constraint on each      |
|                                     | refused package that no release meets; no other index    |
| `uv.lock`                           | current, by `uv lock --check`; each release has a wheel, |
|                                     | and files from PyPI with a sha256; local packages from   |
|                                     | this tree or one in `package_siblings`                   |
| `package.json`, `package-lock.json` | both, and agreeing; each package from npm with a sha512  |
| `requirements*.txt`                 | one version of each package, with a sha256               |
| a script's `# /// script` header    | no dependencies                                          |
| the `.venv` beside a `uv.lock`      | no package, and no version, that the lock does not name; |
|                                     | one the lock names may be missing                        |
| another manager's lock or settings  | none                                                     |

Commands are read from justfiles, shell scripts, container files, workflows, npm's scripts, and
Python's lists, tuples, and `shell=True` strings. Reading them catches a slip and proves nothing: a
program can install what it likes in a way no reader of its text would see.

| command                                 | accepted                                            |
|-----------------------------------------|-----------------------------------------------------|
| `uvx`, `uv tool run`, `uv tool install` | first `NAME@1.2.3`, or `--from NAME==1.2.3`         |
| `uv run`, `uv sync`                     | without `--with`, another index, or `--no-binary`   |
| `pip install`, `uv pip install`         | with `--require-hashes`, from `requirements*.txt`   |
| `npm`                                   | `npm ci --ignore-scripts`, or one of `_NPM_RUNS`    |
| `npx`, `pipx`, and the like             | none                                                |

A package in `REFUSED` is refused in each file and command.

Unscanned: a name a command takes from a variable, the other packages a pinned `uvx` tool brings, a
build backend (held back by `exclude-newer` alone), the operating system's packages, container base
images, CI actions, and settings outside the tree, such as a person's own `uv.toml`.

It imports the standard library alone, so `just check` can run it before anything is installed.
`--files` leaves the environments unread then, since one may still be a lock behind. It runs again
as a gate, once uv has brought the environment up to its lock. A tree that installs this module can
run only the second.

    uv run --no-project --offline python -IS src/effective/sweeps/packages.py --files
    python -m effective.sweeps.packages [ROOT]
"""

import argparse
import ast
import json
import os
import re
import shlex
import subprocess
import tomllib
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from importlib.metadata import distributions
from pathlib import Path
from typing import Any

REFUSED: Mapping[str, str] = {
    "litellm": "releases that steal credentials reached PyPI twice: "
    "https://osv.dev/vulnerability/MAL-2026-2144",
}
"""The packages no tree installs, at any version, and why."""

HOLD = 7
"""The days a release must have been public, in which a poisoned one is usually found."""

PYPI = "https://pypi.org/simple"
PYPI_FILES = "https://files.pythonhosted.org/packages/"
NPM = "https://registry.npmjs.org/"

FOREIGN = frozenset(
    {"uv.toml", "pip.conf", ".npmrc", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml"}
    | {"pylock.toml"}
    | {"bun.lock", "bun.lockb", "poetry.lock", "pdm.lock", "Pipfile", "Pipfile.lock"}
)
"""Locks and settings this gate does not read, so a tree may not hold them."""

MANAGERS = frozenset(
    {"npx", "pnpx", "bunx", "pipx", "yarn", "pnpm", "bun", "corepack"}
    | {"poetry", "pdm", "pipenv", "conda", "mamba", "easy_install"}
)
"""Commands that install with no lock this gate reads."""

_PAIRED = {
    "uv.lock": "pyproject.toml",
    "package.json": "package-lock.json",
    "package-lock.json": "package.json",
}
_LOCAL = ("editable", "directory", "virtual")
_LOOSENS = {
    "index": "packages come from PyPI alone",
    "index-url": "packages come from PyPI alone",
    "extra-index-url": "packages come from PyPI alone",
    "find-links": "packages come from PyPI alone",
    "no-binary": "building a package runs its code",
    "no-binary-package": "building a package runs its code",
}
_UV_VERBS = frozenset({"run", "tool", "pip", "add", "sync", "lock", "export", "build", "venv"})
_NPM_RUNS = frozenset(
    {"run", "run-script", "test", "t", "start", "view", "ls", "list", "audit", "config", "pack"}
    | {"version", "root", "prefix", "whoami", "ping", "help"}
)
_NPM_QUIET = frozenset({"--ignore-scripts", "--no-audit", "--no-fund", "--silent"})
_LEADS = frozenset(
    {"-", "run", "sudo", "env", "exec", "time", "command", "nohup", "timeout", "xargs"}
    | {"then", "do", "else", "if", "while", "until", "!", "{", "eval", "-m"}
)
"""The words that may come before a command's program."""
_UNDERCUTS = re.compile(
    r"--(with|exclude-newer|index|default-index|extra-index-url|find-links|config-file|no-config"
    r"|no-binary)\b|-w"
)
_SETS = re.compile(
    r"(UV_(EXCLUDE_NEWER|INDEX|DEFAULT_INDEX|EXTRA_INDEX_URL|FIND_LINKS|CONFIG_FILE|NO_CONFIG)"
    r"|PIP_(INDEX_URL|EXTRA_INDEX_URL|FIND_LINKS|CONFIG_FILE)|npm_config_\w+)\b",
    re.IGNORECASE,
)
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_PIN = re.compile(r"[\w.-]+(\[[\w,.-]+\])?(@|==)(\d+(\.\d+)+|\{\})")
_VARIABLE = re.compile(r"[${]")
_DAYS = re.compile(r"(\d+) days?( ago)?|-?P(\d+)D")
_SHA256 = re.compile(r"sha256:[0-9a-f]{64}")
_SHA512 = re.compile(r"sha512-[A-Za-z0-9+/]{86}==")
_REQUIREMENT = re.compile(
    r"[\w.-]+(\[[\w,.-]+\])?==[\w.+!]+( *;[^#]*?)?(\s+--hash=sha256:[0-9a-f]{64})+"
)
_REQUIREMENTS = re.compile(r"(.*/)?requirements[^/]*\.txt")
_SCRIPT = re.compile(r"^# /// script\n(?P<toml>(?:#.*\n)*?)# ///$", re.MULTILINE)
_SHELL = re.compile(
    r"(^|/)(\.?justfile|makefile|[^/]*\.(just|sh|bash|zsh)|(docker|container)file[^/]*"
    r"|[^/]*\.(docker|container)file|\.github/.*\.ya?ml)$",
    re.IGNORECASE,
)
_SHEBANG = re.compile(r"#!.*\b(ba|z|da)?sh\b")


@dataclass(frozen=True)
class Finding:
    where: str
    what: str
    why: str


type Findings = Iterator[Finding]
type Table = Mapping[str, Any]


def normal(name: str) -> str:
    """A package's name as PyPI compares it."""
    return re.sub(r"[-_.]+", "-", name).lower()


def refused(requirements: Iterable[str], where: str) -> Findings:
    """The requirements that name a package in `REFUSED`."""
    for requirement in requirements:
        found = _NAME.match(requirement.strip())
        if found and (why := REFUSED.get(normal(found[0]))):
            yield Finding(where, requirement, why)


def held(span: object) -> bool:
    """Whether `exclude-newer` holds each release back `HOLD` days. A date does not: it stands
    still, and the person who moves it can move it to today."""
    found = _DAYS.fullmatch(str(span))
    return found is not None and int(found[1] or found[3]) >= HOLD


# --- uv ---------------------------------------------------------------------------------------


def _requirements(project: Table) -> Iterator[str]:
    """Each requirement in a `pyproject.toml`: of the project, its extras, groups, and build."""
    table = project.get("project", {})
    lists = [table.get("dependencies", []), *table.get("optional-dependencies", {}).values()]
    lists += project.get("dependency-groups", {}).values()
    lists.append(project.get("build-system", {}).get("requires", []))
    lists.append(project.get("tool", {}).get("uv", {}).get("dev-dependencies", []))
    yield from (one for each in lists for one in each if isinstance(one, str))


def settings_findings(settings: Table, where: str) -> Findings:
    """What `[tool.uv]` lets into a resolution."""
    hold, pip = settings.get("exclude-newer"), settings.get("pip", {})
    if not (held(hold) and held(pip.get("exclude-newer", hold))):
        yield Finding(where, "exclude-newer", 'set it to "7 days ago", or to more days')
    for table in (settings, pip):
        for name, span in table.get("exclude-newer-package", {}).items():
            if not held(span):
                yield Finding(where, name, "exclude-newer-package lets it in sooner than the rest")
        for name in sorted(_LOOSENS.keys() & table.keys()):
            if table[name]:
                yield Finding(where, name, _LOOSENS[name])
    constraints = [re.sub(r"\s", "", one) for one in settings.get("constraint-dependencies", [])]
    for name in REFUSED:
        if not any(normal(one.removesuffix("<0")) == name for one in constraints if "<0" in one):
            yield Finding(where, name, "constraint-dependencies needs it, as NAME<0, to refuse it")


def _file_findings(package: Table, where: str) -> Findings:
    """What is wrong with the files of one release in a `uv.lock`."""
    wheels = package.get("wheels", [])
    if not wheels:
        yield Finding(where, package["name"], "it has no wheel, and building it runs its code")
    for file in (*wheels, *([package["sdist"]] if "sdist" in package else [])):
        if not file.get("url", "").startswith(PYPI_FILES):
            yield Finding(where, package["name"], "it has a file that is not PyPI's")
        if not _SHA256.fullmatch(file.get("hash", "")):
            yield Finding(where, package["name"], "it has a file with no sha256")


def lock_findings(lock: Table, at: Path, tree: Tree, where: str) -> Findings:
    """What a `uv.lock` in the directory `at` installs that is not a reviewed release."""
    if not held(lock.get("options", {}).get("exclude-newer-span")):
        yield Finding(where, "exclude-newer", "the lock was made without the hold: run uv lock")
    for package in lock.get("package", []):
        yield from refused([package["name"]], where)
        source = package["source"]
        local = next((source[kind] for kind in _LOCAL if kind in source), None)
        if local is not None:
            if not tree.holds(at / local):
                yield Finding(where, package["name"], "it is outside this tree: package_siblings")
        elif source.get("registry") != PYPI:
            yield Finding(where, package["name"], "it does not come from PyPI")
        else:
            yield from _file_findings(package, where)


def _without(*prefixes: str) -> dict[str, str]:
    """This process's environment, without the variables that turn a tool's answer."""
    return {name: value for name, value in os.environ.items() if not name.startswith(prefixes)}


def current(at: Path) -> bool:
    """Whether uv would leave the lock in `at` as it is. It is asked with no network, and without
    the settings a person keeps outside the tree."""
    outside = {"XDG_CONFIG_HOME": os.devnull, "XDG_CONFIG_DIRS": os.devnull}
    checked = subprocess.run(
        ("uv", "lock", "--check", "--offline", "--project", at),
        env=_without("UV_") | outside | {"UV_PYTHON_DOWNLOADS": "never"},
        capture_output=True,
        check=False,
    )
    return checked.returncode == 0


def environment_findings(lock: Table, site: Path, where: str) -> Findings:
    """What is installed in `site` that `lock` does not name."""
    locked: dict[str, set[str | None]] = {}
    for one in lock.get("package", []):
        locked.setdefault(normal(one["name"]), set()).add(one.get("version"))
    installed = {(one.metadata["Name"], one.version) for one in distributions(path=[str(site)])}
    for name, version in sorted(installed):
        yield from refused([name], where)
        versions = locked.get(normal(name), set())
        if version not in versions and None not in versions:
            yield Finding(
                where, name, "the lock beside it does not name this version: run uv sync"
            )


# --- the other files --------------------------------------------------------------------------


_NPM_ASKS = ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies")


def manifest_findings(manifest: Table, lock: Table, where: str) -> Findings:
    """What a `package.json` asks for that the lock beside it does not record, and its scripts."""
    recorded = lock.get("packages", {}).get("", {})
    for kind in _NPM_ASKS:
        yield from refused(manifest.get(kind, {}), where)
        if manifest.get(kind, {}) != recorded.get(kind, {}):
            yield Finding(
                where, kind, "the lock records others: run npm install --package-lock-only"
            )
    for script in manifest.get("scripts", {}).values():
        yield from line_findings(script, where)


def npm_findings(lock: Table, where: str) -> Findings:
    """What a `package-lock.json` installs that is not a release from npm."""
    if lock.get("lockfileVersion", 0) < 2:
        yield Finding(where, "lockfileVersion", "it lists no packages: use npm 7 or later")
    for path, package in lock.get("packages", {}).items():
        name = path.rpartition("node_modules/")[2]
        yield from refused({name, package.get("name", name)}, where)
        if path and not package.get("resolved", "").startswith(NPM):
            yield Finding(where, name, "it does not come from npm")
        if path and not _SHA512.fullmatch(package.get("integrity", "")):
            yield Finding(where, name, "it has no sha512")


def requirements_findings(text: str, where: str) -> Findings:
    """What a `requirements.txt` installs at no one version, or with no hash."""
    for line in re.sub(r"\\\n", " ", text).splitlines():
        if (asked := re.sub(r"(^|\s)#.*", "", line).strip()) != "":
            yield from refused([asked], where)
            if not _REQUIREMENT.fullmatch(asked):
                yield Finding(where, asked, "give it one version and its hashes")


# --- commands ---------------------------------------------------------------------------------


def _tool(rest: Sequence[str]) -> str | None:
    """What is wrong with the arguments of `uvx`, or `None`."""
    named = rest[1:2] if rest[:1] == ["--from"] else rest[:1]
    if len(rest) > 2 and rest[0] == "--from" and rest[2].startswith("-"):
        return "it takes an option that can bring in other packages"
    if not named or named[0] in {"--version", "--help"} or _VARIABLE.match(named[0]):
        return None
    if not _PIN.fullmatch(named[0]):
        return "name the tool first, at one version: uvx NAME@1.2.3"
    return next((one.why for one in refused(named, "")), None)


def _options(rest: Sequence[str]) -> list[str]:
    """The options of `uv run`, before the program it runs. A word after an option is read as the
    option's value."""
    options: list[str] = []
    for before, word in zip(("", *rest), rest, strict=False):
        if not word.startswith("-") and (not before.startswith("-") or "=" in before):
            break
        options.append(word)
    return options


def _uv(rest: Sequence[str]) -> str | None:
    at = next((i for i, word in enumerate(rest) if word in _UV_VERBS), len(rest))
    verb, after = rest[at : at + 1], rest[at + 1 :]
    options = [*rest[:at], *(_options(after) if verb == ["run"] else after)]
    if verb == ["tool"]:
        return _uv_tool(after)
    if any(_UNDERCUTS.match(option) for option in options):
        return "it adds packages, or settings, that the lock does not hold"
    if verb == ["pip"]:
        return _pip(after)
    return "it installs what no one has read" if verb == ["add"] else None


def _uv_tool(rest: Sequence[str]) -> str | None:
    at = next((i for i, word in enumerate(rest) if word in {"run", "install"}), None)
    if at is None:
        return "it installs what no one has read" if "upgrade" in rest else None
    named = 2 if rest[at + 1 : at + 2] == ["--from"] else 1
    if rest[at] == "install" and len(rest) > at + 1 + named:
        return "it takes an option that can bring in other packages"
    return _tool(rest[at + 1 :])


def _pip(rest: Sequence[str]) -> str | None:
    if not {"install", "sync", "download", "wheel"} & set(rest):
        return None
    files = [
        word.partition("=")[2] if "=" in word else after
        for word, after in zip(rest, (*rest[1:], ""), strict=True)
        if word.partition("=")[0] in {"-r", "--requirement"}
    ]
    if "--require-hashes" in rest and all(map(_REQUIREMENTS.fullmatch, files)):
        return None
    return "install with --require-hashes, from a requirements.txt"


def _npm(rest: Sequence[str]) -> str | None:
    verb = next((word for word in rest if word in _NPM_RUNS | {"ci"}), None)
    if verb is None:
        idle = all(word.startswith("-") for word in rest)
        return None if idle else "install with npm ci --ignore-scripts"
    options = {word for word in rest if word.startswith("-")}
    if verb == "ci" and not {"--ignore-scripts"} <= options <= _NPM_QUIET:
        return "install with npm ci --ignore-scripts"
    return "it installs what no one has read" if verb == "audit" and "fix" in rest else None


def _wrong(program: str, rest: Sequence[str]) -> str | None:
    """What is wrong with how `program` installs packages, if it does."""
    if program in MANAGERS:
        named = MANAGERS | {"npm", "uv", "uvx", "pip"}
        listed = set(rest) <= named  # no words, or a list of such names
        return None if listed else "it installs with no lock this gate reads"
    if re.fullmatch(r"pip[\d.]*", program):
        return _pip(rest)
    readers = {"uvx": _tool, "uv": _uv, "npm": _npm}
    return readers[program](rest) if program in readers else None


def _program(word: str) -> str:
    return word.lstrip("@").rpartition("/")[2]


def _leads(word: str) -> bool:
    """Whether the program may still come after `word`."""
    lead = word.lstrip("@").rstrip(":").lower()
    return (
        lead in _LEADS
        or word.startswith("-")
        or word.isdigit()
        or re.match(r"\w+=", word) is not None
    )


def words_findings(words: Sequence[str], where: str) -> Findings:
    """What one command, as its words, installs."""
    for i, word in enumerate(words):
        if _SETS.match(word):
            yield Finding(where, word, "it changes where packages come from, outside the lock")
        quoted = " " in word and i > 0 and re.fullmatch(r"-\w*c|run:", words[i - 1])
        if quoted:
            yield from line_findings(word, where)
        if quoted or not _leads(word):
            break
    else:
        return
    program, rest = _program(words[i]), words[i + 1 :]
    if (why := _wrong(program, rest)) is not None:
        yield Finding(where, shlex.join(words[i : i + 6]), why)
    elif program == "uv" and "run" in rest:
        yield from words_findings(rest[rest.index("run") + 1 :], where)
    elif re.fullmatch(r"python[\d.]*", program) and "-m" in rest:
        yield from words_findings(rest[rest.index("-m") + 1 :], where)
    elif re.fullmatch(r"(ba|z|da)?sh", program):
        yield from words_findings(rest, where)


def _run_within(word: str) -> list[str]:
    """The commands a quoted word runs, as `$(...)` or between backticks."""
    return ["".join(found) for found in re.findall(r"\$\(([^()]*)\)|`([^`]*)`", word)]


def line_findings(line: str, where: str) -> Findings:
    """What a line of shell installs."""
    if listed := re.fullmatch(r"\s*(?:RUN|CMD|ENTRYPOINT)\s+(\[.*\])\s*", line):
        yield from words_findings(json.loads(listed[1]), where)
        return
    lexer = shlex.shlex(line, posix=True, punctuation_chars=";&|()")
    lexer.whitespace_split = True
    try:
        words = list(lexer)
    except ValueError:  # a quote that closes on another line
        words = line.split()
    for within in (one for word in words if " " in word for one in _run_within(word)):
        yield from line_findings(within, where)
    command: list[str] = []
    for word in (*words, ";"):
        if word and set(word) <= set(";&|()"):
            yield from words_findings(command, where)
            command = []
        elif not re.match(r"\d*[<>]", word):  # a redirection
            command.append(word)


def _word(node: ast.expr) -> str:
    """A string in a Python command, with `{}` for each part that is computed."""
    match node:
        case ast.Constant(value=str(text)):
            return text
        case ast.JoinedStr(values=parts):
            return "".join(map(_word, parts))
        case _:
            return "{}"


def python_findings(source: str, where: str) -> Findings:
    """What the commands in Python source install, and its script header."""
    for node in ast.walk(ast.parse(source)):
        match node:
            case ast.List(elts=parts) | ast.Tuple(elts=parts):
                yield from words_findings([_word(part) for part in parts], _at(where, node.lineno))
            case ast.Call(args=given, keywords=options) if any(o.arg == "shell" for o in options):
                for asked in (*given[:1], *(o.value for o in options if o.arg == "args")):
                    yield from line_findings(_word(asked), _at(where, node.lineno))
            case _:
                pass
    yield from header_findings(source, where)


def header_findings(source: str, where: str) -> Findings:
    """What a script's own header asks uv to install."""
    if header := _SCRIPT.search(source):
        table = tomllib.loads(re.sub(r"^# ?", "", header["toml"], flags=re.MULTILINE))
        for asked in table.get("dependencies", []):
            yield Finding(where, asked, "a script's dependencies have no lock: use a project")


def shell_findings(text: str, where: str) -> Findings:
    number = 1
    for line in re.split(r"(?<!\\)\n", text):  # a trailing backslash joins two lines
        if not line.lstrip().startswith("#"):
            yield from line_findings(line.replace("\\\n", " "), _at(where, number))
        number += line.count("\n") + 1


def _at(where: str, line: int) -> str:
    return ":".join((where, str(line)))


# --- a tree -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Tree:
    root: Path
    siblings: tuple[Path, ...]
    files: frozenset[Path]
    """The files git tracks or would add, by the tree's own `.gitignore` files alone."""

    @classmethod
    def at(cls, root: Path) -> Tree:
        listing = ("git", "ls-files", "-z", "--cached", "--others")
        ran = subprocess.run(
            (*listing, "--exclude-per-directory=.gitignore"),
            cwd=root,
            env=_without("GIT_"),
            capture_output=True,
            text=True,
            check=True,
        )
        listed = [root / name for name in ran.stdout.split("\0") if name]
        files = frozenset(path for path in listed if path.is_file() or path.is_symlink())
        own: Table = {}
        settings = root / "pyproject.toml"
        # A file from outside the tree may not name the trees that would let it in.
        if settings in files and settings.is_file() and settings.resolve().is_relative_to(root):
            own = tomllib.loads(settings.read_text())
        lint = own.get("tool", {}).get("effective", {}).get("lint", {})
        siblings = tuple((root / each).resolve() for each in lint.get("package_siblings", []))
        return cls(root, siblings, files)

    def holds(self, path: Path) -> bool:
        return any(path.resolve().is_relative_to(tree) for tree in (self.root, *self.siblings))

    def name(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()

    def beside(self, path: Path, name: str) -> Path | None:
        """The file `name` in `path`'s directory, when it is one of the tree's."""
        found = path.with_name(name)
        return found if found in self.files and self.holds(found) and found.is_file() else None

    def members(self) -> set[Path]:
        """The directories of the local packages that some project's lock installs."""
        locks = [
            lock
            for path in self.files
            if path.name == "pyproject.toml" and (lock := self.beside(path, "uv.lock"))
        ]
        return {
            (lock.parent / one["source"][kind]).resolve()
            for lock in locks
            for one in tomllib.loads(lock.read_text()).get("package", [])
            for kind in _LOCAL
            if kind in one["source"]
        }


def project_findings(path: Path, tree: Tree, members: set[Path]) -> Findings:
    """What a `pyproject.toml` and the lock beside it let in."""
    where = tree.name(path)
    project = tomllib.loads(path.read_text())
    settings = project.get("tool", {}).get("uv", {})
    yield from refused(_requirements(project), where)
    lock_file = tree.beside(path, "uv.lock")
    if lock_file is None:
        asks = "project" in project or "dependency-groups" in project or settings
        if asks and path.parent.resolve() not in members:
            yield Finding(where, "uv.lock", "the project has none: run uv lock")
        return
    yield from settings_findings(settings, where)
    lock = tomllib.loads(lock_file.read_text())
    yield from lock_findings(lock, path.parent, tree, tree.name(lock_file))
    if not current(path.parent):
        yield Finding(tree.name(lock_file), "uv lock --check", "it fails: run it, then uv lock")


def environments_findings(lock_file: Path, tree: Tree) -> Findings:
    """What the `.venv` beside a lock holds that the lock does not name."""
    lock = tomllib.loads(lock_file.read_text())
    unix, windows = ".venv/lib/python*/site-packages", ".venv/Lib/site-packages"
    for site in sorted([*lock_file.parent.glob(unix), *lock_file.parent.glob(windows)]):
        yield from environment_findings(lock, site, tree.name(site))


def text_findings(path: Path, tree: Tree) -> Findings:
    """What a file other than a `pyproject.toml` lets in."""
    where = tree.name(path)
    if path.name in FOREIGN:
        yield Finding(where, path.name, "this gate does not read it, so the tree may not hold it")
    elif path.name in _PAIRED and tree.beside(path, _PAIRED[path.name]) is None:
        yield Finding(where, _PAIRED[path.name], "it has none beside it")
    elif path.name == "package.json":
        lock = json.loads(path.with_name("package-lock.json").read_text())
        yield from manifest_findings(json.loads(path.read_text()), lock, where)
    elif path.name == "package-lock.json":
        yield from npm_findings(json.loads(path.read_text()), where)
    elif _REQUIREMENTS.fullmatch(path.name):
        yield from requirements_findings(path.read_text(), where)
    elif path.suffix == ".py":
        yield from python_findings(path.read_text(), where)
    elif _SHELL.search(where):
        yield from shell_findings(path.read_text(), where)
    elif path.suffix == "":
        text = path.read_text(errors="replace")
        yield from shell_findings(text, where) if _SHEBANG.match(text) else ()
        yield from header_findings(text, where)


def findings(root: Path, installed: bool = True) -> Findings:
    """What no one has reviewed in the files of the tree at `root` and, when `installed`, in the
    environments beside its locks."""
    tree = Tree.at(root)
    members = tree.members()
    for path in sorted(tree.files):
        if not tree.holds(path):
            yield Finding(tree.name(path), "a link", "it leads out of the trees this gate reads")
        elif not path.is_file():
            continue
        elif path.name == "pyproject.toml":
            yield from project_findings(path, tree, members)
            if installed and (lock := tree.beside(path, "uv.lock")):
                yield from environments_findings(lock, tree)
        else:
            yield from text_findings(path, tree)


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m effective.sweeps.packages")
    parser.add_argument("root", nargs="?", default=".", type=Path)
    parser.add_argument("--files", action="store_true", help="leave the environments unread")
    args = parser.parse_args()
    found = list(findings(args.root.resolve(), installed=not args.files))
    for one in found:
        print(one.where, one.what, one.why, sep=": ")
    print("package-sweep:", len(found), "found")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
