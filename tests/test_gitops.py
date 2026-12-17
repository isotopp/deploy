import pytest

from deploy.gitops import build_update_plan, updater_from_toml
from deploy.models import GoSiteProject


def test_updater_from_toml() -> None:
    text = (
        '[project]\nname = "demo"\nversion = "0.1.0"\n'
        '[tool.deploy]\nupdater = ["uv", "run", "python", "-m", "demo.update"]\n'
    )

    assert updater_from_toml(text) == ("uv", "run", "python", "-m", "demo.update")
    assert updater_from_toml('[project]\nname = "demo"\n') is None


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ('a = 1\nsecret "value"\n', "not valid TOML (line 2, column 8)"),
        ("secret", "not valid TOML (end of document)"),
        ("a = " + "[" * 100_000, "not valid TOML"),
        ("a = " + "9" * 5_000, "not valid TOML"),
        ('a = "secret\udcff"', "not UTF-8 text"),
        ('[tool.deploy]\nupdater = ["a\\u0000b"]', "not valid: the updater contains a null"),
    ],
    ids=["syntax", "truncated", "nested", "number", "bytes", "null"],
)
def test_invalid_pyproject_is_explained_without_its_content(text, message) -> None:
    with pytest.raises(ValueError) as error:
        updater_from_toml(text)

    assert str(error.value).startswith(message)
    assert "secret" not in str(error.value)


def test_update_plan_for_go_site_builds_and_restarts_service(tmp_path) -> None:
    working_tree = tmp_path / "home" / "wiki" / "checkout"
    working_tree.mkdir(parents=True)
    project = GoSiteProject(
        name="wiki",
        project_type="go_site",
        hostname="wiki.snackbag.net",
        source_type="git",
        source="git@github.com:snackbag/wiki.git",
        username="wiki",
        project_dir="checkout",
        upstream_port=3001,
        home=str(working_tree.parent),
    )

    plan = build_update_plan(project)

    assert plan.supported is True
    assert plan.pull_commands == (
        ("git", "reset", "--hard"),
        ("git", "-c", "gc.autoDetach=false", "pull", "--rebase"),
    )
    assert plan.build_commands == (("go", "build", "-o", "wiki"),)
    assert plan.restart_command == ("systemctl", "restart", "wiki.service")
