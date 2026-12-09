"""Emissão de instruções de pagamento com dados preservados para conferência."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
import re
import uuid

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone

from colaborador.models import Colaborador
from core.tenancy import dados_da_empresa, pode_acessar_financeiro, tickets_da_empresa
from tickets.models import Pagamentos
from .models import LancamentoManual, SolicitacaoPagamento


FORMAS_PAGAMENTO = (
    ('pix', 'PIX'),
    ('transferencia', 'Transferência bancária'),
)


@dataclass(frozen=True)
class OrigemPagamento:
    tipo: str
    registro: object
    empresa: object
    valor: object
    vencimento: object
    descricao: str
    ticket: object
    quitado: bool

    @property
    def pk(self):
        return self.registro.pk

    @property
    def colaborador_sugerido_id(self):
        return self.ticket.colaborador_id if self.ticket else None


def _exigir_acesso(user):
    if not pode_acessar_financeiro(user):
        raise PermissionDenied('Seu acesso não permite solicitar pagamentos da empresa.')


def _montar_origem(tipo, registro):
    if tipo == 'ticket':
        ticket = registro.ticket_pagamento
        return OrigemPagamento(
            tipo, registro, ticket.empresa, registro.valor_pagamento,
            registro.data_vencimento, registro.get_tipo_display(),
            ticket, registro.status_pagamento,
        )
    return OrigemPagamento(
        tipo, registro, registro.empresa, registro.valor,
        registro.data_vencimento, registro.descricao,
        None, registro.liquidado,
    )


def obter_origem(user, origem, pk, for_update=False):
    """Resolve somente um débito permitido; leituras não exigem que esteja aberto."""
    _exigir_acesso(user)
    if origem == 'ticket':
        fonte = Pagamentos.objects.filter(
            ticket_pagamento__in=tickets_da_empresa(user),
            ticket_pagamento__empresa__ativo=True,
        ).select_related('ticket_pagamento__empresa')
    elif origem == 'manual':
        fonte = dados_da_empresa(user, LancamentoManual.objects.filter(
            operacao=LancamentoManual.Operacao.DEBITO,
            empresa__ativo=True,
        )).select_related('empresa')
    else:
        # Não expõe IDs ou valores de outras fontes por alteração da URL.
        from django.http import Http404
        raise Http404('Débito não encontrado.')
    if for_update:
        fonte = fonte.select_for_update(of=('self',))
    return _montar_origem(origem, get_object_or_404(fonte, pk=pk))


def validar_origem(origem):
    errors = []
    if origem.empresa is None or not origem.empresa.ativo:
        errors.append('Vincule o débito a uma empresa ativa antes de solicitar o pagamento.')
    if origem.quitado:
        errors.append('O débito já está quitado. Consulte o histórico da solicitação.')
    if not isinstance(origem.valor, Decimal) or not origem.valor.is_finite() or origem.valor <= 0:
        errors.append('Informe um valor maior que zero no débito antes de solicitar o pagamento.')
    if not isinstance(origem.vencimento, date):
        errors.append('Informe o vencimento do débito antes de solicitar o pagamento.')
    if errors:
        raise ValidationError(errors)


def _texto(value):
    return str(value or '').strip()


def _chave_pix(tipo, chave):
    if tipo in ('cpf', 'cnpj'):
        if re.search(r'[^0-9.\-/\s]', chave):
            raise ValidationError('Confira o formato da chave PIX no cadastro do favorecido.')
        digitos = re.sub(r'\D', '', chave)
        if len(digitos) != (11 if tipo == 'cpf' else 14):
            raise ValidationError('Confira o CPF ou CNPJ usado como chave PIX no cadastro do favorecido.')
        return digitos
    if tipo == 'email':
        try:
            validate_email(chave)
        except ValidationError:
            raise ValidationError('Confira o e-mail usado como chave PIX no cadastro do favorecido.')
        return chave
    if tipo == 'telefone':
        if (
            re.search(r'[^0-9+()\s.-]', chave) or chave.count('+') > 1
            or ('+' in chave and not chave.startswith('+'))
        ):
            raise ValidationError('Confira o telefone usado como chave PIX no cadastro do favorecido.')
        digitos = re.sub(r'\D', '', chave)
        if chave.startswith('+') and re.fullmatch(r'[1-9][0-9]{7,14}', digitos):
            return '+' + digitos
        if len(digitos) in (10, 11) and digitos[0] != '0':
            return '+55' + digitos
        if len(digitos) in (12, 13) and digitos.startswith('55'):
            return '+' + digitos
        raise ValidationError('Informe a chave PIX de telefone com DDD ou DDI no cadastro do favorecido.')
    if tipo == 'aleatoria':
        try:
            return str(uuid.UUID(chave))
        except (ValueError, AttributeError, TypeError):
            raise ValidationError('Confira o formato da chave PIX aleatória no cadastro do favorecido.')
    raise ValidationError('Selecione o tipo da chave PIX no cadastro do favorecido.')


def dados_favorecido(colaborador, forma, validar=True):
    """Expõe apenas os dados do método escolhido, sem consultar serviços bancários."""
    formas = dict(FORMAS_PAGAMENTO)
    if forma not in formas:
        raise ValidationError('Selecione PIX ou transferência bancária.')
    pf = colaborador.tipo_pessoa == 'PF'
    favorecido = {
        'id': colaborador.pk, 'tipo_pessoa': colaborador.tipo_pessoa,
        'nome': _texto(colaborador.nome_completo if pf else colaborador.razao_social),
        'documento': _texto(colaborador.cpf if pf else colaborador.cnpj),
    }
    pagamento = {'forma': forma, 'forma_label': formas[forma]}
    errors = []
    if colaborador.tipo_pessoa not in ('PF', 'PJ'):
        errors.append('Confira o tipo de pessoa do favorecido no cadastro.')
    if not favorecido['nome']:
        errors.append('Complete o nome ou a razão social do favorecido no cadastro.')
    documento = re.sub(r'\D', '', favorecido['documento'])
    if (
        re.search(r'[^0-9.\-/\s]', favorecido['documento'])
        or len(documento) != (11 if pf else 14)
    ):
        errors.append('Complete o CPF ou CNPJ do favorecido no cadastro.')
    if forma == 'pix':
        pagamento.update(
            tipo_chave_pix=_texto(colaborador.tipo_chave_pix),
            tipo_chave_pix_label=colaborador.get_tipo_chave_pix_display() or '',
            chave_pix=_texto(colaborador.chave_pix),
        )
        if not pagamento['chave_pix'] or not pagamento['tipo_chave_pix']:
            errors.append('Complete o tipo e a chave PIX do favorecido no cadastro.')
        else:
            try:
                pagamento['chave_pix'] = _chave_pix(pagamento['tipo_chave_pix'], pagamento['chave_pix'])
            except ValidationError as error:
                errors.extend(error.messages)
    else:
        pagamento.update(
            banco=_texto(colaborador.banco), agencia=_texto(colaborador.agencia),
            conta=_texto(colaborador.conta), tipo_conta=_texto(colaborador.tipo_conta),
            tipo_conta_label=colaborador.get_tipo_conta_display() or '',
        )
        if any(not pagamento[campo] for campo in ('banco', 'agencia', 'conta', 'tipo_conta')):
            errors.append('Complete banco, agência, conta e tipo da conta do favorecido no cadastro.')
        elif pagamento['tipo_conta'] not in dict(Colaborador._meta.get_field('tipo_conta').choices):
            errors.append('Confira o tipo da conta do favorecido no cadastro.')
    if validar and errors:
        raise ValidationError(errors)
    return {'favorecido': favorecido, 'pagamento': pagamento}


def _dados_origem(origem):
    return {
        'tipo': origem.tipo, 'id': origem.pk, 'descricao': origem.descricao,
        'valor': str(origem.valor),
        'vencimento': origem.vencimento.isoformat() if origem.vencimento else None,
        'ticket_codigo': str(origem.ticket.ticket or origem.ticket.pk) if origem.ticket else None,
        'ticket_key': str(origem.ticket.key) if origem.ticket else None,
    }


def _filtro_origem(origem):
    return {'pagamento_id' if origem.tipo == 'ticket' else 'lancamento_manual_id': origem.pk}


@transaction.atomic
def emitir_solicitacao(user, origem, pk, favorecido_id, forma, observacoes=''):
    origem = obter_origem(user, origem, pk, for_update=True)
    # Uma repetição do mesmo débito retorna seu documento, inclusive após a baixa.
    # A quitação nunca autoriza criar uma solicitação nova.
    existente = SolicitacaoPagamento.objects.filter(
        empresa_id=origem.empresa.pk if origem.empresa else None,
        status=SolicitacaoPagamento.Status.EMITIDA, **_filtro_origem(origem),
    ).first()
    if existente is not None:
        return existente, False
    validar_origem(origem)
    favorecido = get_object_or_404(Colaborador.objects.select_for_update().filter(
        empresa_id=origem.empresa.pk, ativo=True,
    ), pk=favorecido_id)
    pessoais = dados_favorecido(favorecido, forma)
    observacoes = _texto(observacoes)
    if len(observacoes) > 2000:
        raise ValidationError('As observações permitem até 2.000 caracteres.')
    dados = {
        'versao': 1,
        'empresa': {
            'id': origem.empresa.pk, 'nome': origem.empresa.nome_fantasia,
            'razao_social': origem.empresa.razao_social, 'documento': origem.empresa.cnpj,
        },
        'origem': _dados_origem(origem), **pessoais,
        'solicitante': {'id': user.pk, 'nome': user.get_full_name().strip() or user.username},
        'observacoes': observacoes,
    }
    solicitacao = SolicitacaoPagamento.objects.create(
        empresa=origem.empresa, favorecido=favorecido, criado_por=user,
        dados=dados, **_filtro_origem(origem),
    )
    return solicitacao, True


def _fonte_da_solicitacao(solicitacao, for_update=False):
    if solicitacao.pagamento_id:
        tipo = 'ticket'
        fonte = Pagamentos.objects.select_related('ticket_pagamento__empresa')
        pk = solicitacao.pagamento_id
    else:
        tipo = 'manual'
        fonte = LancamentoManual.objects.select_related('empresa')
        pk = solicitacao.lancamento_manual_id
    if for_update:
        fonte = fonte.select_for_update(of=('self',))
    registro = fonte.get(pk=pk)
    return _montar_origem(tipo, registro)


def estado_origem(solicitacao):
    origem = _fonte_da_solicitacao(solicitacao)
    alterado = (
        (origem.empresa.pk if origem.empresa else None) != solicitacao.empresa_id
        or _dados_origem(origem) != solicitacao.dados.get('origem')
        or (origem.tipo == 'manual' and origem.registro.operacao != LancamentoManual.Operacao.DEBITO)
    )
    avisos = []
    if origem.quitado:
        avisos.append('O lançamento já foi quitado. Esta solicitação permanece disponível para consulta do histórico.')
    if alterado:
        avisos.append('O lançamento foi alterado após a emissão. Confira os dados atuais antes de usar esta solicitação.')
    if solicitacao.status == SolicitacaoPagamento.Status.CANCELADA:
        avisos.append('Esta solicitação foi cancelada e deve ser utilizada somente para consulta do histórico.')
    return {'quitado': origem.quitado, 'alterado': alterado, 'avisos': avisos}


@transaction.atomic
def cancelar_solicitacao(user, key, motivo):
    _exigir_acesso(user)
    fonte = dados_da_empresa(user, SolicitacaoPagamento.objects.all())
    referencia = get_object_or_404(fonte, key=key)
    # Mesma ordem de bloqueios da emissão para permitir cancelar e reemitir.
    origem = _fonte_da_solicitacao(referencia, for_update=True)
    solicitacao = get_object_or_404(fonte.select_for_update(of=('self',)), key=key)
    if solicitacao.status == SolicitacaoPagamento.Status.CANCELADA:
        return solicitacao
    if origem.quitado:
        raise ValidationError('O lançamento já foi quitado. Preserve a solicitação no histórico.')
    motivo = _texto(motivo)
    if not motivo or len(motivo) > 1000:
        raise ValidationError('Informe um motivo de cancelamento com até 1.000 caracteres.')
    solicitacao.status = SolicitacaoPagamento.Status.CANCELADA
    solicitacao.cancelado_por = user
    solicitacao.cancelado_por_nome = user.get_full_name().strip() or user.username
    solicitacao.cancelado_em = timezone.now()
    solicitacao.motivo_cancelamento = motivo
    solicitacao.save(update_fields=(
        'status', 'cancelado_por', 'cancelado_por_nome', 'cancelado_em', 'motivo_cancelamento',
    ))
    return solicitacao
