from django import template

from apps.assistant.services import LABEL_BY_CATEGORY

register = template.Library()


@register.filter
def category_label(slug):
    return LABEL_BY_CATEGORY.get(slug, slug)
