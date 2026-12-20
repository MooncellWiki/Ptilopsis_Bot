"""从国服数据和 Wiki 特例生成剧情页目录。"""

import re
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import chain
from typing import Annotated

from ptilopsis.gamedata.story_review_table import StoryReviewGroupClientData
from ptilopsis.jobs._story_rules import (
    Rules,
    StoryEntry,
    StoryRules,
    script_path,
    valid_script_path,
)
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


@dataclass(frozen=True)
class Script:
    path: str
    title: str
    kind: str
    group: str


@dataclass(frozen=True)
class StoryCatalog:
    stories: dict[str, Script]
    published_paths: set[str]


def _review_title(
    entry: StoryEntry, avg_tags: dict[str, str], activity_code: str | None
) -> str | None:
    """按回顾条目推导页名，缺少页名时仍可按路径关联特例。"""
    name = (entry.story_name or "").strip()
    if activity_code:
        return f"{activity_code}-ST{entry.story_sort:g} {name}/NBT"
    code = (entry.story_code or "").strip()
    tag = entry.avg_tag
    if not code or not tag:
        return None
    subpage = avg_tags.get(tag, tag)
    if entry.story_review_type == "SP":
        return f"{code}/{subpage}"
    base = f"{code} {name}".strip()
    return f"{base}/{subpage}"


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
    overrides = rules.override.get(group_id, {})
    entries = []
    for source in group.info_unlock_datas or ():
        entry = StoryEntry.model_validate(source, from_attributes=True)
        if patch := overrides.get(entry.story_id or ""):
            entry = entry.model_copy(update=patch.model_dump(exclude_unset=True))
        entries.append(entry)
    for extra in rules.append:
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


def _manual_stories(
    rules: StoryRules,
    metadata: dict[str, tuple[str, str]],
    published: dict[str, set[str]],
) -> Iterator[Script]:
    # 旧导航配置仍提供独立剧情的页名、类型和分组。
    for section in ("main", "activities"):
        for group in rules.navigation.get(section, []):
            for row, entries in group.rows.items():
                for manual in entries:
                    if manual.hidden:
                        continue
                    kind, name = metadata.get(manual.path, (group.kind, row))
                    yield _script(
                        manual.path,
                        manual.title,
                        manual.kind or kind,
                        manual.group or name,
                        published,
                    )


def build_catalog(
    review: StoryReviewTable,
    characters: CharacterTable,
    rules: StoryRules,
    published: dict[str, set[str]],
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
    activity_codes = _activity_codes(review, stages)
    stories: dict[str, Script] = {}
    metadata: dict[str, tuple[str, str]] = {}
    for group_id, group in review.items():
        entries = _review_entries(group_id, group, rules)
        kind = rules.act_type.get(group.act_type, "")
        group_name = group.name or group_id
        memory = MEMORY_GROUP.fullmatch(group_id)
        activity_code = activity_codes.get(group_id)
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
            if page := _review_title(entry, rules.avg_tag, activity_code):
                stories[path] = _script(path, page, kind, group_name, published)

    manual_paths = rules.manual_paths
    for script in chain(_roguelike_stories(roguelike), _sandbox_stories(sandbox)):
        if script.path in manual_paths:
            continue
        kind, group_name = metadata.get(script.path, (script.kind, script.group))
        stories[script.path] = _script(
            script.path, script.title, kind, group_name, published
        )

    for story in _manual_stories(rules, metadata, published):
        stories[story.path] = story
    return StoryCatalog(stories, set(published))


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
        "story", "_pageName=title,textPath", order_by="_pageID,_ID"
    )
    published: dict[str, set[str]] = {}
    for row in rows:
        if path := row.get("textPath"):
            published.setdefault(script_path(path), set()).add(row["title"])
    return build_catalog(
        review,
        characters,
        rules,
        published,
        stages=stages,
        roguelike=roguelike,
        sandbox=sandbox,
    )


Catalog = Annotated[StoryCatalog, Depends(_load_catalog)]
