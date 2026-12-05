from collections.abc import Iterable

import pytest

from ptilopsis.gamedata.character_table import CharacterData
from ptilopsis.gamedata.charword_table import (
    CharWordData,
    CharWordTable,
    VoiceLangData,
    VoiceLangGroupData,
    VoiceLangInfoData,
    VoiceLangTypeData,
)
from ptilopsis.gamedata.skin_table import (
    CharSkinData,
    CharSkinDataDisplaySkin,
    SkinTable,
)
from ptilopsis.jobs import charword

BASE_ID = "char_002_amiya"
GUARD_ID = "char_1001_amiya2"
MEDIC_ID = "char_1037_amiya3"
SKIN_ID = "char_1001_amiya2@sale#16"
SKIN_WORD_KEY = "char_1001_amiya2_sale#16"
SKIN_NAME = "于万千宇宙之中"
BASE_PAGE = "阿米娅/语音记录"
GUARD_PAGE = "阿米娅(近卫)/语音记录"


class RecordingWiki:
    def __init__(self, pages: dict[str, str]) -> None:
        self.pages = pages
        self.edits: list[str] = []

    async def read_many(self, titles: Iterable[str]) -> dict[str, str]:
        return {title: self.pages[title] for title in titles}

    async def edit(self, *, title: str, text: str, **kwargs: object) -> None:
        self.pages[title] = text
        self.edits.append(title)


@pytest.mark.anyio
@pytest.mark.parametrize("has_skin_voice", [True, False])
async def test_update_routes_amiya_skin_voice_to_its_form(has_skin_voice: bool) -> None:
    groups = [BASE_ID, GUARD_ID, MEDIC_ID]
    if has_skin_voice:
        groups.append(SKIN_WORD_KEY)
    words = [
        (BASE_ID, 1, "术师台词"),
        (GUARD_ID, 1, "近卫台词"),
        (MEDIC_ID, 1, "医疗台词"),
    ]
    if has_skin_voice:
        words.extend(
            [(SKIN_WORD_KEY, 1, "时装台词"), (SKIN_WORD_KEY, 13, "时装晋升台词")]
        )
    voice_table = CharWordTable(
        char_words={
            f"{key}_{index}": CharWordData(
                word_key=key,
                voice_index=index,
                voice_id=f"CN_{index:03}",
                voice_title="任命助理" if index == 1 else "精英化晋升1",
                voice_text=line,
            )
            for key, index, line in words
        },
        voice_lang_dict={
            key: VoiceLangData(
                char_id=BASE_ID,
                wordkeys=[key],
                dict_={
                    lang: VoiceLangInfoData(wordkey=key)
                    for lang in ("CN_MANDARIN", "JP")
                },
            )
            for key in groups
        },
        voice_lang_group_type_dict={"CUSTOM": VoiceLangGroupData()},
        voice_lang_type_dict={
            "CN_MANDARIN": VoiceLangTypeData(
                name="中文-普通话", group_type="CN_MANDARIN"
            ),
            "JP": VoiceLangTypeData(name="日文", group_type="JP"),
        },
    )
    skin_table = SkinTable(
        char_skins={
            SKIN_ID: CharSkinData(
                char_id=BASE_ID,
                tmpl_id=GUARD_ID,
                voice_id=SKIN_WORD_KEY if has_skin_voice else None,
                dyn_entrance_id="dyn_entrance_char_1001_amiya2_sale#16"
                if has_skin_voice
                else None,
                display_skin=CharSkinDataDisplaySkin(skin_name=SKIN_NAME),
            ),
        },
    )
    jp = "{{VoiceData/word|日文|既存の翻訳}}"
    category = "[[分类:有官方日文文本的干员语音]]"
    old_guard = f"|台词1={jp}\n|语音1=CN_001.wav\n{category}"
    wiki = RecordingWiki(
        {
            BASE_PAGE: f"{{{{VoiceData/word|中文({SKIN_NAME})|时装台词}}}}",
            GUARD_PAGE: old_guard,
        }
    )
    options = {
        "character_table": {BASE_ID: CharacterData(name="阿米娅", profession="CASTER")},
        "charword_table": voice_table,
        "charword_table_jp": None,
        "charword_table_en": None,
        "charword_table_kr": None,
        "skin_table": skin_table,
    }
    await charword.update.func(wiki, **options)

    base = wiki.pages[BASE_PAGE]
    assert SKIN_NAME not in base
    assert "术师台词" in base
    assert "近卫台词" not in base
    assert "医疗台词" not in base
    if has_skin_voice:
        assert wiki.edits == [GUARD_PAGE, BASE_PAGE]
        guard = wiki.pages[GUARD_PAGE]
        assert f"|路径=日语:voice/{GUARD_ID}" in guard
        assert f"中文-普通话({SKIN_NAME}):voice_cn/char_1001_amiya2_sale__16" in guard
        assert f"{{{{VoiceData/word|中文({SKIN_NAME})|时装台词}}}}" in guard
        assert jp in guard
        assert category in guard
        assert "|语音1=CN_001.wav" in guard
        assert "|语音13=\n" in guard
        assert f"|直链13=中文-普通话({SKIN_NAME}):https://" in guard
        assert "/char_1001_amiya2_sale__16/cn_013.mp3" in guard
        assert (
            f"dyn_entrance_char_1001_amiya2_sale__16.mp3 {SKIN_NAME}入场语音]" in guard
        )
    else:
        assert wiki.edits == [BASE_PAGE]
        assert wiki.pages[GUARD_PAGE] == old_guard

    wiki.edits.clear()
    await charword.update.func(wiki, **options)
    assert wiki.edits == []
