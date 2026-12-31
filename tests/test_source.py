import subprocess

import pytest

from agents_basket.agents.critica.source import GITHUB_LINK, SourceError, open_source


def test_secrets_links_and_binaries_are_left_out(tmp_path):
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    (project / "src" / "main.py").write_text("print('hi')\n")
    (project / ".env").write_text("TOKEN=abc")
    (project / ".env.example").write_text("TOKEN=")
    (project / "logo.png").write_bytes(b"\x89PNG\0\0")
    (tmp_path / "private").mkdir()
    (tmp_path / "private" / "notes.txt").write_text("private")
    (project / "link.txt").symlink_to(tmp_path / "private" / "notes.txt")

    with open_source(str(project)) as source:
        copied = {p.relative_to(source.folder).as_posix() for p in source.folder.rglob("*.*")}
        assert set(source.map.files) == {"src/main.py", ".env.example"}
        assert copied == {"src/main.py", ".env.example"}
        assert source.map.withheld == [".env"]
        assert source.map.skipped == ["link.txt", "logo.png"]
        assert ".env" in source.map.describe()
        folder = source.folder
    assert not folder.exists()


def test_files_ignored_by_git_are_left_out(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".gitignore").write_text("local.txt\n")
    (tmp_path / "local.txt").write_text("mine")
    (tmp_path / "naïve name.py").write_text("x = 1")
    with open_source(str(tmp_path)) as source:
        assert set(source.map.files) == {".gitignore", "naïve name.py"}


def test_a_file_behind_a_linked_folder_is_left_out(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (tmp_path / "private").mkdir()
    (tmp_path / "private" / "notes.txt").write_text("private")
    (project / "readme.md").write_text("hello")
    (project / "linked").symlink_to(tmp_path / "private")
    with open_source(str(project)) as source:
        assert set(source.map.files) == {"readme.md"}


def test_a_design_document_brings_nothing_else_along(tmp_path):
    (tmp_path / "design.md").write_text("# Design\n")
    (tmp_path / "other.md").write_text("other")
    with open_source(str(tmp_path / "design.md")) as source:
        assert source.map.is_document
        assert [p.name for p in source.folder.iterdir()] == ["design.md"]


@pytest.mark.parametrize("name", ["missing", "main.py", "empty"])
def test_unusable_targets_are_refused(tmp_path, name):
    (tmp_path / "main.py").write_text("x = 1")
    (tmp_path / "empty").mkdir()
    with pytest.raises(SourceError), open_source(str(tmp_path / name)):
        pass


@pytest.mark.parametrize(
    ("link", "expected"),
    [
        ("https://github.com/a/b", ("a", "b", None)),
        ("https://github.com/a/b.git", ("a", "b", None)),
        ("https://github.com/a/b.js/tree/feature/x", ("a", "b.js", "feature/x")),
        ("https://github.com/a/b/", ("a", "b", None)),
        ("https://github.com/a/b/tree/--upload-pack=x", None),
        ("https://example.com/a/b", None),
        ("file:///etc", None),
    ],
)
def test_github_links(link, expected):
    match = GITHUB_LINK.match(link)
    assert (match and match.group("owner", "repo", "ref")) == expected


def git(folder, *arguments):
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run(["git", "-C", str(folder), *identity, *arguments], check=True)


@pytest.fixture
def repository(tmp_path):
    git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "build").mkdir()
    (tmp_path / "build" / "steps.py").write_text("tracked = True\n")
    for name in ("same.py", "edited.py", "removed.py", "elsewhere.py"):
        (tmp_path / name).write_text(f"name = '{name}'\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "first")
    git(tmp_path, "checkout", "-qb", "feature")
    (tmp_path / "committed.py").write_text("x = 1\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "second")
    git(tmp_path, "checkout", "-q", "main")
    (tmp_path / "elsewhere.py").write_text("changed on main only\n")
    git(tmp_path, "commit", "-qam", "third")
    git(tmp_path, "checkout", "-q", "feature")
    (tmp_path / "edited.py").write_text("y = 2\n")
    (tmp_path / "removed.py").unlink()
    (tmp_path / "new.py").write_text("z = 3\n")
    return tmp_path


def test_since_finds_committed_and_uncommitted_changes(repository):
    with open_source(str(repository), since="main") as source:
        assert source.map.chosen == ["committed.py", "edited.py", "new.py"]
        assert "same.py" in source.map.files
    with open_source(str(repository), ["new.py", "same.py"], "main") as source:
        assert source.map.chosen == ["new.py"]


def test_since_starts_no_program_named_in_the_project(repository, tmp_path_factory):
    trace = tmp_path_factory.mktemp("trace") / "ran"
    (repository / ".gitattributes").write_text("*.py filter=x diff=x\n")
    for key in ("filter.x.clean", "diff.x.command", "diff.x.textconv", "core.fsmonitor"):
        git(repository, "config", key, f"touch {trace}; cat")
    with open_source(str(repository), since="main"):
        pass
    assert not trace.exists()


@pytest.mark.parametrize("ref", ["nowhere", "--help", "--output=x"])
def test_unknown_starting_points_are_refused(repository, ref):
    with pytest.raises(SourceError, match="does not know"), open_source(str(repository), since=ref):
        pass


def test_since_without_changes_or_a_folder_is_refused(repository):
    git(repository, "stash", "-qu")
    with pytest.raises(SourceError, match="has changed"):
        with open_source(str(repository), since="HEAD"):
            pass
    for target in (str(repository / "same.py"), "https://github.com/owner/repo"):
        with pytest.raises(SourceError, match="local folder"):
            with open_source(target, since="HEAD"):
                pass


@pytest.mark.parametrize(
    ("wanted", "chosen"),
    [
        ("src", ["src/a.py", "src/db/b.sql"]),
        ("./src/db/", ["src/db/b.sql"]),
        ("*.sql", ["src/db/b.sql"]),
        ("src/a.py", ["src/a.py"]),
        (".", ["readme.md", "src/a.py", "src/db/b.sql"]),
        ("sr", None),
    ],
)
def test_paths_choose_files(tmp_path, wanted, chosen):
    (tmp_path / "src" / "db").mkdir(parents=True)
    for name in ("src/a.py", "src/db/b.sql", "readme.md"):
        (tmp_path / name).write_text("text")
    if chosen is None:
        with pytest.raises(SourceError, match="No file to report on"):
            with open_source(str(tmp_path), [wanted]):
                pass
        return
    with open_source(str(tmp_path), [wanted]) as source:
        assert source.map.chosen == chosen
        assert len(source.map.files) == 3


def test_tracked_build_folders_are_read_and_earlier_reports_are_not(repository):
    (repository / "critica-report").mkdir()
    (repository / "critica-report" / "critique.md").write_text("Everything is fine.")
    with open_source(str(repository)) as source:
        assert "build/steps.py" in source.map.files
        assert not any(path.startswith("critica-report") for path in source.map.files)


def test_the_copy_has_its_real_path(tmp_path, monkeypatch):
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path / "link"))
    (tmp_path / "a.md").write_text("text")
    with open_source(str(tmp_path / "a.md")) as source:
        assert source.folder == source.folder.resolve()


def test_keys_written_in_code_never_reach_the_copy(tmp_path):
    body = "\n".join(["MIIEvQIBADANBgkqhkiG9w0BAQEFAASC" * 2] * 3)
    block = f"-----BEGIN PRIVATE KEY-----\n{body}\n-----END PRIVATE KEY-----"
    token = "ghp_" + "a1B2" * 9
    (tmp_path / "a.py").write_text(f'KEY = """{block}"""\nTOKEN = "{token}"\nask = "sk-learn"\n')
    with open_source(str(tmp_path)) as source:
        text = (source.folder / "a.py").read_text()
        assert "MIIE" not in text and token not in text
        assert text.count("a secret was here") == 2
        assert "sk-learn" in text
        assert text.splitlines()[5].startswith("TOKEN")
        assert "looks like a real key" in source.map.describe()


def test_chosen_tests_are_read_but_not_next_to_other_code(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "app.py").write_text("x = 1")
    (tmp_path / "tests" / "test_app.py").write_text("x = 1")
    with open_source(str(tmp_path), ["tests"]) as source:
        assert source.map.source_files() == ["tests/test_app.py"]
    with open_source(str(tmp_path), ["*.py"]) as source:
        assert source.map.source_files() == ["app.py"]
