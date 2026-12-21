"""给已有战斗关卡补上地图预览。默认匿名读取，只输出差异和逐页报告。

uv run python scripts/backfill_stage_maps.py out/maps --only 1-7 --only 授法
uv run python scripts/backfill_stage_maps.py out/maps --category 分类:剿灭关卡
uv run python scripts/backfill_stage_maps.py out/maps --only 1-7 --apply
"""

import argparse
import difflib
import json
import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import Any

import anyio

from ptilopsis.config import config, get_settings
from ptilopsis.jobs.params import TABLES
from ptilopsis.jobs.stage import render_stage_map, roguelike_level_id
from ptilopsis.log import logger
from ptilopsis.utils.http import make_client
from ptilopsis.utils.torappu import TorappuClient
from ptilopsis.utils.wiki import PageRevision, Wiki
from ptilopsis.wikitext import MergeError, scan

INFO = re.compile(
    r"\{\{\s*(?:(?:模板|template)\s*:\s*)?(普通|剿灭)关卡信息\s*[|}]", re.I
)
ENEMIES = re.compile(r"\{\{\s*(?:(?:模板|template)\s*:\s*)?敌方情报\s*[|}]", re.I)
MISSIONS = re.compile(r"\{\{\s*(?:(?:模板|template)\s*:\s*)?关卡模组任务\s*[|}]", re.I)
HEADING = re.compile(
    r"^(={1,2})(?!=)(.+?)(?<!=)\1[ \t]*(?:<!--[^\n]*?-->[ \t]*)?\r?$", re.M
)
WIDGET = re.compile(r"\{\{\s*#widget\s*:\s*StageMap\b", re.I)
FOOTER = re.compile(r"^(?:\[\[(?:分类|Category)\s*:|\{\{关卡导航\b)", re.I | re.M)
SPECIAL = {
    "悖论模拟": "handbook_info_table",
    "训练场": "story_review_meta_table",
    "生息演算": "sandbox_perm_table",
    "全息作战矩阵": "crisis_v2_table",
}


@dataclass(frozen=True)
class Target:
    stage_id: str
    source: str
    offset: int
    defer_at: int | None

    def insert(self, text: str, level_id: str) -> str:
        before, after = text[: self.offset], text[self.offset :]
        newline = "\r\n" if "\r\n" in text else "\n"
        block = render_stage_map(level_id, self.stage_id).replace("\n", newline)
        if self.defer_at is not None:
            left, right = before[: self.defer_at], before[self.defer_at :]
            sep = newline if left.endswith("\n") else ""
            before = left + "|关卡模组任务off=1" + sep + right
            block += newline + "{{关卡模组任务}}"
        if not before.endswith("\n"):
            block = newline + block
        if after or text.endswith("\n"):
            block += newline
        return before + block + after


def template_params(inner: str, names: set[str]) -> dict[str, str]:
    _, pipes, _ = scan(inner)
    fields = {}
    for left, right in pairwise([*pipes, len(inner)]):
        key, _, value = inner[left + 1 : right].partition("=")
        key = key.strip().casefold()
        if key not in names:
            continue
        if key in fields:
            raise MergeError(f"重复参数 {key}")
        fields[key] = value.strip()
    return fields


def locate(text: str) -> Target:
    """只接受单关卡、唯一顶层敌方情报。保留提示、手写注释及所有下级标题。"""
    if WIDGET.search(text):
        raise MergeError("已有 StageMap")
    spans, _, equals = scan(text)
    info = [(a, b) for a, b in spans if INFO.match(text, a)]
    if len(info) != 1:
        raise MergeError("无法确定唯一的关卡信息模板")
    start, end = info[0]
    params = template_params(
        text[start + 2 : end - 2], {"关卡id", "关卡类型", "战斗关卡"}
    )
    stage_id = params.get("关卡id", "")
    if not stage_id or params.get("战斗关卡", "").lower() == "false":
        raise MergeError("缺少关卡 id 或非战斗关卡")

    top = set(equals)
    headings = [m for m in HEADING.finditer(text) if m.start() in top]
    if any(m[2].strip() == "地图预览" for m in headings):
        raise MergeError("已有地图预览章节")
    enemy = [
        m for m in headings if m[1] == "==" and m[2].strip() in {"敌方情报", "敌人情报"}
    ]
    if len(enemy) != 1 or enemy[0].start() < end:
        raise MergeError("无法确定唯一的敌方情报章节")
    offset = next(
        (m.start() for m in headings if m.start() > enemy[0].start()), len(text)
    )
    if offset == len(text) and (footer := FOOTER.search(text, enemy[0].end())):
        # 末节可能直接接导航或分类，不能把新章节插在未闭合的模板或注释里。
        scan(text[: footer.start()])
        offset = footer.start()

    # 敌方情报末尾默认调用「关卡模组任务」。保留手动关闭或手动放置的模组任务。
    defer_at = None
    for a, b in spans:
        if not enemy[0].end() <= a < offset:
            continue
        if MISSIONS.match(text, a):
            if defer_at is not None:
                raise MergeError("自动和手动模组任务同时存在")
            offset = a
            break
        if ENEMIES.match(text, a):
            flags = template_params(text[a + 2 : b - 2], {"关卡模组任务off"})
            if flags.get("关卡模组任务off"):
                continue
            if flags or defer_at is not None:
                raise MergeError("无法确定模组任务的显示位置")
            defer_at = b - 2

    source = SPECIAL.get(params.get("关卡类型", ""), "stage_table")
    if stage_id.startswith("ro_"):
        source = "roguelike_table"  # 灰蕈迷境使用独立旧表
    elif re.match(r"ro\d+_", stage_id) or "[[分类:集成战略关卡" in text:
        source = "roguelike_topic_table"
    elif "[[分类:危机合约关卡" in text:
        source = "crisis"
    return Target(stage_id, source, offset, defer_at)


def entries(source: str, table: Any) -> Iterable[tuple[str | None, str | None]]:
    """只使用数据表中的标识，不按关卡名或截图名拼 levelId。"""
    if source == "roguelike_table":
        for stage in (table.stages or {}).values():
            yield stage.id, stage.level_id
        return
    if source == "roguelike_topic_table":
        for topic in (table.details or {}).values():
            for stage in (topic.stages or {}).values():
                yield stage.id, roguelike_level_id(stage)
        return
    if source == "crisis":
        for row in table["info"]["mapStageDataMap"].values():
            yield row.get("stageId"), row.get("levelId")
        return
    if source == "handbook_info_table":
        stages = table.handbook_stage_data or {}
    elif source == "story_review_meta_table":
        if table.training_camp_data is None:
            return
        stages = table.training_camp_data.stage_data or {}
    elif source == "sandbox_perm_table":
        if table.detail is None:
            return
        for act in (table.detail.sandbox_v2 or {}).values():
            for stage in (act.stage_data or {}).values():
                yield stage.stage_id, stage.level_id
        return
    elif source == "crisis_v2_table":
        if table.recal_rune_data is None:
            return
        for season in (table.recal_rune_data.seasons or {}).values():
            for stage in (season.stages or {}).values():
                yield stage.stage_id, stage.level_id
        return
    else:
        stages = table.stages or {}
    for stage in stages.values():
        yield stage.stage_id, stage.level_id


async def load_levels(sources: set[str]) -> dict[tuple[str, str], set[str]]:
    result: dict[tuple[str, str], set[str]] = defaultdict(set)
    if not sources:
        return result
    client = TorappuClient(config.torappu_url)
    try:
        version = None
        for source in sorted(sources):
            if source == "crisis":
                async with make_client() as http:
                    response = await http.get(
                        "https://weedy.prts.wiki/crisis_info.json",
                        follow_redirects=True,
                    )
                    response.raise_for_status()
                    table = response.json()
            else:
                if version is None:
                    version = (await client.latest_version()).res_version
                    logger.info(f"使用资源版本 {version}")
                spec = TABLES[source]
                table = spec.model.model_validate_json(
                    await client.fetch(version, spec.path)
                )
            for stage_id, level_id in entries(source, table):
                if stage_id and level_id and level_id.strip():
                    result[source, stage_id.strip()].add(level_id.strip())
    finally:
        await client.aclose()
    return result


async def category_titles(wiki: Wiki, category: str) -> list[str]:
    # 匿名请求的上限低于 Wiki.category 的分页大小，使用服务器返回的继续标记。
    params: dict[str, Any] = {
        "list": "categorymembers",
        "cmtitle": category,
        "cmnamespace": 0,
        "cmlimit": "max",
    }
    titles = []
    while True:
        response = await wiki._query(params)
        titles.extend(p["title"] for p in response["query"]["categorymembers"])
        if "continue" not in response:
            return titles
        params = {**params, **response["continue"]}


async def backfill(
    wiki: Wiki, out: Path, titles: list[str], *, apply: bool = False
) -> None:
    report: dict[str, str] = {}
    targets: list[tuple[PageRevision, Target]] = []
    pages = await wiki.read_revisions(titles)
    for title in titles:
        if title not in pages:
            report[title] = "页面不存在"
    for page in {p.title: p for p in pages.values()}.values():
        if page.redirect or page.contentmodel != "wikitext":
            report[page.title] = "重定向或非 wikitext 页面"
            continue
        try:
            targets.append((page, locate(page.text)))
        except MergeError as exc:
            report[page.title] = str(exc)

    levels = await load_levels({t.source for _, t in targets})
    edits = []
    diff = []
    for page, target in targets:
        paths = levels.get((target.source, target.stage_id))
        if not paths or len(paths) != 1:
            report[page.title] = f"无法唯一匹配关卡文件 {target.stage_id}"
            continue
        text = target.insert(page.text, next(iter(paths)))
        for line in difflib.unified_diff(
            page.text.splitlines(keepends=True),
            text.splitlines(keepends=True),
            f"{page.title} (r{page.revid})",
            page.title,
        ):
            diff.append(line)
            if not line.endswith("\n"):
                diff.append("\n\\ No newline at end of file\n")
        report[page.title] = "待补录"
        edits.append((page, text))

    directory = anyio.Path(out)
    await directory.mkdir(parents=True, exist_ok=True)
    await (directory / "stage-maps.diff").write_bytes("".join(diff).encode("utf-8"))
    if apply:
        for page, text in edits:
            ok = await wiki.edit_revision(page, text, "在敌方情报后补充关卡地图预览")
            report[page.title] = "已补录" if ok else "版本冲突或页面已删除，跳过"
    await (directory / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    logger.info(
        f"{'写入' if apply else '预览'}模式，共 {len(report)} 页，匹配 {len(edits)} 页"
    )


async def run(out: Path, only: list[str], categories: list[str], apply: bool) -> None:
    if apply:
        settings = get_settings()
        wiki = await Wiki.login(
            config.api_url,
            *settings.require_wiki_credentials(),
            rate_safety=settings.rate_safety,
            write_min_interval=settings.write_min_interval,
        )
    else:
        wiki = Wiki(config.api_url, mode="dev")
    try:
        resolved = await wiki.resolve(only)
        titles = [resolved.get(title, title) for title in only]
        for category in categories:
            titles.extend(await category_titles(wiki, category))
        await backfill(wiki, out, list(dict.fromkeys(titles)), apply=apply)
    finally:
        await wiki.aclose()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="补录关卡地图预览，默认只输出差异", allow_abbrev=False
    )
    parser.add_argument(
        "out", type=Path, help="stage-maps.diff 和 report.json 的输出目录"
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--only", action="append", help="页面名或重定向，可重复")
    group.add_argument("--category", action="append", help="关卡分类全名，可重复")
    parser.add_argument("--apply", action="store_true", help="登录并写入已有页面")
    args = parser.parse_args()
    anyio.run(run, args.out, args.only or [], args.category or [], args.apply)


if __name__ == "__main__":
    main()
