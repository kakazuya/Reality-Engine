"""T-250: Devanagari -> Roman Hinglish converter."""
from reality_engine.processing.roman_hinglish import to_roman


def test_code_mixed_sentence_keeps_latin_and_digits():
    s = "H1 में EBITDA 123 करोड से बढ़कर 178 करोड रहा।"
    assert to_roman(s) == "H1 mein EBITDA 123 karod se badhkar 178 karod raha."


def test_schwa_deletion_and_function_words():
    assert to_roman("आज मैं आपके साथ company की performance के बारे में बात करूंगा") == \
        "aaj main aapke saath company ki performance ke baare mein baat karunga"
    assert to_roman("समझना करना सरकार") == "samajhna karna sarkaar"


def test_conjunct_final_vowel_kept_and_nukta():
    assert to_roman("मित्र क्षेत्र ज़्यादा फ़ायदा") == "mitra kshetra zyaada faayda"


def test_devanagari_digits_and_no_devanagari_left():
    out = to_roman("२०२६ में रूँँँँ॥")
    assert out.startswith("2026 mein")
    assert not any("\u0900" <= c <= "\u097f" for c in out)


def test_latin_only_text_unchanged():
    s = "Revenue grew 12% YoY in Q2FY27."
    assert to_roman(s) == s
