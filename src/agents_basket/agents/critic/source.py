"""Turns a target into a clean, read-only copy to criticize, plus a map of what is in it.

The critic works on a copy so that ignored files, secrets and links that point outside the
project never come within its reach.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from fnmatch import fnmatch
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory

MAX_FILE_BYTES = 1_000_000
MAX_LISTED_FILES = 400
DOCUMENT_SUFFIXES = {".md", ".markdown", ".txt", ".rst", ".adoc"}
SKIPPED_FOLDERS = {
    ".git", ".hg", ".svn", ".venv", "venv", "node_modules", "__pycache__", ".idea", ".tox",
    ".mypy_cache", ".pytest_cache", ".ruff_cache", ".next", ".gradle", "dist", "build", "target",
}  # fmt: skip
SECRET_NAMES = (
    ".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "id_rsa*", "id_ed25519*",
    ".npmrc", ".pypirc", ".netrc", "credentials.json",
)  # fmt: skip
SAFE_ENV_ENDINGS = (".example", ".sample", ".template", ".dist")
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


@dataclass
class ProjectMap:
    is_document: bool
    files: dict[str, int] = field(default_factory=dict)
    """Readable files and their number of lines."""
    withheld: list[str] = field(default_factory=list)
    """Files that look like secrets. Their names are known but their content is not copied."""
    skipped: list[str] = field(default_factory=list)
    """Files that are binary, too large, or links."""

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
        if self.skipped:
            parts.append(f"Not copied (binary, over 1 MB, or a link): {len(self.skipped)} files.")
        parts.append("Files:\n" + "\n".join(listed))
        if len(self.files) > len(listed):
            parts.append(f"... and {len(self.files) - len(listed)} more. Use Glob to find them.")
        return "\n".join(parts)


@dataclass(frozen=True)
class Source:
    folder: Path
    map: ProjectMap


@contextmanager
def open_source(target: str) -> Iterator[Source]:
    """Copy the readable part of `target` to a temporary folder for as long as it is needed."""
    with TemporaryDirectory(prefix="critic-") as temporary:
        copy = Path(temporary, "project")
        copy.mkdir()
        if "://" in target:
            origin = _clone(target, Path(temporary, "clone"))
        else:
            origin = Path(target).expanduser()
        if origin.is_file():
            if origin.suffix.lower() not in DOCUMENT_SUFFIXES:
                kinds = ", ".join(sorted(DOCUMENT_SUFFIXES))
                raise SourceError(f"A single file must be a design document ({kinds}).")
            project = _copy(origin.parent, [origin.name], copy, is_document=True)
        elif origin.is_dir():
            project = _copy(origin, _list_files(origin), copy, is_document=False)
        else:
            raise SourceError(f"There is no file or folder at {target}.")
        if not project.files:
            raise SourceError(f"There is nothing readable in {target}.")
        yield Source(copy, project)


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
    # The project may be hostile, so stop its own git settings from starting a program.
    listing = _git(
        ["git", "-c", "core.fsmonitor=false", "-C", str(folder)]
        + ["ls-files", "-z", "--cached", "--others", "--exclude-standard"]
    )
    if listing.returncode == 0:
        found = [path for path in listing.stdout.split("\0") if path]
    else:
        found = []
        for parent, folders, names in os.walk(folder):
            folders[:] = [name for name in folders if name not in SKIPPED_FOLDERS]
            found += [Path(parent, name).relative_to(folder).as_posix() for name in names]
    return sorted(
        {path for path in found if not SKIPPED_FOLDERS.intersection(PurePosixPath(path).parts[:-1])}
    )


def _git(command: list[str]) -> subprocess.CompletedProcess[str]:
    environment = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        return subprocess.run(
            command, capture_output=True, text=True, errors="surrogateescape", env=environment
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
        shutil.copyfile(file, destination)
        project.files[path] = len(content.splitlines())
    return project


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
