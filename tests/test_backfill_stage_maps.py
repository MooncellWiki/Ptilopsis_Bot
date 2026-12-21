import importlib.util
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from ptilopsis.jobs.stage import render_stage_map
from ptilopsis.utils.wiki import PageRevision, Wiki, WikiError
from ptilopsis.wikitext import MergeError

SCRIPT = Path(__file__).parent.parent / "scripts" / "backfill_stage_maps.py"
spec = importlib.util.spec_from_file_location("backfill_stage_maps", SCRIPT)
assert spec is not None and spec.loader is not None
maps = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = maps
spec.loader.exec_module(maps)

INFO = "{{普通关卡信息\n|关卡id=main_01-07\n|关卡类型=主线\n}}\n"
ENEMIES = "==敌方情报==\n{{敌方情报tips}}\n{{敌方情报|敌人1=甲}}\n"
LEVEL = "Obt/Main/level_main_01-07"
DEFERRED = ENEMIES.replace("甲}}", "甲|关卡模组任务off=1}}")
PREVIEW = render_stage_map(LEVEL, "main_01-07")


def test_cli_needs_an_explicit_scope_and_apply_flag(monkeypatch, tmp_path):
    runner = Mock()
    monkeypatch.setattr(maps.anyio, "run", runner)
    args = [str(SCRIPT), str(tmp_path)]
    for invalid in [[], ["--only", "授法", "--a"]]:
        monkeypatch.setattr(sys, "argv", args + invalid)
        with pytest.raises(SystemExit):
            maps.main()
    runner.assert_not_called()
    monkeypatch.setattr(sys, "argv", [*args, "--only", "授法"])
    maps.main()
    runner.assert_called_once_with(maps.run, tmp_path, ["授法"], [], False)


def test_insert_only_after_entire_section_and_preserve_manual_edits():
    before = (
        "<!--\n==敌方情报==\n{{普通关卡信息|关卡id=注释}}\n-->\n"
        + INFO.replace("主线", "主线\n|描述={{手写|关卡id=嵌套}}")
        + "==突袭==\n{{突袭关卡信息|关卡id=不取这个}}\n"
        + ENEMIES
        + "===补充===\n{{说明|\n==模板里的标题==\n}}\n"
        "<nowiki>\n==示例==\n</nowiki>\n手写文本<ref>注</ref>\n\n"
    )
    after = "==关卡内剧情==\n{{#invoke:IngameStory|list}}\n[[分类:普通难度关卡]]"
    text = before + after
    target = maps.locate(text)
    assert (target.stage_id, target.source) == ("main_01-07", "stage_table")
    updated = target.insert(text, LEVEL)
    assert updated == (
        before.replace(ENEMIES, DEFERRED) + PREVIEW + "\n{{关卡模组任务}}\n" + after
    )
    with pytest.raises(MergeError, match="已有 StageMap"):
        maps.locate(updated)


@pytest.mark.parametrize("manual", ["", "{{关卡模组任务|stage=1-7}}\n"])
def test_preserve_explicit_module_mission_settings(manual):
    before = INFO + DEFERRED + "保留人工说明\n"
    after = manual + "==关卡内剧情=="
    text = before + after
    assert maps.locate(text).insert(text, LEVEL) == before + PREVIEW + "\n" + after


@pytest.mark.parametrize("name", ["basic", "roguelike", "sandbox"])
def test_backfill_matches_new_page_output(name):
    path = Path(__file__).parent / "golden" / "stage" / f"{name}.wiki"
    new = path.read_text(encoding="utf-8")
    original = "".join(
        line
        for line in new.splitlines(keepends=True)
        if not line.startswith(
            (
                "|关卡模组任务off=",
                "==地图预览==",
                "{{#widget:StageMap",
                "{{关卡模组任务}}",
            )
        )
    )
    assert maps.locate(original).insert(original, "Obt/Test/level_normal") == new


@pytest.mark.parametrize("footer", ["", "[[分类:活动]]", "{{关卡导航}}"])
def test_last_section_preserves_newlines_and_places_map_before_footer(footer):
    text = "{{剿灭关卡信息|关卡ID=campaign_1}}\r\n== 敌人情报 ==\r\n正文"
    old = text + ("\r\n" + footer if footer else "")
    new = maps.locate(old).insert(old, "A/B")
    expected = (
        text + "\r\n==地图预览==\r\n{{#widget:StageMap|levelId=A/B|stageId=campaign_1}}"
    )
    assert new == expected + ("\r\n" + footer if footer else "")


@pytest.mark.parametrize(
    "text",
    [
        INFO,
        ENEMIES,
        INFO + INFO + ENEMIES,
        INFO + ENEMIES * 2,
        INFO + ENEMIES + "==地图预览==\n已有手写内容",
        INFO + ENEMIES + "{{ #Widget : stagemap |levelId=manual}}",
        INFO + ENEMIES + "{{未闭合",
        INFO + ENEMIES + "{{关卡模组任务}}",
        INFO + ENEMIES + "{{敌方情报|敌人1=乙}}",
        INFO + "<!--\n" + ENEMIES + "-->",
        INFO.replace("主线", "主线|关卡id=其他") + ENEMIES,
        INFO.replace("主线", "主线|战斗关卡=false") + ENEMIES,
    ],
)
def test_skip_ambiguous_or_existing_sections(text):
    with pytest.raises(MergeError):
        maps.locate(text)


@pytest.mark.parametrize(
    ("stage_type", "table", "data"),
    [
        (
            "悖论模拟",
            "handbook_info_table",
            {"handbookStageData": {"m": {"stageId": "k", "levelId": "a"}}},
        ),
        (
            "训练场",
            "story_review_meta_table",
            {
                "trainingCampData": {
                    "stageData": {"m": {"stageId": "k", "levelId": "a"}}
                }
            },
        ),
        (
            "全息作战矩阵",
            "crisis_v2_table",
            {
                "recalRuneData": {
                    "seasons": {
                        "s": {"stages": {"m": {"stageId": "k", "levelId": "a"}}}
                    }
                }
            },
        ),
        (
            "生息演算",
            "sandbox_perm_table",
            {
                "detail": {
                    "SANDBOX_V2": {
                        "s": {"stageData": {"m": {"stageId": "k", "levelId": "a"}}}
                    }
                }
            },
        ),
    ],
)
def test_special_tables(stage_type, table, data):
    text = INFO.replace("主线", stage_type).replace("main_01-07", "k") + ENEMIES
    source = maps.locate(text).source
    assert source == table
    typed = maps.TABLES[table].model.model_validate(data)
    assert list(maps.entries(source, typed)) == [("k", "a")]
    assert not list(maps.entries(source, maps.TABLES[table].model()))


def test_first_roguelike_and_crisis_use_their_own_sources():
    target = maps.locate(
        INFO.replace("main_01-07", "ro_n_1_1") + ENEMIES + "[[分类:集成战略关卡]]"
    )
    assert target.source == "roguelike_table"
    rogue = maps.TABLES[target.source].model.model_validate(
        {"stages": {"a": {"id": "ro_n_1_1", "levelId": "Activities/ACT12D6/x"}}}
    )
    assert list(maps.entries(target.source, rogue)) == [
        ("ro_n_1_1", "Activities/ACT12D6/x")
    ]
    crisis = maps.locate(INFO + ENEMIES + "[[分类:危机合约关卡]]")
    assert crisis.source == "crisis"
    data = {"info": {"mapStageDataMap": {"a": {"stageId": "k", "levelId": "a"}}}}
    assert list(maps.entries(crisis.source, data)) == [("k", "a")]


def snapshot(title, text=INFO + ENEMIES, *, redirect=False, model="wikitext"):
    return PageRevision(title, text, 42, "saved", "read", redirect, model)


@pytest.mark.anyio
async def test_cli_defaults_to_anonymous_diff_resolves_aliases_once(
    tmp_path, monkeypatch
):
    wiki = AsyncMock()
    wiki.resolve.return_value = {"授法": "ISW-DF 授法", "ISW-DF 授法": "ISW-DF 授法"}
    text = INFO.replace("main_01-07", "ro4_b_7") + ENEMIES + "==敌方装置==\n手写\n"
    page = snapshot("ISW-DF 授法", text)
    wiki.read_revisions.return_value = {page.title: page}
    factory = Mock(return_value=wiki)
    monkeypatch.setattr(maps, "Wiki", factory)
    monkeypatch.setattr(maps, "get_settings", Mock(side_effect=AssertionError))
    torappu = AsyncMock()
    torappu.latest_version.return_value.res_version = "test"
    data = {
        "details": {
            "rogue_4": {
                "stages": {
                    "boss": {
                        "id": "ro4_b_7",
                        "levelId": "regular",
                        "levelReplaceIds": ["first", "second"],
                    }
                }
            }
        }
    }
    torappu.fetch.return_value = json.dumps(data).encode()
    monkeypatch.setattr(maps, "TorappuClient", Mock(return_value=torappu))
    await maps.run(tmp_path, ["授法", page.title], [], False)
    factory.assert_called_once_with(maps.config.api_url, mode="dev")
    wiki.read_revisions.assert_awaited_once_with([page.title])
    wiki.edit_revision.assert_not_called()
    wiki.edit.assert_not_called()
    torappu.fetch.assert_awaited_once_with("test", "excel/roguelike_topic_table.json")
    diff = (tmp_path / "stage-maps.diff").read_text(encoding="utf-8")
    assert diff.count("+==地图预览==") == 1
    assert "+{{#widget:StageMap|levelId=first|stageId=ro4_b_7}}" in diff
    assert "r42" in diff
    assert json.loads((tmp_path / "report.json").read_text(encoding="utf-8")) == {
        page.title: "待补录"
    }


@pytest.mark.anyio
async def test_apply_only_unique_pages_and_respect_revision_conflict(
    tmp_path, monkeypatch
):
    wiki = Wiki("https://example.invalid/api.php", client=AsyncMock())
    pages = [
        snapshot("主线"),
        snapshot("重定向", redirect=True),
        snapshot("数据", model="json"),
        snapshot("已补录", INFO + ENEMIES + render_stage_map(LEVEL, "main_01-07")),
        snapshot("缺数据", INFO.replace("main_01-07", "absent") + ENEMIES),
        snapshot("歧义", INFO.replace("main_01-07", "ambiguous") + ENEMIES),
    ]
    wiki.read_revisions = AsyncMock(return_value={p.title: p for p in pages})
    wiki.edit = AsyncMock(side_effect=WikiError("editconflict", "changed"))
    monkeypatch.setattr(
        maps,
        "load_levels",
        AsyncMock(
            return_value={
                ("stage_table", "main_01-07"): {LEVEL},
                ("stage_table", "ambiguous"): {"a", "b"},
            }
        ),
    )
    await maps.backfill(
        wiki, tmp_path, [p.title for p in pages] + ["不存在"], apply=True
    )
    wiki.edit.assert_awaited_once()
    edit = wiki.edit.await_args.kwargs
    assert edit["title"] == "主线"
    assert (
        edit["nocreate"]
        and edit["baserevid"] == 42
        and edit["starttimestamp"] == "read"
    )
    assert edit["text"] == INFO + DEFERRED + PREVIEW + "\n{{关卡模组任务}}\n"
    report = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert len(report) == 7
    assert "冲突" in report["主线"]
    assert report["不存在"] == "页面不存在"
    assert report["已补录"] == "已有 StageMap"


@pytest.mark.anyio
async def test_category_preview_uses_server_continuation():
    wiki = AsyncMock()
    wiki._query.side_effect = [
        {
            "query": {"categorymembers": [{"title": "一"}]},
            "continue": {"cmcontinue": "next"},
        },
        {"query": {"categorymembers": [{"title": "二"}]}},
    ]
    assert await maps.category_titles(wiki, "分类:普通难度关卡") == ["一", "二"]
    assert wiki._query.await_args.args[0]["cmcontinue"] == "next"


@pytest.mark.anyio
async def test_repeated_run_and_pages_without_terminal_newline(tmp_path, monkeypatch):
    wiki = AsyncMock()
    wiki.edit_revision.return_value = True
    original = (INFO + ENEMIES).rstrip()
    wiki.read_revisions.return_value = {
        title: snapshot(title, original) for title in ["甲", "乙"]
    }
    monkeypatch.setattr(
        maps,
        "load_levels",
        AsyncMock(return_value={("stage_table", "main_01-07"): {LEVEL}}),
    )
    await maps.backfill(wiki, tmp_path, ["甲", "乙"], apply=True)
    assert wiki.edit_revision.await_count == 2
    diff = (tmp_path / "stage-maps.diff").read_text(encoding="utf-8")
    assert "\n--- 乙 (r42)\n" in diff
    updated = wiki.edit_revision.await_args.args[1]
    assert updated == INFO + DEFERRED + PREVIEW + "\n{{关卡模组任务}}"
    wiki.read_revisions.return_value = {"乙": snapshot("乙", updated)}
    await maps.backfill(wiki, tmp_path, ["乙"], apply=True)
    assert wiki.edit_revision.await_count == 2
    assert (tmp_path / "stage-maps.diff").read_bytes() == b""
