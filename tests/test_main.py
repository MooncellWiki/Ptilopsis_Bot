"""``ptil`` 命令行入口：参数解析与 ``--remote`` 自动提交行为。"""

import pytest
from click.exceptions import UsageError

import ptilopsis.__main__ as main_mod
from ptilopsis.__main__ import (
    MODE_JOBS,
    REMOTE_COMMIT_PATHS,
    REMOTE_VERSION_FILE,
    _push_remote,
    jobs_for,
)
from ptilopsis.jobs import discover_jobs
from ptilopsis.utils.data import YOSTAR_DIR


def test_expands_modes_in_declared_order() -> None:
    # 参数顺序不影响展开顺序,仍按 MODE_JOBS 的键顺序
    discover_jobs()
    assert jobs_for(("special", "new")) == [
        *MODE_JOBS["new"],
        *MODE_JOBS["special"],
    ]


def test_new_updates_avatars_once_after_operator_pages() -> None:
    discover_jobs()
    jobs = jobs_for(("new",))
    assert jobs.index("basic.run") < jobs.index("avatar.update")
    assert jobs_for(("new", "avatar.update")) == jobs


def test_regular_runs_story_once_after_review() -> None:
    discover_jobs()
    regular = jobs_for(("regular",))
    start = regular.index("story_review.run") + 1
    assert regular[start : start + 2] == ["story.pages", "story.navigation"]
    assert jobs_for(("regular", "story", "story.pages", "story.navigation")) == regular


def test_appends_job_names_after_modes() -> None:
    discover_jobs()
    assert jobs_for(("new", "relic.run")) == [*MODE_JOBS["new"], "relic.run"]


def test_dedupes_job_already_covered_by_mode() -> None:
    discover_jobs()
    assert jobs_for(("regular", "furni.run")) == MODE_JOBS["regular"]


def test_dedupes_repeated_job_names() -> None:
    discover_jobs()
    assert jobs_for(("relic.run", "relic.run")) == ["relic.run"]


def test_mode_jobs_only_references_registered_jobs() -> None:
    # MODE_JOBS 里的笔误同样在启动时就失败,而不是登录 Wiki 之后
    discover_jobs()
    for mode in MODE_JOBS:
        jobs_for((mode,))


def test_rejects_unknown_name() -> None:
    with pytest.raises(UsageError, match=r"unknown mode/job: nope\.run"):
        jobs_for(("regular", "nope.run"))


def test_empty_args() -> None:
    assert jobs_for(()) == []


def test_push_remote_noop_when_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, ...]] = []
    monkeypatch.setattr(main_mod, "_git", lambda *args: calls.append(args) or 0)

    _push_remote(False)

    assert calls == []


def test_push_remote_stages_and_commits_explicit_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, ...]] = []
    monkeypatch.setattr(main_mod, "_git", lambda *args: calls.append(args) or 0)

    _push_remote(True)

    assert REMOTE_COMMIT_PATHS == (REMOTE_VERSION_FILE, YOSTAR_DIR)
    assert calls == [
        ("add", "--", REMOTE_VERSION_FILE, YOSTAR_DIR),
        ("commit", "-m", "remote update", "--", REMOTE_VERSION_FILE, YOSTAR_DIR),
        ("push",),
    ]


def test_push_remote_skips_push_when_commit_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, ...]] = []

    def fake_git(*args: str) -> int:
        calls.append(args)
        return 1 if args[0] == "commit" else 0

    monkeypatch.setattr(main_mod, "_git", fake_git)

    _push_remote(True)

    assert calls == [
        ("add", "--", REMOTE_VERSION_FILE, YOSTAR_DIR),
        ("commit", "-m", "remote update", "--", REMOTE_VERSION_FILE, YOSTAR_DIR),
    ]
