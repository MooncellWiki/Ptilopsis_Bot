import importlib.util
import json
import sys
from collections import defaultdict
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


def catalog_of(
    levels: dict[tuple[str, str], set[str]],
    *,
    source_errors: dict[str, str] | None = None,
    scene_pairs: dict[str, str] | None = None,
    multiplay_hard_ids: set[str] | None = None,
    res_version: str | None = "test",
):
    return maps.LevelCatalog(
        levels=defaultdict(set, levels),
        source_errors=dict(source_errors or {}),
        scene_pairs=scene_pairs if scene_pairs is not None else {},
        multiplay_hard_ids=set(multiplay_hard_ids or ()),
        res_version=res_version,
    )


def all_available(level_ids, _catalog, *, client=None):
    return dict.fromkeys(level_ids, ("available", None))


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


def test_comment_and_case_handling_in_template_params():
    # 参数名或值里的 HTML 注释按 MediaWiki 语义剥离，不能重新打开人工关闭的模组任务
    commented_off = (
        INFO + "==敌方情报==\n{{敌方情报|敌人1=甲|关卡模组任务off<!--手动关闭-->=1}}\n"
    )
    target = maps.locate(commented_off)
    assert target.defer_at is None
    assert target.insert(commented_off, LEVEL) == commented_off + PREVIEW + "\n"

    # MediaWiki 模板参数区分大小写：大写 OFF 在站内并未关闭模组任务，仍需补小写 off=1
    upper_off = INFO + "==敌方情报==\n{{敌方情报|敌人1=甲|关卡模组任务OFF=1}}\n"
    target = maps.locate(upper_off)
    assert target.defer_at is not None
    updated = target.insert(upper_off, LEVEL)
    assert "|关卡模组任务OFF=1|关卡模组任务off=1}}" in updated
    assert "{{关卡模组任务}}" in updated

    # 战斗关卡=false 后跟注释仍识别为非战斗关
    story = INFO.replace("主线", "主线|战斗关卡=false<!--剧情关-->") + ENEMIES
    with pytest.raises(MergeError, match="非战斗"):
        maps.locate(story)


def test_benign_noinclude_and_infobox_tabber_are_allowed():
    recal = (
        "{{pathnav2|关卡一览}}\n"
        "<noinclude>{{DISPLAYTITLE:全息11-6 #演绎文明}}</noinclude>\n"
        + INFO.replace("主线", "全息作战矩阵").replace("main_01-07", "recal_1")
        + ENEMIES
    )
    assert maps.locate(recal).source == "crisis_v2_table"

    sandbox = (
        "{{普通关卡信息\n|关卡id=sandbox_1_01\n|关卡类型=生息演算\n"
        "|特殊地图=<tabber>实景地图=图|-|全地图={{#Widget:XbMapViewer}}</tabber>\n}}\n"
        + ENEMIES
    )
    assert maps.locate(sandbox).source == "sandbox_perm_table"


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
        INFO + ENEMIES + "==地图预览<!--编辑说明-->==\n已有手写内容",
        INFO + ENEMIES + "===地图预览===\n已有手写内容",
        INFO + ENEMIES + "{{ #Widget : stagemap |levelId=manual}}",
        INFO + ENEMIES + "{{未闭合",
        INFO + ENEMIES + "{{关卡模组任务}}",
        INFO + ENEMIES + "{{敌方情报|敌人1=乙}}",
        INFO + ENEMIES + "{{敌方情报|敌人1=乙|关卡模组任务off=1}}",
        INFO
        + "==敌方情报==\n{{关卡模组任务|stage=1-7}}\n"
        + "{{敌方情报|敌人1=甲|关卡模组任务off=1}}\n",
        INFO + DEFERRED + "{{关卡模组任务}}\n手写正文\n==关卡内剧情==",
        INFO + "==敌方情报==\n{{折叠面板|内容={{敌方情报|敌人1=甲}}}}\n",
        INFO + "==敌方情报==\n{{敌方情报|敌人1=甲|关卡模组任务off={{#if:|1|}}}}\n",
        INFO
        + "==敌方情报==\n<tabber>普通=\n{{敌方情报|敌人1=甲}}\n"
        + "|-|突袭=\n==详细说明==\n正文\n</tabber>\n==注释与链接==",
        INFO + "<includeonly>\n" + ENEMIES + "</includeonly>\n==注释与链接==",
        INFO + "<!--\n" + ENEMIES + "-->",
        INFO.replace("主线", "主线|关卡id=其他") + ENEMIES,
        INFO.replace("主线", "主线|战斗关卡=false") + ENEMIES,
        INFO + ENEMIES + "==关卡内剧情==\n{{关卡模组任务}}\n",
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


def test_first_roguelike_sandbox_and_crisis_routing():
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

    # 危机合约支持中英文分类且忽略注释里的分类
    for cat in ("[[分类:危机合约关卡]]", "[[Category:危机合约关卡]]"):
        crisis = maps.locate(INFO + ENEMIES + cat)
        assert crisis.source == "crisis"
    commented_cat = maps.locate(INFO + ENEMIES + "<!-- [[分类:危机合约关卡]] -->")
    assert commented_cat.source == "stage_table"
    data = {"info": {"mapStageDataMap": {"a": {"stageId": "k", "levelId": "a"}}}}
    assert list(maps.entries("crisis", data)) == [("k", "a")]

    # 初代生息演算路由到 sandbox_table；三代多区块直接跳过
    sb0 = maps.locate(
        INFO.replace("主线", "生息演算").replace("main_01-07", "sandbox_0_01") + ENEMIES
    )
    assert sb0.source == "sandbox_table"
    sb0_data = {
        "sandboxActTables": {
            "act1sandbox": {
                "stageDatas": {
                    "sandbox_0_01": {
                        "stageId": "sandbox_0_01",
                        "levelId": "Activities/ACT1SANDBOX/level_sandbox_01",
                    }
                }
            }
        }
    }
    assert list(maps.entries("sandbox_table", sb0_data)) == [
        ("sandbox_0_01", "Activities/ACT1SANDBOX/level_sandbox_01")
    ]
    with pytest.raises(MergeError, match="多区块"):
        maps.locate(
            INFO.replace("主线", "生息演算").replace("main_01-07", "sandbox_2_01")
            + ENEMIES
        )

    with pytest.raises(ValueError, match="未知关卡来源"):
        list(maps.entries("unknown_source", {}))


def snapshot(title, text=INFO + ENEMIES, *, redirect=False, model="wikitext", ns=0):
    return PageRevision(title, text, 42, "saved", "read", redirect, model, ns)


@pytest.mark.anyio
async def test_cli_defaults_to_anonymous_diff_uses_last_roguelike_replacement(
    tmp_path, monkeypatch
):
    wiki = AsyncMock()
    wiki.resolve.return_value = {
        "坏邻居": "ISW-NO 坏邻居",
        "ISW-NO 坏邻居": "ISW-NO 坏邻居",
    }
    text = INFO.replace("main_01-07", "ro4_n_1_1") + ENEMIES + "==地图装置==\n手写\n"
    page = snapshot("ISW-NO 坏邻居", text)
    wiki.read_revisions.return_value = {page.title: page}
    factory = Mock(return_value=wiki)
    monkeypatch.setattr(maps, "Wiki", factory)
    monkeypatch.setattr(maps, "get_settings", Mock(side_effect=AssertionError))
    torappu = AsyncMock()
    torappu.latest_version.return_value.res_version = "test"
    roguelike_data = {
        "details": {
            "rogue_4": {
                "stages": {
                    "ro4_n_1_1": {
                        "id": "ro4_n_1_1",
                        "levelId": "Obt/Roguelike/RO4/level_rogue4_1-1",
                        "levelReplaceIds": [
                            "Obt/Roguelike/RO4/LevelReplacers/level_rogue4_1-1_r1",
                            "Obt/Roguelike/RO4/LevelReplacers/level_rogue4_1-1_r2",
                        ],
                    }
                }
            }
        }
    }

    async def fake_fetch(version: str, path: str) -> bytes:
        assert version == "test"
        if path == "excel/roguelike_topic_table.json":
            return json.dumps(roguelike_data).encode()
        if path == "battle/battle_misc_table.json":
            return b'{"levelScenePairs": {}}'
        raise FileNotFoundError(path)

    torappu.fetch.side_effect = fake_fetch
    torappu.exists.return_value = True
    monkeypatch.setattr(maps, "TorappuClient", Mock(return_value=torappu))
    await maps.run(tmp_path, ["坏邻居", page.title], [], False)
    factory.assert_called_once_with(maps.config.api_url, mode="dev")
    wiki.read_revisions.assert_awaited_once_with([page.title])
    wiki.edit_revision.assert_not_called()
    wiki.edit.assert_not_called()
    diff = (tmp_path / "stage-maps.diff").read_text(encoding="utf-8")
    assert diff.count("+==地图预览==") == 1
    assert (
        "+{{#widget:StageMap|levelId=Obt/Roguelike/RO4/LevelReplacers/level_rogue4_1-1_r2|stageId=ro4_n_1_1}}"
        in diff
    )
    assert "r42" in diff
    assert json.loads((tmp_path / "report.json").read_text(encoding="utf-8")) == {
        page.title: "待补录"
    }


@pytest.mark.anyio
async def test_verify_levels_checks_scene_pair_archive_fallback_and_errors():
    client = AsyncMock()
    scene_key = "Activities/ACT21side/Mission/level_act21side_01_m"
    scene_actual = "Activities/ACT21side/level_act21side_01"
    catalog = catalog_of(
        {},
        scene_pairs={scene_key.lower(): scene_actual},
        res_version="v1",
    )

    async def fake_exists(ver: str, path: str) -> bool:
        if path == "levels/activities/act21side/level_act21side_01.json":
            return ver == "all"
        if path == "levels/obt/main/only_latest.json":
            return ver == "v1"
        if path == "levels/activities/act12d6/missing.json":
            return False
        if path == "levels/obt/main/all_err_latest_ok.json":
            if ver == "all":
                raise RuntimeError("502")
            return True
        if path == "levels/obt/main/all_err_latest_404.json":
            if ver == "all":
                raise RuntimeError("502")
            return False
        return False

    client.exists.side_effect = fake_exists
    got = await maps.verify_levels(
        [
            scene_key,
            "Obt/Main/only_latest",
            "Activities/ACT12D6/missing",
            "Obt/Main/all_err_latest_ok",
            "Obt/Main/all_err_latest_404",
        ],
        catalog,
        client=client,
    )
    assert got[scene_key] == ("available", None)
    assert got["Obt/Main/only_latest"] == ("available", None)
    assert got["Activities/ACT12D6/missing"] == ("missing", None)
    assert got["Obt/Main/all_err_latest_ok"] == ("available", None)
    assert got["Obt/Main/all_err_latest_404"] == ("error", "502")


@pytest.mark.anyio
async def test_apply_filters_non_mainspace_missing_files_multiplay_and_partial_errors(
    tmp_path, monkeypatch
):
    wiki = Wiki("https://example.invalid/api.php", client=AsyncMock())
    pages = [
        snapshot("冲突页"),
        snapshot("模板:示例/doc", ns=10),
        snapshot("重定向", redirect=True),
        snapshot("数据", model="json"),
        snapshot("已补录", INFO + ENEMIES + render_stage_map(LEVEL, "main_01-07")),
        snapshot("缺数据", INFO.replace("main_01-07", "absent") + ENEMIES),
        snapshot("歧义", INFO.replace("main_01-07", "ambiguous") + ENEMIES),
        snapshot("双404", INFO.replace("main_01-07", "gone") + ENEMIES),
        snapshot("联机困难", INFO.replace("main_01-07", "act2multi_ex01") + ENEMIES),
        snapshot(
            "危机合约",
            INFO.replace("main_01-07", "level_rune_01-01")
            + ENEMIES
            + "[[Category:危机合约关卡]]",
        ),
        snapshot(
            "映射关",
            INFO.replace("main_01-07", "act21side_01_m") + ENEMIES,
        ),
        snapshot("受保护页", INFO.replace("main_01-07", "protected_stage") + ENEMIES),
        snapshot("成功页", INFO.replace("main_01-07", "ok_stage") + ENEMIES),
    ]
    wiki.read_revisions = AsyncMock(return_value={p.title: p for p in pages})

    async def fake_edit(**kwargs):
        title = kwargs["title"]
        if title == "冲突页":
            raise WikiError("editconflict", "changed")
        if title == "受保护页":
            raise WikiError("protectedpage", "sysop only")
        if title == "映射关":
            return {"edit": {"result": "Failure", "captcha": {}}}
        return {"edit": {"result": "Success"}}

    wiki.edit = AsyncMock(side_effect=fake_edit)
    scene_key = "Activities/ACT21side/Mission/level_act21side_01_m"
    scene_actual = "Activities/ACT21side/level_act21side_01"
    monkeypatch.setattr(maps, "TorappuClient", Mock(return_value=AsyncMock()))
    monkeypatch.setattr(
        maps,
        "load_levels",
        AsyncMock(
            return_value=catalog_of(
                {
                    ("stage_table", "main_01-07"): {LEVEL},
                    ("stage_table", "ambiguous"): {"a", "b"},
                    ("stage_table", "gone"): {"Activities/ACT12D6/gone"},
                    ("stage_table", "act2multi_ex01"): {
                        "Activities/ACT2MULTI/level_act2multi_01"
                    },
                    ("stage_table", "act21side_01_m"): {scene_key},
                    ("stage_table", "protected_stage"): {"Obt/Main/p"},
                    ("stage_table", "ok_stage"): {"Obt/Main/ok"},
                },
                source_errors={
                    "crisis": "数据源 crisis 当前无可用关卡映射（休赛期或表为空）"
                },
                scene_pairs={scene_key.lower(): scene_actual},
                multiplay_hard_ids={"act2multi_ex01"},
            )
        ),
    )

    async def fake_verify(level_ids, catalog, *, client=None):
        return {
            lid: ("missing", None)
            if lid == "Activities/ACT12D6/gone"
            else ("available", None)
            for lid in level_ids
        }

    monkeypatch.setattr(maps, "verify_levels", fake_verify)

    await maps.backfill(
        wiki, tmp_path, [p.title for p in pages] + ["不存在"], apply=True
    )
    report = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert "冲突" in report["冲突页"]
    assert report["模板:示例/doc"] == "非主名字空间页面，跳过"
    assert report["不存在"] == "页面不存在"
    assert report["已补录"] == "已有 StageMap"
    assert report["双404"] == "torappu 缺少关卡文件 Activities/ACT12D6/gone"
    assert report["联机困难"] == "联机困难关卡暂不支持 StageMap 显式难度"
    assert "休赛期" in report["危机合约"]
    # Failure 响应不会误报为“已补录”，受保护页失败后仍继续处理并保留最终 report.json
    assert report["映射关"].startswith("写入失败（editfailed）")
    assert report["受保护页"].startswith("写入失败（protectedpage）")
    assert report["成功页"] == "已补录"
    # 映射关写入 diff 时仍保留原始 levelId（而非替换后的 actual levelId）
    diff = (tmp_path / "stage-maps.diff").read_text(encoding="utf-8")
    assert (
        "+{{#widget:StageMap|levelId=Activities/ACT21side/Mission/level_act21side_01_m|stageId=act21side_01_m}}"
        in diff
    )


@pytest.mark.anyio
async def test_global_edit_error_still_persists_partial_report(tmp_path, monkeypatch):
    wiki = AsyncMock()
    wiki.read_revisions.return_value = {
        "甲": snapshot("甲"),
        "乙": snapshot("乙"),
        "丙": snapshot("丙"),
    }
    wiki.edit_revision.side_effect = [True, WikiError("readonly", "db locked")]
    monkeypatch.setattr(maps, "TorappuClient", Mock(return_value=AsyncMock()))
    monkeypatch.setattr(
        maps,
        "load_levels",
        AsyncMock(return_value=catalog_of({("stage_table", "main_01-07"): {LEVEL}})),
    )
    monkeypatch.setattr(maps, "verify_levels", AsyncMock(side_effect=all_available))

    with pytest.raises(WikiError, match="readonly"):
        await maps.backfill(wiki, tmp_path, ["甲", "乙", "丙"], apply=True)

    report = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert report["甲"] == "已补录"
    assert report["乙"].startswith("写入失败（readonly）")
    assert report["丙"] == "待补录"


@pytest.mark.anyio
async def test_load_levels_isolates_source_failure():
    client = AsyncMock()
    client.latest_version.return_value.res_version = "v1"

    async def fake_fetch(ver: str, path: str) -> bytes:
        if path == "excel/stage_table.json":
            return json.dumps(
                {"stages": {"main_01-07": {"stageId": "main_01-07", "levelId": LEVEL}}}
            ).encode()
        if path == "excel/story_review_meta_table.json":
            raise FileNotFoundError(path)
        if path == "battle/battle_misc_table.json":
            return b'{"levelScenePairs": {}}'
        if path == "excel/activity_table.json":
            return json.dumps(
                {
                    "activity": {
                        "MULTIPLAY_V3": {
                            "act2multi": {
                                "mapDataDict": {
                                    "act2multi_01": {"modeId": "m1"},
                                    "act2multi_ex01": {"modeId": "m2"},
                                },
                                "mapTypeDataDict": {
                                    "m1": {"difficulty": "ORDINARY"},
                                    "m2": {"difficulty": "DIFFICULTY"},
                                },
                            }
                        }
                    }
                }
            ).encode()
        raise FileNotFoundError(path)

    client.fetch.side_effect = fake_fetch
    catalog = await maps.load_levels(
        {"stage_table", "story_review_meta_table"}, client=client
    )
    assert catalog.levels[("stage_table", "main_01-07")] == {LEVEL}
    assert "story_review_meta_table" in catalog.source_errors
    assert catalog.multiplay_hard_ids == {"act2multi_ex01"}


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
    monkeypatch.setattr(maps, "TorappuClient", Mock(return_value=AsyncMock()))
    monkeypatch.setattr(
        maps,
        "load_levels",
        AsyncMock(return_value=catalog_of({("stage_table", "main_01-07"): {LEVEL}})),
    )
    monkeypatch.setattr(maps, "verify_levels", AsyncMock(side_effect=all_available))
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
