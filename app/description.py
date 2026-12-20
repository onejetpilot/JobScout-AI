import re

SECTION = re.compile(
    r"^(обязанности|требования|условия|задачи|чем предстоит заниматься|что предстоит делать|"
    r"наши ожидания|мы предлагаем|будет плюсом|будет преимуществом|о компании|"
    r"ключевые навыки|что (?:мы )?предлагаем|что (?:мы )?ожидаем от вас|что для нас важно|"
    r"что нужно будет делать|что нужно делать|чем вы будете заниматься|почему мы|"
    r"о нас|о команде|о проекте|кого мы ищем|стек(?: технологий)?|наши преимущества|"
    r"(?:(?:ваши|твои|основные|должностные|функциональные) )?(?:обязанности|задачи)|"
    r"требования к кандидату|условия работы|мы ожидаем)(?:\s*[:]\s*(.*)|\s*[?]?)$", re.I,
)
BULLET = re.compile(r"^(?:[•●▪◦‣►✓✔]\s*|[*–—-]\s+|\d{1,2}[.)]\s+)(.+)$")
INTRO = re.compile(r"^(?:о (?:нас|компании|команде|проекте)|кого мы ищем|почему мы)$", re.I)
LEAD = re.compile(r"(?:^|\s)(?:ищем|приглашаем|требуется|позицию|в роли|на должность|"
                  r"работать с|опыт работы с|знание|и|или|для|по|в|на|с|от|до)$", re.I)


def _lines(text):
    for raw in (text or "").splitlines():
        line = " ".join(raw.replace("\u200b", "").split())
        if not line:
            continue
        for part in re.split(r"\s+(?=[•●▪◦‣►✓✔]\s*)", line):
            match = SECTION.fullmatch(part)
            if match:
                yield "heading", match[1]
                if match[2]:
                    yield "text", match[2]
            elif len(part) <= 65 and re.fullmatch(r"[А-ЯЁA-Z][^:;.!?]{2,}:", part):
                yield "heading", part[:-1]
            elif bullet := BULLET.fullmatch(part):
                yield "bullet", part
            else:
                yield "text", part


def _join_fragments(items):
    result = []
    for i, (kind, line) in enumerate(items):
        if result and kind != "heading" and result[-1][0] != "heading":
            previous = result[-1][1]
            punctuation = line[0] in ",.;:!?)]%"
            continuation = (kind == "text" and (punctuation or previous.endswith((",", "(", "«"))
                            or LEAD.search(previous)
                            or (i+1 < len(items) and items[i+1][1][0] in ",.)" and
                                not previous.endswith((".", ";", "!", "?")))))
            if continuation or (line.startswith(("— ", "– ")) and len(previous) < 45
                                and result[-1][0] == "text" and previous[-1].isalnum()
                                and line[2:3].islower()):
                space = "" if punctuation or previous.endswith(("(", "«")) else " "
                result[-1][1] += space + line
                continue
        if kind == "bullet":
            line = BULLET.fullmatch(line)[1]
        result.append([kind, line])
    return result


def description_blocks(text):
    blocks = []
    lines = _join_fragments(list(_lines(text)))
    as_list = False
    for i, (kind, line) in enumerate(lines):
        if kind == "heading":
            if line.isupper() and len(line) > 6 and line.isalpha():
                line = line.capitalize()
            blocks.append(("heading", line[0].upper() + line[1:]))
            as_list = (not INTRO.fullmatch(line) and i+2 < len(lines)
                       and lines[i+1][0] == lines[i+2][0] == "text")
            continue
        if kind == "bullet" or (as_list and len(line) < 360):
            if not blocks or blocks[-1][0] != "list":
                blocks.append(("list", []))
            blocks[-1][1].append(line)
        else:
            blocks.append(("paragraph", line))
    return blocks
