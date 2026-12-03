"""
URL configuration for mediata project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.2/topics/http/urls/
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
from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import path, include, re_path
from tickets.downloads import arquivo_privado

urlpatterns = [
    re_path(r'^media/(?P<path>(?:nfe|comprovantes|anexos|recebimentos)/.+)$', arquivo_privado, name='arquivo-privado'),
    path('admin/', admin.site.urls),
    path("accounts/", include("django.contrib.auth.urls")),
    path('', include('core.urls')),
    path('usuarios/', include('usuarios.urls')),
    path('tickets/', include('tickets.urls')),
    path('insumos/', include('insumos.urls')),
    path('clientes/', include('clientes.urls')),
    path('colaborador/', include('colaborador.urls')),
    path('relatorios/', include('relatorios.urls')),
    path('financeiro/', include('financeiro.urls')),
    path('whatsapp/', include('whatsapp.urls')),
    path('cronograma/', include('cronograma.urls')),
]

if settings.DEBUG:
    urlpatterns += static(
        settings.MEDIA_URL,
        document_root=settings.MEDIA_ROOT
    )

