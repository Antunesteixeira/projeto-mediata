from django.urls import path

from . import views

app_name = 'cronograma'

urlpatterns = [
    path('', views.index, name='index'),
    path('ticket/<uuid:key>/', views.ticket, name='ticket'),
    path('ticket/<uuid:key>/configurar/', views.configurar, name='configurar'),
    path('ticket/<uuid:key>/etapas/nova/', views.etapa_criar, name='etapa_criar'),
    path('etapas/<int:pk>/editar/', views.etapa_editar, name='etapa_editar'),
    path('etapas/<int:pk>/andamento/', views.etapa_andamento, name='etapa_andamento'),
    path('etapas/<int:pk>/excluir/', views.etapa_excluir, name='etapa_excluir'),
    path('ticket/<uuid:key>/aprovar/', views.aprovar, name='aprovar'),
    path('calendario/<int:empresa_id>/', views.calendario, name='calendario'),
]
