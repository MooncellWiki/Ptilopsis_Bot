"""给已有战斗关卡补上地图预览。默认匿名读取，只输出差异和逐页报告。

uv run python scripts/backfill_stage_maps.py out/maps --only 1-7 --only 授法
uv run python scripts/backfill_stage_maps.py out/maps --category 分类:剿灭关卡
uv run python scripts/backfill_stage_maps.py out/maps --only 1-7 --apply
"""

import argparse
import difflib
import json
import re
import uuid
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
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
from ptilopsis.utils.wiki import PageRevision, Wiki, WikiError
from ptilopsis.wikitext import OPAQUE_TAG, MergeError, scan

INFO = re.compile(
    r"\{\{\s*(?:(?:模板|template)\s*:\s*)?(普通|剿灭)关卡信息\s*[|}]", re.I
)
ENEMIES = re.compile(r"\{\{\s*(?:(?:模板|template)\s*:\s*)?敌方情报\s*[|}]", re.I)
MISSIONS = re.compile(r"\{\{\s*(?:(?:模板|template)\s*:\s*)?关卡模组任务\s*[|}]", re.I)
ANY_HEADING = re.compile(
    r"^(={1,6})(?!=)(.+?)(?<!=)\1[ \t]*(?:<!--[^\n]*?-->[ \t]*)*\r?$", re.M
)
WIDGET = re.compile(r"\{\{\s*#widget\s*:\s*StageMap\b", re.I)
FOOTER = re.compile(r"^(?:\[\[(?:分类|Category)\s*:|\{\{关卡导航\b)", re.I | re.M)
CONTAINER_TAG = re.compile(
    r"<(/?)(tabber|tabbertransclude|includeonly|noinclude|onlyinclude|gallery|poem)\b[^>]*>",
    re.I,
)
CAT_ROGUELIKE = re.compile(
    r"\[\[\s*(?:分类|Category)\s*:\s*集成战略关卡\s*(?:\||\]\])", re.I
)
CAT_CRISIS = re.compile(
    r"\[\[\s*(?:分类|Category)\s*:\s*危机合约关卡\s*(?:\||\]\])", re.I
)
SPECIAL = {
    "悖论模拟": "handbook_info_table",
    "训练场": "story_review_meta_table",
    "生息演算": "sandbox_perm_table",
    "全息作战矩阵": "crisis_v2_table",
}
GLOBAL_EDIT_ERRORS = frozenset(
    {"assertuserfailed", "notloggedin", "badtoken", "readonly", "ratelimited"}
)


def normalize_level_id(level_id: str) -> str:
    """对齐 StageMap/data.ts 的路径规范化规则。"""
    return level_id.strip().removesuffix(".json").removesuffix(".JSON").lower()


def level_file_path(level_id: str) -> str:
    return f"levels/{normalize_level_id(level_id)}.json"


def _scan_ignored_ranges(text: str) -> list[tuple[int, int, bool]]:
    """找出 HTML 注释与不透明标签范围，返回 ``(start, end, is_comment)``。"""
    ranges: list[tuple[int, int, bool]] = []
    i = 0
    while i < len(text):
        if text.startswith("<!--", i):
            end = text.find("-->", i + 4)
            if end < 0:
                raise MergeError("有未闭合的注释")
            ranges.append((i, end + 3, True))
            i = end + 3
            continue
        if tag := OPAQUE_TAG.match(text, i):
            if tag.group().endswith("/>"):
                ranges.append((i, tag.end(), False))
                i = tag.end()
                continue
            close = re.compile(rf"</{tag[1]}\s*>", re.I).search(text, tag.end())
            if not close:
                raise MergeError(f"有未闭合的 <{tag[1]}> 标签")
            ranges.append((i, close.end(), False))
            i = close.end()
            continue
        i += 1
    return ranges


def strip_comments(text: str) -> str:
    """移除不透明标签之外的 HTML 注释，贴近 MediaWiki 模板参数解析语义。"""
    ranges = _scan_ignored_ranges(text)
    if not any(is_comment for _, _, is_comment in ranges):
        return text
    parts: list[str] = []
    pos = 0
    for start, end, is_comment in ranges:
        if not is_comment:
            continue
        parts.append(text[pos:start])
        pos = end
    parts.append(text[pos:])
    return "".join(parts)


def mask_non_wikitext(text: str) -> str:
    """将注释与不透明标签替换为等长空白（保留换行），保持字符偏移不变。"""
    ranges = _scan_ignored_ranges(text)
    if not ranges:
        return text
    parts: list[str] = []
    pos = 0
    for start, end, _ in ranges:
        parts.append(text[pos:start])
        parts.append(re.sub(r"[^\r\n]", " ", text[start:end]))
        pos = end
    parts.append(text[pos:])
    return "".join(parts)


def container_spans(text: str) -> list[tuple[int, int]]:
    """找出顶层容器标签（tabber/includeonly/noinclude 等）的范围。

    跳过注释、不透明标签、模板调用与内部链接里的标签，避免误判 infobox 内的
    ``<tabber>``。遇到未闭合或交错的容器标签抛 MergeError。
    """
    stack: list[tuple[str, int]] = []
    containers: list[tuple[str, int]] = []
    spans: list[tuple[int, int]] = []
    links = 0
    i = 0
    while i < len(text):
        if text.startswith("<!--", i):
            end = text.find("-->", i + 4)
            if end < 0:
                raise MergeError("有未闭合的注释")
            i = end + 3
            continue
        if tag := OPAQUE_TAG.match(text, i):
            if tag.group().endswith("/>"):
                i = tag.end()
                continue
            close = re.compile(rf"</{tag[1]}\s*>", re.I).search(text, tag.end())
            if not close:
                raise MergeError(f"有未闭合的 <{tag[1]}> 标签")
            i = close.end()
            continue
        if text.startswith("{{{{", i):
            raise MergeError("有连续四个以上的 {,需要完整的 MediaWiki 解析器")
        if text.startswith("{{{", i):
            stack.append(("argument", i))
            i += 3
            continue
        if text.startswith("{{", i):
            stack.append(("template", i))
            i += 2
            continue
        if stack and text.startswith("}}}" if stack[-1][0] == "argument" else "}}", i):
            kind, _ = stack.pop()
            i += 3 if kind == "argument" else 2
            continue
        if text.startswith("[[", i):
            links += 1
            i += 2
            continue
        if text.startswith("]]", i):
            if not links:
                raise MergeError("有多余的链接结束括号")
            links -= 1
            i += 2
            continue
        if not stack and not links and (ctag := CONTAINER_TAG.match(text, i)):
            closing = bool(ctag[1])
            name = ctag[2].lower()
            if not closing and ctag.group().endswith("/>"):
                i = ctag.end()
                continue
            if not closing:
                containers.append((name, i))
            else:
                if not containers or containers[-1][0] != name:
                    raise MergeError(f"有未匹配或交错的 </{ctag[2]}> 标签")
                _, start = containers.pop()
                if not containers:
                    spans.append((start, ctag.end()))
            i = ctag.end()
            continue
        i += 1
    if containers:
        raise MergeError(f"有未闭合的 <{containers[-1][0]}> 标签")
    return spans


def _in_any(pos: int, spans: list[tuple[int, int]]) -> bool:
    return any(start <= pos < end for start, end in spans)


def _strictly_in_any(pos: int, spans: list[tuple[int, int]]) -> bool:
    return any(start < pos < end for start, end in spans)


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


def template_params(
    inner: str, names: set[str], *, aliases: dict[str, str] | None = None
) -> dict[str, str]:
    """按 MediaWiki 区分大小写、跳过注释和嵌套等号的规则提取指定命名参数。"""
    _, pipes, _ = scan(inner)
    fields: dict[str, str] = {}
    for left, right in pairwise([*pipes, len(inner)]):
        part = inner[left + 1 : right]
        _, _, equals = scan(part)
        if not equals:
            continue
        raw_key = strip_comments(part[: equals[0]]).strip()
        key = (aliases or {}).get(raw_key, raw_key)
        if key not in names:
            continue
        if key in fields:
            raise MergeError(f"重复参数 {key}")
        fields[key] = strip_comments(part[equals[0] + 1 :]).strip()
    return fields


def locate(text: str) -> Target:
    """只接受单关卡、唯一顶层敌方情报。保留提示、手写注释及所有下级标题。"""
    active = mask_non_wikitext(text)
    if WIDGET.search(active):
        raise MergeError("已有 StageMap")
    spans, _, equals = scan(text)
    containers = container_spans(text)

    info = [(a, b) for a, b in spans if INFO.match(text, a)]
    if len(info) != 1 or _in_any(info[0][0], containers):
        raise MergeError("无法确定唯一的关卡信息模板")
    start, end = info[0]
    params = template_params(
        text[start + 2 : end - 2],
        {"关卡id", "关卡类型", "战斗关卡"},
        aliases={"关卡ID": "关卡id"},
    )
    stage_id = params.get("关卡id", "")
    stage_type = params.get("关卡类型", "")
    battle_flag = params.get("战斗关卡", "")
    if "{{" in stage_id or "{{" in stage_type or "{{" in battle_flag:
        raise MergeError("关卡信息参数含模板表达式，无法确定取值")
    if not stage_id or battle_flag.lower() == "false":
        raise MergeError("缺少关卡 id 或非战斗关卡")

    top = set(equals)
    all_headings = [m for m in ANY_HEADING.finditer(text) if m.start() in top]
    if any(strip_comments(m[2]).strip() == "地图预览" for m in all_headings):
        raise MergeError("已有地图预览章节")
    headings = [m for m in all_headings if len(m[1]) <= 2]
    enemy = [
        m
        for m in headings
        if m[1] == "==" and strip_comments(m[2]).strip() in {"敌方情报", "敌人情报"}
    ]
    if len(enemy) != 1 or enemy[0].start() < end:
        raise MergeError("无法确定唯一的敌方情报章节")
    if _in_any(enemy[0].start(), containers):
        raise MergeError("敌方情报章节位于容器标签内，无法安全定位")

    offset = next(
        (
            m.start()
            for m in headings
            if m.start() > enemy[0].start() and not _in_any(m.start(), containers)
        ),
        len(text),
    )
    if any(
        enemy[0].end() <= m.start() < offset and _in_any(m.start(), containers)
        for m in headings
    ):
        raise MergeError("敌方情报章节的容器标签内含有标题，无法安全定位")

    if offset == len(text) and (footer := FOOTER.search(active, enemy[0].end())):
        # 末节可能直接接导航或分类，不能把新章节插在未闭合的模板、注释或容器里。
        if _in_any(footer.start(), containers):
            raise MergeError("页脚位于容器标签内，无法安全定位")
        scan(text[: footer.start()])
        offset = footer.start()
    if _strictly_in_any(offset, containers):
        raise MergeError("插入位置位于容器标签内，无法安全定位")

    # 敌方情报末尾默认调用「关卡模组任务」。保留手动关闭或手动放置的模组任务。
    section_spans = [(a, b) for a, b in spans if enemy[0].end() <= a < offset]
    span_starts = {a for a, _ in section_spans}
    if any(
        m.start() not in span_starts
        for m in ENEMIES.finditer(active, enemy[0].end(), offset)
    ):
        raise MergeError("敌方情报嵌套在其他模板内，无法安全定位")
    if any(
        m.start() not in span_starts
        for m in MISSIONS.finditer(active, enemy[0].end(), offset)
    ):
        raise MergeError("模组任务嵌套在其他模板内，无法安全定位")

    enemy_calls = [(a, b) for a, b in section_spans if ENEMIES.match(text, a)]
    mission_calls = [(a, b) for a, b in section_spans if MISSIONS.match(text, a)]
    if any(_in_any(a, containers) for a, _ in enemy_calls + mission_calls):
        raise MergeError("敌方情报或模组任务位于容器标签内，无法安全定位")
    if len(enemy_calls) > 1 or len(mission_calls) > 1:
        raise MergeError("无法确定模组任务的显示位置")

    defer_at = None
    if enemy_calls:
        ea, eb = enemy_calls[0]
        flags = template_params(text[ea + 2 : eb - 2], {"关卡模组任务off"})
        off_value = flags.get("关卡模组任务off", "")
        if "{{" in off_value:
            raise MergeError("无法确定模组任务开关取值")
        if off_value:
            pass
        elif flags:
            raise MergeError("无法确定模组任务的显示位置")
        else:
            defer_at = eb - 2

    if mission_calls:
        ma, mb = mission_calls[0]
        if defer_at is not None:
            raise MergeError("自动和手动模组任务同时存在")
        if enemy_calls and ma < enemy_calls[0][0]:
            raise MergeError("模组任务位于敌方情报模板之前")
        if strip_comments(text[mb:offset]).strip():
            raise MergeError("手动模组任务后仍有正文，无法确定插入位置")
        offset = ma
    elif defer_at is not None and MISSIONS.search(active, offset):
        raise MergeError("页面已有手动模组任务")

    source = SPECIAL.get(stage_type, "stage_table")
    if stage_id.startswith("ro_"):
        source = "roguelike_table"  # 灰蕈迷境使用独立旧表
    elif re.match(r"ro\d+_", stage_id) or CAT_ROGUELIKE.search(active):
        source = "roguelike_topic_table"
    elif CAT_CRISIS.search(active):
        source = "crisis"
    elif stage_type == "生息演算":
        if stage_id.startswith("sandbox_0_"):
            source = "sandbox_table"
        elif stage_id.startswith("sandbox_2_"):
            raise MergeError("多区块生息演算关卡暂不支持 StageMap")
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
        for row in (table.get("info", {}).get("mapStageDataMap") or {}).values():
            yield row.get("stageId"), row.get("levelId")
        return
    if source == "sandbox_table":
        for act in (table.get("sandboxActTables") or {}).values():
            for stage in (act.get("stageDatas") or {}).values():
                yield stage.get("stageId"), stage.get("levelId")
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
    elif source == "stage_table":
        stages = table.stages or {}
    else:
        raise ValueError(f"未知关卡来源：{source}")
    for stage in stages.values():
        yield stage.stage_id, stage.level_id


@dataclass
class LevelCatalog:
    """一次补录批量加载到的关卡表、场景映射与特殊难度索引。"""

    levels: dict[tuple[str, str], set[str]] = field(
        default_factory=lambda: defaultdict(set)
    )
    source_errors: dict[str, str] = field(default_factory=dict)
    scene_pairs: dict[str, str] | None = field(default_factory=dict)
    multiplay_hard_ids: set[str] = field(default_factory=set)
    res_version: str | None = None

    def effective_level_id(self, level_id: str) -> str:
        if not self.scene_pairs:
            return level_id
        return self.scene_pairs.get(normalize_level_id(level_id), level_id)


def _extract_scene_pairs(table: Any) -> dict[str, str]:
    pairs: dict[str, str] = {}
    for key, pair in (table.level_scene_pairs or {}).items():
        if pair.level_id and pair.level_id.strip():
            pairs[normalize_level_id(key)] = pair.level_id.strip()
    return pairs


def _extract_multiplay_hard_ids(table: Any) -> set[str]:
    hard: set[str] = set()
    activity = table.activity
    if activity is None:
        return hard
    for multiplayer in (activity.multiplay_v3 or {}).values():
        modes = multiplayer.map_type_data_dict or {}
        for stage_id, stage_map in (multiplayer.map_data_dict or {}).items():
            if stage_map.mode_id is None:
                continue
            mode = modes.get(stage_map.mode_id)
            if (
                mode is not None
                and mode.difficulty in ("DIFFICULTY", "3")
                and not (stage_id.endswith("#f#") or stage_id.startswith("tough_"))
            ):
                hard.add(stage_id)
    return hard


async def load_levels(
    sources: set[str], *, client: TorappuClient | None = None
) -> LevelCatalog:
    catalog = LevelCatalog()
    if not sources:
        return catalog
    owns_client = client is None
    if client is None:
        client = TorappuClient(config.torappu_url)
    try:
        version: str | None = None

        async def ensure_version() -> str:
            nonlocal version
            if version is None:
                version = (await client.latest_version()).res_version
                catalog.res_version = version
                logger.info(f"使用资源版本 {version}")
            return version

        for source in sorted(sources):
            try:
                if source == "crisis":
                    async with make_client() as http:
                        response = await http.get(
                            "https://weedy.prts.wiki/crisis_info.json",
                            follow_redirects=True,
                        )
                        response.raise_for_status()
                        table = response.json()
                    if not (table.get("info", {}).get("mapStageDataMap") or {}):
                        catalog.source_errors[source] = (
                            "数据源 crisis 当前无可用关卡映射（休赛期或表为空）"
                        )
                        continue
                elif source == "sandbox_table":
                    ver = await ensure_version()
                    table = json.loads(
                        await client.fetch(ver, "excel/sandbox_table.json")
                    )
                else:
                    ver = await ensure_version()
                    spec = TABLES[source]
                    table = spec.model.model_validate_json(
                        await client.fetch(ver, spec.path)
                    )
                for stage_id, level_id in entries(source, table):
                    if stage_id and level_id and level_id.strip():
                        catalog.levels[source, stage_id.strip()].add(level_id.strip())
            except Exception as exc:
                logger.warning(f"读取数据源 {source} 失败：{exc}")
                catalog.source_errors[source] = f"数据源 {source} 读取失败：{exc}"

        if catalog.levels:
            try:
                ver = await ensure_version()
                misc_spec = TABLES["battle_misc_table"]
                misc_table = misc_spec.model.model_validate_json(
                    await client.fetch(ver, misc_spec.path)
                )
                catalog.scene_pairs = _extract_scene_pairs(misc_table)
            except Exception as exc:
                logger.warning(f"读取 battle_misc_table 失败：{exc}")
                catalog.scene_pairs = None

            if "stage_table" in sources and "stage_table" not in catalog.source_errors:
                try:
                    ver = await ensure_version()
                    act_spec = TABLES["activity_table"]
                    act_table = act_spec.model.model_validate_json(
                        await client.fetch(ver, act_spec.path)
                    )
                    catalog.multiplay_hard_ids = _extract_multiplay_hard_ids(act_table)
                except Exception as exc:
                    logger.warning(f"读取 activity_table 失败：{exc}")
    finally:
        if owns_client:
            await client.aclose()
    return catalog


async def verify_levels(
    level_ids: Iterable[str],
    catalog: LevelCatalog,
    *,
    client: TorappuClient | None = None,
) -> dict[str, tuple[str, str | None]]:
    """探测解析后的关卡 JSON 在 torappu 归档（all）或当前版本是否真实存在。

    返回 ``{原始 level_id: ("available" | "missing" | "error", 详情)}``。
    探测时先按 ``levelScenePairs`` 解析实际路径，写入 Widget 仍保留原始 ``levelId``。
    """
    unique_ids = list(dict.fromkeys(level_ids))
    if not unique_ids:
        return {}
    path_by_id = {
        level_id: level_file_path(catalog.effective_level_id(level_id))
        for level_id in unique_ids
    }
    unique_paths = list(dict.fromkeys(path_by_id.values()))
    path_status: dict[str, tuple[str, str | None]] = {}

    owns_client = client is None
    if client is None:
        client = TorappuClient(config.torappu_url)
    try:

        async def probe_one(path: str) -> None:
            all_error: Exception | None = None
            try:
                if await client.exists("all", path):
                    path_status[path] = ("available", None)
                    return
            except Exception as exc:
                all_error = exc
            if catalog.res_version is not None:
                try:
                    if await client.exists(catalog.res_version, path):
                        path_status[path] = ("available", None)
                        return
                except Exception as exc:
                    path_status[path] = ("error", str(exc))
                    return
            if all_error is not None:
                path_status[path] = ("error", str(all_error))
                return
            if catalog.scene_pairs is None:
                path_status[path] = ("error", "无法读取 battle_misc_table")
                return
            path_status[path] = ("missing", None)

        async with anyio.create_task_group() as tg:
            for path in unique_paths:
                tg.start_soon(probe_one, path)
    finally:
        if owns_client:
            await client.aclose()

    return {level_id: path_status[path] for level_id, path in path_by_id.items()}


async def _write_report(path: anyio.Path, report: dict[str, str]) -> None:
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    await tmp.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    await tmp.replace(path)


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
        if page.ns != 0:
            report[page.title] = "非主名字空间页面，跳过"
            continue
        if page.redirect or page.contentmodel != "wikitext":
            report[page.title] = "重定向或非 wikitext 页面"
            continue
        try:
            targets.append((page, locate(page.text)))
        except MergeError as exc:
            report[page.title] = str(exc)

    sources = {t.source for _, t in targets}
    torappu = TorappuClient(config.torappu_url) if sources else None
    try:
        catalog = await load_levels(sources, client=torappu)
        matched: list[tuple[PageRevision, Target, str]] = []
        for page, target in targets:
            if target.source in catalog.source_errors:
                report[page.title] = catalog.source_errors[target.source]
                continue
            if (
                target.source == "stage_table"
                and target.stage_id in catalog.multiplay_hard_ids
            ):
                report[page.title] = "联机困难关卡暂不支持 StageMap 显式难度"
                continue
            paths = catalog.levels.get((target.source, target.stage_id))
            if not paths:
                report[page.title] = (
                    f"数据源 {target.source} 中未找到 {target.stage_id}"
                )
                continue
            if len(paths) != 1:
                report[page.title] = f"无法唯一匹配关卡文件 {target.stage_id}"
                continue
            matched.append((page, target, next(iter(paths))))

        availability = await verify_levels(
            (level_id for _, _, level_id in matched), catalog, client=torappu
        )
    finally:
        if torappu is not None:
            await torappu.aclose()

    edits = []
    diff = []
    for page, target, level_id in matched:
        status, detail = availability[level_id]
        if status == "missing":
            effective = catalog.effective_level_id(level_id)
            report[page.title] = f"torappu 缺少关卡文件 {effective}"
            continue
        if status != "available":
            report[page.title] = f"校验关卡文件失败：{detail}"
            continue
        text = target.insert(page.text, level_id)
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
    report_path = directory / "report.json"
    await _write_report(report_path, report)
    if apply:
        try:
            for page, text in edits:
                try:
                    ok = await wiki.edit_revision(
                        page, text, "在敌方情报后补充关卡地图预览"
                    )
                except WikiError as exc:
                    report[page.title] = f"写入失败（{exc.code}）：{exc.info}"
                    logger.warning(f"写入失败：{page.title} ({exc.code}: {exc.info})")
                    if exc.code in GLOBAL_EDIT_ERRORS:
                        raise
                    continue
                report[page.title] = "已补录" if ok else "版本冲突或页面已删除，跳过"
        finally:
            await _write_report(report_path, report)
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
