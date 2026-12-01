"""Hook title over the first seconds and coloured caption keywords."""
from clipper import edit


def words(text, step=0.4):
    return [{"word": w, "start": i * step, "end": i * step + 0.3}
            for i, w in enumerate(text.split())]


def events(ass, style):
    return [line for line in ass.splitlines() if line.startswith("Dialogue:")
            and line.split(",")[3] == style]


def test_keywords_are_numbers_stressed_words_and_shouts():
    ws = words("we got 3 kills and he never saw the car coming Look!")
    assert edit.keywords(ws) == {2, 6, 11}


def test_keywords_stay_rare():
    ws = words("no no no no no no no")
    assert edit.keywords(ws) == {0, 3, 6}


def test_hook_is_shown_for_the_first_seconds_only():
    ass = edit.build_ass(words("this is fine"), "group", 1380, hook="He lost the car",
                         hook_y=300, hook_seconds=2.0)
    hook = events(ass, "Hook")
    assert len(hook) == 1
    assert hook[0].startswith("Dialogue: 1,0:00:00.00,0:00:02.00,Hook")
    assert hook[0].endswith("He lost the car") and "pos(540,300)" in hook[0]


def test_no_hook_for_an_empty_or_fallback_title():
    for title in ("", "Clip", "clip.", "ok", None):
        assert edit.hook_text(title) == ""
        assert events(edit.build_ass(words("hi there"), "group", 1380, hook=title), "Hook") == []
    assert events(edit.build_ass(words("hi there"), "group", 1380, hook="A real title",
                                 hook_seconds=0), "Hook") == []


def test_a_title_cannot_add_caption_commands():
    assert edit.hook_text("{\\an8}Big {win}\\N now") == "an8Big winN now"


def test_keyword_is_green_and_grows_while_spoken():
    ass = edit.build_ass(words("he never stops"), "group", 1380)
    cap = events(ass, "Cap")
    assert len(cap) == 3
    green = "{\\c" + edit.KEY_COLOUR
    assert all(green in line for line in cap)            # green for the whole group
    assert "fscx112" not in cap[0] and "fscx112" in cap[1]
    assert "{\\c" + edit.SPOKEN + "}HE" in cap[0]        # other words: yellow when said


def test_keywords_can_be_turned_off():
    ass = edit.build_ass(words("he never stops"), "group", 1380, keys=False)
    assert edit.KEY_COLOUR not in ass
    assert edit.KEY_COLOUR in edit.build_ass(words("he never stops"), "word", 1380)
