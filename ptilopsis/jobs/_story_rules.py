"""剧情页的 Wiki 特例与剧本路径规范。"""

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated

import anyio
from pydantic import Field, field_validator

from ptilopsis.config import get_settings
from ptilopsis.gamedata._base import GameDataModel
from ptilopsis.utils.di import Depends

SCRIPT_PATH = re.compile(r"[\w\[\].-]+(?:/[\w\[\].-]+)+")
RULES_PATH = Path(__file__).with_name("story_rules.json")


def title_key(title: str) -> str:
    """Wiki 将下划线和连续空白规范化成单个空格。"""
    return " ".join(title.replace("_", " ").split())


def script_path(path: str) -> str:
    return path.strip().removesuffix(".txt")


def valid_script_path(path: str) -> bool:
    return bool(SCRIPT_PATH.fullmatch(path)) and not {".", ".."}.intersection(
        path.split("/")
    )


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


class ManualStory(GameDataModel):
    title: str
    label: str
    path: str
    # 省略时复用导航文案，显式 null 时按游戏数据取名。
    display_title: str | None = Field(default_factory=lambda data: data["label"])
    kind: str | None = None
    group: str | None = None
    hidden: bool = False

    @field_validator("path")
    @classmethod
    def normalize_path(cls, path: str) -> str:
        path = script_path(path)
        if not valid_script_path(path):
            raise ValueError(f"无效的剧本路径：{path}")
        return path


class ManualGroup(GameDataModel):
    name: str
    kind: str
    rows: dict[str, list[ManualStory]]


class StoryRules(GameDataModel):
    act_type: dict[str, str]
    avg_tag: dict[str, str]
    append: list[StoryEntry]
    override: dict[str, dict[str, StoryEntry]]
    display_titles: dict[str, str]
    navigation: dict[str, list[ManualGroup]]

    def manual_stories(self) -> Iterator[ManualStory]:
        for groups in self.navigation.values():
            for group in groups:
                for entries in group.rows.values():
                    yield from entries

    @property
    def manual_paths(self) -> set[str]:
        # 隐藏条目也要排除，避免从玩法档案重新生成。
        return {entry.path for entry in self.manual_stories()}


async def _load_story_rules() -> StoryRules:
    rules_path = get_settings().story_rules_path or RULES_PATH
    return StoryRules.model_validate_json(await anyio.Path(rules_path).read_bytes())


Rules = Annotated[StoryRules, Depends(_load_story_rules)]
