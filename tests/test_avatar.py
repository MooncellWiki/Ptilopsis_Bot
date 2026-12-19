from collections.abc import Iterable
from dataclasses import replace

import pytest

from ptilopsis.gamedata.character_table import CharacterData
from ptilopsis.jobs.avatar import merge_ops, update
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
        self.rows = [{"name": "阿米娅(近卫)", "profession": "近卫", "rarity": "4"}]
        self.edits = []

    async def read_revisions(self, titles: Iterable[str]) -> dict[str, PageRevision]:
        assert list(titles) == [TITLE]
        return {TITLE: self.page} if self.page else {}

    async def cargo_rows(self, table: str, fields: str, *, order_by: str) -> list[dict]:
        assert table == "chara"
        assert fields == "_pageName=name,profession,rarity"
        assert order_by == "_pageID,_ID"
        return self.rows

    async def edit(self, *args, **kwargs) -> dict:
        assert not args
        self.edits.append(kwargs)
        return {"edit": {"result": "Success"}}


@pytest.mark.anyio
async def test_update_merges_cargo_and_new_operators_without_touching_widget_code():
    wiki = AvatarWiki()
    chars = {
        "new": CharacterData(name=" Lancet-2 ", profession="MEDIC", rarity="TIER_1"),
        "token": CharacterData(name="召唤物", profession="TOKEN"),
        "trap": CharacterData(name="装置", profession="TRAP"),
        "npc": CharacterData(
            name="预备干员-术师",
            profession="CASTER",
            rarity="TIER_4",
            is_not_obtainable=True,
        ),
    }
    await update.func(wiki, chars)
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
    await update.func(wiki, chars)
    assert wiki.edits == [edit]


@pytest.mark.anyio
async def test_cargo_corrects_existing_entry_and_takes_priority_over_game_name():
    wiki = AvatarWiki()
    wiki.rows = [{"name": "阿米娅", "profession": "术师", "rarity": "4"}]
    wiki.page = replace(PAGE, text=PAGE.text.replace("'术师', '4'", "'近卫', '5'"))
    char = CharacterData(name="阿米娅", profession="MEDIC", rarity="TIER_5")
    await update.func(wiki, {"amiya": char})
    assert wiki.edits[0]["text"] == PAGE.text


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
    with pytest.raises(SkipJob):
        await update.func(wiki, {})
    assert not wiki.edits


@pytest.mark.anyio
@pytest.mark.parametrize(
    "rows",
    [
        [],
        [{"profession": "狙击", "rarity": "5"}],
        [{"name": "W", "profession": "狙击", "rarity": "5"}] * 2,
        [{"name": "W", "profession": "未知", "rarity": "5"}],
        [{"name": "W", "profession": "狙击", "rarity": "6"}],
        [{"name": "分隔符}-->", "profession": "狙击", "rarity": "5"}],
    ],
)
async def test_invalid_cargo_never_writes_the_widget(rows: list[dict[str, str]]):
    wiki = AvatarWiki()
    wiki.rows = rows
    with pytest.raises(SkipJob):
        await update.func(wiki, {})
    assert not wiki.edits
