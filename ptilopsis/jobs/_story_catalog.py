"""把国服剧情回顾表和 Wiki 特例合成剧情页目录。"""

import re
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import chain
from pathlib import Path
from typing import Annotated

import anyio
from pydantic import Field

from ptilopsis.config import get_settings
from ptilopsis.gamedata._base import GameDataModel
from ptilopsis.gamedata.story_review_table import StoryReviewGroupClientData
from ptilopsis.jobs.params import (
    CharacterTable,
    RoguelikeTopicTable,
    SandboxPermTable,
    StageTable,
    StoryReviewTable,
)
from ptilopsis.log import logger
from ptilopsis.utils.di import Depends
from ptilopsis.utils.wiki import Wiki

MEMORY_GROUP = re.compile(r"story_(.+)_set_(\d+)")
SCRIPT_PATH = re.compile(r"[\w\[\].-]+(?:/[\w\[\].-]+)+")
RULES_PATH = Path(__file__).with_name("story_rules.json")


class Variation(GameDataModel):
    id: str
    name: str | None = None


class StoryEntry(GameDataModel):
    story_id: str | None = None
    story_group: str | None = None
    story_sort: float = 0
    story_can_show: int = 0
    story_review_type: str = "NONE"
    story_code: str | None = None
    story_name: str | None = None
    avg_tag: str | None = None
    story_txt: str | None = None
    story_variation: Variation | None = None
    wiki_type: str | None = None
    wiki_group: str | None = None


class ManualRow(GameDataModel):
    name: str
    story_type: str | None = None
    info_unlock_datas: list[StoryEntry]


class ManualGroup(GameDataModel):
    group_name: str = ""
    story_type: str | None = None
    group_datas: list[ManualRow]


class StoryRules(GameDataModel):
    derive_from_gamedata: bool = False
    act_code: dict[str, str] = Field(default_factory=dict)
    act_type: dict[str, str]
    avg_tag: dict[str, str]
    append: dict[str, StoryEntry]
    override: dict[str, dict[str, StoryEntry]]
    navigation: dict[str, list[ManualGroup]]


@dataclass(frozen=True)
class Script:
    path: str
    title: str
    kind: str
    group: str


@dataclass(frozen=True)
class StoryCatalog:
    stories: dict[str, Script]
    ambiguous_paths: set[str]
    complete: set[str]


def title_key(title: str) -> str:
    """Wiki 将下划线和连续空白规范化成单个空格。"""
    return " ".join(title.replace("_", " ").split())


def script_path(path: str) -> str:
    return path.strip().removesuffix(".txt")


def valid_script_path(path: str) -> bool:
    return bool(SCRIPT_PATH.fullmatch(path)) and not {".", ".."}.intersection(
        path.split("/")
    )


def _title(
    entry: StoryEntry, avg_tags: dict[str, str], activity_code: str | None
) -> str | None:
    name = (entry.story_name or "").strip()
    if activity_code:
        return f"{activity_code}-ST{entry.story_sort:g} {name}/NBT"
    if not entry.story_code or not entry.avg_tag:
        return None
    code = entry.story_code.strip()
    subpage = avg_tags.get(entry.avg_tag, entry.avg_tag)
    if entry.story_review_type == "SP":
        return f"{code}/{subpage}"
    title = f"{code} {name}".strip() + f"/{subpage}"
    if variation := entry.story_variation:
        title += f"/{variation.id}"
    return title


def _script(
    path: str, title: str, kind: str, group: str, published: dict[str, set[str]]
) -> Script:
    titles = published.get(path, set())
    if len(titles) == 1:
        title = next(iter(titles))
    return Script(path, title, kind, group)


def _activity_codes(review: StoryReviewTable, stages: StageTable) -> dict[str, str]:
    prefixes: dict[str, set[str]] = defaultdict(set)
    for stage_id, stage in (stages.stages or {}).items():
        group_id = stage_id.partition("_")[0]
        group = review.get(group_id)
        if group is None or group.act_type != "MINI_STORY":
            continue
        prefix, separator, _ = (stage.code or "").partition("-")
        if prefix and separator:
            prefixes[group_id].add(prefix)
    return {
        group_id: next(iter(codes))
        for group_id, codes in prefixes.items()
        if len(codes) == 1
    }


def _roguelike_stories(table: RoguelikeTopicTable) -> Iterator[Script]:
    for topic_id, topic in (table.topics or {}).items():
        topic_number = re.fullmatch(r"rogue_([1-9][0-9]*)", topic_id)
        details = (table.details or {}).get(topic_id)
        if (
            not topic_number
            or not topic.name
            or not details
            or not details.archive_comp
        ):
            continue
        endbook = details.archive_comp.endbook
        if not endbook:
            continue
        number = topic_number[1]
        for ending in (endbook.endbook or {}).values():
            ending_number = re.fullmatch(
                rf"ro{number}_ending_([1-9][0-9]*)", ending.ending_id or ""
            )
            path = script_path(ending.avg_id or "").lower()
            if ending.has_avg and ending_number and valid_script_path(path):
                yield Script(
                    path, f"RO{number}-END-{ending_number[1]}/NBT", "剧情", topic.name
                )


def _sandbox_stories(table: SandboxPermTable) -> Iterator[Script]:
    if table.detail is None:
        return
    details = (table.detail.sandbox_v2 or {}) | (table.detail.sandbox_v3 or {})
    for topic_id, topic in (table.basic_info or {}).items():
        topic_number = re.fullmatch(r"sandbox_([1-9][0-9]*)", topic_id)
        detail = details.get(topic_id)
        if not topic_number or not topic.topic_name or not detail:
            continue
        prefix = f"RA{topic_number[1]}"
        special = {"sandbox_2_xb2smy": "SP-1", "sandbox_2_xb2amy": "SP-2"}
        for quest in (detail.archive_quest_data or {}).values():
            for avg in quest.avg_data_list or ():
                path = script_path(avg.avg_id or "").lower()
                if not valid_script_path(path):
                    continue
                filename = path.rsplit("/", 1)[-1]
                if filename == f"{topic_id}_entry":
                    yield Script(path, f"{prefix}/ENTRY", "剧情", topic.topic_name)
                elif number := re.fullmatch(
                    rf"{topic_id}_ending_([1-9][0-9]*)", filename
                ):
                    yield Script(
                        path, f"{prefix}-END-{number[1]}/NBT", "剧情", topic.topic_name
                    )
                elif number := re.fullmatch(rf"{topic_id}_([1-9][0-9]*)", filename):
                    yield Script(
                        path, f"{prefix}-ST{number[1]}/NBT", "剧情", topic.topic_name
                    )
                elif filename in special:
                    yield Script(
                        path,
                        f"{prefix}-{special[filename]}/NBT",
                        "剧情",
                        topic.topic_name,
                    )


def _review_entries(
    group_id: str, group: StoryReviewGroupClientData, rules: StoryRules
) -> list[StoryEntry]:
    overrides = {
        story_id: patch.model_dump(by_alias=True, exclude_unset=True)
        for story_id, patch in rules.override.get(group_id, {}).items()
    }
    entries = [
        StoryEntry.model_validate(
            entry.model_dump(by_alias=True) | overrides.get(entry.story_id or "", {})
        )
        for entry in group.info_unlock_datas or ()
    ]
    for extra in rules.append.values():
        if extra.story_group != group_id or any(
            entry.story_id == extra.story_id for entry in entries
        ):
            continue
        index = next(
            (
                i
                for i, entry in enumerate(entries)
                if entry.story_sort >= extra.story_sort
            ),
            len(entries),
        )
        entries.insert(index, extra)
    return entries


def build_catalog(
    review: StoryReviewTable,
    characters: CharacterTable,
    rules: StoryRules,
    published: dict[str, set[str]],
    complete: set[str],
    *,
    stages: StageTable,
    roguelike: RoguelikeTopicTable,
    sandbox: SandboxPermTable,
) -> StoryCatalog:
    char_names = {
        char_id.split("_", 2)[2]: char.name
        for char_id, char in characters.items()
        if char_id.startswith("char_") and char_id.count("_") >= 2 and char.name
    }
    inferred_codes = (
        _activity_codes(review, stages) if rules.derive_from_gamedata else {}
    )
    activity_codes = inferred_codes | rules.act_code
    stories: dict[str, Script] = {}
    metadata: dict[str, tuple[str, str]] = {}
    for group_id, group in review.items():
        entries = _review_entries(group_id, group, rules)
        kind = rules.act_type.get(group.act_type, "")
        group_name = group.name or group_id
        memory = MEMORY_GROUP.fullmatch(group_id)
        for entry in entries:
            path = script_path(entry.story_txt or "")
            if not valid_script_path(path):
                continue
            if memory:
                if entry.story_can_show == -1:
                    continue
                code, index = memory.groups()
                if name := char_names.get(code):
                    subpage = index
                    if len(entries) > 1:
                        subpage += f"-{path.rsplit('_', 1)[-1]}"
                    title = f"{name}/干员密录/{subpage}"
                    stories[path] = _script(path, title, "干员密录", name, published)
                else:
                    logger.warning(f"干员密录找不到干员：{group_id}")
                continue
            if not kind:
                continue
            metadata[path] = (kind, group_name)
            if entry.story_can_show == -1:
                continue
            if naming := _title(entry, rules.avg_tag, activity_codes.get(group_id)):
                story = _script(
                    path,
                    naming,
                    entry.wiki_type or kind,
                    entry.wiki_group or group_name,
                    published,
                )
                stories[path] = story

    manual_paths = {
        script_path(entry.story_txt or "")
        for groups in rules.navigation.values()
        for group in groups
        for row in group.group_datas
        for entry in row.info_unlock_datas
    }
    archive_stories = (
        chain(_roguelike_stories(roguelike), _sandbox_stories(sandbox))
        if rules.derive_from_gamedata
        else ()
    )
    for script in archive_stories:
        if script.path in manual_paths:
            continue
        kind, group = metadata.get(script.path, (script.kind, script.group))
        stories[script.path] = _script(
            script.path, script.title, kind, group, published
        )

    for section, groups in rules.navigation.items():
        default_kind = "主线" if section == "main" else "支线"
        for group in groups:
            for row in group.group_datas:
                for entry in row.info_unlock_datas:
                    path = script_path(entry.story_txt or "")
                    if entry.story_can_show == -1 or not valid_script_path(path):
                        continue
                    if title := _title(
                        entry,
                        rules.avg_tag,
                        activity_codes.get(entry.story_group or ""),
                    ):
                        kind, group_name = metadata.get(
                            path,
                            (
                                row.story_type or group.story_type or default_kind,
                                row.name,
                            ),
                        )
                        stories[path] = _script(
                            path,
                            title,
                            entry.wiki_type or kind,
                            entry.wiki_group or group_name,
                            published,
                        )

    return StoryCatalog(
        stories,
        {path for path, titles in published.items() if len(titles) > 1},
        complete,
    )


async def _load_story_rules() -> StoryRules:
    rules_path = get_settings().story_rules_path or RULES_PATH
    return StoryRules.model_validate_json(await anyio.Path(rules_path).read_bytes())


Rules = Annotated[StoryRules, Depends(_load_story_rules)]


async def _load_catalog(
    wiki: Wiki,
    review: StoryReviewTable,
    characters: CharacterTable,
    stages: StageTable,
    roguelike: RoguelikeTopicTable,
    sandbox: SandboxPermTable,
    rules: Rules,
) -> StoryCatalog:
    rows = await wiki.cargo_rows(
        "story", "_pageName=title,textPath,storyType,storyGroup", order_by="_pageID,_ID"
    )
    published: dict[str, set[str]] = {}
    complete: set[str] = set()
    for row in rows:
        if path := row.get("textPath"):
            published.setdefault(script_path(path), set()).add(row["title"])
            if row.get("storyType") and row.get("storyGroup"):
                complete.add(row["title"])
    return build_catalog(
        review,
        characters,
        rules,
        published,
        complete,
        stages=stages,
        roguelike=roguelike,
        sandbox=sandbox,
    )


Catalog = Annotated[StoryCatalog, Depends(_load_catalog)]
