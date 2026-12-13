from collections.abc import Iterable
from dataclasses import replace
from unittest.mock import Mock

import pytest

from ptilopsis.__main__ import jobs_for
from ptilopsis.gamedata.character_table import CharacterData
from ptilopsis.gamedata.roguelike_topic_table import RoguelikeTopicTable
from ptilopsis.gamedata.sandbox_perm_table import SandboxPermTable
from ptilopsis.gamedata.stage_table import StageTable
from ptilopsis.gamedata.story_review_meta_table import StoryReviewMetaTable
from ptilopsis.gamedata.story_review_table import (
    StoryReviewGroupClientData,
    StoryReviewTable,
)
from ptilopsis.jobs._story_catalog import (
    NavigationEntry,
    Script,
    StoryCatalog,
    build_catalog,
)
from ptilopsis.jobs._story_display_titles import (
    StoryDisplayTitles,
    build_display_titles,
)
from ptilopsis.jobs._story_rules import RULES_PATH, StoryRules
from ptilopsis.jobs._story_wikitext import DATA_REFERENCE
from ptilopsis.jobs.story import navigation, pages
from ptilopsis.utils.data import GameData
from ptilopsis.utils.job import SkipJob, registered_jobs
from ptilopsis.utils.wiki import PageRevision, Wiki


def test_story_exposes_only_page_creation_and_navigation() -> None:
    assert jobs_for(("story",)) == ["story.pages", "story.navigation"]
    assert {job.name for job in registered_jobs() if job.name.startswith("story.")} == {
        "story.pages",
        "story.navigation",
    }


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
        stages=StageTable(),
        roguelike=RoguelikeTopicTable(),
        sandbox=SandboxPermTable(),
        titles=StoryDisplayTitles({}, {}),
    )
    story = catalog.stories[variation]
    assert story.title == "15-17 “她”/END/SP1"
    assert story.group == "离解复合"
    assert catalog.stories[renamed].title == "6-16 黑兔子，白兔子/BEG"
    assert catalog.published_paths == {renamed}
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
            },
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
                                    "title": "测试结局",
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
        stages=stages,
        roguelike=roguelike,
        sandbox=sandbox,
        titles=build_display_titles(
            rules, review, StoryReviewMetaTable(), roguelike, sandbox
        ),
    )

    assert catalog.stories[mini_path].title == "SW-ST1 测试幕间/NBT"
    assert catalog.stories[rogue_path] == Script(
        rogue_path, "RO5-END-1/NBT", "剧情", "岁的界园志异"
    )
    assert catalog.stories[sandbox_path] == Script(
        sandbox_path, "已有生息演算页", "剧情", "重启锚点"
    )
    groups = {group.name: group.rows for group in catalog.activities}
    assert groups["战地秘闻"]["剧情"] == [NavigationEntry(mini_path, "测试幕间")]
    assert groups["集成战略"]["岁的界园志异"] == [
        NavigationEntry("obt/roguelike/ro5/level_rogue5_entry", "序章"),
        NavigationEntry(rogue_path, "测试结局"),
    ]
    assert groups["生息演算"]["重启锚点"] == [
        NavigationEntry(sandbox_path, "已有生息演算页")
    ]


STORY = Script(
    "obt/main/level_main_00-01_beg",
    "0-1 坍塌/BEG",
    "主线",
    "黑暗时代·上",
)
TITLES = StoryDisplayTitles({}, {STORY.path: "显示标题"})


class CaptureWiki(Wiki):
    def __init__(self, *pages: PageRevision) -> None:
        self.pages = {page.title: page for page in pages}
        self.edits = []
        self.mode = "product"

    async def read_revisions(self, titles: Iterable[str]) -> dict[str, PageRevision]:
        return {title: self.pages[title] for title in titles if title in self.pages}

    async def edit(self, *args, **kwargs) -> dict | None:
        assert not args
        self.edits.append(kwargs)
        return {"edit": {"result": "Success"}}


def revision(title: str, text: str, contentmodel: str = "wikitext") -> PageRevision:
    return PageRevision(title, text, 123, "base", "start", False, contentmodel)


@pytest.mark.anyio
async def test_pages_skips_published_and_unindexed_existing_pages() -> None:
    published = replace(STORY, path="obt/main/other", title="沿用的旧标题")
    catalog = StoryCatalog(
        {published.path: published, STORY.path: STORY}, {published.path}
    )
    # 即使缺少全部 Cargo 字段，也不允许改写现有页面或新建其 /data。
    wiki = CaptureWiki(revision(STORY.title, "{{剧情模拟器|文本数据=\n原文\n}}"))
    data = Mock(spec=GameData)
    data.get_txt.return_value = "~~~~"
    await pages.func(wiki, data, catalog, TITLES)
    data.get_txt.assert_not_awaited()
    assert wiki.edits == []


@pytest.mark.anyio
async def test_pages_creates_inline_story_with_cargo_fields() -> None:
    wiki = CaptureWiki()
    data = Mock(spec=GameData)
    data.get_txt.return_value = "\ufeff[Dialog]\r\n正文\r\n"
    await pages.func(wiki, data, StoryCatalog({STORY.path: STORY}, set()), TITLES)
    data.get_txt.assert_awaited_once_with(f"story/{STORY.path}.txt")
    [parent] = wiki.edits
    assert parent["title"] == STORY.title and parent["createonly"]
    assert parent["text"] == (
        "{{DISPLAYTITLE:显示标题}}\n"
        "{{剧情模拟器|文本路径=obt/main/level_main_00-01_beg|剧情类型=主线"
        "|剧情分组=黑暗时代·上|文本数据=\n[Dialog]\n正文\n}}\n{{剧情导航}}"
    )


@pytest.mark.anyio
async def test_story_with_signature_creates_plain_text_before_linking() -> None:
    wiki = CaptureWiki()
    data = Mock(spec=GameData)
    data.get_txt.return_value = "[Dialog]\n~~~~"
    await pages.func(wiki, data, StoryCatalog({STORY.path: STORY}, set()), TITLES)
    subpage, parent = wiki.edits
    assert (subpage["title"], subpage["contentmodel"], subpage["text"]) == (
        f"{STORY.title}/data",
        "text",
        "[Dialog]\n~~~~",
    )
    assert subpage["createonly"] and parent["createonly"]
    assert DATA_REFERENCE in parent["text"]
    assert parent["text"].startswith(
        "{{DISPLAYTITLE:显示标题}}\n{{剧情模拟器|文本路径="
    )
    assert all(
        key not in parent["text"] for key in ("图片数据=", "角色数据=", "音频数据=")
    )


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("text", "model", "reuse"),
    [("~~~~", "text", True), ("手工剧本", "text", False), ("~~~~", "wikitext", False)],
)
async def test_pages_only_reuses_identical_text_subpage(
    text: str, model: str, reuse: bool
) -> None:
    wiki = CaptureWiki(revision(f"{STORY.title}/data", text, model))
    data = Mock(spec=GameData)
    data.get_txt.return_value = "~~~~"
    await pages.func(wiki, data, StoryCatalog({STORY.path: STORY}, set()), TITLES)
    if reuse:
        [parent] = wiki.edits
        assert parent["title"] == STORY.title and parent["createonly"]
        assert DATA_REFERENCE in parent["text"]
    else:
        assert wiki.edits == []


@pytest.mark.anyio
async def test_conflicting_concurrent_subpage_creation_skips_parent() -> None:
    class ConcurrentWiki(CaptureWiki):
        async def edit(self, *args, **kwargs) -> None:
            assert not args
            # createonly 撞到并发建页，Wiki.edit 返回 None。
            assert kwargs["createonly"] and kwargs["title"] == f"{STORY.title}/data"
            title = kwargs["title"]
            self.pages[title] = revision(title, "其他内容", "text")
            return None

    wiki = ConcurrentWiki()
    data = Mock(spec=GameData)
    data.get_txt.return_value = "~~~~"
    await pages.func(wiki, data, StoryCatalog({STORY.path: STORY}, set()), TITLES)
    assert wiki.pages[f"{STORY.title}/data"].text == "其他内容"


def test_display_titles_use_wiki_overrides_and_unambiguous_game_names() -> None:
    prologue_path = "obt/guide/beg/0_welcome_to_guide"
    archive_path = "obt/roguelike/ro5/level_rogue5_ending_1"
    hidden_path = "activities/act13side/level_act13side_hidden_st01"
    rules = StoryRules.model_validate_json(RULES_PATH.read_bytes())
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
                    "ending": {"contentPath": archive_path.upper(), "desc": "依律镇抚"},
                    "hidden": {"contentPath": hidden_path, "desc": "游戏标题"},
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
    assert titles.for_page("W2G/BEG", prologue_path) == "序章·上"
    assert titles.overrides["RO2-BEG/NBT"] == "序章"
    assert titles.overrides["EP09/ENTRY"] == "EP09 前情提要"
    assert titles.overrides["CFA-01/NBT"] == "泰拉与电影资料"
    assert titles.for_page("NL-HD-1/NBT", hidden_path) == "游戏标题"
    assert "RO6-END-5/NBT" not in titles.overrides


def navigation_review() -> dict[str, StoryReviewGroupClientData]:
    intro = "obt/main/intro"
    event = "activities/test/entry"
    hidden = "activities/test/hidden"
    return StoryReviewTable.validate_python(
        {
            "main_0": {
                "name": "序章",
                "actType": "MAIN_STORY",
                "infoUnlockDatas": [
                    {
                        "storyCode": "0-1",
                        "storyName": "测试",
                        "avgTag": "行动前",
                        "storyTxt": intro,
                    }
                ],
            },
            "act_test": {
                "name": "测试活动",
                "actType": "ACTIVITY_STORY",
                "infoUnlockDatas": [
                    {
                        "storyCode": "EV-1",
                        "storyName": "开场",
                        "avgTag": "幕间",
                        "storyTxt": event,
                    },
                    {
                        "storyCode": "EV-2",
                        "storyName": "隐藏",
                        "avgTag": "幕间",
                        "storyTxt": hidden,
                        "storyCanShow": -1,
                    },
                ],
            },
        }
    )


async def update_navigation(
    wiki: Wiki, review: dict[str, StoryReviewGroupClientData]
) -> None:
    rules = StoryRules.model_validate_json(RULES_PATH.read_bytes())
    catalog = build_catalog(
        review,
        {},
        rules,
        {"obt/main/intro": {"现有序章页"}},
        stages=StageTable(),
        roguelike=RoguelikeTopicTable(),
        sandbox=SandboxPermTable(),
        titles=StoryDisplayTitles({}, {}),
    )
    await navigation.func(wiki, catalog)


@pytest.mark.anyio
@pytest.mark.parametrize("keep", [None, "main_0", "act_test"])
async def test_manual_links_cannot_mask_missing_review_groups(keep: str | None) -> None:
    review = {key: group for key, group in navigation_review().items() if key == keep}
    wiki = CaptureWiki(revision("模板:剧情导航", "既有模板"))
    with pytest.raises(SkipJob, match="主线或活动"):
        await update_navigation(wiki, review)
    assert wiki.edits == []


@pytest.mark.anyio
async def test_unresolved_review_links_cannot_enable_navigation() -> None:
    review = navigation_review()
    [intro] = review["main_0"].info_unlock_datas or []
    intro.story_code = None
    wiki = CaptureWiki(revision("模板:剧情导航", "既有模板"))
    with pytest.raises(SkipJob, match="主线或活动"):
        await update_navigation(wiki, review)
    assert wiki.edits == []


@pytest.mark.anyio
@pytest.mark.parametrize("link", ["[[EV-3 旧剧情/NBT|旧剧情]]", "[[EV-3 旧剧情/NBT]]"])
async def test_incomplete_navigation_does_not_drop_existing_links(link: str) -> None:
    wiki = CaptureWiki(revision("模板:剧情导航", link))
    with pytest.raises(SkipJob, match="EV-3 旧剧情/NBT"):
        await update_navigation(wiki, navigation_review())
    assert wiki.edits == []


@pytest.mark.anyio
async def test_navigation_updates_existing_template_from_the_shared_catalog() -> None:
    template = revision("模板:剧情导航", "[[现有序章页|旧标题]][[分类:旧分类]]")
    wiki = CaptureWiki(template)
    await update_navigation(wiki, navigation_review())
    [edit] = wiki.edits
    assert (edit["title"], edit["baserevid"]) == (template.title, template.revid)
    assert edit["nocreate"]
    text = edit["text"]
    assert "wikitable nodesktop" in text
    assert "{{Navbox|child" in text
    assert text.count("[[现有序章页|0-1 测试 行动前]]") == 2
    assert text.count("[[EV-1 开场/NBT|EV-1 开场]]") == 2
    assert text.count("[[EP09/ENTRY|EP09 序曲]]") == 2
    assert "RO6-END-5" not in text
    assert "EV-2" not in text
    assert "{{{nocat|no}}}" in text
    unchanged = CaptureWiki(replace(template, text=text))
    await update_navigation(unchanged, navigation_review())
    assert unchanged.edits == []
