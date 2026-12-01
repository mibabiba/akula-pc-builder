from django.contrib import admin
from django.utils.html import format_html

from apps.catalog.models import Component


@admin.register(Component)
class ComponentAdmin(admin.ModelAdmin):
    list_display = (
        "thumb",
        "name",
        "category",
        "price",
        "in_stock",
        "socket",
        "ram_type",
        "product_code",
    )
    list_display_links = ("thumb", "name")
    list_filter = ("category", "in_stock", "socket", "ram_type")
    search_fields = ("name", "product_code")
    list_editable = ("price", "in_stock")
    list_per_page = 50
    readonly_fields = ("created_at", "updated_at", "image_preview")
    fieldsets = (
        (None, {"fields": ("category", "category_name", "name", "product_code", "in_stock")}),
        ("Цена и картинка", {"fields": ("price", "image", "image_preview")}),
        (
            "Совместимость",
            {"fields": ("socket", "ram_type", "tdp_watts", "psu_wattage", "recommended_psu_watts")},
        ),
        ("Характеристики", {"fields": ("specs",)}),
        ("Служебное", {"fields": ("created_at", "updated_at")}),
    )

    @admin.display(description="Фото")
    def thumb(self, obj: Component):
        if obj.image:
            return format_html('<img src="{}" style="height:40px;border-radius:4px;">', obj.image.url)
        return "—"

    @admin.display(description="Превью")
    def image_preview(self, obj: Component):
        if obj.image:
            return format_html('<img src="{}" style="max-height:200px;border-radius:6px;">', obj.image.url)
        return "нет изображения"
