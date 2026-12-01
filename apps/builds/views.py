from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from apps.catalog.models import Component
from apps.catalog.views import SLOT_SLUGS, _build_context

from .models import BuildConfiguration, SavedBuild


def _default_build_name(components) -> str:
    cpu = next((c for c in components if c.category == "processors"), None)
    gpu = next((c for c in components if c.category == "video_cards"), None)
    parts = [p.name.split()[0:3] and " ".join(p.name.split()[:3]) for p in [cpu, gpu] if p]
    if parts:
        return " + ".join(parts)
    return "Моя сборка"


@require_POST
@login_required
def save_from_configurator(request):
    """Сохраняет в профиль текущую сборку, собранную в конфигураторе (хранится в сессии)."""
    build = request.session.get("build", {})
    ids = [pk for cat, pk in build.items() if cat in SLOT_SLUGS]

    if not ids:
        messages.error(request, "В сборке нет ни одного компонента — нечего сохранять.")
        return redirect("core:home")

    components = list(Component.objects.filter(id__in=ids))
    configuration = BuildConfiguration.get_or_create_from_components(components)
    name = request.POST.get("name") or _default_build_name(components)

    SavedBuild.objects.create(user=request.user, configuration=configuration, name=name)
    messages.success(request, "Сборка сохранена в профиле.")

    is_htmx = request.headers.get("HX-Request") == "true"
    if is_htmx:
        response = render(request, "catalog/_build_summary.html", _build_context(request))
        response["HX-Trigger"] = "buildSaved"
        return response
    return redirect("accounts:profile")


@require_POST
@login_required
def save_from_ai(request):
    """Сохраняет в профиль сборку, предложенную AI Ассистентом (id компонентов формой)."""
    ids = request.POST.getlist("component_id")
    name = request.POST.get("name") or "AI Сборка"

    components = list(Component.objects.filter(id__in=ids))
    if not components:
        return render(request, "assistant/_toast.html", {"ok": False, "text": "Не удалось сохранить сборку."})

    configuration = BuildConfiguration.get_or_create_from_components(components)
    SavedBuild.objects.create(user=request.user, configuration=configuration, name=name[:100])

    return render(request, "assistant/_toast.html", {"ok": True, "text": "Сборка сохранена в профиле."})


@require_POST
@login_required
def apply_ai_build_to_configurator(request):
    """Переносит предложенную AI сборку в конфигуратор (кладёт id-шники в сессию)."""
    ids = request.POST.getlist("component_id")
    components = Component.objects.filter(id__in=ids)

    new_build = {c.category: c.id for c in components if c.category in SLOT_SLUGS}
    request.session["build"] = new_build
    request.session.modified = True

    messages.success(request, "Сборка от AI Ассистента перенесена в конфигуратор.")
    return redirect("core:home")


@require_POST
@login_required
def delete_build(request, pk):
    saved = get_object_or_404(SavedBuild, pk=pk, user=request.user)
    saved.delete()
    messages.success(request, "Сборка удалена.")
    return redirect("accounts:profile")
