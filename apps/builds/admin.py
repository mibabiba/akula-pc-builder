from django.contrib import admin

from apps.builds.models import BuildConfiguration, ConfigurationItem, SavedBuild


class ConfigurationItemInline(admin.TabularInline):
    model = ConfigurationItem
    extra = 0
    autocomplete_fields = ["component"]


@admin.register(BuildConfiguration)
class BuildConfigurationAdmin(admin.ModelAdmin):
    list_display = ("id", "content_hash", "created_at")
    search_fields = ("content_hash", "id")
    inlines = [ConfigurationItemInline]
    readonly_fields = ("content_hash", "created_at")


@admin.register(SavedBuild)
class SavedBuildAdmin(admin.ModelAdmin):
    list_display = ("name", "user", "share_slug", "is_public", "updated_at")
    list_filter = ("is_public",)
    search_fields = ("name", "share_slug", "user__username")
    readonly_fields = ("share_slug", "created_at", "updated_at")
    autocomplete_fields = ["configuration"]
