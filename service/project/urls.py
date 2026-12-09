"""
URL configuration for project project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/4.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""

from django.contrib import admin
from django.urls import path, include
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView
from rest_framework_simplejwt.views import TokenRefreshView
from project.views import test_sentry
from project import settings

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api-auth/", include("rest_framework.urls")),
    path("", include("game.urls")),
    path("", include("member.urls")),
    path("", include("channel.urls")),
    path("", include("order.urls")),
    path("", include("phase.urls")),
    path("", include("version.urls")),
    path("", include("update.urls")),
    path("", include("user_profile.urls")),
    path("", include("login.urls")),
    path("", include("variant.urls")),
    path("", include("health.urls")),
    path("", include("draw_proposal.urls")),
    path("", include("report.urls")),
    path("", include("rating.urls")),
    path("", include("blog.urls")),
    path("", include("bot.urls")),
    path("", include("rating.urls")),
    path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
    path(
        "api/docs/",
        SpectacularSwaggerView.as_view(url_name="schema"),
        name="swagger-ui",
    ),
    path("api/token/refresh/", TokenRefreshView.as_view(), name="token-refresh"),
]

if settings._FIREBASE_PROJECT_ID:
    from notification.views import NotificationDeviceViewSet

    urlpatterns += [
        path(
            "devices/",
            NotificationDeviceViewSet.as_view(
                {"get": "list", "post": "create", "put": "update"}
            ),
            name="devices",
        ),
    ]

# Only enable in development
if settings.DEBUG:
    urlpatterns += [
        path("api/test-sentry/", test_sentry, name="test-sentry"),
    ]
