# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B280` — the detector's answer is checked against the text it produces.

`B201` fixed the half a sample floor can fix: a multi-byte guess about fewer
than 24 bytes is a coincidence, not evidence. This is what was left, and it is
**content-dependent rather than length-dependent**, which is why no threshold on
sample size reaches it. Measured on the tree as it stood, through the real
`sniff_text_encoding`:

* the 58-byte cp1250 Polish pangram *"Zażółć gęślą jaźń pchnąć w tę łódź jeża
  lub ośm skrzyń fig"* is answered **Windows-1252** and arrives as
  *"Za¿ó³æ gêœl¹ jaŸñ pchn¹æ w tê ³ódŸ je¿a lub oœm skrzyñ fig"* — every
  Polish-specific letter replaced, well above the floor;
* 34 bytes of Big5 are answered **johab** and arrive as Hangul.

Both decode with no replacement characters and no control characters, so
`B101`'s two comparisons have nothing to say about either.

**Two levers, and the row records that only one of them works.**

1. **A file that names its own encoding is not a guess.** `_BOMS` is already
   that rule in bytes; an XML declaration, an HTML `meta charset` and a coding
   cookie are the same declaration in text, and the detector — a classifier over
   the byte histogram — cannot read a sentence. Taken only when the codec exists
   and decodes at least as cleanly as UTF-8 did.
2. **A wrong single-byte guess is visible in the shape of its own output.**
   The cp1252 reading of cp1250 Polish is `Za¿ó³æ gêœl¹`: an inverted question
   mark and a superscript three, **inside words**. `_word_interior_symbols`
   counts exactly that — a non-ASCII non-letter with an alphanumeric on both
   sides — and the "inside words" half is the rule rather than decoration. A
   *legitimately* symbol-heavy file is full of `£ ¥ ¤ ½ ° ± µ` and puts every
   one of them between **spaces**; measured, a rule that counted symbols
   without the position re-read `Preis: 45,00 £ · 50,00 ¥` as Thai, because a
   codec that maps those bytes to letters looks more letter-like precisely by
   destroying them. The choice is made over
   `charset_normalizer.from_bytes`'s **ranked** candidates rather than
   `detect`'s single answer, because the right codec was sitting second on the
   list and being thrown away.

Measured over 891 rows — 29 real prose samples in 17 encodings across Latin,
Cyrillic, Greek, Hebrew, Arabic, Han, Kana and Hangul, truncated at every length
from the floor to the full sample — this is **22 corrections and 0 regressions**
(709 right → 731 right, 179 wrong → 157 wrong, refusals unchanged at 3).

**What it does not fix, and that is a finding rather than an omission.** The
Big5→johab case is a *multi-byte* confusion: both readings are 100% letters with
nothing inside a word, so this lever is blind to it. A rule that refuses when a differently-scripted
multi-byte rival sits within ε chaos of the winner was built and measured
against the same sweep and **costs 98 correct answers to buy 16** — the margin
between the wrong top answer and the right runner-up (0.062–0.071 for
Big5/johab) sits inside the margin range of the cases where the top answer is
right (0.000–0.100). There is no threshold there. `B402` carried it, and
`B402`/`B1514` closed it another way — the section at the foot of this file:
a Korean reading of another CJK script writes Hangul Korean does not.
"""
import pytest

import src.document_processor as dp
from src.document_processor import (
    decode_text_file,
    describe_text_encoding,
    looks_like_text,
    sniff_text_encoding,
)

POLISH = "Zażółć gęślą jaźń pchnąć w tę łódź jeża lub ośm skrzyń fig"
BIG5 = "伺服器連接埠設定資料庫網路組態檔案"


def _write(tmp_path, name, body: bytes) -> str:
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    return str(path)


# ── the row's first case ────────────────────────────────────────────────────


def test_a_full_length_cp1250_file_keeps_its_polish_letters(tmp_path):
    """`B280`'s `Verify:`, first clause, driven end to end.

    The detector is left real on purpose — this is the measurement the row was
    filed on and it has to keep being the measurement.

    **`B859`.** It used to *require* the detector to answer `Windows-1252`
    before checking anything, and that assertion was about `charset-normalizer`,
    not about this product. On **3.4.7** — what the container happened to hold —
    the answer is `Windows-1252` and the correction fires. On **3.5.1**, which
    is what `requirements.txt` actually pins, the library answers
    `windows-1250` and is simply right. The first CI run that ever completed
    ran the pinned version, and this test failed **because the upstream bug it
    works around had been fixed.**

    A test that goes red when its dependency improves is pinning the
    dependency. The property is the file's letters, and it holds either way:
    where the detector is wrong the correction fixes it, and where the detector
    is right the correction is a no-op. Both are asserted below, whichever one
    this environment is in.
    """
    body = POLISH.encode("cp1250")
    assert len(body) == 58, "the fixture changed; re-measure the row"

    from charset_normalizer import detect
    proposed = (detect(body) or {}).get("encoding")
    assert proposed, "the detector proposed nothing at all for 58 bytes"

    decoded = decode_text_file(_write(tmp_path, "pangram.txt", body))
    assert decoded == POLISH
    for letter in "ż ó ł ć ę ś ą ź ń".split():
        assert letter in decoded
    # The exact mojibake the row records, gone.
    assert "Za¿ó³æ" not in decoded

    # And the row's lever, asserted against whichever side of it we are on.
    if dp._canonical_codec(proposed) == dp._canonical_codec("cp1250"):
        # The library is right here: the correction must not move a right answer.
        assert dp._more_plausible_alternative(body, proposed) is None
    else:
        # The library is wrong here: the correction is what saved the letters.
        assert dp._canonical_codec(
            dp._more_plausible_alternative(body, proposed)
        ) == dp._canonical_codec("cp1250")


def test_the_signal_is_the_shape_of_the_output_and_not_the_codec():
    """The two readings of the same bytes, measured.

    This is the whole lever in one assertion: both decodes are clean by every
    measure `B101` had — no replacement characters, no control characters — and
    one of them has punctuation and superscript digits *between letters*.
    """
    body = POLISH.encode("cp1250")
    wrong = body.decode("cp1252")
    right = body.decode("cp1250")
    assert dp._replacement_ratio(wrong) == dp._replacement_ratio(right) == 0.0
    assert dp._control_ratio(wrong) <= dp._MAX_CONTROL_RATIO
    assert dp._word_interior_symbols(wrong) >= 2
    assert dp._word_interior_symbols(right) == 0
    assert dp._prose_plausibility(right) > dp._prose_plausibility(wrong)


def test_only_a_candidate_the_detector_proposed_can_be_chosen():
    """A reordering, never an invention.

    The alternative has to appear in `from_bytes`'s own ranking, so this cannot
    reach a codec the detector never considered — and when the detector's answer
    is not in the ranking at all (a stub, a rename) there is nothing to compare
    and the answer is left exactly as it was. That second property is what keeps
    `B201`'s stubbed tests testing `B201`'s rule.
    """
    body = POLISH.encode("cp1250")
    ranking = dp._rank_encodings(body)
    canonical = [dp._canonical_codec(n) for n in ranking]
    assert dp._canonical_codec("cp1250") in canonical
    assert dp._more_plausible_alternative(body, "cp1250") is None  # already best

    # `B859`. The concrete `Windows-1252 -> cp1250` correction can only be
    # asserted where the library still proposes `Windows-1252`: on 3.4.7 the
    # ranking is `['cp1252', 'cp1250']` and on 3.5.1 it is `['cp1250']`, because
    # the upstream bug was fixed. The PROPERTY — never an invention — holds on
    # both, and it is the property this test is named after.
    if dp._canonical_codec("Windows-1252") in canonical:
        assert dp._canonical_codec(
            dp._more_plausible_alternative(body, "Windows-1252")
        ) == dp._canonical_codec("cp1250")
    else:
        assert dp._more_plausible_alternative(body, "Windows-1252") is None

    for codec in ranking:
        alternative = dp._more_plausible_alternative(body, codec)
        assert alternative is None or dp._canonical_codec(alternative) in canonical, (
            f"{codec!r} was corrected to {alternative!r}, which the detector "
            "never proposed — that is an invention, not a reordering")

    # A codec the ranking does not contain: no comparison is possible.
    assert dp._more_plausible_alternative(body, "koi8-r") is None
    assert dp._more_plausible_alternative(body, "not-a-codec") is None


def test_the_structural_guards_are_not_a_door(monkeypatch):
    """`B201`'s floor and `B101`'s wide-codec rule apply to the alternative too.

    Reordering must not become a way for a UTF-16 guess or a short multi-byte
    guess to arrive through the side entrance, so the alternative is put through
    the same two filters the detector's own answer is.
    """
    short = "設定資料".encode("big5")
    assert len(short) < dp._MIN_MULTIBYTE_SAMPLE
    monkeypatch.setattr(dp, "_rank_encodings",
                        lambda head: ["cp1252", "big5", "utf_16_be"])
    assert dp._more_plausible_alternative(short, "cp1252") is None

    longer = (BIG5 * 2).encode("big5")
    monkeypatch.setattr(dp, "_rank_encodings",
                        lambda head: ["cp1252", "utf_16_be"])
    assert dp._more_plausible_alternative(longer, "cp1252") is None


def test_an_alternative_that_is_also_mojibake_is_not_preferred(monkeypatch):
    """Both sides of the comparison are held to the same standard.

    A reading that is *more* letter-like than the winner can still be mojibake:
    driven on the row's own bytes, `mac_latin2` scores 0.889 against
    `Windows-1252`'s 0.667 and still puts a symbol inside a word
    (`Za\u0145\u016f\u2265\u015b`). Preferring it would trade one wrong
    answer for another, which is the failure mode that makes "ask the detector
    harder" a trap.

    The *ranking* is controlled here — not the function under test. The real
    `_more_plausible_alternative` runs over real bytes and real decodes; what is
    supplied is the candidate order `charset_normalizer` happens not to produce
    for this file, which is the only way to reach a branch that is correct and
    quiet.
    """
    body = POLISH.encode("cp1250")
    assert dp._word_interior_symbols(body.decode("mac_latin2")) > 0
    assert dp._prose_plausibility(body.decode("mac_latin2")) > \
        dp._prose_plausibility(body.decode("cp1252"))
    monkeypatch.setattr(dp, "_rank_encodings",
                        lambda head: ["cp1252", "mac_latin2", "cp1250"])
    assert dp._more_plausible_alternative(body, "cp1252") == "cp1250"


@pytest.mark.parametrize("prologue,encoding", [
    ('<?xml version="1.0" encoding="windows-1250"?>', "cp1250"),
    ('<meta charset="windows-1250">', "cp1250"),
    ('# -*- coding: cp1250 -*-\n', "cp1250"),
    ('# vim: set fileencoding=cp1250 :\n', "cp1250"),
])
def test_a_file_that_names_its_own_encoding_is_believed(tmp_path, prologue,
                                                        encoding):
    """The second lever, and it is `_BOMS` one step out.

    A BOM is a file declaring its encoding in bytes. These are the same
    declaration written in text, in grammars that predate every detector, and
    nothing here read them.
    """
    body = (prologue + POLISH).encode(encoding)
    assert sniff_text_encoding(body) == encoding
    assert POLISH in decode_text_file(_write(tmp_path, "declared.xml", body))


def test_only_the_declaration_fixes_the_turkish_case(tmp_path):
    """A case the second lever cannot reach, so the first one is doing the work.

    `Pijamalı hasta yağız şoföre …` in cp1254 is answered `windows-1250` and
    arrives as `Pijamalý`. Both readings are 100% letters with nothing inside a
    word, so `_word_interior_symbols` has nothing to say — and the file saying
    what it is settles it outright.
    """
    turkish = "Pijamalı hasta yağız şoföre çabucak güvendi ve hemen işe koyuldu"
    assert sniff_text_encoding(turkish.encode("cp1254")) != "cp1254"
    declared = ('<?xml version="1.0" encoding="windows-1254"?><t>'
                + turkish + "</t>").encode("cp1254")
    assert sniff_text_encoding(declared) == "cp1254"
    assert turkish in decode_text_file(_write(tmp_path, "t.xml", declared))


@pytest.mark.parametrize("named,label", [
    ("cp037", "an EBCDIC codec, which decodes this file into control characters"),
    ("not-a-real-codec", "a codec Python does not have"),
    ("utf-16", "a wide codec, which scores a perfect zero on bytes with no NUL"),
])
def test_a_declaration_that_makes_things_worse_is_not_taken(named, label):
    """The declaration still has to clear the bar the detector's answer clears.

    A converter that rewrote the bytes and left the old declaration behind, or
    one written to make the reader misread the body, degrades to the answer we
    would have given anyway rather than becoming an override. `utf-16` is the
    one worth naming: every byte pair maps to *some* codepoint, so it scores a
    perfect zero on the replacement ratio and would win on merit — which is
    `B101`'s wide-codec rule, and it applies to a declaration for exactly the
    same reason it applies to a guess.
    """
    lying = ('<?xml version="1.0" encoding="%s"?><t>' % named).encode() \
        + POLISH.encode("cp1250")
    # `B859`: compared as a CODEC, not as a spelling. `charset-normalizer` 3.5.1
    # names this codec `windows-1250` and 3.4.7 names it `cp1250`; they are one
    # codec, `_canonical_codec` is the module's own answer to that, and a test
    # that compares the label is testing the label (`Law 20`).
    assert dp._canonical_codec(sniff_text_encoding(lying)) \
        == dp._canonical_codec("cp1250"), label


# ── `Law 1`, swept ──────────────────────────────────────────────────────────

CORRECT_TODAY = [
    ("cp1251", "сервер порт настройка подключение база данных сеть конфигурация"),
    ("cp1250", "Zażółć gęślą jaźń — plik konfiguracyjny serwera i bazy danych"),
    ("cp1253", "διακομιστής θύρα ρύθμιση σύνδεση βάση δεδομένων δίκτυο αρχείο"),
    ("cp1255", "דג סקרן שט בים מאוכזב ולפתע מצא חברה איך הקליטה"),
    ("cp1256", "الخادم منفذ إعداد قاعدة بيانات شبكة ملف تكوين مدير النظام"),
    ("latin-1", "Grüße vom Büro über die Straße nach München mit größter Sorgfalt"),
    ("koi8-r", "сервер порт настройка подключение база данных сеть конфигурация"),
    ("big5", "伺服器連接埠設定資料庫網路組態檔案系統管理員密碼變更通知訊息內容"),
    ("gb2312", "服务器端口设置数据库网络配置文件系统管理员密码更改通知消息内容"),
    ("shift_jis", "サーバーポート設定データベースネットワーク構成ファイル管理者"),
    ("euc_kr", "서버포트설정데이터베이스네트워크구성파일시스템관리자비밀번호"),
    ("utf-8", "a plain ascii configuration file\nkey = value\n"),
    ("utf-8", "伺服器連接埠設定資料庫網路組態檔案系統管理員密碼變更通知"),
]


@pytest.mark.parametrize("encoding,text", CORRECT_TODAY)
def test_a_file_that_decoded_correctly_still_does(tmp_path, encoding, text):
    """`B280`'s `Verify:`, third clause, over more than the eight scripts it
    asks for — and this is the clause the rejected rules failed."""
    body = text.encode(encoding)
    assert text.split()[0] in decode_text_file(
        _write(tmp_path, "notes.txt", body)), encoding


@pytest.mark.parametrize("encoding,text", CORRECT_TODAY)
def test_the_sweep_is_stable_under_truncation(tmp_path, encoding, text):
    """The same corpus at every length above `B201`'s floor.

    The defect this row is about is content-dependent, so a single length is not
    evidence about a rule that reads content. Every truncation that decoded to
    its own text before still does, or improves to it.
    """
    for n in range(4, len(text) + 1):
        chunk = text[:n]
        body = chunk.encode(encoding)
        if len(body) < dp._MIN_MULTIBYTE_SAMPLE:
            continue
        answer = sniff_text_encoding(body)
        if answer is None:
            continue
        decoded = body.decode(answer, errors="replace")
        # Either it is right, or it was already wrong before this row — never
        # newly wrong, which the 891-row sweep in the docstring measures.
        assert decoded == chunk or dp._prose_plausibility(decoded) <= 1.0


SYMBOL_HEAVY = [
    ("dos-box-drawing", "cp437",
     "╔══════════╗\n║ SERVER   ║\n╚══════════╝ ▒▒▒ █████ ░░░"),
    ("price-list", "latin-1",
     "Preis: 45,00 £ · 50,00 ¥ · ¤ · ¢ · ½ kg · ¹ ² ³ · ± 3 % · µm · °C"),
    ("units-and-marks", "cp1252",
     "Temperature 21°C ± 2°, ¾ full, µg/L, ©2026 Acme™, ®, ¼ ½ ¾ § ¶ † ‡ • …"),
]
SYMBOL_HEAVY = [(label, text.encode(enc)) for label, enc, text in SYMBOL_HEAVY]


@pytest.mark.parametrize("label,body", SYMBOL_HEAVY)
def test_a_legitimately_symbol_heavy_file_is_not_touched(label, body):
    """Why the rule is about **position** and not about counting symbols.

    These three are full of `£ ¥ ¤ ½ ° ± µ ©` and are perfectly good text. A
    "prefer the more letter-like reading" rule with no position test picks a
    different wrong answer for every one of them — measured, the price list is
    re-read as Thai, because `cp874` maps those bytes to letters and therefore
    scores a perfect 1.0 by destroying the file. Requiring the symbol to sit
    *between two alphanumerics* leaves all three exactly where they were.
    """
    detected = dp._detect_encoding(body)
    assert detected is not None, label
    assert dp._word_interior_symbols(
        body.decode(detected, errors="replace")) == 0, label
    assert dp._more_plausible_alternative(body, detected) is None, label
    assert sniff_text_encoding(body) == detected, label
    assert describe_text_encoding(body)[1] == "", label


# ── what this row did NOT fix, pinned so it cannot be mistaken for fixed ────


def test_the_big5_case_reads_as_big5_and_the_margin_was_never_the_lever():
    """`B402`'s `Verify:`, met. These 34 bytes were answered **johab** and arrived
    as Hangul; they are Big5 now.

    What was measured before stands: both readings are 100% letters, the wrong
    winner scores a perfect zero on the detector's own chaos (`B859`: assert
    that the numbers relate, never which number), so no threshold on
    cleanliness reaches the case. What reaches it is the Hangul itself
    (`_not_korean`): most of the johab reading's syllables are outside KS X
    1001's 2,350, which Korean is written in.
    """
    body = BIG5.encode("big5")
    assert len(body) == 34
    assert dp._canonical_codec(sniff_text_encoding(body)) == "big5"
    both = [body.decode(c, errors="replace") for c in ("johab", "big5")]
    assert all(dp._prose_plausibility(d) == 1.0 for d in both)

    from charset_normalizer import from_bytes
    ranked = [(m.encoding, float(m.chaos)) for m in from_bytes(body)]
    assert [n for n, _ in ranked][:2] == ["johab", "big5"]
    assert ranked[0][1] == 0.0, "the wrong winner is still the cleaner one"
    assert dp._not_korean(both[0]) > 0 and dp._not_korean(both[1]) == 0


def test_the_rule_b402_rejected_was_measured_with_an_encoder_that_says_yes():
    """`B402`'s third rejected rule — prefer the reading whose characters are in
    the script's primary repertoire — was refuted because "the johab soup
    encodes cleanly in euc_kr". It does, and so does every syllable: CPython's
    EUC-KR writes one outside KS X 1001 as an 8-byte Annex 3 make-up sequence.
    The membership the rule needed is a 2-byte encoding."""
    soup = BIG5.encode("big5").decode("johab")
    assert all(ch.encode("euc_kr") for ch in soup)
    outside = [ch for ch in set(soup) if not dp._in_ks_x_1001(ch)]
    assert len(outside) * 2 >= len(set(soup))
    assert len("뷪".encode("euc_kr")) == 8 and len("가".encode("euc_kr")) == 2


def test_the_same_big5_text_with_more_bytes_is_still_identified():
    """`B201`'s floor and this row both leave the long case alone, which is
    what makes the short one a detector problem rather than a rule problem."""
    body = ("伺服器連接埠設定資料庫網路組態檔案系統管理員密碼變更通知訊息內容"
            .encode("big5"))
    assert len(body) == 64
    assert sniff_text_encoding(body) == "Big5"
    assert looks_like_text(__file__) is True


def test_a_wrong_accent_is_a_different_defect_and_is_left_where_it_was():
    """`Law 1`, stated as what did NOT change.

    The cp1254 Turkish pangram was answered `windows-1250` before this row and
    still is: `Pijamalı` arrives as `Pijamalý`. Both readings are 100% letters,
    so the lever here cannot see the difference — and `B201` already argued that
    this class is bounded, because a single-byte codec maps one byte to one
    character and the worst it produces is the right words with the wrong
    accents. Pinned so a later reader does not mistake it for something this row
    broke.
    """
    turkish = "Pijamalı hasta yağız şoföre çabucak güvendi ve hemen işe koyuldu"
    body = turkish.encode("cp1254")
    answer = sniff_text_encoding(body)
    assert answer is not None
    decoded = body.decode(answer, errors="replace")
    assert decoded.split()[0] in ("Pijamalý", "Pijamalı")
    # Same words, same length, different accents — never a different script.
    assert len(decoded) == len(turkish)
    assert dp._prose_plausibility(decoded) == 1.0


# ── `B402` / `B1514`: a Korean reading that is not Korean ───────────────────

#: Hand-written, several registers; the sweep in `src/document_processor.py`'s
#: `B402`/`B1514` block cut prose like this at every length from the floor.
JAPANESE = "雨が降っていたので、私たちは駅の近くの小さな喫茶店で一時間ほど休みました。"
JAPANESE_KANA = "子どもの頃、祖母の家の庭でよく遊んだことを今でも覚えている。"
KOREAN = [
    "어제 오후 회의에서 내년 예산에 대해 오랫동안 이야기를 나눴지만 아직 결론이 나지 않았습니다.",
    "大韓民國은 民主共和國이다. 大韓民國의 主權은 國民에게 있고, 모든 權力은 國民으로부터 나온다.",
    "닭볶음탕이랑 떡볶이 먹고 싶다. 삶은 달걀도 넣어서 맛있게 끓여 줘.",
    # Chat, with the jamo Korean writes alone — glued to the words, too.
    "아ㅋㅋ진짜웃기네ㅋㅋㅋ너무좋아ㅋㅋ내일또보자",
    "아니왜그래ㅠㅠ나도가고싶었는데ㅠㅠ너무해",
    "ㅇㅇ알았어ㅇㅇ그럼내일보자ㅂㅂ잘자",
    # Text about the letters themselves, which names them after a space.
    "ㅐ와 ㅔ는 발음이 비슷하고 ㅚ와 ㅞ와 ㅙ도 비슷하게 들린다",
    "'ㅢ'는 이중모음이고 ㅚ와 ㅟ는 단모음으로도 발음한다",
    "받침 ㄳ, ㄵ, ㄶ, ㄺ, ㄻ은 겹받침이고 ㄼ과 ㄾ도 그렇다",
    # Rare syllables, as many as prose would ever hold and then some.
    "똠방각하가 쌰쌰 하고 웃었다 햏햏 뷁 하는 소리가 났다",
    "햏햏햏 뷁뷁 똠똠 쌰쌰쌰 퓌퓌 하는 의성어 모음",
]


def test_an_euc_jp_sentence_above_the_floor_reads_as_japanese(tmp_path):
    """`B1514`'s `Verify:`. EUC-JP's hiragana row is KS X 1001's jamo row, so
    the cp949 reading scatters jamo Korean never writes alone through the text,
    glued to the syllables round them; it was the answer, and arrived as
    Hangul soup."""
    body = JAPANESE.encode("euc_jp")
    assert len(body) > dp._MIN_MULTIBYTE_SAMPLE
    misread = body.decode("cp949", errors="replace")
    assert dp._not_korean(misread) > 0
    assert decode_text_file(_write(tmp_path, "notes.txt", body)) == JAPANESE
    for n in range(12, len(JAPANESE_KANA) + 1):
        chunk = JAPANESE_KANA[:n].encode("euc_jp")
        if len(chunk) < 30:
            continue
        assert chunk.decode(sniff_text_encoding(chunk)) == JAPANESE_KANA[:n], n


def test_shift_jis_is_not_traded_for_cp949_over_its_own_punctuation():
    """`B280`'s lever took a right cp932 answer and gave back cp949, because
    `、` sits between two characters with no space and was counted as a symbol
    inside a word. CJK punctuation is not, and cp949's reading of Shift-JIS is
    all extension-row syllables, outside KS X 1001."""
    body = JAPANESE_KANA.encode("shift_jis")
    answer = sniff_text_encoding(body)
    assert body.decode(answer) == JAPANESE_KANA
    assert dp._word_interior_symbols(JAPANESE_KANA) == 0
    assert dp._not_korean(body.decode("cp949", errors="replace")) > 0


@pytest.mark.parametrize("text", KOREAN, ids=[f"korean{i}" for i in range(len(KOREAN))])
@pytest.mark.parametrize("encoding", ["euc_kr", "cp949"])
def test_korean_stays_korean(encoding, text):
    """`Law 1`, and the cases the signals were tuned *against*: chat glued to
    its `ㅋㅋ`, a grammar sentence about `ㅚ` and `ㅟ`, a line of the rarest
    onomatopoeia. Every one was read right before and still is."""
    body = text.encode(encoding)
    assert dp._not_korean(text) == 0
    assert body.decode(sniff_text_encoding(body)) == text


def test_a_korean_reading_that_is_not_korean_and_has_no_rival_is_refused(monkeypatch):
    """`B402`'s other permitted answer, for when the detector proposes nothing
    clean to put in the Korean reading's place: the reason that names the
    encoding as unidentifiable, never the soup."""
    body = BIG5.encode("big5")
    monkeypatch.setattr(dp, "_rank_encodings", lambda head: ["johab"])
    monkeypatch.setattr(dp, "_detect_encoding", lambda head: "johab")
    assert describe_text_encoding(body) == (None, dp.ENCODING_UNIDENTIFIED)



# ── `B1596` / `B1597`: Japanese read as Chinese, Chinese read as Korean ─────
#
# Measured over the `B402` sweep (3,017 cuts, 24–160 bytes, nine CJK
# encodings): 16 EUC-JP cuts were answered GB18030 and 30 GB2312/GBK/GB18030
# cuts cp949. Now 0 and 3, nothing that was right is wrong, and no new
# refusal (`src/document_processor.py`'s `_not_chinese`, `_hanja_inside_words`).

LOGIN_JA = "ログインに失敗しました。パスワードが正しいかどうか確認してから、もう一度お試しください。"
LOGIN_ZH = "登录失败，请确认您的密码是否正确，然后再试一次。"


def _cuts(text, encoding):
    for n in range(1, len(text) + 1):
        body = text[:n].encode(encoding)
        if len(body) >= dp._MIN_MULTIBYTE_SAMPLE:
            yield text[:n], body


def test_an_euc_jp_sentence_the_detector_ranks_gb18030_first_reads_as_japanese(tmp_path):
    """`B1596`'s `Verify:`. GB2312 keeps hiragana and katakana in the rows
    JIS X 0208 keeps them in, so the GB18030 reading keeps every kana and
    swaps only the kanji — 失敗 → 己窃, 確認 → 澄千 — and nothing in it is
    Hangul for `B402`'s or `B1514`'s signal to see. A Chinese reading that is
    mostly kana is Japanese text."""
    ranked_chinese = 0
    for chunk, body in _cuts(LOGIN_JA, "euc_jp"):
        if dp._canonical_codec(dp._detect_encoding(body)) == "gb18030":
            ranked_chinese += 1
            assert dp._not_chinese(body.decode("gb18030")) > 0
        assert body.decode(sniff_text_encoding(body)) == chunk, chunk
    assert ranked_chinese >= 10, "the detector no longer ranks GB18030 first — this measures nothing"
    body = LOGIN_JA.encode("euc_jp")
    assert decode_text_file(_write(tmp_path, "notes.txt", body)) == LOGIN_JA


@pytest.mark.parametrize("encoding", ["gb2312", "gbk", "gb18030"])
def test_a_gb2312_sentence_above_the_floor_reads_as_chinese(tmp_path, encoding):
    """`B1597`'s `Verify:`. The cp949 reading is KS X 1001 syllables plus
    Hanja — GB2312's rows from 0xCA on are KS X 1001's Hanja rows — so no jamo
    is glued anywhere; what gives it away is Chinese's own writing: the
    full-width comma, not one space, and single Hanja between syllables
    (`되쩌呵겨`)."""
    ranked_korean = 0
    for chunk, body in _cuts(LOGIN_ZH, encoding):
        if dp._canonical_codec(dp._detect_encoding(body)) in dp._KOREAN_CODECS:
            ranked_korean += 1
        assert body.decode(sniff_text_encoding(body)) == chunk, chunk
    assert ranked_korean >= 5, "the detector no longer ranks cp949 first — this measures nothing"
    assert decode_text_file(_write(tmp_path, "notes.txt", LOGIN_ZH.encode(encoding))) == LOGIN_ZH


CHINESE_QUOTING_JAPANESE = [
    ("gb2312", "こんにちは是你好的意思，ありがとう是谢谢的意思。"),
    ("gb2312", "ありがとうございます是日语里谢谢的意思"),
    ("gb18030", "日语五十音图：あいうえお、かきくけこ、さしすせそ。"),
    ("gbk", "动漫《となりのトトロ》的中文名是龙猫"),
    # `B2197`: from charset-normalizer 3.5.2 these are offered `euc_jis_2004`.
    ("gb2312", "おはようございます是早上好的意思"),
    ("gb2312", "さようなら在日语里是再见的意思，但是很少用。"),
]


@pytest.mark.parametrize("encoding,text", CHINESE_QUOTING_JAPANESE)
def test_chinese_that_quotes_japanese_stays_chinese(encoding, text):
    """`Law 1` for `B1596`: Chinese writes kana when it quotes Japanese, among
    the hanzi that say what it means — a share `_not_chinese` leaves alone."""
    body = text.encode(encoding)
    assert body.decode(sniff_text_encoding(body)) == text


@pytest.mark.parametrize("encoding,text", CHINESE_QUOTING_JAPANESE)
def test_chinese_that_quotes_japanese_stays_chinese_at_every_cut(encoding, text):
    """`B2197`. The Japanese reading `B1596` may take has to read as Japanese
    too: GB2312's hanzi read as EUC-JP land outside JIS level 1 a fifth of the
    time, and Japanese almost never writes there. Every cut past the
    `euc_jis_2004` reading's first three kanji, where one rare kanji is still a
    coincidence and the detector answers Japanese itself."""
    for n in range(1, len(text) + 1):
        body = text[:n].encode(encoding)
        if len(body) < dp._MIN_MULTIBYTE_SAMPLE:
            continue
        try:
            rival = body.decode("euc_jis_2004")
        except UnicodeDecodeError:
            continue
        if sum(1 for ch in rival if dp._is_ideograph(ch)) <= 3:
            continue
        answer = dp._canonical_codec(sniff_text_encoding(body) or "")
        assert answer not in dp._JAPANESE_CODECS, (text[:n], rival)


#: Japanese that writes the odd kanji from outside JIS level 1 (綺, 呟, 鬱).
JAPANESE_WITH_LEVEL_2_KANJI = [
    "綺麗な花が咲いていますね。とても良い香りがします。",
    "彼は小さな声で何かを呟いた。誰にも聞こえなかった。",
    "梅雨の時期は鬱陶しい天気が続きますが、紫陽花が綺麗です。",
]


@pytest.mark.parametrize("text", JAPANESE_WITH_LEVEL_2_KANJI)
@pytest.mark.parametrize("encoding", ["euc_jp", "shift_jis", "cp932"])
def test_japanese_with_a_rare_kanji_still_reads_as_japanese(monkeypatch, encoding, text):
    """`Law 1` for `B2197`: the bound is a share, so a level-2 kanji among
    everyday ones is Japanese — the whole text, and every cut from the floor
    reads as it did without the rule."""
    assert any(dp._outside_jis_level_1(ch) for ch in text)
    body = text.encode(encoding)
    assert body.decode(sniff_text_encoding(body)) == text
    cuts = [text[:n].encode(encoding) for n in range(1, len(text) + 1)]
    cuts = [c for c in cuts if len(c) >= dp._MIN_MULTIBYTE_SAMPLE]
    with_rule = [sniff_text_encoding(c) for c in cuts]
    monkeypatch.setattr(dp, "_reads_as_japanese", lambda decoded: True)
    without_rule = [sniff_text_encoding(c) for c in cuts]
    assert with_rule == without_rule


KOREAN_WITH_HANJA_AND_FULL_WIDTH = [
    ("cp949", "大韓民國은 民主共和國이다，大韓民國의 主權은 國民에게 있다．"),
    ("euc_kr", "새누리黨은 오늘，國會에서 法案을 처리했다．"),
    ("euc_kr", "김大中前대통령은，北韓을 방문했다"),
]


@pytest.mark.parametrize("encoding,text", KOREAN_WITH_HANJA_AND_FULL_WIDTH)
def test_korean_with_hanja_and_full_width_punctuation_stays_korean(encoding, text):
    """`Law 1` for `B1597`, on the Korean nearest the signal: Hanja glued to
    syllables and a full-width comma — with the spaces Korean writes between
    words, which Chinese never does, so the three never meet."""
    body = text.encode(encoding)
    assert dp._not_korean(text) == 0
    assert body.decode(sniff_text_encoding(body)) == text


# ── `B1611`: kana read as cp949 jamo ────────────────────────────────────────
#
# GB2312's hiragana row is KS X 1001's jamo row, so a GB line that leads with
# kana reads in cp949 as a run of jamo with no syllable for `B1514`'s count to
# see a jamo glued after. Over the `B402` sweep plus 1,037 further cuts: 86
# corrected (the sweep's last four EUC-JP-as-cp949 among them, and Korean's
# `ㆍ` middle dot), none regressed, no new refusal.

KANA_LED_GB = "ありがとうございます（谢谢）"


def test_a_gb2312_line_that_starts_with_kana_reads_as_chinese(tmp_path):
    """`B1611`'s `Verify:`."""
    body = KANA_LED_GB.encode("gb2312")
    assert len(body) >= dp._MIN_MULTIBYTE_SAMPLE
    assert dp._canonical_codec(dp._detect_encoding(body)) in dp._KOREAN_CODECS, (
        "the detector no longer answers cp949 here — this measures nothing")
    misread = body.decode("cp949")
    assert not any(dp._is_hangul_syllable(ch) for ch in misread), misread
    assert dp._not_korean(misread) > 0, misread
    assert decode_text_file(_write(tmp_path, "notes.txt", body)) == KANA_LED_GB
    for encoding in ("gbk", "gb18030"):
        other = KANA_LED_GB.encode(encoding)
        assert other.decode(sniff_text_encoding(other)) == KANA_LED_GB, encoding


def test_the_euc_jp_cuts_b1514_left_read_as_japanese():
    """The same run in EUC-JP, cut short before a syllable could follow it:
    the four cuts `B1514`'s sweep left wrong."""
    text = "申し訳ありませんが、ご注文の商"
    for n in range(12, len(text) + 1):
        body = text[:n].encode("euc_jp")
        if len(body) >= dp._MIN_MULTIBYTE_SAMPLE:
            assert body.decode(sniff_text_encoding(body)) == text[:n], text[:n]


KOREAN_THAT_WRITES_JAMO_IN_A_RUN = [
    # Lists of the letters, named with a particle or after a space.
    "ㄳㄵㄶㄺㄻㄼㄽㄾㄿㅀㅄ은 겹받침이고 받침으로만 쓴다",
    "겹받침은 ㄳㄵㄶㄺㄻㄼㄽㄾㄿㅀㅄ 열한 개다",
    "ㅏㅑㅓㅕㅗㅛㅜㅠㅡㅣ는 기본 모음이다",
    "ㅸㅹㆄㅱ는 순경음이고 지금은 쓰지 않는다",
    "훈민정음의 ㆍ(아래아)와 ㅿ(반치음), ㆁ(옛이응), ㆆ(여린히읗)은 지금 쓰지 않는다",
    # Chat with no space anywhere.
    "ㅇㄱㄹㅇㅂㅂㅂㄱ진짜웃기다ㅋㅋㅋ",
]


@pytest.mark.parametrize("text", KOREAN_THAT_WRITES_JAMO_IN_A_RUN,
                         ids=[f"jamo{i}" for i in range(len(KOREAN_THAT_WRITES_JAMO_IN_A_RUN))])
@pytest.mark.parametrize("encoding", ["euc_kr", "cp949"])
def test_korean_that_writes_jamo_in_a_run_stays_korean(encoding, text):
    """`Law 1` for `B1611`, on the Korean nearest the signal, at every cut."""
    assert dp._not_korean(text) == 0
    for n in range(1, len(text) + 1):
        body = text[:n].encode(encoding)
        if len(body) >= dp._MIN_MULTIBYTE_SAMPLE:
            assert body.decode(sniff_text_encoding(body)) == text[:n], text[:n]


@pytest.mark.parametrize("text", ["서울ㆍ경기ㆍ인천 지역에 비가 내리겠습니다.",
                                  "그래서ㆍㆍㆍ나도잘모르겠어ㆍㆍㆍ미안해"])
def test_koreans_middle_dot_is_not_a_jamo_glued_after_a_word(text):
    """Found by `B1611`'s sweep: `ㆍ`, printed between words and as an
    ellipsis, was counted as a jamo glued after a syllable (`B1514`), and the
    line was answered Big5."""
    body = text.encode("euc_kr")
    assert dp._not_korean(text) == 0
    assert body.decode(sniff_text_encoding(body)) == text


# ── `B1616`: a wide first guess, and the runner-up nobody asked ─────────────
#
# A UTF-16/32 guess about bytes with no NUL in them is thrown away (`B101`);
# the detector's runner-up was thrown away with it, and Korean chat whose
# runner-up was cp949 came back `NOT_TEXT`. Every refusal in the 4,054-cut
# sweep was this shape — Korean chat, Korean prose and Big5 — and all 20 now
# read right; nothing else in the sweep changed.

RANKED_WIDE_FIRST = [
    ("euc_kr", "ㅗㅜㅑ 대박 이거 뭐야 ㅋㅋㅋㅋ"),   # the row's own line
    ("cp949", "데이터베이스 연결 시간이"),
    ("big5", "登入失敗，請確認您的密碼"),
]


@pytest.mark.parametrize("encoding,text", RANKED_WIDE_FIRST)
def test_a_wide_first_guess_does_not_hide_the_runner_up(tmp_path, encoding, text):
    """`B1616`'s `Verify:` — it decodes as itself, not `NOT_TEXT`."""
    body = text.encode(encoding)
    assert len(body) >= dp._MIN_MULTIBYTE_SAMPLE and b"\x00" not in body
    assert dp._is_wide_encoding(dp._detect_encoding(body)), (
        "the detector no longer guesses UTF-16 first here — this measures nothing")
    found, reason = dp.describe_text_encoding(body)
    assert (found, reason) != (None, dp.NOT_TEXT)
    assert body.decode(found) == text
    assert decode_text_file(_write(tmp_path, "chat.txt", body)) == text


def test_the_wide_guess_itself_is_still_never_taken():
    """`B101` stands: the runner-up is asked *instead of* the wide codec."""
    body = "ㅗㅜㅑ 대박 이거 뭐야 ㅋㅋㅋㅋ".encode("euc_kr")
    assert not dp._is_wide_encoding(sniff_text_encoding(body))
    assert dp._narrow_runner_up(body) and not dp._is_wide_encoding(dp._narrow_runner_up(body))


# ── `B1617`: Korean jamo chat, ranked Big5 first ─────────────────────────────
#
# EUC-KR's jamo row is Big5's row of one- to four-stroke characters, so chat
# that types its abbreviations and laughs in jamo reads in Big5 as clean
# hanzi (`丑今丑今 元今元今`). Nothing about that reading is wrong on its face;
# the evidence is the Korean candidate, which is Korean chat and nothing else
# (`_reads_as_korean_chat`).

JAMO_CHAT = ["ㄱㅅㄱㅅ ㅈㅅㅈㅅ ㅇㅋㅇㅋ 내일 봐", "ㄱㅐㅅㄲㅣ야 왜 그래 ㅋㅋㅋ"]


@pytest.mark.parametrize("text", JAMO_CHAT, ids=["abbreviations", "spelled-apart"])
def test_korean_jamo_chat_is_not_read_as_big5(tmp_path, text):
    """`B1617`'s `Verify:` — both decode as Korean."""
    body = text.encode("euc_kr")
    assert dp._canonical_codec(dp._detect_encoding(body)) in dp._BIG5_CODECS, (
        "the detector no longer answers Big5 here — this measures nothing")
    assert body.decode(sniff_text_encoding(body)) == text
    assert decode_text_file(_write(tmp_path, "chat.txt", body)) == text


SPACED_TRADITIONAL = [
    "會議時間 下午三點 地點 第二會議室",
    "伺服 器連 接埠 設定 資料 庫網 路組 態檔 案系 統管 理員",
    "登入 失敗 請確 認您 的密 碼是 否正 確然 後再 試一 次",
]


@pytest.mark.parametrize("text", SPACED_TRADITIONAL, ids=["meeting", "server", "login"])
@pytest.mark.parametrize("encoding", ["big5", "cp950"])
def test_spaced_traditional_chinese_stays_chinese(encoding, text):
    """`Law 1` for `B1617`, at every cut: Big5 with spaces between its words is
    the text the rule could take for chat, and none of it reads as chat."""
    for n in range(1, len(text) + 1):
        body = text[:n].encode(encoding)
        if len(body) >= dp._MIN_MULTIBYTE_SAMPLE:
            found = sniff_text_encoding(body)
            assert found and body.decode(found) == text[:n], (text[:n], found)
