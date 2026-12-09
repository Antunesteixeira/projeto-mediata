from django.urls import path
from . import views
from . import solicitacao_views
from . import solicitacao_whatsapp_views

app_name = 'financeiro'
urlpatterns = [
    path('', views.index, name='index'),
    path('novo/', views.novo_lancamento, name='novo-lancamento'),
    path('manuais/<int:pk>/editar/', views.editar_manual, name='editar-manual'),
    path('pagamentos/<int:pk>/editar/', views.editar_pagamento, name='editar-pagamento'),
    path('recebimentos/<int:pk>/editar/', views.editar_recebimento, name='editar-recebimento'),
    path('solicitacoes/nova/<str:origem>/<int:pk>/', solicitacao_views.solicitar_pagamento, name='solicitar-pagamento'),
    path('solicitacoes/dados/<str:origem>/<int:pk>/<int:colaborador_id>/', solicitacao_views.solicitacao_favorecido, name='solicitacao-favorecido'),
    path('solicitacoes/<uuid:key>/', solicitacao_views.solicitacao_detalhe, name='solicitacao-detalhe'),
    path('solicitacoes/<uuid:key>/pdf/', solicitacao_views.solicitacao_pdf, name='solicitacao-pdf'),
    path('solicitacoes/<uuid:key>/cancelar/', solicitacao_views.solicitacao_cancelar, name='solicitacao-cancelar'),
    path('solicitacoes/<uuid:key>/whatsapp/previa/', solicitacao_whatsapp_views.previa, name='solicitacao-whatsapp-previa'),
    path('solicitacoes/<uuid:key>/whatsapp/enviar/', solicitacao_whatsapp_views.enviar, name='solicitacao-whatsapp-enviar'),
]
