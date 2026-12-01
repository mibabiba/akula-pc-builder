from django.urls import path

from . import views

app_name = 'builds'

urlpatterns = [
    path('save/', views.save_from_configurator, name='save'),
    path('save-ai/', views.save_from_ai, name='save_ai'),
    path('apply-ai/', views.apply_ai_build_to_configurator, name='apply_ai'),
    path('<int:pk>/delete/', views.delete_build, name='delete'),
]
