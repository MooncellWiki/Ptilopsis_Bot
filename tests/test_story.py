from collections.abc import Iterable
from dataclasses import replace

import pytest

from ptilopsis.gamedata.character_table import CharacterData
from ptilopsis.gamedata.roguelike_topic_table import RoguelikeTopicTable
from ptilopsis.gamedata.sandbox_perm_table import SandboxPermTable
from ptilopsis.gamedata.stage_table import StageTable
from ptilopsis.gamedata.story_review_meta_table import StoryReviewMetaTable
from ptilopsis.gamedata.story_review_table import StoryReviewTable
from ptilopsis.jobs._story_catalog import RULES_PATH, Script, StoryRules, build_catalog
from ptilopsis.jobs._story_display_titles import (
    DisplayTitleRules,
    build_display_titles,
)
from ptilopsis.jobs._story_wikitext import (
    DATA_REFERENCE,
    add_display_title,
    add_story_fields,
    render_story,
)
from ptilopsis.jobs.story import _sync_story, display_titles
from ptilopsis.utils.wiki import PageRevision, Wiki


def test_catalog_uses_live_title_review_metadata_and_special_scripts() -> None:
    rules = StoryRules.model_validate_json(RULES_PATH.read_bytes())
    variation = "obt/main/level_main_15-15_end_variation01"
    renamed = "obt/main/level_main_06-14_beg"
    review = StoryReviewTable.validate_python(
        {
            "main_15": {
                "name": "离解复合",
                "actType": "MAIN_STORY",
                "infoUnlockDatas": [
                    {
                        "storyId": "main_15_level_main_15-15_end_variation01",
                        "storyCode": "15-17",
                        "storyName": "“她”",
                        "avgTag": "幕间",
                        "storyTxt": variation,
                    }
                ],
            },
            "main_6": {
                "name": "局部坏死",
                "actType": "MAIN_STORY",
                "infoUnlockDatas": [
                    {
                        "storyCode": "6-16",
                        "storyName": "黑兔子,白兔子",
                        "avgTag": "行动前",
                        "storyTxt": renamed,
                    }
                ],
            },
            "story_otter_set_1": {
                "infoUnlockDatas": [
                    {"storyTxt": "obt/memory/story_otter_1_1"},
                    {"storyTxt": "obt/memory/story_otter_1_2"},
                ],
            },
        }
    )
    catalog = build_catalog(
        review,
        {"char_242_otter": CharacterData(name="梅尔")},
        rules,
        {renamed: {"6-16 黑兔子，白兔子/BEG"}},
        set(),
        stages=StageTable(),
        roguelike=RoguelikeTopicTable(),
        sandbox=SandboxPermTable(),
    )
    story = catalog.stories[variation]
    assert story.title == "15-17 “她”/END/SP1"
    assert story.group == "离解复合"
    assert catalog.stories[renamed].title == "6-16 黑兔子，白兔子/BEG"
    assert catalog.stories["obt/memory/story_otter_1_2"].title == "梅尔/干员密录/1-2"
    ending = catalog.stories["obt/roguelike/ro6/level_rogue6_ending_4"]
    assert (ending.title, ending.kind) == ("RO6-END-4/NBT", "剧情")
    assert "obt/roguelike/ro6/level_rogue6_ending_5" not in catalog.stories


def test_catalog_derives_ministory_and_archive_pages_from_game_tables() -> None:
    rules = StoryRules.model_validate_json(RULES_PATH.read_bytes())
    mini_path = "activities/act4d0/level_act4d0_st01"
    rogue_path = "obt/roguelike/ro5/level_rogue5_ending_1"
    sandbox_path = "obt/sandboxperm/sandbox_2/sandbox_2_xb2smy"
    review = StoryReviewTable.validate_python(
        {
            "act4d0": {
                "name": "战地秘闻",
                "actType": "MINI_STORY",
                "infoUnlockDatas": [
                    {"storyName": "测试幕间", "storySort": 1, "storyTxt": mini_path}
                ],
            }
        }
    )
    stages = StageTable.model_validate(
        {"stages": {"act4d0_01": {"code": "SW-EV-1", "zoneId": "main_1"}}}
    )
    roguelike = RoguelikeTopicTable.model_validate(
        {
            "topics": {"rogue_5": {"name": "岁的界园志异"}},
            "details": {
                "rogue_5": {
                    "archiveComp": {
                        "endbook": {
                            "endbook": {
                                "endbook_rogue_5_1": {
                                    "endingId": "ro5_ending_1",
                                    "avgId": rogue_path.upper(),
                                    "hasAvg": True,
                                }
                            }
                        }
                    }
                }
            },
        }
    )
    sandbox = SandboxPermTable.model_validate(
        {
            "basicInfo": {"sandbox_2": {"topicName": "重启锚点"}},
            "detail": {
                "SANDBOX_V3": {
                    "sandbox_2": {
                        "archiveQuestData": {
                            "story_5": {
                                "avgDataList": [{"avgId": sandbox_path.upper()}]
                            }
                        }
                    }
                }
            },
        }
    )
    catalog = build_catalog(
        review,
        {},
        rules,
        {sandbox_path: {"已有生息演算页"}},
        set(),
        stages=stages,
        roguelike=roguelike,
        sandbox=sandbox,
    )

    assert catalog.stories[mini_path].title == "SW-ST1 测试幕间/NBT"
    assert catalog.stories[rogue_path] == Script(
        rogue_path, "RO5-END-1/NBT", "剧情", "岁的界园志异"
    )
    assert catalog.stories[sandbox_path] == Script(
        sandbox_path, "已有生息演算页", "剧情", "重启锚点"
    )


STORY = Script(
    "obt/main/level_main_00-01_beg",
    "0-1 坍塌/BEG",
    "主线",
    "黑暗时代·上",
)


def test_backfill_only_touches_empty_fields_on_the_simulator_call() -> None:
    original = (
        "手工序言\n{{剧情模拟器\n"
        "|音频数据={{Widget:Data_Audio}}\n|剧情类型=\n|剧情分组=人工分组\n"
        "|文本数据=\n[Dialog]\n}}\n{{剧情导航}}\n手工附注"
    )
    updated = add_story_fields(original, STORY)
    assert updated is not None
    assert "|文本路径=obt/main/level_main_00-01_beg" in updated
    assert "|剧情类型=主线\n|剧情分组=人工分组" in updated
    assert updated.startswith("手工序言\n")
    assert updated.endswith("|文本数据=\n[Dialog]\n}}\n{{剧情导航}}\n手工附注")
    assert add_story_fields(updated, STORY) == updated
    assert add_story_fields(updated, replace(STORY, path="obt/main/other")) is None


class CaptureWiki(Wiki):
    def __init__(self, *pages: PageRevision) -> None:
        self.pages = {page.title: page for page in pages}
        self.edits = []
        self.mode = "product"

    async def read_revisions(self, titles: Iterable[str]) -> dict[str, PageRevision]:
        return {title: self.pages[title] for title in titles if title in self.pages}

    async def edit(self, **kwargs):
        self.edits.append(kwargs)
        return {"edit": {"result": "Success"}}


def revision(title: str, text: str, contentmodel: str = "wikitext") -> PageRevision:
    return PageRevision(title, text, 123, "base", "start", False, contentmodel)


@pytest.mark.anyio
async def test_story_with_signature_creates_plain_text_before_linking() -> None:
    wiki = CaptureWiki()
    await _sync_story(wiki, STORY, None, "[Dialog]\n~~~~", "显示标题")
    data, parent = wiki.edits
    assert (data["title"], data["contentmodel"], data["text"]) == (
        f"{STORY.title}/data",
        "text",
        "[Dialog]\n~~~~",
    )
    assert data["createonly"] and parent["createonly"]
    assert DATA_REFERENCE in parent["text"]
    assert parent["text"].startswith(
        "{{DISPLAYTITLE:显示标题}}\n{{剧情模拟器|文本路径="
    )
    assert all(
        key not in parent["text"] for key in ("图片数据=", "角色数据=", "音频数据=")
    )


@pytest.mark.anyio
async def test_explicit_script_refresh_preserves_manual_wikitext_and_data_model() -> (
    None
):
    original = render_story(STORY, "unused", subpage=True)
    parent = revision(STORY.title, f"手工前言\n{original}\n手工附注")
    data = revision(f"{STORY.title}/data", "[Dialog]\n~~~~", "text")
    wiki = CaptureWiki(parent, data)
    await _sync_story(wiki, STORY, parent, "[Dialog]\n屏幕上有一行字")
    [edit] = wiki.edits
    assert edit["title"] == data.title and edit["baserevid"] == data.revid
    assert edit["nocreate"] and edit["text"] == "[Dialog]\n屏幕上有一行字"


def test_add_display_title_preserves_an_existing_localized_title() -> None:
    original = render_story(STORY, "[Dialog]", subpage=False)
    assert (
        add_display_title(original, "新标题") == "{{DISPLAYTITLE:新标题}}\n" + original
    )
    manual = "{{显示标题:人工标题}}\n" + original
    assert add_display_title(manual, "新标题") == manual


@pytest.mark.anyio
async def test_display_title_migration_writes_story_page_at_its_revision() -> None:
    prologue_path = "obt/guide/beg/0_welcome_to_guide"
    archive_path = "obt/roguelike/ro5/level_rogue5_ending_1"
    rules = DisplayTitleRules(
        backfill=["W2G/BEG", "G2H/END"],
        overrides={"EP09/ENTRY": "EP09 前情提要", "人工页": "迁移标题"},
    )
    review = StoryReviewTable.validate_python(
        {
            "main_0": {
                "infoUnlockDatas": [
                    {"storyTxt": prologue_path, "storyName": " 序章·上 "},
                    {"storyTxt": "obt/guide/conflict", "storyName": "标题一"},
                    {"storyTxt": "obt/guide/conflict", "storyName": "标题二"},
                    {"storyTxt": "obt/guide/unsafe", "storyName": "标题|额外参数"},
                ]
            }
        }
    )
    archives = StoryReviewMetaTable.model_validate(
        {
            "actArchiveResData": {
                "avgs": {
                    "ending": {"contentPath": archive_path.upper(), "desc": "依律镇抚"}
                }
            }
        }
    )
    titles = build_display_titles(
        rules, review, archives, RoguelikeTopicTable(), SandboxPermTable()
    )
    assert titles.for_page("新页", archive_path) == "依律镇抚"
    assert titles.for_page("新页", "obt/guide/conflict") is None
    assert titles.for_page("新页", "obt/guide/unsafe") is None
    body = render_story(replace(STORY, path=prologue_path), "[Dialog]", subpage=False)
    prologue = revision("W2G/BEG", body)
    wrong_script = revision("G2H/END", body.replace(prologue_path, STORY.path))
    override = revision("EP09/ENTRY", body)
    manual = revision("人工页", "{{DISPLAYTITLE:人工标题}}\n" + body)
    outside_scope = revision("另一页", body)
    wiki = CaptureWiki(prologue, wrong_script, override, manual, outside_scope)
    await display_titles.func(wiki, titles)
    derived_edit, override_edit = wiki.edits
    assert derived_edit["title"] == prologue.title
    assert derived_edit["baserevid"] == prologue.revid
    assert derived_edit["nocreate"]
    assert derived_edit["text"] == "{{DISPLAYTITLE:序章·上}}\n" + body
    assert override_edit["text"] == "{{DISPLAYTITLE:EP09 前情提要}}\n" + body
