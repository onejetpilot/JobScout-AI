"""Conservative work format hints for cards without a structured HH value."""
import re

LABELS = {"remote":"Удалённо", "office":"В офисе", "hybrid":"Гибрид", "travel":"Разъездной"}
# PostgreSQL patterns operate on HH fields as well as our short labels.
PATTERNS = {
    "remote": r"\m(удал[её]н|дистанцион|remote|telecommute)",
    "office": r"\m(офис|на месте работодателя|on.site|office)",
    "hybrid": r"\m(гибрид|hybrid)",
    "travel": r"\m(разъезд|field.work)",
}
WORDS = r"(?:гибрид\w*|удален\w*|дистанцион\w*|офис\w*|в офисе|на месте работодателя|разъезд\w*|remote|hybrid)"
OFFER = re.compile(
    rf"\b(?:формат(?: работы)?|режим работы|график работы)\s*[:—–-]?\s*(?:полностью )?({WORDS})\b"
    rf"|\b({WORDS})\s+(?:формат|режим|график|работа|работу|занятость)\b"
    r"|\b(работа в офисе|работать удаленно|работаем удаленно|полностью удаленно|полная удаленка|fully remote)\b"
)
ALTERNATIVE = re.compile(rf"\s*(?:или|либо|/)\s*({WORDS})\b")
NEGATIVE = re.compile(r"\b(?:нет|не предусмотр\w*|не рассматрива\w*|невозмож\w*|исключен\w*)\b")
PARTIAL = re.compile(r"\b(?:[1-4]|один|два|три|четыре) (?:день|дня|дней)(?: в неделю)? (?:в офисе|удаленно|из дома)\b")


def infer(text):
    if not text:
        return None
    text = " ".join(text.lower().replace("ё","е").split())
    def category(word):
        if "гибрид" in word or "hybrid" in word:
            return "hybrid"
        if "офис" in word or "работодателя" in word:
            return "office"
        if "разъезд" in word:
            return "travel"
        return "remote"
    if PARTIAL.search(text):
        return LABELS["hybrid"]
    for match in OFFER.finditer(text):
        before, after = text[max(0,match.start()-30):match.start()], text[match.end():]
        if re.search(r"\b(не|без|нет|опыт|навыки|частично|преимущественно)\s+$",before):
            continue
        if NEGATIVE.search(re.split(r"[.;!\n]",after[:30])[0]):
            continue
        word = next(w for w in match.groups() if w)
        choices = [category(word)]
        while alt := ALTERNATIVE.match(after):
            choices.append(category(alt[1]))
            after = after[alt.end():]
        return " или ".join(LABELS[k] for k in dict.fromkeys(choices))
    return None
