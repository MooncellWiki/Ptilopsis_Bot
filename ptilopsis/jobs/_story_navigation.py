"""由剧情目录生成模板:剧情导航的移动端表格和桌面端 Navbox。"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from html import escape

from ptilopsis.jobs._story_catalog import (
    Script,
    StoryCatalog,
    StoryEntry,
    StoryRules,
    _activity_codes,
    _review_entries,
    _roguelike_stories,
    _sandbox_stories,
    script_path,
    title_key,
)
from ptilopsis.jobs._story_display_titles import StoryDisplayTitles
from ptilopsis.jobs.params import (
    RoguelikeTopicTable,
    SandboxPermTable,
    StageTable,
    StoryReviewTable,
)
from ptilopsis.wikitext import WikiTemplate

MOBILE_TABLE = (
    '{| class="wikitable nodesktop navigation-not-searchable" '
    'style="white-space:normal;display:table;text-align:left;width:720px;"'
)


def navigation_links(text: str) -> set[str]:
    """提取导航的剧情链接目标，忽略文案、分区标题和分类。"""
    return {
        title_key(target)
        for target in re.findall(r"\[\[([^]|\n]+)(?:\|[^]\n]*)?\]\]", text)
        if target != "剧情一览" and not target.startswith(("分类:", "Category:"))
    }


@dataclass
class NavigationGroup:
    name: str
    rows: dict[str, list[str]]
    curated: bool = False


def _plain_text(text: str) -> str:
    return (
        escape(text, quote=False)
        .translate(
            str.maketrans(
                {
                    "|": "&#124;",
                    "[": "&#91;",
                    "]": "&#93;",
                    "{": "&#123;",
                    "}": "&#125;",
                }
            )
        )
        .replace("\n", " ")
        .replace("\r", " ")
    )


def _link(target: str, label: str) -> str:
    return f"[[{target}|{_plain_text(label or target)}]]"


def _label(entry: StoryEntry, avg_tags: dict[str, str], mini_story: bool) -> str:
    name = (entry.story_name or "").strip()
    if mini_story or entry.story_review_type == "SP":
        return name
    parts = [entry.story_code or "", name]
    if entry.avg_tag and avg_tags.get(entry.avg_tag) not in (None, "NBT"):
        parts.append(entry.avg_tag)
    if entry.story_variation and entry.story_variation.name:
        parts.append(entry.story_variation.name)
    return " ".join(filter(None, parts))


def _archive_rows(
    stories: Iterable[Script],
    catalog: StoryCatalog,
    titles: StoryDisplayTitles,
    manual_paths: set[str],
) -> dict[str, list[str]]:
    rows: dict[str, list[str]] = {}
    for story in stories:
        if story.path in manual_paths:
            continue
        if current := catalog.stories.get(story.path):
            label = titles.for_page(current.title, current.path)
            rows.setdefault(story.group, []).append(
                _link(current.title, label or current.title)
            )
    return rows


def _manual_groups(
    catalog: StoryCatalog,
    rules: StoryRules,
    archives: dict[str, dict[str, list[str]]],
    activity_codes: dict[str, str],
) -> dict[str, list[NavigationGroup]]:
    sections: dict[str, list[NavigationGroup]] = {"main": [], "activities": []}
    for section, groups in sections.items():
        for group in rules.navigation.get(section, []):
            generated_rows = (
                archives.pop(group.group_name, {}) if section == "activities" else {}
            )
            rows = {}
            for row in group.group_datas:
                links = []
                pending = generated_rows.pop(row.name, [])
                for entry in row.info_unlock_datas:
                    if entry.story_can_show == -1:
                        continue
                    path = script_path(entry.story_txt or "")
                    if story := catalog.stories.get(path):
                        links.append(
                            _link(
                                story.title,
                                _label(
                                    entry,
                                    rules.avg_tag,
                                    entry.story_group in activity_codes,
                                ),
                            )
                        )
                        # 集成战略的首条手工记录是序章，游戏档案结局接在其后。
                        links.extend(pending)
                        pending = []
                if links or pending:
                    rows[row.name] = links + pending
            rows.update(generated_rows)
            if rows:
                groups.append(NavigationGroup(group.group_name, rows, curated=True))
    for name, rows in archives.items():
        if rows:
            sections["activities"].append(NavigationGroup(name, rows, curated=True))
    return sections


def _render_section(heading: str, groups: list[NavigationGroup]) -> tuple[str, str]:
    heading_link = f"[[剧情一览|{heading}剧情一览]]"
    mobile = [
        MOBILE_TABLE,
        "|-",
        f'! colspan="3" style="font-size:20px;text-align:center;"|{heading_link}',
    ]
    desktop = WikiTemplate("Navbox").add_all(
        {
            "state": "uncollapsed",
            "name": "{{PAGENAME}}",
            "title": heading_link,
            "listclass": "hlist",
        }
    )
    for group_index, group in enumerate(groups, start=1):
        name = _plain_text(group.name)
        nested = WikiTemplate("Navbox|child")
        for row_index, (row, links) in enumerate(group.rows.items(), start=1):
            row_name = _plain_text(row)
            mobile.append("|-")
            mobile_links = "{{dot}}".join(links)
            if group.curated:
                if row_index == 1:
                    mobile.append(f'! rowspan="{len(group.rows)}"|{name}')
                mobile.extend((f"! {row_name}", f"| {mobile_links}"))
            else:
                mobile.extend(
                    (
                        f'! width="120px"|{name}',
                        f'! width="40px"|{row_name}',
                        f'| width="560px"|{mobile_links}',
                    )
                )
            nested.add(f"group{row_index}", row_name)
            nested.add(
                f"list{row_index}", "".join(f"<li>{link}</li>" for link in links)
            )
        desktop.add(f"group{group_index}", name).add_block(
            f"list{group_index}", str(nested)
        )
    mobile.append("|}")
    return "\n".join(mobile), str(desktop)


def build_navigation(
    catalog: StoryCatalog,
    rules: StoryRules,
    titles: StoryDisplayTitles,
    review: StoryReviewTable,
    stages: StageTable,
    roguelike: RoguelikeTopicTable,
    sandbox: SandboxPermTable,
) -> str | None:
    inferred_codes = (
        _activity_codes(review, stages) if rules.derive_from_gamedata else {}
    )
    activity_codes = inferred_codes | rules.act_code
    archives = {}
    if rules.derive_from_gamedata:
        manual_paths = {
            script_path(entry.story_txt or "")
            for groups in rules.navigation.values()
            for group in groups
            for row in group.group_datas
            for entry in row.info_unlock_datas
        }
        archives = {
            "集成战略": _archive_rows(
                _roguelike_stories(roguelike), catalog, titles, manual_paths
            ),
            "生息演算": _archive_rows(
                _sandbox_stories(sandbox), catalog, titles, manual_paths
            ),
        }
    # 手工特例和玩法档案本身就能填满两个分区，单独检查回顾表生成的分组。
    review_groups: dict[str, list[NavigationGroup]] = {"main": [], "activities": []}
    for group_id, group in review.items():
        kind = rules.act_type.get(group.act_type)
        if not kind or not group.info_unlock_datas:
            continue
        links = []
        for entry in _review_entries(group_id, group, rules):
            if entry.story_can_show == -1:
                continue
            if story := catalog.stories.get(script_path(entry.story_txt or "")):
                links.append(
                    _link(
                        story.title,
                        _label(entry, rules.avg_tag, group_id in activity_codes),
                    )
                )
        if links:
            section = "main" if group_id.startswith("main_") else "activities"
            review_groups[section].append(
                NavigationGroup(group.name or group_id, {kind: links})
            )
    if not all(review_groups.values()):
        return None
    sections = _manual_groups(catalog, rules, archives, activity_codes)
    for section, groups in review_groups.items():
        sections[section].extend(groups)
    main_mobile, main_desktop = _render_section("主线", sections["main"])
    act_mobile, act_desktop = _render_section("活动", sections["activities"])
    return (
        f'{main_mobile}\n{act_mobile}\n<div class="nomobile">'
        f"{main_desktop}\n{act_desktop}\n"
        "</div>__NOTOC__<includeonly>{{#ifeq:{{{nocat|no}}}|yes||[[分类:剧情]]}}</includeonly>"
        "<noinclude>[[分类:PRTS导航模板]]</noinclude>"
    )
