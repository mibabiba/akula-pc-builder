import re
from dataclasses import dataclass
from decimal import Decimal

INTRO = (
    "Привет! Я нейросетевой ассистент «Akula». Помогу подобрать комплектующие "
    "для твоего будущего компьютера. Напиши, для чего нужен ПК и какой у тебя бюджет."
)
REDIRECT = (
    "Я помогаю со сборкой, апгрейдом и совместимостью комплектующих ПК. "
    "Например, напиши: «Подбери игровой ПК до 100 000 ₽»."
)
ASK_BUDGET = (
    "Укажи верхнюю границу бюджета в рублях, например «до 100 000 ₽», и задачи для ПК."
)

_HARDWARE = re.compile(
    r"\b(?:пк|компьютер\w*|комплектующ\w*|процессор\w*|видеокарт\w*|матплат\w*|материнск\w+ плат\w*|"
    r"блок\w* питани\w*|оперативн\w+ памят\w*|кулер\w*|сокет\w*|апгрейд\w*|"
    r"рабоч\w+ станци\w*|cpu|gpu|ssd|nvme|ram|ddr[345]|ryzen|geforce|radeon|rtx|gtx)\b"
)
_BUILD = re.compile(
    r"\b(?:сборк\w*|собер\w*|собра\w*|конфигураци\w*|подбер\w*|подобр\w*|"
    r"игров\w+|офисн\w+|рабоч\w+ станци\w*)\b"
)
_SINGLE_PART = re.compile(
    r"\b(?:подбер\w*|подобр\w*|выбер\w*|купить|посовет\w*)\s+(?:мне\s+)?(?:\w+\s+)?"
    r"\b(?:процессор\w*|видеокарт\w*|матплат\w*|материнск\w+ плат\w*|кулер\w*|"
    r"корпус\w*|блок\w* питани\w*|памят\w*|ssd|cpu|gpu|ram)\b"
)
_NO_LIMIT = re.compile(
    r"без ограничени\w*(?: по)? бюджет\w*|бюджет не ограничен\w*|любой бюджет"
)
_FOREIGN_CURRENCY = re.compile(
    r"[$€£₴₸]|\b(?:доллар\w*|евро|грив\w*|тенге|usd|eur|kzt)\b"
)
_OFF_TOPIC = re.compile(
    r"\b(?:напиши|придумай|сочини|переведи)\b.*\b(?:стих\w*|песн\w*|анекдот\w*|сказк\w*|рассказ\w*|рецепт\w*)\b|\bпрогноз погод\w*\b"
)
_NUM = r"(?:\d{1,3}(?: \d{3})+|\d+)(?:[.,]\d{1,2})?"
_SCALE = r"(?:тыс(?:яч\w*)?\.?|[kк])"
_MONEY = r"(?:₽|руб\w*\.?|rub)"
_AMOUNT = rf"{_NUM}(?:\s*{_SCALE})?(?:\s*{_MONEY})?"
_END_AMOUNT = r"(?!\w|[.,]\d| \d)"
_RANGE = re.compile(
    rf"(?<![\w.,])(?:от\s+)?(?P<low>{_AMOUNT})\s*(?:[-–—]|до)\s*(?P<high>{_AMOUNT}){_END_AMOUNT}"
)
_MENTIONED_BUDGET = re.compile(
    rf"\b(?:бюджет\w*|стоимост\w*|цен\w*)\s*[:=]?\s*(?:до\s+)?({_AMOUNT}){_END_AMOUNT}"
)
_MARKED_AMOUNT = re.compile(
    rf"(?<![\w.,-])({_NUM}(?:\s*{_SCALE}(?:\s*{_MONEY})?|\s*{_MONEY})){_END_AMOUNT}"
)
_UPPER_LIMIT = re.compile(
    rf"\b(?:до|не дороже|не (?:выше|больше)|максимум|потолок)\s+({_AMOUNT}){_END_AMOUNT}"
)
_PLAIN_AMOUNT = re.compile(
    rf"(?<!\w)(?:до|за|на|около|в пределах)\s+({_AMOUNT}){_END_AMOUNT}"
)


@dataclass(frozen=True)
class Budget:
    upper: Decimal
    lower: Decimal = Decimal(0)

    @property
    def minimum(self) -> Decimal:
        return max(self.lower, self.upper - 15000, Decimal(0))


def normalize(text: str) -> str:
    return " ".join(text.lower().replace("ё", "е").split())


def _amount(text: str, shared_scale: bool = False) -> Decimal:
    number = re.match(_NUM, text).group()
    value = Decimal(number.replace(" ", "").replace(",", "."))
    if re.search(_SCALE, text[len(number) :]) or (shared_scale and value < 1000):
        value *= 1000
    return value


def parse_budget(text: str) -> Budget | None:
    text = normalize(text).rstrip(".!?")
    if _FOREIGN_CURRENCY.search(text) or re.search(
        r"(?:бюджет\w*\s*[:=]?\s*|^)\s*(?:мин(?:имум)?\.?|не (?:ниже|меньше))\s+\d",
        text,
    ):
        return None
    caps = [
        _amount(match[1])
        for match in _UPPER_LIMIT.finditer(text)
        if re.search(rf"{_SCALE}|{_MONEY}", match[1]) or _amount(match[1]) >= 10000
    ]
    for match in _RANGE.finditer(text):
        left, right = match.group("low", "high")
        # Plain digit ranges like 1080–1440 need a price marker or ruble-sized values.
        if not (
            re.search(rf"{_SCALE}|{_MONEY}", left + right) or _amount(right) >= 10000
        ):
            continue
        shared_scale = bool(re.search(_SCALE, right))
        low, high = _amount(left, shared_scale), _amount(right)
        high = min(high, *caps) if caps else high
        return Budget(high, low) if 0 < low <= high else None
    if caps:
        return Budget(min(caps)) if min(caps) > 0 else None
    if re.search(rf"\bот\s+{_AMOUNT}{_END_AMOUNT}", text):
        return None  # Нижняя граница без потолка не ограничивает расходы.
    for pattern in (_MENTIONED_BUDGET, _MARKED_AMOUNT, _PLAIN_AMOUNT):
        match = pattern.search(text)
        if match:
            value = _amount(match.group(1))
            if value > 0 and (pattern != _PLAIN_AMOUNT or value >= 10000):
                return Budget(value)
    if re.fullmatch(_NUM, text) and _amount(text) >= 10000:
        return Budget(_amount(text))
    return None


def is_budget_reply(text: str) -> bool:
    return bool(
        re.fullmatch(
            rf"(?:бюджет\s*[:=]?\s*)?(?:до\s+|от\s+)?{_AMOUNT}(?:\s*(?:[-–—]|до)\s*{_AMOUNT})?",
            normalize(text).rstrip(".!?"),
        )
        and parse_budget(text)
    ) or bool(_NO_LIMIT.fullmatch(normalize(text).rstrip(".!?")))


def is_full_build(text: str) -> bool:
    text = normalize(text)
    if _SINGLE_PART.search(text):
        return False
    return bool(
        (_BUILD.search(text) and _HARDWARE.search(text))
        or re.fullmatch(
            r"(?:подбери|собери|посоветуй)\s+(?:мне\s+)?сборку(?:\s+(?:до|за|на|для игр)\b.*)?[.!?]*",
            text,
        )
        or re.match(
            r"^(?:топов\w*|игров\w*|офисн\w*)\s+сборк\w*(?:$|\s+(?:до|за|на|для игр|без ограничений)\b)",
            text,
        )
        or re.match(
            r"^(?:(?:мне\s+)?(?:нужен|хочу)\s+(?:новый\s+)?(?:пк|компьютер)\b|"
            r"(?:пк|компьютер|сборк\w*)\s+(?:до|от|за|на|для игр|не дороже|не выше|в пределах)\b|"
            r"(?:пк|компьютер)\s+для\b)",
            text,
        )
    )


def unlimited_budget(text: str) -> bool:
    return bool(_NO_LIMIT.search(normalize(text)))


def local_reply(text: str) -> str | None:
    text = normalize(text).strip(" .,!?:;")
    if re.fullmatch(
        r"привет(?:ик)?|здравствуй(?:те)?|добр(?:ый день|ый вечер|ое утро)|приветствую|hello|hi",
        text,
    ):
        return INTRO
    if _OFF_TOPIC.search(text):
        return REDIRECT
    if is_full_build(text) or _HARDWARE.search(text):
        return None
    return REDIRECT
