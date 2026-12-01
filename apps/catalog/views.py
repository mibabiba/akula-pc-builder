import unicodedata

from django.core.paginator import Paginator
from django.db.models import Max, Min, Q
from django.http import Http404
from django.shortcuts import render
from django.views.decorators.http import require_POST

from apps.catalog import services
from apps.catalog.models import Category, Component

# ── Порядок и подписи "слотов" сборки (вкладки конфигуратора) ──────────────
SLOTS = [
    (Category.PROCESSORS, "Процессор"),
    (Category.MOTHERBOARDS, "Материнская плата"),
    (Category.VIDEO_CARDS, "Видеокарта"),
    (Category.RAM, "Память"),
    (Category.SSD, "Накопитель SSD"),
    (Category.HDD, "Накопитель HDD"),
    (Category.PSU, "Блок питания"),
    (Category.CASES, "Корпус"),
    (Category.COOLERS, "Охлаждение"),
]
SLOT_LABELS = dict(SLOTS)
SLOT_SLUGS = {slug for slug, _ in SLOTS}

# Подпись для вкладки "несовместимо" — своя для каждой категории, где вообще
# есть проверяемое ограничение (иначе вкладка просто не показывается).
INCOMPATIBLE_LABELS = {
    Category.PROCESSORS: "другой сокет",
    Category.MOTHERBOARDS: "другой сокет",
    Category.RAM: "другой тип памяти",
    Category.PSU: "не хватит мощности",
}

PAGE_SIZE = 20
PSU_SAFETY_MARGIN = 0.2  # запас по мощности БП, как в services.check_psu
PAGE_WINDOW_SIZE = (
    4  # сколько кружков-страниц показывать перед полем "перейти на страницу"
)

# ── Сортировка по цене ───────────────────────────────────────────────────────
SORT_PRICE_ASC = "price_asc"
SORT_PRICE_DESC = "price_desc"
SORT_OPTIONS = {
    SORT_PRICE_ASC: "price",
    SORT_PRICE_DESC: "-price",
}
DEFAULT_SORT = SORT_PRICE_ASC


# ── Глубокие фильтры по категориям ──────────────────────────────────────────


def _distinct_values(qs, field: str):
    """
    Непустые уникальные значения поля, отсортированные по возрастанию.

    ВАЖНО: сбрасываем ordering() перед distinct(). У Component задан
    Meta.ordering = ["price"], и без сброса Django/SQLite добавляют price
    в SELECT DISTINCT неявно (иначе ORDER BY по полю вне SELECT недопустим) —
    в итоге "уникальными" считаются пары (значение, цена), и один и тот же
    сокет/тип памяти дублируется в фильтре по разу на каждую цену.
    """
    values = (
        qs.exclude(**{field: ""}).order_by().values_list(field, flat=True).distinct()
    )
    return sorted(v for v in values if v not in (None, ""))


# ── Тип охлаждения (вкладка "Охлаждение") ───────────────────────────────────
# В каталоге нет отдельного поля под это — категория "coolers" объединяет
# кулеры для процессоров, жидкостное охлаждение и разные мелочи (термопасту,
# термопрокладки, радиаторы для SSD/RAM и т.п.). Раскладываем по названию.
COOLER_TYPE_CPU = "cpu"
COOLER_TYPE_LIQUID = "liquid"
COOLER_TYPE_OTHER = "other"
COOLER_TYPE_KEY = "cooler_type"
COOLER_TYPE_ORDER = [COOLER_TYPE_CPU, COOLER_TYPE_LIQUID, COOLER_TYPE_OTHER]
COOLER_TYPE_LABELS = {
    COOLER_TYPE_CPU: "Кулеры для процессоров",
    COOLER_TYPE_LIQUID: "Жидкостное охлаждение",
    COOLER_TYPE_OTHER: "Другое",
}
# Ключевые слова для жидкостного охлаждения: "СЖО" (сама аббревиатура —
# фитинги/водоблоки/жидкость/резервуары для неё) и "Система охлаждения"
# (для AIO-систем, у которых в названии сокращение не используется).
#
# ВАЖНО: сравнение регистрозависимое (contains, а не icontains). SQLite
# по умолчанию НЕ умеет приводить к одному регистру кириллицу (только
# латиницу ASCII), поэтому icontains здесь просто не находит "СЖО" в
# запросе "сжо" — а сами названия в каталоге пишутся стабильно капсом/
# заглавными, так что точный регистр надёжнее, чем "регистронезависимый"
# поиск, который на кириллице регистр всё равно не игнорирует.
_COOLER_LIQUID_KEYWORDS = ["СЖО", "Система охлаждения"]


def _cooler_cpu_q() -> Q:
    return Q(name__startswith="Кулер")


def _cooler_liquid_q() -> Q:
    q = Q()
    for kw in _COOLER_LIQUID_KEYWORDS:
        q |= Q(name__contains=kw)
    return q & ~_cooler_cpu_q()


def cooler_type_q(cooler_type: str) -> Q:
    cpu_q = _cooler_cpu_q()
    liquid_q = _cooler_liquid_q()
    if cooler_type == COOLER_TYPE_CPU:
        return cpu_q
    if cooler_type == COOLER_TYPE_LIQUID:
        return liquid_q
    if cooler_type == COOLER_TYPE_OTHER:
        return ~cpu_q & ~liquid_q
    return Q(pk__in=[])


COOLER_TYPE_Q_BY_LABEL = {
    COOLER_TYPE_LABELS[t]: cooler_type_q(t) for t in COOLER_TYPE_ORDER
}


def _int_or_none(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _normalize_search(value: str) -> str:
    # Форматирующие символы (BOM, zero-width space и т. п.) могут попасть из буфера.
    value = unicodedata.normalize("NFKC", value)
    visible = "".join(
        char
        for char in value
        if char.isspace() or unicodedata.category(char) not in {"Cf", "Cc"}
    )
    return " ".join(visible.split())


def _search_filter(qs, q: str):
    """
    Регистронезависимый поиск по названию — с учётом кириллицы.

    В SQLite (в отличие от Postgres) icontains компилируется в обычный LIKE,
    а его встроенное сравнение без учёта регистра работает только для
    ASCII-букв: "видеокарта" не находит "Видеокарта", хотя по-английски то
    же самое "geforce" находит "GeForce" без проблем. Каталог небольшой
    (пара тысяч строк на категорию), поэтому сравниваем регистр на стороне
    Python — это надёжно работает для любого языка и не требует правки
    SQLite-функций уровня соединения.
    """
    if not q:
        return qs
    q_norm = q.casefold()
    matching_ids = [
        obj_id
        for obj_id, name in qs.values_list("id", "name")
        if q_norm in _normalize_search(name).casefold()
    ]
    return qs.filter(id__in=matching_ids)


def get_category_filter_blocks(category: str, options_qs) -> list[dict]:
    """
    Описание виджетов фильтрации для конкретной категории — под неё же
    строится и левая панель фильтров. options_qs используется, чтобы
    посчитать доступные значения/диапазоны (уже с учётом поиска по названию).
    """
    blocks = []

    brands = _distinct_values(options_qs, "brand")
    if brands:
        blocks.append(
            {
                "type": "checkbox",
                "key": "brand",
                "label": "Бренд",
                "options": [(b, options_qs.filter(brand=b).count()) for b in brands],
            }
        )

    if category == Category.PROCESSORS:
        sockets = _distinct_values(options_qs, "socket")
        blocks.append(
            {
                "type": "checkbox",
                "key": "socket",
                "label": "Сокет",
                "options": [(s, options_qs.filter(socket=s).count()) for s in sockets],
            }
        )
        cores_bounds = options_qs.aggregate(mn=Min("cpu_cores"), mx=Max("cpu_cores"))
        blocks.append(
            {
                "type": "range",
                "key": "cores",
                "label": "Количество ядер",
                "min": cores_bounds["mn"] or 0,
                "max": cores_bounds["mx"] or 0,
                "unit": "",
            }
        )
        freq_bounds = options_qs.aggregate(
            mn=Min("cpu_boost_clock_mhz"), mx=Max("cpu_boost_clock_mhz")
        )
        blocks.append(
            {
                "type": "range",
                "key": "freq",
                "label": "Макс. частота, МГц",
                "min": freq_bounds["mn"] or 0,
                "max": freq_bounds["mx"] or 0,
                "unit": "МГц",
            }
        )

    elif category == Category.MOTHERBOARDS:
        sockets = _distinct_values(options_qs, "socket")
        blocks.append(
            {
                "type": "checkbox",
                "key": "socket",
                "label": "Сокет",
                "options": [(s, options_qs.filter(socket=s).count()) for s in sockets],
            }
        )
        ram_types = _distinct_values(options_qs, "ram_type")
        blocks.append(
            {
                "type": "checkbox",
                "key": "ram_type",
                "label": "Тип памяти",
                "options": [
                    (s, options_qs.filter(ram_type=s).count()) for s in ram_types
                ],
            }
        )

    elif category == Category.VIDEO_CARDS:
        vram_values = sorted(
            {v for v in options_qs.values_list("gpu_vram_gb", flat=True) if v}
        )
        blocks.append(
            {
                "type": "checkbox",
                "key": "vram",
                "label": "Видеопамять, ГБ",
                "options": [
                    (v, options_qs.filter(gpu_vram_gb=v).count()) for v in vram_values
                ],
            }
        )
        bus_bounds = options_qs.aggregate(
            mn=Min("gpu_bus_width_bit"), mx=Max("gpu_bus_width_bit")
        )
        blocks.append(
            {
                "type": "range",
                "key": "bus",
                "label": "Шина памяти, бит",
                "min": bus_bounds["mn"] or 0,
                "max": bus_bounds["mx"] or 0,
                "unit": "бит",
            }
        )

    elif category == Category.RAM:
        ram_types = _distinct_values(options_qs, "ram_type")
        blocks.append(
            {
                "type": "checkbox",
                "key": "ram_type",
                "label": "Тип памяти",
                "options": [
                    (s, options_qs.filter(ram_type=s).count()) for s in ram_types
                ],
            }
        )

    elif category == Category.PSU:
        watt_bounds = options_qs.aggregate(mn=Min("psu_wattage"), mx=Max("psu_wattage"))
        blocks.append(
            {
                "type": "range",
                "key": "watt",
                "label": "Мощность, Вт",
                "min": watt_bounds["mn"] or 0,
                "max": watt_bounds["mx"] or 0,
                "unit": "Вт",
            }
        )

    elif category == Category.COOLERS:
        blocks.append(
            {
                "type": "checkbox",
                "key": COOLER_TYPE_KEY,
                "label": "Тип охлаждения",
                "options": [
                    (COOLER_TYPE_LABELS[t], options_qs.filter(cooler_type_q(t)).count())
                    for t in COOLER_TYPE_ORDER
                ],
            }
        )

    return blocks


FILTER_FIELD_MAP = {
    "cores": "cpu_cores",
    "freq": "cpu_boost_clock_mhz",
    "bus": "gpu_bus_width_bit",
    "watt": "psu_wattage",
    "price": "price",
}
FILTER_CHECKBOX_MAP = {
    "socket": "socket",
    "ram_type": "ram_type",
    "vram": "gpu_vram_gb",
    "brand": "brand",
}


def _apply_filters(qs, params):
    """
    Применяет фильтры по характеристикам, переданные в
    query-параметрах запроса. Возвращает (qs, applied) — applied нужен
    шаблону, чтобы подсветить активные значения и показать кнопку сброса.
    """
    applied = {}

    for key, field in FILTER_CHECKBOX_MAP.items():
        values = [v for v in params.getlist(key) if v != ""]
        if values:
            qs = qs.filter(**{f"{field}__in": values})
            applied[key] = set(values)

    # "Тип охлаждения" — не настоящее поле модели, а группировка по названию
    # (см. COOLER_TYPE_Q_BY_LABEL), поэтому фильтруется через Q, а не __in.
    cooler_type_values = [v for v in params.getlist(COOLER_TYPE_KEY) if v != ""]
    if cooler_type_values:
        combined_q = Q()
        for label in cooler_type_values:
            combined_q |= COOLER_TYPE_Q_BY_LABEL.get(label, Q(pk__in=[]))
        qs = qs.filter(combined_q)
        applied[COOLER_TYPE_KEY] = set(cooler_type_values)

    for key, field in FILTER_FIELD_MAP.items():
        mn = _int_or_none(params.get(f"{key}_min"))
        mx = _int_or_none(params.get(f"{key}_max"))
        if mn is not None:
            qs = qs.filter(**{f"{field}__gte": mn})
            applied[f"{key}_min"] = mn
        if mx is not None:
            qs = qs.filter(**{f"{field}__lte": mx})
            applied[f"{key}_max"] = mx

    return qs, applied


def _get_build(request) -> dict:
    """Текущая сборка из сессии: {category_slug: component_id}."""
    return request.session.get("build", {})


def _get_selected_components(request) -> dict:
    """То же самое, но со свежими объектами Component из БД."""
    build = _get_build(request)
    if not build:
        return {}
    ids = list(build.values())
    components = Component.objects.in_bulk(ids)
    return {
        category: components[comp_id]
        for category, comp_id in build.items()
        if comp_id in components
    }


def _build_context(request) -> dict:
    """Контекст для сайдбара "Ваша сборка" — используется и на главной, и в HTMX-ответах."""
    selected = _get_selected_components(request)

    slots = []
    for slug, label in SLOTS:
        slots.append(
            {
                "slug": slug,
                "label": label,
                "component": selected.get(slug),
            }
        )

    total_price = sum((c.price for c in selected.values()), start=0)
    selected_count = len(selected)

    pairing = None
    if selected.get(Category.PROCESSORS) and selected.get(Category.VIDEO_CARDS):
        pairing = services.pairing_indicator(
            selected[Category.PROCESSORS], selected[Category.VIDEO_CARDS]
        )

    psu_check = None
    psu_load_percent = 0
    total_tdp_no_psu = sum(
        c.tdp_watts for k, c in selected.items() if k != Category.PSU
    )
    if selected.get(Category.PSU):
        other_components = [c for k, c in selected.items() if k != Category.PSU]
        psu_check = services.check_psu(selected[Category.PSU], other_components)
        if psu_check.psu_wattage:
            psu_load_percent = min(
                100, round(psu_check.total_tdp / psu_check.psu_wattage * 100)
            )

    return {
        "slots": slots,
        "total_price": total_price,
        "selected_count": selected_count,
        "total_slots": len(SLOTS),
        "pairing": pairing,
        "psu_check": psu_check,
        "psu_load_percent": psu_load_percent,
        "total_tdp_no_psu": total_tdp_no_psu,
    }


def _compatible_ids_for(category: str, selected: dict):
    """
    Множество id совместимых товаров категории с учётом уже выбранных
    компонентов — или None, если для категории нет проверяемого ограничения
    (или пока нечего проверять, ничего не выбрано).
    """
    if category == Category.MOTHERBOARDS and selected.get(Category.PROCESSORS):
        return set(
            services.compatible_motherboards(selected[Category.PROCESSORS]).values_list(
                "id", flat=True
            )
        )
    if category == Category.PROCESSORS and selected.get(Category.MOTHERBOARDS):
        return set(
            services.compatible_processors(selected[Category.MOTHERBOARDS]).values_list(
                "id", flat=True
            )
        )
    if category == Category.RAM and selected.get(Category.MOTHERBOARDS):
        return set(
            services.compatible_ram(selected[Category.MOTHERBOARDS]).values_list(
                "id", flat=True
            )
        )
    if category == Category.PSU:
        other_tdp = sum(c.tdp_watts for k, c in selected.items() if k != Category.PSU)
        if other_tdp > 0:
            required_watts = other_tdp * (1 + PSU_SAFETY_MARGIN)
            return set(
                Component.objects.category(category)
                .in_stock()
                .filter(psu_wattage__gte=required_watts)
                .values_list("id", flat=True)
            )
    return None


def feed_context(
    request, category: str, filter_mode: str = None, page_number: int = 1
) -> dict:
    """Строит контекст ленты товаров категории — переиспользуется и главной страницей, и HTMX-view."""
    if category not in SLOT_SLUGS:
        raise Http404("Неизвестная категория")

    selected = _get_selected_components(request)
    base_qs = Component.objects.category(category).in_stock()

    # Поиск по названию учитывается при подсчёте вариантов фильтров (facet-counts),
    # остальные фильтры по характеристикам — нет, чтобы не прятать возможность
    # расширить выборку, сняв соседний чекбокс.
    search_q = _normalize_search(request.GET.get("q", ""))
    options_qs = _search_filter(base_qs, search_q)
    filter_blocks = get_category_filter_blocks(category, options_qs)

    qs, applied_filters = _apply_filters(options_qs, request.GET)
    if search_q:
        applied_filters["q"] = search_q

    sort = request.GET.get("sort") or DEFAULT_SORT
    if sort not in SORT_OPTIONS:
        sort = DEFAULT_SORT
    qs = qs.order_by(SORT_OPTIONS[sort])

    compatible_ids = _compatible_ids_for(category, selected)

    total_count = qs.count()
    if compatible_ids is not None:
        compatible_count = qs.filter(id__in=compatible_ids).count()
        incompatible_count = total_count - compatible_count
    else:
        compatible_count = total_count
        incompatible_count = 0

    # Если фильтр не передан явно — сами выбираем разумный вариант по умолчанию:
    # если есть ограничение и хоть что-то совместимо, сразу показываем совместимые.
    if filter_mode is None:
        if compatible_ids is not None and compatible_count > 0:
            filter_mode = "compatible"
        else:
            filter_mode = "all"

    if compatible_ids is not None:
        if filter_mode == "compatible":
            qs = qs.filter(id__in=compatible_ids)
        elif filter_mode == "incompatible":
            qs = qs.exclude(id__in=compatible_ids)

    paginator = Paginator(qs, PAGE_SIZE)
    page_obj = paginator.get_page(page_number)

    num_pages = paginator.num_pages
    page_window = list(range(1, min(PAGE_WINDOW_SIZE, num_pages) + 1))
    show_page_jump = num_pages > PAGE_WINDOW_SIZE

    selected_component = selected.get(category)

    # Разметим чекбоксы для checked-состояния строковыми значениями.
    for block in filter_blocks:
        if block["type"] == "checkbox":
            selected_values = applied_filters.get(block["key"]) or set()
            block["selected"] = {str(v) for v in selected_values}
        elif block["type"] == "range":
            block["min_selected"] = applied_filters.get(f"{block['key']}_min", "")
            block["max_selected"] = applied_filters.get(f"{block['key']}_max", "")

    return {
        "category": category,
        "category_label": SLOT_LABELS.get(category, category),
        "page_obj": page_obj,
        "num_pages": num_pages,
        "page_window": page_window,
        "show_page_jump": show_page_jump,
        "filter_mode": filter_mode,
        "compatible_ids": compatible_ids,
        "has_constraint": compatible_ids is not None,
        "total_count": total_count,
        "compatible_count": compatible_count,
        "incompatible_count": incompatible_count,
        "incompatible_label": INCOMPATIBLE_LABELS.get(category, "не подходит"),
        "selected_id": selected_component.id if selected_component else None,
        "is_continuation": page_number > 1,
        "filter_blocks": filter_blocks,
        "applied_filters": applied_filters,
        "has_active_filters": bool(applied_filters),
        "search_q": search_q,
        "preserve_search": "q" in request.GET,
        "sort": sort,
        "sort_asc": SORT_PRICE_ASC,
        "sort_desc": SORT_PRICE_DESC,
    }


def component_feed(request, category: str):
    filter_mode = request.GET.get("filter") or None
    try:
        page_number = int(request.GET.get("page", 1))
    except ValueError:
        page_number = 1

    context = feed_context(request, category, filter_mode, page_number)
    return render(request, "catalog/_feed.html", context)


@require_POST
def select_component(request, category: str, pk: int):
    if category not in SLOT_SLUGS:
        raise Http404("Неизвестная категория")

    build = _get_build(request)
    if build.get(category) == pk:
        build.pop(category, None)
    else:
        build[category] = pk
    request.session["build"] = build
    request.session.modified = True

    response = render(request, "catalog/_build_summary.html", _build_context(request))
    response["HX-Trigger"] = "buildChanged"
    return response


@require_POST
def clear_build(request):
    request.session["build"] = {}
    request.session.modified = True

    response = render(request, "catalog/_build_summary.html", _build_context(request))
    response["HX-Trigger"] = "buildChanged"
    return response
