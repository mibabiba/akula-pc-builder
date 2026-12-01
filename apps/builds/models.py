import hashlib
import uuid
from decimal import Decimal

from django.conf import settings
from django.db import models

from apps.catalog.models import Category, Component


def generate_share_slug() -> str:
    """Короткий непредсказуемый идентификатор для ссылки вида /b/<slug>/."""
    return uuid.uuid4().hex[:10]


def _content_hash(component_ids: list[int]) -> str:
    canonical = ",".join(str(i) for i in sorted(component_ids))
    return hashlib.sha256(canonical.encode()).hexdigest()


class BuildConfiguration(models.Model):
    """
    Канонический набор комплектующих. Если два пользователя (или один
    дважды) выбрали абсолютно одинаковый состав — они получат одну и ту же
    BuildConfiguration, но каждый может завести под неё свою SavedBuild с
    собственным названием. Дублирования состава в БД не происходит.
    """

    content_hash = models.CharField(max_length=64, unique=True, editable=False, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Конфигурация сборки"
        verbose_name_plural = "Конфигурации сборок"

    def __str__(self) -> str:
        return f"Конфигурация #{self.pk}"

    @property
    def total_price(self) -> Decimal:
        return sum(
            (i.component.price for i in self.items.select_related("component")), Decimal("0")
        )

    @property
    def total_tdp(self) -> int:
        return sum(i.component.tdp_watts for i in self.items.select_related("component"))

    @classmethod
    def get_or_create_from_components(cls, components: list[Component]) -> "BuildConfiguration":
        """Ищет конфигурацию с таким же составом либо создаёт новую."""
        content_hash = _content_hash([c.pk for c in components])
        existing = cls.objects.filter(content_hash=content_hash).first()
        if existing:
            return existing

        config = cls.objects.create(content_hash=content_hash)
        ConfigurationItem.objects.bulk_create(
            [
                ConfigurationItem(configuration=config, component=c, category=c.category)
                for c in components
            ]
        )
        return config


class ConfigurationItem(models.Model):
    configuration = models.ForeignKey(
        BuildConfiguration, on_delete=models.CASCADE, related_name="items"
    )
    component = models.ForeignKey(Component, on_delete=models.CASCADE, related_name="+")
    category = models.CharField(max_length=32, choices=Category.choices)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["configuration", "category"], name="one_component_per_slot_in_config"
            )
        ]
        verbose_name = "Компонент конфигурации"
        verbose_name_plural = "Компоненты конфигурации"

    def __str__(self) -> str:
        return f"{self.category}: {self.component.name}"


class SavedBuild(models.Model):
    """
    Именованная сборка в профиле пользователя. Требует регистрации —
    анонимные пользователи могут собирать конфигурацию, но не сохранять её.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="saved_builds"
    )
    configuration = models.ForeignKey(
        BuildConfiguration, on_delete=models.PROTECT, related_name="saved_builds"
    )
    name = models.CharField(max_length=100, default="Моя сборка")
    share_slug = models.SlugField(
        max_length=20, unique=True, default=generate_share_slug, editable=False
    )
    is_public = models.BooleanField(
        default=True, help_text="Доступна ли сборка любому по прямой ссылке."
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]
        indexes = [models.Index(fields=["user"]), models.Index(fields=["share_slug"])]
        verbose_name = "Сохранённая сборка"
        verbose_name_plural = "Сохранённые сборки"

    def __str__(self) -> str:
        return f"{self.name} ({self.share_slug})"

    @property
    def total_price(self) -> Decimal:
        return self.configuration.total_price

    @property
    def total_tdp(self) -> int:
        return self.configuration.total_tdp
