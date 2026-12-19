from collections.abc import Iterable
from dataclasses import replace

import pytest

from ptilopsis.gamedata.char_patch_table import CharPatchData
from ptilopsis.gamedata.character_table import CharacterData
from ptilopsis.jobs.avatar import collect_ops, merge_ops, update
from ptilopsis.utils.job import SkipJob
from ptilopsis.utils.wiki import PageRevision, Wiki

TITLE = "微件:干员头像"
START = '<includeonly><!--{assign var="ops" value=[\n'
END = (
    '\n]}--><!--{assign var="jobIcons" value=[\n'
    "    '术师'=>'icon.png'\n"
    "]}--><!--{if $glow}-->发光<!--{/if}--></includeonly>"
    "<noinclude>{{Documentation}}</noinclude>"
)
PAGE = PageRevision(
    TITLE,
    START + "    '阿米娅'=>['术师', '4'],\n    '预备干员-术师'=>['术师', '2']" + END,
    123,
    "base",
    "start",
    False,
    "wikitext",
)


class AvatarWiki(Wiki):
    def __init__(self, page: PageRevision | None = PAGE) -> None:
        self.page = page
        self.edits = []

    async def read_revisions(self, titles: Iterable[str]) -> dict[str, PageRevision]:
        assert list(titles) == [TITLE]
        return {TITLE: self.page} if self.page else {}

    async def edit(self, *args, **kwargs) -> dict:
        assert not args
        self.edits.append(kwargs)
        return {"edit": {"result": "Success"}}


@pytest.mark.anyio
async def test_update_merges_gamedata_without_touching_manual_rows_or_widget_code():
    wiki = AvatarWiki()
    chars = {
        "new": CharacterData(name=" Lancet-2 ", profession="MEDIC", rarity="TIER_1"),
        "token": CharacterData(name="召唤物", profession="TOKEN"),
        "trap": CharacterData(name="装置", profession="TRAP"),
    }
    patches = CharPatchData.model_validate(
        {
            "patchChars": {
                "char_1001_amiya2": {
                    "name": "阿米娅",
                    "profession": "WARRIOR",
                    "rarity": "TIER_5",
                }
            }
        }
    )
    await update.func(wiki, chars, patches)
    [edit] = wiki.edits
    assert edit["title"] == TITLE
    assert edit["baserevid"] == PAGE.revid and edit["nocreate"]
    assert edit["text"] == (
        START + "    'Lancet-2'=>['医疗', '0'],\n"
        "    '阿米娅'=>['术师', '4'],\n"
        "    '阿米娅(近卫)'=>['近卫', '4'],\n"
        "    '预备干员-术师'=>['术师', '2']" + END
    )
    wiki.page = replace(PAGE, text=edit["text"])
    await update.func(wiki, chars, patches)
    assert wiki.edits == [edit]


@pytest.mark.anyio
async def test_gamedata_corrects_existing_profession_and_rarity():
    wiki = AvatarWiki(
        replace(PAGE, text=PAGE.text.replace("'术师', '4'", "'近卫', '5'"))
    )
    char = CharacterData(name="阿米娅", profession="CASTER", rarity="TIER_5")
    await update.func(wiki, {"char_002_amiya": char}, CharPatchData())
    assert wiki.edits[0]["text"] == PAGE.text


def test_ops_distinguishes_unobtainable_operators_and_patch_forms():
    def npc(name: str, profession: str, rarity: str) -> CharacterData:
        return CharacterData(
            name=name, profession=profession, rarity=rarity, is_not_obtainable=True
        )

    chars = {
        "char_002_amiya": CharacterData(
            name="阿米娅", profession="CASTER", rarity="TIER_5"
        ),
        "char_4025_aprot2": CharacterData(
            name="暮落", profession="TANK", rarity="TIER_5"
        ),
        "char_512_aprot": npc("暮落", "TANK", "TIER_5"),
        "char_505_rcast": npc("预备干员-术师", "CASTER", "TIER_3"),
        "char_604_ccast": npc("预备干员-术师", "CASTER", "TIER_4"),
        "char_508_aguard": npc("Sharp", "WARRIOR", "TIER_5"),
        "char_609_acguad": npc("Sharp", "WARRIOR", "TIER_6"),
        "char_614_acsupo": npc("Raidian", "SUPPORT", "TIER_6"),
        "char_617_sharp2": npc("领主·Sharp", "WARRIOR", "TIER_6"),
    }
    patches = CharPatchData.model_validate(
        {
            "patchChars": {
                "char_1037_amiya3": {
                    "name": "阿米娅",
                    "profession": "MEDIC",
                    "rarity": "TIER_5",
                }
            }
        }
    )
    assert collect_ops(chars, patches) == {
        "阿米娅": ("术师", "4"),
        "阿米娅(医疗)": ("医疗", "4"),
        "暮落": ("重装", "4"),
        "暮落(集成战略)": ("重装", "4"),
        "预备干员-术师": ("术师", "2"),
        "预备干员-术师(卫戍协议)": ("术师", "3"),
        "Sharp": ("近卫", "4"),
        "Sharp(卫戍协议)": ("近卫", "5"),
        "Raidian(卫戍协议)": ("辅助", "5"),
        "领主·Sharp": ("近卫", "5"),
    }


def test_quoted_name_round_trips_and_unchanged_rows_keep_their_order():
    new = {"O'Brien": ("先锋", "5")}
    text = merge_ops(PAGE.text, new)
    assert r"'O\'Brien'=>['先锋', '5']" in text
    assert merge_ops(text, new) == text
    unsorted = START + "    'W'=>['狙击', '5'],\n    '12F'=>['术师', '1']" + END
    assert merge_ops(unsorted, {"W": ("狙击", "5")}) == unsorted


@pytest.mark.anyio
@pytest.mark.parametrize(
    "page",
    [
        None,
        replace(PAGE, redirect=True),
        replace(PAGE, contentmodel="text"),
        replace(PAGE, text="其他代码"),
        replace(PAGE, text=PAGE.text * 2),
        replace(PAGE, text=PAGE.text.replace("预备干员-术师", "阿米娅")),
        replace(PAGE, text=PAGE.text.replace("=>", "=")),
        replace(PAGE, text=PAGE.text.removesuffix(END)),
    ],
)
async def test_unexpected_widget_is_not_rewritten(page: PageRevision | None):
    wiki = AvatarWiki(page)
    chars = {
        "char_113_cqbw": CharacterData(name="W", profession="SNIPER", rarity="TIER_6")
    }
    with pytest.raises(SkipJob):
        await update.func(wiki, chars, CharPatchData())
    assert not wiki.edits


@pytest.mark.anyio
@pytest.mark.parametrize(
    "chars",
    [
        [],
        [CharacterData(profession="SNIPER")],
        [CharacterData(name="W", profession="SNIPER")] * 2,
        [CharacterData(name="W", profession="UNKNOWN")],
        [CharacterData(name="W", profession="SNIPER", rarity="TIER_7")],
        [CharacterData(name="分隔符}-->", profession="SNIPER")],
    ],
)
async def test_invalid_gamedata_never_writes_the_widget(chars: list[CharacterData]):
    wiki = AvatarWiki()
    table = {f"char_{i}": char for i, char in enumerate(chars)}
    with pytest.raises(SkipJob):
        await update.func(wiki, table, CharPatchData())
    assert not wiki.edits
