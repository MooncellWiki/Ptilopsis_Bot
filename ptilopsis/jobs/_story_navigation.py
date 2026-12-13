"""由剧情目录生成模板:剧情导航的移动端表格和桌面端 Navbox。"""

import re
from html import escape

from ptilopsis.jobs._story_catalog import NavigationGroup, StoryCatalog
from ptilopsis.jobs._story_rules import title_key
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


def _render_section(
    heading: str, groups: list[NavigationGroup], catalog: StoryCatalog
) -> tuple[str, str]:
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
        for row_index, (row, entries) in enumerate(group.rows.items(), start=1):
            links = [
                _link(catalog.stories[entry.path].title, entry.label)
                for entry in entries
            ]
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


def build_navigation(catalog: StoryCatalog) -> str | None:
    # 手工特例和玩法档案不能替代回顾表中的主线或活动剧情。
    for section in (catalog.main, catalog.activities):
        if all(group.curated for group in section):
            return None
    main_mobile, main_desktop = _render_section("主线", catalog.main, catalog)
    act_mobile, act_desktop = _render_section("活动", catalog.activities, catalog)
    return (
        f'{main_mobile}\n{act_mobile}\n<div class="nomobile">'
        f"{main_desktop}\n{act_desktop}\n"
        "</div>__NOTOC__<includeonly>{{#ifeq:{{{nocat|no}}}|yes||[[分类:剧情]]}}</includeonly>"
        "<noinclude>[[分类:PRTS导航模板]]</noinclude>"
    )
