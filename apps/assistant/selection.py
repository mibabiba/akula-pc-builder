import re
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache
from heapq import nlargest

from apps.catalog.models import Category, Component
from apps.catalog.services import (
    balance_percent,
    normalized_perf_score,
    performance_references,
)

from .intent import Budget, normalize

MIN_BALANCE = 70


@dataclass(frozen=True)
class BuildCandidate:
    parts: tuple[Component, ...]
    price: Decimal
    balance: float
    performance: float
    ram_gb: int
    ssd_gb: int
    release_year: int
    estimated_psu: bool

    @property
    def rank(self):
        return (
            self.performance,
            self.balance,
            self.release_year,
            min(self.ram_gb, 32),
            min(self.ssd_gb, 2000),
            -self.price,
        )


def _spec(part, key):
    return str(part.get_spec(key) or "")


def _number(text):
    match = re.search(r"\d+", text)
    return int(match.group()) if match else 0


def _values(text):
    return {
        value.strip().lower().removesuffix(" ещё")
        for value in text.split(",")
        if value.strip()
    }


def _ram_size(part):
    text = _spec(part, "Объем памяти") or _spec(part, "Объем") or part.name
    match = re.search(r"(\d+)\s*(?:ГБ|GB)(?:\s*[хx×]\s*(\d+))?", text, re.I)
    return int(match[1]) * int(match[2] or 1) if match else 0


def _ssd_size(part):
    match = re.search(
        r"(\d+(?:[.,]\d+)?)\s*(ГБ|GB|ТБ|TB)",
        _spec(part, "Объем накопителя") or part.name,
        re.I,
    )
    if not match:
        return 0
    return int(
        Decimal(match[1].replace(",", "."))
        * (1000 if match[2].lower() in ("тб", "tb") else 1)
    )


def _cheapest_per_size(parts, size):
    by_capacity = {}
    for part in parts:
        capacity = size(part)
        if capacity:
            by_capacity.setdefault(capacity, part)
    return tuple(by_capacity.items())


def select_builds(
    components: list[Component], budget: Budget | None, prompt: str
) -> list[BuildCandidate]:
    """Ищем по каталогу, а не по случайной выборке в промпте. Цена считается в Decimal."""
    groups = defaultdict(list)
    for part in sorted(components, key=lambda c: (c.price, c.pk or 0)):
        if (
            part.in_stock
            and part.price > 0
            and (budget is None or part.price <= budget.upper)
        ):
            groups[part.category].append(part)

    # Шкала одинакова для любых бюджетов и для индикатора в конфигураторе.
    references = performance_references([c for c in components if c.in_stock])
    drives = _cheapest_per_size(
        [
            c
            for c in groups[Category.SSD]
            if "sata накопитель" in _spec(c, "Тип").lower() and "2.5" in _spec(c, "Тип")
        ],
        _ssd_size,
    )
    if not drives:
        return []
    psus = groups[Category.PSU]
    boards = defaultdict(list)
    cases = {}
    for case in groups[Category.CASES]:
        for form in _values(_spec(case, "Форм-фактор плат")):
            cases.setdefault(form, case)
    for board in groups[Category.MOTHERBOARDS]:
        case = cases.get(_spec(board, "Форм-фактор").strip().lower())
        if (
            case
            and board.socket
            and board.ram_type
            and _number(_spec(board, "Портов SATA"))
            and _number(_spec(board, "Слотов PCI-E x16"))
        ):
            boards[board.socket].append((board, case))

    memory = defaultdict(list)
    for part in groups[Category.RAM]:
        if not re.search(
            r"so[ -]?dimm|ddr3l", f"{part.name} {_spec(part, 'Объем')}", re.I
        ):
            memory_type = re.search(r"\bDDR[345]\b", _spec(part, "Объем"), re.I)
            memory[
                part.ram_type or (memory_type[0].upper() if memory_type else "")
            ].append(part)
    memory_options = {
        kind: _cheapest_per_size(parts, _ram_size) for kind, parts in memory.items()
    }
    coolers = defaultdict(list)
    for cooler in groups[Category.COOLERS]:
        capacity = _number(_spec(cooler, "Рассеиваемая мощность"))
        if capacity and "кулер для процессора" in _spec(cooler, "Тип").lower():
            for socket in _values(cooler.socket):
                coolers[socket].append((capacity, cooler))

    @lru_cache(maxsize=None)
    def platforms(socket, ram_type, cpu_tdp):
        cooler = next(
            (c for watts, c in coolers[socket.lower()] if watts >= cpu_tdp), None
        )
        if cooler is None:
            return ()
        options = {}
        for board, case in boards[socket]:
            if ram_type and ram_type != board.ram_type:
                continue
            # В каталоге нет параметров VRM. Не ставим CPU с высоким TDP
            # на самые бюджетные чипсеты, даже если сокет совпадает.
            if cpu_tdp > 125 and re.search(
                r"\b(?:h610|h510|a520|a620|a320)\b", board.name, re.I
            ):
                continue
            for capacity, ram in memory_options.get(board.ram_type, ()):
                base = board.price + case.price + cooler.price + ram.price
                previous = options.get(capacity)
                if previous is None or base < previous[0]:
                    options[capacity] = (base, (board, ram, case, cooler))
        combinations = [
            (price + drive.price, (*parts, drive), ram_gb, ssd_gb)
            for ram_gb, (price, parts) in options.items()
            for ssd_gb, drive in drives
        ]
        # Не тратим остаток бюджета на дорогой корпус или плату ради цены.
        return sorted(
            combinations,
            key=lambda c: (min(c[2], 32), min(c[3], 2000), -c[0]),
            reverse=True,
        )

    @lru_cache(maxsize=None)
    def supply(cpu_tdp, gpu_tdp, recommended, estimated):
        # 75 Вт на остальные детали и 25% запаса. Если источник не содержит
        # TDP/рекомендации GPU, применяем консервативную оценку, а не ноль.
        minimum = max((cpu_tdp + (gpu_tdp or estimated) + 75) * 1.25, recommended)
        return next((psu for psu in psus if psu.psu_wattage >= minimum), None)

    gpu_options = []
    for gpu in groups[Category.VIDEO_CARDS]:
        score = normalized_perf_score(gpu, references)
        if score and re.search(r"\bpci[- ]?e\b", _spec(gpu, "Интерфейс"), re.I):
            estimate = (
                0
                if gpu.tdp_watts
                else (300 if score < 80 else 450 if score < 120 else 600)
            )
            gpu_options.append((gpu, score, estimate))

    task = normalize(prompt)
    cpu_weight = (
        0.65
        if re.search(r"монтаж|рендер|компиляц", task)
        else 0.25
        if re.search(r"игр|gaming", task)
        else 0.5
    )

    def candidates():
        for cpu in groups[Category.PROCESSORS]:
            cpu_score = normalized_perf_score(cpu, references)
            if not cpu_score or not cpu.socket or not cpu.tdp_watts:
                continue
            options = platforms(cpu.socket, cpu.ram_type, cpu.tdp_watts)
            if not options:
                continue
            cheapest_base = min(price for price, *_ in options)
            year = _number(_spec(cpu, "Год релиза"))
            for gpu, gpu_score, estimate in gpu_options:
                pair_price = cpu.price + gpu.price
                if budget and pair_price + cheapest_base > budget.upper:
                    break  # GPU отсортированы по цене.
                balance = balance_percent(cpu_score, gpu_score)
                if balance < MIN_BALANCE:
                    continue
                psu = supply(
                    cpu.tdp_watts, gpu.tdp_watts, gpu.recommended_psu_watts, estimate
                )
                if psu is None:
                    continue
                performance = cpu_score**cpu_weight * gpu_score ** (1 - cpu_weight)
                fixed_price = pair_price + psu.price
                for addon_price, parts, ram_gb, ssd_gb in options:
                    price = fixed_price + addon_price
                    if budget and not budget.minimum <= price <= budget.upper:
                        continue
                    yield BuildCandidate(
                        (cpu, gpu, *parts, psu),
                        price,
                        round(balance, 1),
                        performance,
                        ram_gb,
                        ssd_gb,
                        year,
                        bool(estimate),
                    )
                    break

    top = nlargest(6, candidates(), key=lambda build: build.rank)
    return [build for build in top if build.performance >= top[0].performance * 0.97]
