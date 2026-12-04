"""Deterministic Devanagari -> readable Roman Hinglish (T-250; Shivam 4 Dec 2026: speech in "Roman Hinglish").

Runs after speech-to-text (Trelis/whisper-hinglish writes Hindi in Devanagari). No dependencies.
Bench and results: D:/RealityEngine/reports/2026-12-04_laptop_stt_models.html.
Only Devanagari runs are converted; Latin-script words, digits and punctuation are left untouched.
Rules:
  * consonant + inherent 'a'; virama kills it; matras map to typed-Hinglish vowels (aa, i, u, e, ai, o, au; long i/u written short)
  * schwa deletion: word-final inherent 'a' dropped (kept after a conjunct ending in y/r/v, e.g. 'mitra', 'vidya'; dropped otherwise, 'sampark'); then medial
    schwa in a V C_a C V context dropped, scanning right to left, never two neighbours (badhakar -> badhkar)
  * word-final 'aa' -> 'a', final 'ee' -> 'i', final 'oo' -> 'u' (karna, raha, nahi, ki)
  * anusvara/chandrabindu -> 'n' ('m' before p/b/m), visarga -> 'h', nukta forms -> q/kh/gh/z/f/d/dh
  * a small fixed table for the most frequent function words (mein, hain, nahi, yeh, woh, ...)
  * danda -> '.', Devanagari digits -> 0-9
"""
import re
import unicodedata

C = {"क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "n", "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "n",
     "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n", "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
     "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m", "य": "y", "र": "r", "ल": "l", "ळ": "l", "व": "v",
     "श": "sh", "ष": "sh", "स": "s", "ह": "h"}
NUKTA = {"क": "q", "ख": "kh", "ग": "gh", "ज": "z", "फ": "f", "ड": "d", "ढ": "dh", "य": "y"}
V = {"अ": "a", "आ": "aa", "इ": "i", "ई": "ee", "उ": "u", "ऊ": "oo", "ऋ": "ri", "ए": "e", "ऐ": "ai", "ओ": "o",
     "औ": "au", "ऑ": "o", "ऍ": "e"}
M = {"ा": "aa", "ि": "i", "ी": "i", "ु": "u", "ू": "u", "ृ": "ri", "े": "e", "ै": "ai", "ो": "o", "ौ": "au",
     "ॉ": "o", "ॅ": "e"}
VIRAMA, NUK, ANU, CHANDRA, VIS = "्", "़", "ं", "ँ", "ः"
WORDS = {"में": "mein", "मैं": "main", "हैं": "hain", "है": "hai", "नहीं": "nahi", "नही": "nahi", "यह": "yeh",
         "वह": "woh", "ये": "ye", "वो": "wo", "और": "aur", "कि": "ki", "की": "ki", "ही": "hi", "भी": "bhi",
         "हूँ": "hoon", "हूं": "hoon", "क्यों": "kyon", "कहाँ": "kahan", "यहाँ": "yahan", "वहाँ": "wahan",
         "एक": "ek", "हाँ": "haan", "हां": "haan", "जी": "ji", "तो": "to", "का": "ka", "के": "ke", "को": "ko",
         "से": "se", "पर": "par", "हम": "hum", "आप": "aap", "साल": "saal", "ज्ञान": "gyaan", "लिए": "liye", "लिये": "liye", "दिए": "diye", "किए": "kiye",
         "गए": "gaye", "गये": "gaye", "गई": "gayi", "हुए": "hue", "चाहिए": "chahiye"}
DIG = {chr(0x966 + i): str(i) for i in range(10)}
DEV_WORD = re.compile(r"[ऀ-ॣ॰-ॿ]+")


def _units(w):
    """Split a word into units: [onset consonants(list), vowel str or None(=inherent schwa) or '' (virama), nasal]."""
    units, i = [], 0
    while i < len(w):
        ch = w[i]
        if ch in C:
            cons = C[ch]
            if i + 1 < len(w) and w[i + 1] == NUK:
                cons = NUKTA.get(ch, cons); i += 1
            i += 1
            if i < len(w) and w[i] == VIRAMA:  # conjunct: attach to next unit's onset
                i += 1
                if units and units[-1][1] == "" and units[-1][3]:
                    units[-1][0].append(cons)
                else:
                    units.append([[cons], "", "", True])  # pending onset
                continue
            vowel = None
            if i < len(w) and w[i] in M:
                vowel = M[w[i]]; i += 1
            if units and units[-1][1] == "" and units[-1][3]:
                u = units[-1]; u[0].append(cons); u[1] = vowel; u[3] = False
            else:
                units.append([[cons], vowel, "", False])
        elif ch in V:
            units.append([[], V[ch], "", False]); i += 1
        elif ch in (ANU, CHANDRA):
            if units:
                units[-1][2] = "n"
            i += 1
        elif ch == VIS:
            if units:
                units[-1][2] = "h"
            i += 1
        else:
            i += 1  # stray marks
    for u in units:  # unresolved virama at word end (e.g. 'क्') -> bare consonants
        if u[3]:
            u[1] = ""; u[3] = False
    return units


def word_to_roman(w):
    if w in WORDS:
        return WORDS[w]
    us = _units(w)
    if not us:
        return ""
    n = len(us)
    # final schwa deletion (keep after conjunct onset, and in single-unit words)
    if n > 1 and us[-1][1] is None and (len(us[-1][0]) == 1 or us[-1][0][-1] not in ("y", "r", "v")):
        us[-1][1] = ""
    # medial schwa deletion, right to left
    i = n - 2
    while i >= 1:
        u, prev, nxt = us[i], us[i - 1], us[i + 1]
        if u[1] is None and len(u[0]) == 1 and not u[2] and prev[1] != "":
            if nxt[0] and nxt[1] != "":  # next unit is C + (some vowel)
                u[1] = ""
                i -= 2
                continue
        i -= 1
    out = []
    for k, (cons, vowel, nasal, _) in enumerate(us):
        v = "a" if vowel is None else vowel
        if k == n - 1 and not nasal:
            v = {"aa": "a", "ee": "i", "oo": "u"}.get(v, v)
        if nasal == "n" and k + 1 < n and us[k + 1][0] and us[k + 1][0][0][:1] in ("p", "b", "m"):
            nasal = "m"
        out.append("".join(cons) + v + nasal)
    return "".join(out)


def to_roman(text):
    text = unicodedata.normalize("NFC", text)
    text = "".join(DIG.get(c, c) for c in text).replace("॥", ".").replace("।", ".")
    return DEV_WORD.sub(lambda m: word_to_roman(m.group(0)), text)


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    for s in ["आज मैं आपके साथ company की performance के बारे में बात करूंगा",
              "H1 में EBITDA 123 करोड से बढ़कर 178 करोड रहा. इसी तरह quarter 2 का PAT 39 से बढ़कर 57 करोड हुआ.",
              "हमारी profitability में इस improvement के पीछे patented product से बेहतर margins",
              "समझना करना सरकार मित्र क्षेत्र ज़्यादा फ़ायदा रूँँँँ॥"]:
        print(s, "\n ->", to_roman(s))
