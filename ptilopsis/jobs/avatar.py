"""同步「微件:干员头像」中的干员名、职业和稀有度。"""

import re

from ptilopsis.jobs.basic import iter_operators, trans_profession, trans_rarity
from ptilopsis.jobs.params import CharacterTable
from ptilopsis.utils.job import SkipJob, job
from ptilopsis.utils.wiki import Wiki

TITLE = "微件:干员头像"
OPS_START = '<!--{assign var="ops" value=[\n'
OPS_END = "\n]}-->"
PROFESSIONS = {"先锋", "近卫", "重装", "狙击", "术师", "医疗", "辅助", "特种"}
RARITIES = {"0", "1", "2", "3", "4", "5"}
ENTRY = re.compile(r"    '((?:[^'\\\n]|\\')+)'=>\['([^'\n]+)', '([0-5])'\]")


def merge_ops(text: str, updates: dict[str, tuple[str, str]]) -> str:
    """只替换已有的 ops 数组，保留暂未收录或手动补入的条目。"""
    prefix, _, rest = text.partition(OPS_START)
    body, end, suffix = rest.partition(OPS_END)
    if text.count(OPS_START) != 1 or not end:
        raise SkipJob(f"{TITLE} 缺少唯一的 ops 数组")

    ops: dict[str, tuple[str, str]] = {}
    for line in body.split(",\n"):
        match = ENTRY.fullmatch(line)
        if not match:
            raise SkipJob(f"{TITLE} 的 ops 格式已变化")
        name, profession, rarity = match.groups()
        name = name.replace("\\'", "'")
        if name in ops:
            raise SkipJob(f"{TITLE} 的 ops 中干员名重复：{name}")
        ops[name] = profession, rarity

    merged = ops | updates
    if merged == ops:
        return text
    lines = []
    for name in sorted(merged, key=str.casefold):
        profession, rarity = merged[name]
        # 这些值会直接写入 Smarty 的单引号字符串。
        if not re.fullmatch(r"[\w .·“”()'’-]+", name) or not name.strip():
            raise SkipJob(f"无法写入干员名：{name!r}")
        if profession not in PROFESSIONS or rarity not in RARITIES:
            raise SkipJob(f"{name} 的职业或稀有度无效：{profession}, {rarity}")
        escaped = name.replace("'", "\\'")
        lines.append(f"    '{escaped}'=>['{profession}', '{rarity}']")
    return prefix + OPS_START + ",\n".join(lines) + end + suffix


@job
async def update(wiki: Wiki, character_table: CharacterTable) -> None:
    current = (await wiki.read_revisions([TITLE])).get(TITLE)
    if current is None or current.redirect or current.contentmodel != "wikitext":
        raise SkipJob(f"{TITLE} 不存在或无法编辑")

    # 页名能区分升变和卫戍协议等同名干员。
    rows = await wiki.cargo_rows(
        "chara", "_pageName=name,profession,rarity", order_by="_pageID,_ID"
    )
    if not rows:
        raise SkipJob("chara 表为空")
    ops: dict[str, tuple[str, str]] = {}
    for row in rows:
        name = row.get("name")
        if not isinstance(name, str) or not name:
            raise SkipJob("chara 表中存在缺少页名的干员")
        if name in ops:
            raise SkipJob(f"chara 表中干员名重复：{name}")
        ops[name] = row.get("profession") or "", str(row.get("rarity"))

    # 新建干员页可能还没进 Cargo，沿用 basic.run 的筛选及字段转换。
    for _, char in iter_operators(character_table):
        if char.name and char.name not in ops:
            ops[char.name] = (
                trans_profession(char.profession) or "",
                str(trans_rarity(char.rarity)),
            )

    await wiki.edit_revision(
        current, merge_ops(current.text, ops), "更新干员头像的职业和稀有度"
    )
