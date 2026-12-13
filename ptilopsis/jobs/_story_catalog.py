"""从国服数据和 Wiki 特例生成剧情页目录与导航分组。"""

import re
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Annotated

from ptilopsis.gamedata.story_review_table import StoryReviewGroupClientData
from ptilopsis.jobs._story_display_titles import DisplayTitles, StoryDisplayTitles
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
class NavigationEntry:
    path: str
    label: str


@dataclass(frozen=True)
class NavigationGroup:
    name: str
    rows: dict[str, list[NavigationEntry]]
    curated: bool = False


@dataclass(frozen=True)
class StoryCatalog:
    stories: dict[str, Script]
    published_paths: set[str]
    main: list[NavigationGroup] = field(default_factory=list)
    activities: list[NavigationGroup] = field(default_factory=list)


def _review_names(
    entry: StoryEntry, avg_tags: dict[str, str], activity_code: str | None
) -> tuple[str | None, str]:
    """按回顾条目推导页名和导航文案，缺少页名时仍可按路径关联特例。"""
    name = (entry.story_name or "").strip()
    if activity_code:
        return f"{activity_code}-ST{entry.story_sort:g} {name}/NBT", name
    code = (entry.story_code or "").strip()
    tag = entry.avg_tag or ""
    subpage = avg_tags.get(tag, tag)
    if entry.story_review_type == "SP":
        return (f"{code}/{subpage}" if code and tag else None), name
    base = f"{code} {name}".strip()
    title = f"{base}/{subpage}" if code and tag else None
    label = f"{base} {tag}".strip() if tag in avg_tags and subpage != "NBT" else base
    return title, label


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


def _manual_groups(
    rules: StoryRules,
    stories: dict[str, Script],
    metadata: dict[str, tuple[str, str]],
    published: dict[str, set[str]],
    archives: dict[str, dict[str, list[NavigationEntry]]],
) -> dict[str, list[NavigationGroup]]:
    sections: dict[str, list[NavigationGroup]] = {"main": [], "activities": []}
    for section, groups in sections.items():
        for group in rules.navigation.get(section, []):
            generated = archives.pop(group.name, {}) if section == "activities" else {}
            rows = {}
            for row, entries in group.rows.items():
                links = []
                for manual in entries:
                    if manual.hidden:
                        continue
                    path = manual.path
                    kind, name = metadata.get(path, (group.kind, row))
                    stories[path] = _script(
                        path,
                        manual.title,
                        manual.kind or kind,
                        manual.group or name,
                        published,
                    )
                    links.append(NavigationEntry(path, manual.label))
                # 集成战略的首条手工记录是序章，游戏档案结局接在其后。
                links[1:1] = generated.pop(row, [])
                if links:
                    rows[row] = links
            rows.update(generated)
            if rows:
                groups.append(NavigationGroup(group.name, rows, curated=True))
    for name, rows in archives.items():
        if rows:
            sections["activities"].append(NavigationGroup(name, rows, curated=True))
    return sections


def build_catalog(
    review: StoryReviewTable,
    characters: CharacterTable,
    rules: StoryRules,
    published: dict[str, set[str]],
    *,
    stages: StageTable,
    roguelike: RoguelikeTopicTable,
    sandbox: SandboxPermTable,
    titles: StoryDisplayTitles,
) -> StoryCatalog:
    char_names = {
        char_id.split("_", 2)[2]: char.name
        for char_id, char in characters.items()
        if char_id.startswith("char_") and char_id.count("_") >= 2 and char.name
    }
    activity_codes = _activity_codes(review, stages)
    stories: dict[str, Script] = {}
    metadata: dict[str, tuple[str, str]] = {}
    review_rows: list[tuple[str, str, str, list[NavigationEntry]]] = []
    for group_id, group in review.items():
        entries = _review_entries(group_id, group, rules)
        kind = rules.act_type.get(group.act_type, "")
        group_name = group.name or group_id
        memory = MEMORY_GROUP.fullmatch(group_id)
        links = []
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
            page, label = _review_names(entry, rules.avg_tag, activity_code)
            if page:
                stories[path] = _script(path, page, kind, group_name, published)
            links.append(NavigationEntry(path, label))
        if group.info_unlock_datas and links:
            section = "main" if group_id.startswith("main_") else "activities"
            review_rows.append((section, group_name, kind, links))

    manual_paths = rules.manual_paths
    archives = {}
    for name, scripts in (
        ("集成战略", _roguelike_stories(roguelike)),
        ("生息演算", _sandbox_stories(sandbox)),
    ):
        rows: dict[str, list[NavigationEntry]] = {}
        for script in scripts:
            if script.path in manual_paths:
                continue
            kind, group_name = metadata.get(script.path, (script.kind, script.group))
            story = _script(script.path, script.title, kind, group_name, published)
            stories[story.path] = story
            label = titles.for_page(story.title, story.path) or story.title
            rows.setdefault(script.group, []).append(NavigationEntry(story.path, label))
        archives[name] = rows

    sections = _manual_groups(rules, stories, metadata, published, archives)
    # 部分回顾条目需要靠手工配置或玩法档案补全页名。
    for section, name, kind, links in review_rows:
        resolved = [link for link in links if link.path in stories]
        if resolved:
            sections[section].append(NavigationGroup(name, {kind: resolved}))

    return StoryCatalog(
        stories, set(published), sections["main"], sections["activities"]
    )


async def _load_catalog(
    wiki: Wiki,
    review: StoryReviewTable,
    characters: CharacterTable,
    stages: StageTable,
    roguelike: RoguelikeTopicTable,
    sandbox: SandboxPermTable,
    rules: Rules,
    titles: DisplayTitles,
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
        titles=titles,
    )


Catalog = Annotated[StoryCatalog, Depends(_load_catalog)]
