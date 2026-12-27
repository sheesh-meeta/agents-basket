import subprocess

import pytest

from agents_basket.agents.critic.source import GITHUB_LINK, SourceError, open_source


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
