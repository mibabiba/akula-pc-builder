from django.urls import path

from . import views

app_name = 'catalog'

urlpatterns = [
    path('feed/<slug:category>/', views.component_feed, name='feed'),
    path('select/<slug:category>/<int:pk>/', views.select_component, name='select'),
    path('clear/', views.clear_build, name='clear'),
]
