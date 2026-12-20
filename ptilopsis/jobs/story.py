"""新建缺失的 StoryPlayer 剧情页。"""

from collections import Counter

from ptilopsis.jobs._story_catalog import Catalog
from ptilopsis.jobs._story_display_titles import DisplayTitles
from ptilopsis.jobs._story_rules import title_key
from ptilopsis.jobs._story_wikitext import SUBPAGE_REQUIRED, render_story
from ptilopsis.log import logger
from ptilopsis.utils.data import GameData
from ptilopsis.utils.job import job
from ptilopsis.utils.wiki import Wiki


async def _ensure_data_page(wiki: Wiki, title: str, script: str) -> bool:
    """新建剧本数据页。上次中断留下的同内容纯文本页可以直接引用。"""
    current = (await wiki.read_revisions([title])).get(title)
    if current is None:
        if await wiki.create(
            title, script, summary="发布剧本数据", contentmodel="text"
        ):
            return True
        # 其他任务刚刚建页，确认实际内容后再引用。
        current = (await wiki.read_revisions([title])).get(title)
    if (
        current
        and not current.redirect
        and current.contentmodel == "text"
        and current.text == script
    ):
        return True
    logger.warning(f"剧本数据页无法复用，跳过建页：{title}")
    return False


@job
async def pages(
    wiki: Wiki, data: GameData, catalog: Catalog, titles: DisplayTitles
) -> None:
    """只新建缺少的剧情页，保留已有页面及其 /data 子页。"""
    title_counts = Counter(title_key(story.title) for story in catalog.stories.values())
    candidates = []
    for story in catalog.stories.values():
        if story.path in catalog.published_paths:
            continue
        if title_counts[title_key(story.title)] > 1:
            logger.warning(f"剧情标题重复，跳过：{story.title} ({story.path})")
            continue
        candidates.append(story)

    # Cargo 未收录的页面也可能已经存在，先确认再下载剧本或创建子页。
    existing = await wiki.read_revisions(story.title for story in candidates)
    for story in candidates:
        if story.title in existing:
            continue
        try:
            script = await data.get_txt(f"story/{story.path}.txt")
        except FileNotFoundError:
            logger.warning(f"资源版本缺少剧本：{story.path}")
            continue
        script = script.lstrip("\ufeff").replace("\r\n", "\n").strip("\n")
        if not script.strip():
            logger.warning(f"跳过空剧本：{story.path}")
            continue
        subpage = bool(SUBPAGE_REQUIRED.search(script))
        if subpage and not await _ensure_data_page(wiki, f"{story.title}/data", script):
            continue
        text = render_story(
            story,
            script,
            subpage=subpage,
            display_title=titles.for_page(story.title, story.path),
        )
        await wiki.create(story.title, text, summary="发布剧情")
