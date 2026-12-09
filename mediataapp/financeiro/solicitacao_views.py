"""Prévia, emissão e consulta das solicitações internas de pagamento."""

import hashlib
import json
from datetime import date
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import F, Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.crypto import constant_time_compare
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST, require_http_methods
from weasyprint import HTML

from colaborador.models import Colaborador
from core.tenancy import dados_da_empresa, pode_acessar_financeiro
from .forms import FiltroFinanceiroForm
from .models import SolicitacaoPagamento
from .solicitacao_forms import CancelarSolicitacaoForm, SolicitacaoPagamentoForm
from .solicitacao_pdf import gerar_pdf_solicitacao
from .solicitacoes import (
    cancelar_solicitacao, dados_favorecido, emitir_solicitacao,
    estado_origem, obter_origem,
)


SALT_CONFERENCIA = 'financeiro.solicitacao.conferencia.v1'
VALIDADE_PREVIA = 30 * 60


def _exigir_acesso(user):
    if not pode_acessar_financeiro(user):
        raise PermissionDenied('Seu acesso não permite solicitar pagamentos.')


def _voltar_url(request):
    filtros = {
        key: request.GET[key] for key in FiltroFinanceiroForm.base_fields
        if request.GET.get(key)
    }
    pagina = request.GET.get('page', '')
    if pagina.isascii() and pagina.isdecimal() and len(pagina) <= 10 and int(pagina) > 0:
        filtros['page'] = pagina
    return reverse('financeiro:index') + ('?' + urlencode(filtros) if filtros else '')


def _resumo_origem(origem):
    ticket = origem.ticket
    return {
        'tipo': origem.tipo, 'id': origem.pk, 'empresa_id': origem.empresa.pk,
        'empresa_nome': origem.empresa.nome_fantasia,
        'empresa_documento': origem.empresa.cnpj,
        'label': 'Pagamento do ticket' if ticket else 'Débito manual',
        'descricao': origem.descricao, 'valor': origem.valor,
        'vencimento': origem.vencimento,
        'ticket_codigo': ticket.ticket if ticket else '',
        'ticket_key': str(ticket.key) if ticket else '',
        'quitado': origem.quitado,
    }


def _pendencias_origem(origem):
    erros = []
    if origem.quitado:
        erros.append('O lançamento já está quitado.')
    if origem.valor is None or origem.valor <= 0:
        erros.append('Informe um valor maior que zero no lançamento antes de solicitar o pagamento.')
    if origem.vencimento is None:
        erros.append('Informe o vencimento do lançamento antes de solicitar o pagamento.')
    return erros


def _impressao_conferencia(user, origem, dados):
    resumo = _resumo_origem(origem)
    conteudo = {
        'usuario': user.pk, 'origem': resumo,
        'favorecido': dados['favorecido'], 'pagamento': dados['pagamento'],
    }
    serializado = json.dumps(conteudo, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(serializado.encode('utf-8')).hexdigest()


def _previa(user, origem, favorecido, forma):
    dados = dados_favorecido(favorecido, forma, validar=False)
    pendencias = _pendencias_origem(origem)
    try:
        dados_favorecido(favorecido, forma, validar=True)
    except ValidationError as error:
        pendencias.extend(error.messages)
    dados.update(pendencias=pendencias, completo=not pendencias, conferencia_token='')
    if not pendencias:
        dados['conferencia_token'] = signing.dumps({
            'usuario': user.pk, 'impressao': _impressao_conferencia(user, origem, dados),
        }, salt=SALT_CONFERENCIA, compress=True)
    return dados


def _validar_conferencia(user, origem, dados, token):
    try:
        conferido = signing.loads(token, salt=SALT_CONFERENCIA, max_age=VALIDADE_PREVIA)
        valido = (
            isinstance(conferido, dict) and conferido.get('usuario') == user.pk
            and constant_time_compare(
                str(conferido.get('impressao', '')),
                _impressao_conferencia(user, origem, dados),
            )
        )
    except (signing.BadSignature, TypeError, ValueError):
        valido = False
    if not valido:
        raise ValidationError(
            'A prévia expirou ou os dados foram alterados. Confira a prévia atual e confirme novamente.'
        )


def _ativa(origem):
    campo = 'pagamento_id' if origem.tipo == 'ticket' else 'lancamento_manual_id'
    return SolicitacaoPagamento.objects.filter(
        empresa=origem.empresa, status=SolicitacaoPagamento.Status.EMITIDA,
        **{campo: origem.pk},
    ).first()


def _atualizar_previa_form(form, previa):
    token = previa.get('conferencia_token', '') if previa else ''
    if form.is_bound:
        form.data = form.data.copy()
        form.data['conferencia_token'] = token
        form.data.pop('confirmar_dados', None)
    else:
        form.initial['conferencia_token'] = token


@login_required
@never_cache
@require_GET
def solicitacao_favorecido(request, origem, pk, colaborador_id):
    _exigir_acesso(request.user)
    fonte = obter_origem(request.user, origem, pk)
    favorecido = get_object_or_404(
        Colaborador.objects.filter(empresa=fonte.empresa, ativo=True), pk=colaborador_id,
    )
    forma = request.GET.get('forma_pagamento', 'pix')
    if forma not in ('pix', 'transferencia'):
        return JsonResponse({'erro': 'Selecione uma forma de pagamento válida.'}, status=400)
    return JsonResponse(_previa(request.user, fonte, favorecido, forma))


@login_required
@never_cache
@require_http_methods(['GET', 'POST'])
def solicitar_pagamento(request, origem, pk):
    _exigir_acesso(request.user)
    previa = None
    status_code = 200
    conferir = request.method == 'POST' and request.POST.get('acao') == 'conferir'
    with transaction.atomic():
        fonte = obter_origem(request.user, origem, pk, for_update=request.method == 'POST')
        ativa = _ativa(fonte)
        if ativa is not None:
            return redirect('financeiro:solicitacao-detalhe', key=ativa.key)
        form = SolicitacaoPagamentoForm(
            request.POST if request.method == 'POST' else None,
            empresa=fonte.empresa, conferir=conferir,
            initial={'favorecido': fonte.colaborador_sugerido_id, 'forma_pagamento': 'pix'},
        )
        if request.method == 'POST':
            if form.is_valid():
                # A origem e o cadastro permanecem bloqueados até a emissão,
                # garantindo que os dados usados sejam os mesmos da conferência.
                favorecido = get_object_or_404(
                    Colaborador.objects.select_for_update().filter(empresa=fonte.empresa, ativo=True),
                    pk=form.cleaned_data['favorecido'].pk,
                )
                previa = _previa(request.user, fonte, favorecido, form.cleaned_data['forma_pagamento'])
                if not conferir:
                    try:
                        if previa['pendencias']:
                            raise ValidationError(previa['pendencias'])
                        _validar_conferencia(
                            request.user, fonte, previa, form.cleaned_data['conferencia_token'],
                        )
                        solicitacao, criada = emitir_solicitacao(
                            request.user, origem, pk, favorecido.pk,
                            form.cleaned_data['forma_pagamento'],
                            observacoes=form.cleaned_data['observacoes'],
                        )
                    except ValidationError as error:
                        form.add_error(None, error)
                        status_code = 400
                    else:
                        messages.success(request, 'Solicitação de pagamento emitida.' if criada else 'Este lançamento já possui uma solicitação emitida.')
                        return redirect('financeiro:solicitacao-detalhe', key=solicitacao.key)
                _atualizar_previa_form(form, previa)
            else:
                # Erros em observações ou na confirmação não apagam os dados
                # já selecionados. Mantemos a prévia disponível para corrigir
                # o formulário e confirmar novamente, sem emitir o documento.
                favorecido = form.cleaned_data.get('favorecido')
                forma = form.cleaned_data.get('forma_pagamento')
                if favorecido is not None and forma:
                    atual = Colaborador.objects.select_for_update().filter(
                        pk=favorecido.pk, empresa=fonte.empresa, ativo=True,
                    ).first()
                    if atual is not None:
                        previa = _previa(request.user, fonte, atual, forma)
                _atualizar_previa_form(form, previa)
                status_code = 400
        elif fonte.colaborador_sugerido_id:
            favorecido = Colaborador.objects.filter(
                pk=fonte.colaborador_sugerido_id, empresa=fonte.empresa, ativo=True,
            ).first()
            if favorecido is not None:
                previa = _previa(request.user, fonte, favorecido, 'pix')
                _atualizar_previa_form(form, previa)
        url_dados = reverse('financeiro:solicitacao-favorecido', kwargs={
            'origem': origem, 'pk': pk, 'colaborador_id': 0,
        }).replace('/0/', '/__id__/')
        contexto = {
            'form': form, 'origem': _resumo_origem(fonte), 'preview': previa,
            'url_post': request.get_full_path(), 'voltar_url': _voltar_url(request),
            'dados_favorecido_url': url_dados, 'origem_avisos': _pendencias_origem(fonte),
            'corrigir_origem_url': reverse(
                'financeiro:editar-pagamento' if origem == 'ticket' else 'financeiro:editar-manual',
                kwargs={'pk': pk},
            ),
        }
        fragmento = request.method == 'GET' and request.GET.get('apresentacao') == 'modal'
        return render(request, 'financeiro/_solicitacao_campos.html' if fragmento else 'financeiro/solicitacao_form.html', contexto, status=status_code)


def _obter_solicitacao(user, key):
    _exigir_acesso(user)
    return get_object_or_404(
        dados_da_empresa(user, SolicitacaoPagamento.objects.select_related(
            'empresa', 'pagamento__ticket_pagamento', 'lancamento_manual',
        )), key=key,
    )


def _contexto_solicitacao(request, solicitacao, cancel_form=None):
    estado = estado_origem(solicitacao)
    pode_enviar_whatsapp = (
        solicitacao.status == SolicitacaoPagamento.Status.EMITIDA
        and solicitacao.empresa.ativo and not estado['quitado'] and not estado['alterado']
        and Colaborador.objects.filter(
            pk=solicitacao.favorecido_id, empresa_id=solicitacao.empresa_id, ativo=True,
        ).exists()
    )
    try:
        vencimento = date.fromisoformat(solicitacao.dados['origem']['vencimento'])
    except (KeyError, TypeError, ValueError):
        vencimento = None
    tipo = 'ticket' if solicitacao.pagamento_id else 'manual'
    pk = solicitacao.pagamento_id or solicitacao.lancamento_manual_id
    nova_url = ''
    if solicitacao.status == SolicitacaoPagamento.Status.CANCELADA and not estado['quitado']:
        try:
            atual = obter_origem(request.user, tipo, pk)
        except (Http404, ValidationError):
            pass
        else:
            if atual.empresa.pk == solicitacao.empresa_id:
                nova_url = reverse('financeiro:solicitar-pagamento', kwargs={'origem': tipo, 'pk': pk})
    historico = SolicitacaoPagamento.objects.filter(
        empresa_id=solicitacao.empresa_id,
        **{'pagamento_id' if tipo == 'ticket' else 'lancamento_manual_id': pk},
    ).exclude(pk=solicitacao.pk).only('id', 'key', 'criado_em', 'status').order_by('-criado_em', '-pk')
    return {
        'solicitacao': solicitacao, 'dados': solicitacao.dados, 'vencimento': vencimento,
        'estado_origem': estado, 'cancel_form': cancel_form if cancel_form is not None else CancelarSolicitacaoForm(),
        'pode_cancelar': solicitacao.status == SolicitacaoPagamento.Status.EMITIDA and not estado['quitado'],
        'url_voltar': _voltar_url(request),
        'nova_solicitacao_url': nova_url, 'historico': historico,
        'pode_enviar_whatsapp': pode_enviar_whatsapp,
    }


@login_required
@never_cache
@require_GET
def solicitacao_detalhe(request, key):
    solicitacao = _obter_solicitacao(request.user, key)
    return render(request, 'financeiro/solicitacao_detalhe.html', _contexto_solicitacao(request, solicitacao))


@login_required
@never_cache
@require_GET
def solicitacao_pdf(request, key):
    solicitacao = _obter_solicitacao(request.user, key)
    documento = gerar_pdf_solicitacao(solicitacao, renderer=HTML)
    response = HttpResponse(documento, content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="{solicitacao.numero}.pdf"'
    response['X-Content-Type-Options'] = 'nosniff'
    return response


@login_required
@never_cache
@require_POST
def solicitacao_cancelar(request, key):
    solicitacao = _obter_solicitacao(request.user, key)
    form = CancelarSolicitacaoForm(request.POST)
    if form.is_valid():
        try:
            cancelar_solicitacao(request.user, key, form.cleaned_data['motivo'])
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, 'Solicitação cancelada. O histórico foi preservado.')
            return redirect('financeiro:solicitacao-detalhe', key=key)
    return render(request, 'financeiro/solicitacao_detalhe.html', _contexto_solicitacao(request, solicitacao, form), status=400)


def adicionar_acoes_solicitacao(linhas, user, consulta=''):
    """Uma consulta por página; a listagem não carrega dados bancários."""
    debitos = [linha for linha in linhas if linha['operacao'] == 'debito']
    if not debitos:
        return
    pagamentos = [linha['origem_id'] for linha in debitos if linha['origem'] == 'ticket']
    manuais = [linha['origem_id'] for linha in debitos if linha['origem'] == 'manual']
    fontes = Q(pagamento_id__in=pagamentos) | Q(lancamento_manual_id__in=manuais)
    historico = dados_da_empresa(user, SolicitacaoPagamento.objects.filter(fontes)).only(
        'id', 'key', 'criado_em', 'status', 'pagamento_id', 'lancamento_manual_id',
    ).annotate(nome_favorecido=F('dados__favorecido__nome')).order_by('-criado_em', '-pk')
    recentes = {}
    for solicitacao in historico:
        identidade = ('ticket', solicitacao.pagamento_id) if solicitacao.pagamento_id else ('manual', solicitacao.lancamento_manual_id)
        recentes.setdefault(identidade, solicitacao)
    for linha in debitos:
        solicitacao = recentes.get((linha['origem'], linha['origem_id']))
        if solicitacao:
            linha['solicitacao_existente'] = True
            linha['solicitacao_numero'] = solicitacao.numero
            linha['solicitacao_status_label'] = solicitacao.get_status_display()
            linha['url_solicitacao'] = reverse('financeiro:solicitacao-detalhe', kwargs={'key': solicitacao.key})
            if solicitacao.status == SolicitacaoPagamento.Status.EMITIDA:
                linha['favorecido_nome'] = solicitacao.nome_favorecido
        elif linha['situacao'] != 'pago' and linha['empresa_ativa']:
            linha['url_solicitacao'] = reverse('financeiro:solicitar-pagamento', kwargs={
                'origem': linha['origem'], 'pk': linha['origem_id'],
            }) + ('?' + consulta if consulta else '')
