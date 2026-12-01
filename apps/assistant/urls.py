from django.urls import path

from . import views

app_name = 'assistant'

urlpatterns = [
    path('', views.chat_view, name='chat'),
    path('send/', views.send_message, name='send'),
    path('session/<int:pk>/', views.load_session, name='session'),
    path('session/<int:pk>/delete/', views.delete_session, name='delete_session'),
]
