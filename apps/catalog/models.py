import re
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.core.validators import MinValueValidator
from django.db import models


class Category(models.TextChoices):
    """Слаги совпадают с полем "category" в catalog_detailed.json."""

    PROCESSORS = "processors", "Процессоры"
    MOTHERBOARDS = "motherboards", "Материнские платы"
    VIDEO_CARDS = "video_cards", "Видеокарты"
    RAM = "ram", "Оперативная память"
    SSD = "ssd", "Накопители SSD"
    HDD = "hdd", "Накопители HDD"
    PSU = "psu", "Блоки питания"
    CASES = "cases", "Корпуса"
    COOLERS = "coolers", "Охлаждение"


# Картинки товаров сохраняются прямо в static/, а не в media/ — так их можно
# отдавать через {% static %} и они уходят в STATIC_ROOT при collectstatic.
component_image_storage = FileSystemStorage(
    location=Path(settings.BASE_DIR) / "static",
    base_url="/" + settings.STATIC_URL.lstrip("/"),
)


def component_image_upload_to(instance: "Component", filename: str) -> str:
    """static/<category>/<product_code>.webp — по одной папке на категорию."""
    return f"{instance.category}/{filename}"


class ComponentQuerySet(models.QuerySet):
    def in_stock(self):
        """Возвращает товары, которые есть в наличии."""
        return self.filter(in_stock=True)

    def category(self, slug: str):
        """Фильтрация по слагу категории."""
        return self.filter(category=slug)

    def compatible_socket(self, socket: str):
        """Компоненты без сокета (RAM, SSD и т.д.) не фильтруются по нему."""
        return self.filter(
            models.Q(socket="")
            | models.Q(socket__isnull=True)
            | models.Q(socket=socket)
        )


class Component(models.Model):
    """Комплектующее в каталоге, заполняется командой import_dns_catalog."""

    # ── данные "как из магазина" ───────────────────────────────────────
    category = models.CharField(
        max_length=32, choices=Category.choices, db_index=True, verbose_name="Категория"
    )
    category_name = models.CharField(
        max_length=100, blank=True, verbose_name="Категория (текст)"
    )
    name = models.CharField(max_length=300, db_index=True, verbose_name="Название")
    brand = models.CharField(
        max_length=100,
        blank=True,
        db_index=True,
        verbose_name="Бренд",
        help_text='Извлекается из характеристики "Модель" при импорте.',
    )
    product_code = models.CharField(
        max_length=64, unique=True, db_index=True, verbose_name="Код товара"
    )
    price = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0"))],
        verbose_name="Цена",
    )
    image = models.ImageField(
        storage=component_image_storage,
        upload_to=component_image_upload_to,
        blank=True,
        null=True,
        verbose_name="Изображение (static/<category>/<код>.webp)",
    )
    specs = models.JSONField(
        default=dict,
        blank=True,
        verbose_name="Характеристики (сырые)",
        help_text='Весь словарь "Характеристики" из JSON — можно выводить как есть на странице товара.',
    )

    # ── нормализованные поля для проверки совместимости сборки ─────────
    socket = models.CharField(
        max_length=100, blank=True, db_index=True, verbose_name="Сокет"
    )
    ram_type = models.CharField(
        max_length=20, blank=True, db_index=True, verbose_name="Тип памяти"
    )
    tdp_watts = models.PositiveIntegerField(default=0, verbose_name="TDP, Вт")
    psu_wattage = models.PositiveIntegerField(default=0, verbose_name="Мощность БП, Вт")
    recommended_psu_watts = models.PositiveIntegerField(
        default=0, verbose_name="Рекомендуемый БП, Вт"
    )

    # ── поля для эвристического индекса производительности (индикатор КПД CPU/GPU) ──
    # Это НЕ реальные бенчмарк-баллы (PassMark/3DMark), а прокси-метрика,
    # собранная из паспортных характеристик DNS. Используется только для
    # относительного ранжирования компонентов друг с другом внутри каталога.
    cpu_cores = models.PositiveIntegerField(default=0, verbose_name="Ядер CPU (всего)")
    cpu_boost_clock_mhz = models.PositiveIntegerField(
        default=0, verbose_name="Макс. частота CPU, МГц"
    )
    gpu_vram_gb = models.PositiveIntegerField(default=0, verbose_name="Видеопамять, ГБ")
    gpu_bus_width_bit = models.PositiveIntegerField(
        default=0, verbose_name="Шина памяти, бит"
    )
    gpu_core_clock_mhz = models.PositiveIntegerField(
        default=0, verbose_name="Макс. частота видеочипа, МГц"
    )

    in_stock = models.BooleanField(default=True, verbose_name="В наличии")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = ComponentQuerySet.as_manager()

    class Meta:
        ordering = ["price"]
        indexes = [
            models.Index(fields=["category", "price"]),
            models.Index(fields=["category", "socket"]),
            models.Index(fields=["category", "brand"]),
        ]
        verbose_name = "Комплектующее"
        verbose_name_plural = "Комплектующие"

    def __str__(self) -> str:
        return f"{self.name} ({self.get_category_display()})"

    def get_spec(self, key: str, default=None):
        """Достать значение прямо из сырого словаря "Характеристики"."""
        return self.specs.get(key, default)

    def raw_perf_index(self) -> float:
        """
        Эвристический "сырой" индекс производительности — только для
        относительного сравнения компонентов внутри своей категории
        (не абсолютное значение, не бенчмарк-балл).
        """
        if self.category == Category.PROCESSORS:
            if not self.cpu_cores or not self.cpu_boost_clock_mhz:
                return 0.0
            efficient = re.match(
                r"\s*(\d+)\s*[xх×]", str(self.get_spec("Энергоэффективные ядра") or "")
            )
            efficient_cores = min(self.cpu_cores, int(efficient[1])) if efficient else 0
            # Число ядер не масштабирует производительность линейно;
            # малые ядра не приравниваем к производительным.
            effective_cores = self.cpu_cores - 0.5 * efficient_cores
            return effective_cores**0.75 * self.cpu_boost_clock_mhz
        if self.category == Category.VIDEO_CARDS:
            return (
                float(self.gpu_vram_gb)
                * float(self.gpu_bus_width_bit)
                * float(self.gpu_core_clock_mhz)
            )
        return 0.0
