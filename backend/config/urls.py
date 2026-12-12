"""
URL configuration for config project.
"""
from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path(
        "api/portal/",
        include(("core.portal_urls", "portal"), namespace="portal"),
    ),
    path("api/", include(("core.urls", "core"), namespace="api")),
    # Keep old unprefixed URLs available without duplicating API routes.
    path("", include(("core.urls", "core"), namespace="legacy")),
]

urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
