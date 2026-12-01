from django.urls import include
from django.contrib import admin
from django.urls import path

urlpatterns = [
    path('admin/', admin.site.urls),
    path('catalog/', include('apps.catalog.urls')),
    path('builds/', include('apps.builds.urls')),
    path('accounts/', include('apps.accounts.urls')),
    path('assistant/', include('apps.assistant.urls')),
    path('', include('apps.core.urls')),
]
