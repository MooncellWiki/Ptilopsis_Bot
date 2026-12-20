"""同步「微件:干员头像」中的干员名、职业和稀有度。"""

import re
from itertools import chain

from ptilopsis.jobs.basic import trans_profession, trans_rarity
from ptilopsis.jobs.params import CharacterTable, CharPatchTable
from ptilopsis.utils.job import SkipJob, job
from ptilopsis.utils.wiki import Wiki

TITLE = "微件:干员头像"
OPS_START = '<!--{assign var="ops" value=[\n'
OPS_END = "\n]}-->"
PROFESSIONS = {"先锋", "近卫", "重装", "狙击", "术师", "医疗", "辅助", "特种"}
RARITIES = {"0", "1", "2", "3", "4", "5"}
ENTRY = re.compile(r"    '((?:[^'\\\n]|\\')+)'=>\['([^'\n]+)', '([0-5])'\]")

# Wiki 对这些干员使用带「(卫戍协议)」的页名。领主·Sharp 等仍用原名。
AUTOCHESS_IDS = {
    "char_600_cpione",
    "char_601_cguard",
    "char_602_cdfend",
    "char_603_csnipe",
    "char_604_ccast",
    "char_605_cmedic",
    "char_606_csuppo",
    "char_607_cspec",
    "char_608_acpion",
    "char_609_acguad",
    "char_610_acfend",
    "char_611_acnipe",
    "char_612_accast",
    "char_613_acmedc",
    "char_614_acsupo",
    "char_615_acspec",
}


def collect_ops(
    character_table: CharacterTable, char_patch_table: CharPatchTable
) -> dict[str, tuple[str, str]]:
    """保留不可获得的玩法干员，按 Wiki 页名区分同名角色和升变形态。"""
    patches = char_patch_table.patch_chars or {}
    ops: dict[str, tuple[str, str]] = {}
    for char_id, char in chain(character_table.items(), patches.items()):
        if char.profession in ("TOKEN", "TRAP"):
            continue
        name = (char.name or "").strip()
        if not name:
            raise SkipJob(f"干员缺少名称：{char_id}")
        profession = trans_profession(char.profession) or ""
        if char_id in patches:
            name += f"({profession})"
        elif char_id in AUTOCHESS_IDS:
            name += "(卫戍协议)"
        elif char_id == "char_512_aprot":
            name += "(集成战略)"
        if name in ops:
            raise SkipJob(f"干员页名重复：{name} ({char_id})")
        ops[name] = profession, str(trans_rarity(char.rarity))
    if not ops:
        raise SkipJob("游戏数据中没有干员")
    return ops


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
async def update(
    wiki: Wiki, character_table: CharacterTable, char_patch_table: CharPatchTable
) -> None:
    current = (await wiki.read_revisions([TITLE])).get(TITLE)
    if current is None or current.redirect or current.contentmodel != "wikitext":
        raise SkipJob(f"{TITLE} 不存在或无法编辑")

    ops = collect_ops(character_table, char_patch_table)
    await wiki.edit_revision(
        current, merge_ops(current.text, ops), "更新干员头像的职业和稀有度"
    )
