"""
Алгоритмическое ядро конфигуратора: проверка совместимости (hard-constraints)
и эвристический индикатор "КПД" пары CPU/GPU (bottleneck-индикатор).

Важно: индекс производительности — ЭВРИСТИКА на основе паспортных
характеристик (ядра/частоты/объём и шина памяти), а не измеренный бенчмарк
(PassMark/3DMark). Он используется только для относительного сравнения
компонентов друг с другом внутри собственного каталога. Это осознанное
упрощение, о котором стоит прямо сказать в описании проекта/на защите.
"""

from dataclasses import dataclass

from apps.catalog.models import Category, Component

# ──────────────────────────────────────────────────────────────────────────
# Hard-constraints: проверка совместимости
# ──────────────────────────────────────────────────────────────────────────


def compatible_motherboards(cpu: Component):
    """Материнки, подходящие под сокет данного процессора."""
    if cpu.category != Category.PROCESSORS or not cpu.socket:
        return Component.objects.none()
    return Component.objects.category(Category.MOTHERBOARDS).filter(socket=cpu.socket)


def compatible_processors(motherboard: Component):
    """Процессоры, подходящие под сокет данной материнской платы."""
    if motherboard.category != Category.MOTHERBOARDS or not motherboard.socket:
        return Component.objects.none()
    return Component.objects.category(Category.PROCESSORS).filter(
        socket=motherboard.socket
    )


def compatible_ram(motherboard: Component):
    """Модули памяти, подходящие по типу (DDR4/DDR5) под материнскую плату."""
    if motherboard.category != Category.MOTHERBOARDS or not motherboard.ram_type:
        return Component.objects.category(Category.RAM)
    return Component.objects.category(Category.RAM).filter(
        ram_type=motherboard.ram_type
    )


@dataclass
class PsuCheck:
    total_tdp: int
    psu_wattage: int
    margin_watts: int
    margin_percent: float
    is_sufficient: bool


def check_psu(
    psu: Component, components: list[Component], safety_margin: float = 0.2
) -> PsuCheck:
    """
    Хватает ли мощности БП на суммарный TDP остальных компонентов сборки.
    safety_margin — рекомендуемый запас по мощности (по умолчанию 20%).
    """
    total_tdp = sum(c.tdp_watts for c in components)
    required = total_tdp * (1 + safety_margin)
    margin_watts = psu.psu_wattage - total_tdp
    margin_percent = (
        (psu.psu_wattage - total_tdp) / total_tdp * 100 if total_tdp else 100.0
    )
    return PsuCheck(
        total_tdp=total_tdp,
        psu_wattage=psu.psu_wattage,
        margin_watts=margin_watts,
        margin_percent=round(margin_percent, 1),
        is_sufficient=psu.psu_wattage >= required,
    )


# ──────────────────────────────────────────────────────────────────────────
# Soft-metric: эвристический индикатор пары CPU/GPU
# ──────────────────────────────────────────────────────────────────────────


def performance_references(components) -> dict[str, float]:
    """P90 уникальных индексов: единичные экстремумы и дубли не задают шкалу."""
    references = {}
    for category in (Category.PROCESSORS, Category.VIDEO_CARDS):
        values = sorted(
            {c.raw_perf_index() for c in components if c.category == category} - {0.0}
        )
        if values:
            references[category] = values[(len(values) * 9 - 1) // 10]
    return references


def normalized_perf_score(component: Component, references: dict[str, float]) -> float:
    reference = references.get(component.category)
    return 100 * (component.raw_perf_index() / reference) ** 0.5 if reference else 0.0


def balance_percent(cpu_score: float, gpu_score: float) -> float:
    return (
        min(cpu_score, gpu_score) / max(cpu_score, gpu_score) * 100
        if cpu_score and gpu_score
        else 0.0
    )


@dataclass
class PairingResult:
    cpu_score: float
    gpu_score: float
    efficiency_percent: float  # min/max * 100 — насколько пара сбалансирована
    bottleneck: str  # "cpu" | "gpu" | "balanced" | "unknown"
    direction: str  # "up" | "down" | "neutral" — стрелка для GPU относительно CPU


def pairing_indicator(cpu: Component, gpu: Component) -> PairingResult:
    references = performance_references(
        list(
            Component.objects.in_stock().filter(
                category__in=(Category.PROCESSORS, Category.VIDEO_CARDS)
            )
        )
    )
    cpu_score = normalized_perf_score(cpu, references)
    gpu_score = normalized_perf_score(gpu, references)
    efficiency = balance_percent(cpu_score, gpu_score)

    if not cpu_score or not gpu_score:
        bottleneck, direction = "unknown", "neutral"
    elif efficiency >= 90:
        bottleneck, direction = "balanced", "neutral"
    elif cpu_score < gpu_score:
        bottleneck, direction = (
            "cpu",
            "down",
        )  # GPU мощнее CPU — стрелка вниз (не раскроется)
    else:
        bottleneck, direction = (
            "gpu",
            "up",
        )  # GPU слабее CPU — есть запас, апгрейд GPU оправдан

    return PairingResult(
        cpu_score=cpu_score,
        gpu_score=gpu_score,
        efficiency_percent=round(efficiency, 1),
        bottleneck=bottleneck,
        direction=direction,
    )
