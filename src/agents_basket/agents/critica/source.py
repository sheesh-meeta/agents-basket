"""Copies the readable part of a target, and lists what is in it.

The copy leaves out ignored files, secrets, and links that point outside the project.
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
from collections import Counter
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from fnmatch import fnmatch, fnmatchcase
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory

MAX_FILE_BYTES = 1_000_000
MAX_LISTED_FILES = 400
DOCUMENT_SUFFIXES = {".md", ".markdown", ".txt", ".rst", ".adoc"}
REPORT_FOLDER = "critica-report"
RECORD_FOLDER = ".critica"
RECORD_FILE = "CRITICA.md"
SKIPPED_FOLDERS = {
    ".git", ".hg", ".svn", ".venv", "venv", "node_modules", "__pycache__", REPORT_FOLDER,
    RECORD_FOLDER,
}  # fmt: skip
"""Always skipped. An earlier report would influence a new one."""
GENERATED_FOLDERS = SKIPPED_FOLDERS | {
    ".idea", ".tox", ".mypy_cache", ".pytest_cache", ".ruff_cache", ".next", ".gradle", "dist",
    "build", "target",
}  # fmt: skip
"""Usually generated. Skipped only if the project does not use git."""
SECRET_NAMES = (
    ".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "id_rsa*", "id_ed25519*",
    ".npmrc", ".pypirc", ".netrc", ".htpasswd", "credentials.json", "service-account*.json",
    "*.tfstate", "*.tfstate.*", "*.tfvars",
)  # fmt: skip
CODE_SUFFIXES = {
    ".c", ".cc", ".cjs", ".cpp", ".cs", ".dart", ".ex", ".exs", ".go", ".h", ".hpp", ".java", ".js",
    ".jsx", ".kt", ".lua", ".mjs", ".php", ".pl", ".py", ".r", ".rb", ".rs", ".scala", ".sh",
    ".sql", ".svelte", ".swift", ".ts", ".tsx", ".vue",
}  # fmt: skip
SIDE_FOLDERS = {
    "benchmark", "benchmarks", "bench", "demo", "docs", "example", "examples", "fixtures",
    "third_party", "vendor",
}  # fmt: skip
"""Folders whose code is not part of the running project."""
SAFE_ENV_ENDINGS = (".example", ".sample", ".template", ".dist")
KNOWN_SECRETS = re.compile(
    rb"sk-ant-[\w-]{20,}|sk-(?:proj-)?[A-Za-z0-9_-]{32,}|[sr]k_live_[A-Za-z0-9]{16,}"
    rb"|gh[pousr]_[A-Za-z0-9]{36,}|github_pat_\w{40,}|glpat-[\w-]{20,}|xox[abprs]-[\w-]{10,}"
    rb"|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|AIza[\w-]{35}|npm_[A-Za-z0-9]{36}"
    rb"|(?<=PRIVATE KEY-----)[A-Za-z0-9+/=\s\\]{60,}(?=-----END)"
)
"""Keys with a known shape. They are removed from the copy."""
SECRET_MARK = b"[a secret was here, removed by Critica]"
MANIFESTS = {
    "package.json", "pyproject.toml", "requirements.txt", "setup.py", "go.mod", "Cargo.toml",
    "pom.xml", "build.gradle", "build.gradle.kts", "Gemfile", "composer.json", "Dockerfile",
    "docker-compose.yml", "Makefile",
}  # fmt: skip
GITHUB_LINK = re.compile(
    r"^https://github\.com/(?P<owner>[A-Za-z0-9][A-Za-z0-9-]*)/(?P<repo>[A-Za-z0-9._-]+?)(?:\.git)?"
    r"(?:/tree/(?P<ref>[A-Za-z0-9._][A-Za-z0-9._/-]*?))?/?$"
)


class SourceError(Exception):
    """The target cannot be read."""


class NothingChanged(SourceError):
    """No file to report on has changed since the given commit."""


@dataclass
class ProjectMap:
    is_document: bool
    files: dict[str, int] = field(default_factory=dict)
    """Readable files and their number of lines."""
    withheld: list[str] = field(default_factory=list)
    """Files that look like secrets. Only their names are kept."""
    skipped: list[str] = field(default_factory=list)
    """Files that are binary, too large, or links."""
    redacted: list[str] = field(default_factory=list)
    """Files from which keys were removed."""
    chosen: list[str] | None = None
    """The files that findings may be about. None means all of them."""

    def source_files(self) -> list[str]:
        """The project's own code, without tests, examples, type stubs and generated files.

        If only such files were chosen, they are what the user wants to have read."""
        wanted = self.files if self.chosen is None else self.chosen
        code = [
            path
            for path in sorted(wanted)
            if PurePosixPath(path).suffix.lower() in CODE_SUFFIXES and self.files[path]
        ]
        own = [
            path
            for path in code
            if not _is_test(path)
            and not SIDE_FOLDERS.intersection(PurePosixPath(path.lower()).parts[:-1])
            and not path.endswith((".d.ts", ".min.js"))
        ]
        return own if own or self.chosen is None else code

    def describe(self) -> str:
        if self.is_document:
            return f"A design document: {next(iter(self.files))}. There is no code to look at."
        languages: Counter[str] = Counter()
        for path, lines in self.files.items():
            languages[PurePosixPath(path).suffix or "no extension"] += lines
        tests = [path for path in self.files if _is_test(path)]
        manifests = [path for path in self.files if PurePosixPath(path).name in MANIFESTS]
        largest = sorted(self.files, key=lambda path: self.files[path], reverse=True)[:10]
        listed = sorted(self.files)[:MAX_LISTED_FILES]
        parts = [
            f"{len(self.files)} readable files, {sum(self.files.values())} lines.",
            "Lines by file type: " + ", ".join(f"{k} {n}" for k, n in languages.most_common(12)),
            f"Files that look like tests: {len(tests)}.",
            "Build and dependency files: " + (", ".join(manifests) or "none"),
            "Largest files: " + ", ".join(f"{path} ({self.files[path]})" for path in largest),
        ]
        if self.withheld:
            parts.append(
                "Present in the project but withheld from you because the names suggest secrets: "
                + ", ".join(self.withheld)
            )
        if self.redacted:
            parts.append(
                "Files that contain what looks like a real key, removed from your copy: "
                + ", ".join(self.redacted)
            )
        if self.skipped:
            parts.append(f"Not copied (binary, over 1 MB, or a link): {len(self.skipped)} files.")
        if self.chosen is not None:
            parts.append(
                "Only findings about these files are wanted. Read the others for context:\n"
                + "\n".join(self.chosen[:MAX_LISTED_FILES])
            )
            if len(self.chosen) > MAX_LISTED_FILES:
                parts.append(f"... and {len(self.chosen) - MAX_LISTED_FILES} more.")
        parts.append("Files:\n" + "\n".join(listed))
        if len(self.files) > len(listed):
            parts.append(f"... and {len(self.files) - len(listed)} more. Use Glob to find them.")
        return "\n".join(parts)


@dataclass(frozen=True)
class Source:
    folder: Path
    map: ProjectMap


@contextmanager
def open_source(
    target: str, paths: Sequence[str] = (), since: str | None = None
) -> Iterator[Source]:
    """Copy the readable part of `target` to a temporary folder, and delete it afterwards.

    `paths` and `since` choose which files to report on. The others are copied too, for context.
    """
    if since is not None and ("://" in target or not Path(target).expanduser().is_dir()):
        raise SourceError("Changes since a commit can only be found in a local folder.")
    with TemporaryDirectory(prefix="critica-") as temporary:
        # On a Mac the temporary folder is behind a link, and the model reports the real path.
        copy = Path(temporary).resolve() / "project"
        copy.mkdir()
        if "://" in target:
            origin = _clone(target, Path(temporary, "clone"))
        else:
            origin = Path(target).expanduser()
        if origin.is_file():
            if origin.suffix.lower() not in DOCUMENT_SUFFIXES:
                kinds = ", ".join(sorted(DOCUMENT_SUFFIXES))
                raise SourceError(
                    f"A single file must be a design document ({kinds}). For a code file, give its "
                    "project as the target and the file as the path to report on."
                )
            project = _copy(origin.parent, [origin.name], copy, is_document=True)
        elif origin.is_dir():
            project = _copy(origin, _list_files(origin), copy, is_document=False)
        else:
            raise SourceError(f"There is no file or folder at {target}.")
        if not project.files:
            raise SourceError(f"There is nothing readable in {target}.")
        if since is not None:
            changed = _changed_since(since, origin, copy, project)
            if not changed:
                raise NothingChanged(f"No readable file has changed since {since}.")
            project.chosen = changed
        if paths:
            project.chosen = [
                path
                for path in (sorted(project.files) if project.chosen is None else project.chosen)
                if any(_matches(path, wanted) for wanted in paths)
            ]
            if not project.chosen:
                error = SourceError if since is None else NothingChanged
                raise error(f"No file to report on matches {', '.join(paths)}.")
        yield Source(copy, project)


def _matches(path: str, wanted: str) -> bool:
    wanted = wanted.strip().removeprefix("./").rstrip("/")
    return (
        wanted in ("", ".", path)  # A name such as [id].ts is also a pattern, so compare it first.
        or path.startswith(f"{wanted}/")
        or fnmatchcase(path, wanted)
    )


def project_of(file: Path) -> tuple[Path, str] | None:
    """The git project that a code file is in, and the file's path there."""
    if file.suffix.lower() in DOCUMENT_SUFFIXES or not file.is_file():
        return None
    file = file.resolve()
    done = _git(["git", "-C", str(file.parent), "rev-parse", "--show-toplevel"])
    if done.returncode != 0:
        return None
    root = Path(done.stdout.removesuffix("\n")).resolve()
    return (root, file.relative_to(root).as_posix()) if file.is_relative_to(root) else None


def current_commit(folder: Path) -> str:
    """The short hash of the commit that is checked out. Empty if there is none."""
    done = _git(["git", "-C", str(folder), "rev-parse", "--short", "--verify", "--quiet", "HEAD"])
    return done.stdout.strip() if done.returncode == 0 else ""


def _changed_since(ref: str, origin: Path, copy: Path, project: ProjectMap) -> list[str]:
    """Files that differ from where the current branch left `ref`, committed or not.

    This compares hashes, because `git diff` can start programs named in the project's git settings.
    """
    git = ["git", "-C", str(origin)]
    commit = _git(
        [*git, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{ref}^{{commit}}"]
    )
    if commit.returncode != 0:
        raise SourceError(f"Git does not know {ref} in this folder.")
    start = commit.stdout.strip()
    base = _git([*git, "merge-base", start, "HEAD"])
    if base.returncode == 0:
        start = base.stdout.strip()
    tree = _git([*git, "ls-tree", "-r", "-z", start])
    if tree.returncode != 0:
        raise SourceError(f"Could not read {ref}: {tree.stderr.strip()}")
    before = {}
    for entry in filter(None, tree.stdout.split("\0")):
        facts, path = entry.split("\t", 1)
        before[path] = facts.split()[2]
    return [
        path
        for path in sorted(project.files)
        if path not in before or before[path] != _blob_hash(copy / path, len(before[path]))
    ]


def _blob_hash(file: Path, length: int) -> str:
    content = file.read_bytes()
    algorithm = hashlib.sha256 if length == 64 else hashlib.sha1
    return algorithm(b"blob %d\0" % len(content) + content).hexdigest()


def _clone(link: str, destination: Path) -> Path:
    match = GITHUB_LINK.match(link)
    if match is None:
        raise SourceError(
            "Only links such as https://github.com/owner/repo or .../tree/branch are supported."
        )
    command = ["git", "-c", "core.symlinks=false", "clone", "--quiet", "--depth", "1"]
    if match["ref"]:
        command += ["--branch", match["ref"]]
    command += ["--", f"https://github.com/{match['owner']}/{match['repo']}.git", str(destination)]
    done = _git(command)
    if done.returncode != 0:
        raise SourceError(f"Could not clone {link}: {done.stderr.strip()}")
    return destination


def _list_files(folder: Path) -> list[str]:
    # The project may be hostile. Stop its git settings from starting programs.
    listing = _git(
        ["git", "-c", "core.fsmonitor=false", "-C", str(folder)]
        + ["ls-files", "-z", "--cached", "--others", "--exclude-standard"]
    )
    if listing.returncode == 0:
        found = [path for path in listing.stdout.split("\0") if path]
    else:
        found = []
        for parent, folders, names in os.walk(folder):
            folders[:] = [name for name in folders if name not in GENERATED_FOLDERS]
            found += [Path(parent, name).relative_to(folder).as_posix() for name in names]
    return sorted(
        {
            path
            for path in found
            if not SKIPPED_FOLDERS.intersection(PurePosixPath(path).parts[:-1])
            and PurePosixPath(path).name != RECORD_FILE
        }
    )


def _git(command: list[str]) -> subprocess.CompletedProcess[str]:
    environment = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        return subprocess.run(
            command,
            stdin=subprocess.DEVNULL,  # Under the MCP server, stdin carries the client's messages.
            capture_output=True,
            text=True,
            errors="surrogateescape",
            env=environment,
        )
    except FileNotFoundError:
        return subprocess.CompletedProcess(command, 127, "", "git is not installed")


def _copy(origin: Path, paths: list[str], copy: Path, *, is_document: bool) -> ProjectMap:
    project = ProjectMap(is_document)
    root = origin.resolve()
    for path in paths:
        file = origin / path
        if _looks_secret(path):
            project.withheld.append(path)
            continue
        if not file.is_file():
            continue  # Deleted but still listed by git, or a submodule.
        # A link, or a file behind a linked folder, may lead outside the project.
        if file.resolve() != root / path or file.stat().st_size > MAX_FILE_BYTES:
            project.skipped.append(path)
            continue
        content = file.read_bytes()
        if b"\0" in content[:8000]:
            project.skipped.append(path)
            continue
        destination = copy / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        hidden = KNOWN_SECRETS.sub(_hide, content)
        destination.write_bytes(hidden)
        if hidden != content:
            project.redacted.append(path)
        project.files[path] = len(content.splitlines())
    return project


def _hide(secret: re.Match[bytes]) -> bytes:
    return SECRET_MARK + b"\n" * secret[0].count(b"\n")  # So that line numbers stay right.


def _looks_secret(path: str) -> bool:
    name = PurePosixPath(path).name.lower()
    if name.endswith(SAFE_ENV_ENDINGS):
        return False
    return any(fnmatch(name, pattern) for pattern in SECRET_NAMES)


def _is_test(path: str) -> bool:
    parts = PurePosixPath(path.lower())
    in_test_folder = {"test", "tests", "__tests__", "spec", "e2e"}.intersection(parts.parts[:-1])
    return bool(in_test_folder) or bool(
        re.search(r"(^test_|[._-](test|spec)\.|_tests?\.)", parts.name)
    )
