"""Prévia e envio explícito do documento ao favorecido da solicitação."""

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils.cache import patch_vary_headers
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from whatsapp.client import EvolutionError
from whatsapp.payment_services import PaymentWhatsAppError, enviar_pagamento, montar_previa_pagamento
from .solicitacao_views import _obter_solicitacao


def _json(data, *, status=200):
    response = JsonResponse(data, status=status)
    patch_vary_headers(response, ('Cookie',))
    return response


def _pagina(request, solicitacao, *, previa=None, resultado=None, erro='', status=200):
    response = render(request, 'financeiro/solicitacao_whatsapp.html', {
        'solicitacao': solicitacao, 'previa': previa, 'resultado': resultado,
        'erro_mensagem': erro,
        'url_voltar': reverse('financeiro:solicitacao-detalhe', kwargs={'key': solicitacao.key}),
        'pode_revisar': not resultado or resultado.get('estado') in ('falhou', 'incerto'),
    }, status=status)
    patch_vary_headers(response, ('Cookie',))
    return response


@login_required
@never_cache
@require_GET
def previa(request, key):
    solicitacao = _obter_solicitacao(request.user, key)
    pagina = request.GET.get('apresentacao') == 'pagina'
    try:
        dados = montar_previa_pagamento(solicitacao, request.user)
    except (PaymentWhatsAppError, EvolutionError) as error:
        if pagina:
            return _pagina(request, solicitacao, erro=error.mensagem, status=error.status_code)
        return _json({'ok': False, 'mensagem': error.mensagem}, status=error.status_code)
    if pagina:
        return _pagina(request, solicitacao, previa=dados)
    return _json(dados)


@login_required
@never_cache
@require_POST
def enviar(request, key):
    solicitacao = _obter_solicitacao(request.user, key)
    pagina = request.POST.get('apresentacao') == 'pagina'
    try:
        dados, status = enviar_pagamento(solicitacao, request.user, request.POST.get('confirmacao', ''))
    except (PaymentWhatsAppError, EvolutionError) as error:
        if pagina:
            return _pagina(request, solicitacao, erro=error.mensagem, status=error.status_code)
        return _json({'ok': False, 'mensagem': error.mensagem}, status=error.status_code)
    if pagina:
        return _pagina(request, solicitacao, resultado=dados, status=status)
    return _json(dados, status=status)
