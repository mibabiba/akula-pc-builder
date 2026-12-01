from django.contrib import messages
from django.contrib.auth import authenticate, login, logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from apps.builds.models import SavedBuild


def _safe_next(request, default_name):
    """Не даём открытому редиректу увести на чужой домен."""
    next_url = request.POST.get("next") or request.GET.get("next")
    if next_url and next_url.startswith("/"):
        return next_url
    from django.urls import reverse

    return reverse(default_name)


def register_view(request):
    if request.user.is_authenticated:
        return redirect("accounts:profile")

    errors = []
    username = ""
    email = ""

    if request.method == "POST":
        username = request.POST.get("username", "").strip()
        email = request.POST.get("email", "").strip()
        password = request.POST.get("password", "")
        password2 = request.POST.get("password2", "")

        if not username:
            errors.append("Введите имя пользователя.")
        elif User.objects.filter(username__iexact=username).exists():
            errors.append("Это имя пользователя уже занято.")

        if password != password2:
            errors.append("Пароли не совпадают.")
        else:
            try:
                validate_password(password)
            except ValidationError as e:
                errors.extend(e.messages)

        if not errors:
            user = User.objects.create_user(username=username, email=email, password=password)
            login(request, user)
            messages.success(request, "Добро пожаловать! Аккаунт создан.")
            return redirect(_safe_next(request, "accounts:profile"))

    return render(
        request,
        "accounts/register.html",
        {"errors": errors, "username": username, "email": email},
    )


def login_view(request):
    if request.user.is_authenticated:
        return redirect("accounts:profile")

    error = None
    username = ""

    if request.method == "POST":
        username = request.POST.get("username", "").strip()
        password = request.POST.get("password", "")
        user = authenticate(request, username=username, password=password)
        if user is not None:
            login(request, user)
            return redirect(_safe_next(request, "accounts:profile"))
        error = "Неверное имя пользователя или пароль."

    return render(
        request,
        "accounts/login.html",
        {"error": error, "username": username, "next": request.GET.get("next", "")},
    )


@require_POST
def logout_view(request):
    logout(request)
    messages.info(request, "Вы вышли из аккаунта.")
    return redirect("core:home")


@login_required
def profile_view(request):
    builds = (
        SavedBuild.objects.filter(user=request.user)
        .select_related("configuration")
        .prefetch_related("configuration__items__component")
    )
    return render(request, "accounts/profile.html", {"builds": builds})


@require_POST
@login_required
def update_profile(request):
    new_username = request.POST.get("newUserName", "").strip()
    new_password = request.POST.get("newPassword", "")
    user = request.user
    update_message = None
    errors = []

    if new_username and new_username != user.username:
        if User.objects.filter(username__iexact=new_username).exclude(pk=user.pk).exists():
            errors.append("Это имя пользователя уже занято.")
        else:
            user.username = new_username

    if new_password:
        try:
            validate_password(new_password, user=user)
            user.set_password(new_password)
        except ValidationError as e:
            errors.extend(e.messages)

    if errors:
        for e in errors:
            messages.error(request, e)
    else:
        user.save()
        if new_password:
            update_session_auth_hash(request, user)
        messages.success(request, "Профиль обновлён.")

    return redirect("accounts:profile")
