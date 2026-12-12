"""新建 StoryPlayer 剧情页，更新剧情导航模板。"""

from collections import Counter

from ptilopsis.jobs._story_catalog import Catalog, Rules, title_key
from ptilopsis.jobs._story_display_titles import DisplayTitles
from ptilopsis.jobs._story_navigation import build_navigation, navigation_links
from ptilopsis.jobs._story_wikitext import SUBPAGE_REQUIRED, render_story
from ptilopsis.jobs.params import (
    RoguelikeTopicTable,
    SandboxPermTable,
    StageTable,
    StoryReviewTable,
)
from ptilopsis.log import logger
from ptilopsis.utils.data import GameData
from ptilopsis.utils.job import SkipJob, job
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


@job
async def navigation(
    wiki: Wiki,
    catalog: Catalog,
    rules: Rules,
    titles: DisplayTitles,
    review: StoryReviewTable,
    stages: StageTable,
    roguelike: RoguelikeTopicTable,
    sandbox: SandboxPermTable,
) -> None:
    """更新剧情导航模板的主线、活动和玩法剧情索引。"""
    title = "模板:剧情导航"
    text = build_navigation(catalog, rules, titles, review, stages, roguelike, sandbox)
    if text is None:
        raise SkipJob("游戏数据缺少主线或活动剧情，跳过剧情导航更新")
    current = (await wiki.read_revisions([title])).get(title)
    if current is None or current.redirect or current.contentmodel != "wikitext":
        raise SkipJob("剧情导航模板不存在或无法编辑")
    missing = navigation_links(current.text) - navigation_links(text)
    if missing:
        sample = "、".join(sorted(missing)[:5])
        raise SkipJob(f"新导航缺少 {len(missing)} 个已有剧情链接，跳过更新：{sample}")
    await wiki.edit_revision(current, text, "更新剧情导航", bot=False)
