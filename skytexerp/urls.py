# skytex_erp/urls.py

from django.contrib import admin
from django.urls import path, include
from django.contrib.auth import views as auth_views
from django.conf import settings
from django.conf.urls.static import static

urlpatterns = [
    path('admin/', admin.site.urls),
    path('', include('apps.dashboard.urls')),  # Dashboard as home
    path('hr/', include('apps.hr.urls')),
    path('accounts/', include('apps.accounts.urls')),
    path('commercial/', include('apps.commercial.urls')),
    path('merchandising/', include('apps.merchandising.urls')),
    path('inventory/', include('apps.inventory.urls')),
    path('login/', auth_views.LoginView.as_view(template_name='base/login.html'), name='login'),
    path('logout/', auth_views.LogoutView.as_view(), name='logout'),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
    urlpatterns += static(settings.STATIC_URL, document_root=settings.STATIC_ROOT)