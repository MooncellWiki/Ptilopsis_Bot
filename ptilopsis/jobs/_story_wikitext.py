"""生成新剧情页的 StoryPlayer 调用。"""

import re

from ptilopsis.jobs._story_catalog import Script
from ptilopsis.wikitext import inline_template

DATA_REFERENCE = "{{:{{PAGENAME}}/data}}"
SUBPAGE_REQUIRED = re.compile(r"~{3,}|[|]|\{\{|\}\}|\[\[|<!--|</?nowiki\b", re.I)


def render_story(
    story: Script, script: str, *, subpage: bool, display_title: str | None
) -> str:
    header = f"{{{{DISPLAYTITLE:{display_title}}}}}\n" if display_title else ""
    body = DATA_REFERENCE if subpage else script
    tail = "[[分类:干员密录]]" if story.kind == "干员密录" else "{{剧情导航}}"
    call = inline_template(
        "剧情模拟器",
        f"文本路径={story.path}",
        f"剧情类型={story.kind}",
        f"剧情分组={story.group}",
        f"文本数据=\n{body}\n",
    )
    return f"{header}{call}\n{tail}"
