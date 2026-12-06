"""从国服剧本元数据取显示标题，保留旧播放器的 Wiki 特例。"""

import re
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

import anyio

from ptilopsis.gamedata._base import GameDataModel
from ptilopsis.jobs._story_catalog import script_path, title_key
from ptilopsis.jobs.params import (
    RoguelikeTopicTable,
    SandboxPermTable,
    StoryReviewMetaTable,
    StoryReviewTable,
)
from ptilopsis.utils.di import Depends

DISPLAY_TITLES_PATH = Path(__file__).with_name("story_display_titles.json")
WIKITEXT_SYNTAX = re.compile(r"[{}\[\]|<>\r\n]|~{3,}")


class DisplayTitleRules(GameDataModel):
    backfill: list[str]
    overrides: dict[str, str]


@dataclass(frozen=True)
class StoryDisplayTitles:
    rules: DisplayTitleRules
    names: dict[str, str]

    def for_page(self, page: str, path: str) -> str | None:
        return self.rules.overrides.get(title_key(page)) or self.names.get(
            script_path(path.lower())
        )


def _index_names(
    entries: Iterable[tuple[str | None, str | None]],
) -> dict[str, set[str]]:
    names: dict[str, set[str]] = defaultdict(set)
    for path, name in entries:
        if path and name and (clean_name := name.strip()):
            names[script_path(path.lower())].add(clean_name)
    return names


def _archive_entries(
    archives: StoryReviewMetaTable,
    roguelike: RoguelikeTopicTable,
    sandbox: SandboxPermTable,
) -> Iterator[tuple[str | None, str | None]]:
    if archive := archives.act_archive_res_data:
        for entry in (archive.avgs or {}).values():
            yield entry.content_path, entry.desc
    for detail in (roguelike.details or {}).values():
        endbook = detail.archive_comp.endbook if detail.archive_comp else None
        if endbook:
            for entry in (endbook.endbook or {}).values():
                yield entry.avg_id, entry.title
    if sandbox.detail:
        details = (sandbox.detail.sandbox_v2 or {}) | (sandbox.detail.sandbox_v3 or {})
        for detail in details.values():
            for quest in (detail.archive_quest_data or {}).values():
                for entry in quest.avg_data_list or ():
                    yield entry.avg_id, entry.avg_name


def build_display_titles(
    rules: DisplayTitleRules,
    review: StoryReviewTable,
    archives: StoryReviewMetaTable,
    roguelike: RoguelikeTopicTable,
    sandbox: SandboxPermTable,
) -> StoryDisplayTitles:
    review_names = _index_names(
        (entry.story_txt, entry.story_name)
        for group in review.values()
        for entry in group.info_unlock_datas or ()
    )
    archive_names = _index_names(_archive_entries(archives, roguelike, sandbox))
    names = {}
    for path, candidates in (archive_names | review_names).items():
        if len(candidates) == 1:
            [name] = candidates
            if not WIKITEXT_SYNTAX.search(name):
                names[path] = name
    return StoryDisplayTitles(rules, names)


async def _load_display_titles(
    review: StoryReviewTable,
    archives: StoryReviewMetaTable,
    roguelike: RoguelikeTopicTable,
    sandbox: SandboxPermTable,
) -> StoryDisplayTitles:
    rules = DisplayTitleRules.model_validate_json(
        await anyio.Path(DISPLAY_TITLES_PATH).read_bytes()
    )
    return build_display_titles(rules, review, archives, roguelike, sandbox)


DisplayTitles = Annotated[StoryDisplayTitles, Depends(_load_display_titles)]
