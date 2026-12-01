from django.shortcuts import render

from apps.catalog.views import SLOTS, _build_context, feed_context
from apps.catalog.models import Category

FAQ_ITEMS = [
    (
        "Как работает конфигуратор?",
        "Выбирайте по одному компоненту в каждой категории — процессор, материнская плата, "
        "видеокарта и так далее. Несовместимые с уже выбранными деталями товары отмечаются "
        "автоматически, а панель «Ваша сборка» справа считает итоговую цену и нагрузку на "
        "блок питания в реальном времени.",
    ),
    (
        "Что делает AI Ассистент?",
        "Опишите словами, какой компьютер вам нужен — например, «игровой ПК до 150 000 ₽» — "
        "и нейросеть подберёт совместимую сборку из товаров, которые реально есть в каталоге. "
        "Итоговый состав можно перенести в конфигуратор одним нажатием или сохранить в профиль.",
    ),
    (
        "Нужна ли регистрация?",
        "Собирать конфигурацию и смотреть каталог можно без регистрации. Аккаунт нужен только "
        "для двух вещей: сохранения сборок в профиле и доступа к AI Ассистенту.",
    ),
    (
        "Как сохранить сборку?",
        "В панели «Ваша сборка» нажмите «Сохранить сборку» — если вы не авторизованы, сначала "
        "потребуется войти или зарегистрироваться. Сохранённые сборки хранятся в разделе "
        "«Профиль» вместе с датой создания и итоговой ценой.",
    ),
    (
        "Насколько точны цены и наличие?",
        "Цены и статус «в наличии» ориентировочные и могут отличаться от актуальных на момент "
        "покупки — сверяйте их перед оформлением заказа.",
    ),
]


def faq(request):
    return render(request, "core/faq.html", {"faq_items": FAQ_ITEMS})


def home(request):
    initial_category = request.GET.get("category", Category.PROCESSORS)
    if initial_category not in {slug for slug, _ in SLOTS}:
        initial_category = Category.PROCESSORS

    context = {
        "tabs": SLOTS,
        "active_category": initial_category,
    }
    context.update(feed_context(request, initial_category))
    context.update(_build_context(request))
    return render(request, "core/home.html", context)
