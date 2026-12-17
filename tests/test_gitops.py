from deploy.gitops import (
    build_update_plan,
    discover_updater,
)
from deploy.models import GoSiteProject


def test_discover_updater_from_pyproject(tmp_path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        (
            '[project]\nname = "demo"\nversion = "0.1.0"\n'
            '[tool.deploy]\nupdater = ["uv", "run", "python", "-m", "demo.update"]\n'
        ),
        encoding="utf-8",
    )

    updater = discover_updater(tmp_path)

    assert updater == ("uv", "run", "python", "-m", "demo.update")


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
    assert plan.commands[0] == ("git", "reset", "--hard")
    assert plan.commands[1] == ("git", "-c", "gc.autoDetach=false", "pull", "--rebase")
    assert plan.commands[2] == ("go", "build", "-o", "wiki")
    assert plan.commands[3] == ("systemctl", "restart", "wiki.service")
