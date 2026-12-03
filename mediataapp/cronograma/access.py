"""Os cronogramas seguem a mesma visibilidade operacional dos tickets."""

from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404

from core.tenancy import empresa_do_usuario, pode_gerenciar_empresa, tickets_da_empresa
from usuarios.access import is_assinante
from .models import Cronograma, Etapa


VALORES_TICKET = (
    'valor_material', 'valor_mao_obra', 'valor_custo',
    'valor_faturamento', 'valor_equipamento',
)


def pode_ver_cronograma(user):
    return bool(
        user.is_authenticated and user.is_active and not is_assinante(user)
        and (user.is_superuser or empresa_do_usuario(user) is not None)
    )


def exigir_visualizacao(user):
    if not pode_ver_cronograma(user):
        raise PermissionDenied('Sua conta não permite consultar os cronogramas da empresa.')


def exigir_gestao(user):
    exigir_visualizacao(user)
    if not pode_gerenciar_empresa(user):
        raise PermissionDenied('O planejamento e a atualização do cronograma são restritos aos gerentes.')


def tickets_visiveis(user):
    exigir_visualizacao(user)
    return tickets_da_empresa(user).defer(*VALORES_TICKET)


def ticket_visivel(user, **lookup):
    return get_object_or_404(tickets_visiveis(user).select_related('empresa'), **lookup)


def cronogramas_visiveis(user):
    return Cronograma.objects.filter(ticket__in=tickets_visiveis(user)).select_related(
        'ticket__empresa', 'calendario', 'aprovado_por',
    ).defer(*(f'ticket__{campo}' for campo in VALORES_TICKET))


def etapa_visivel(user, **lookup):
    exigir_visualizacao(user)
    return get_object_or_404(
        Etapa.objects.filter(cronograma__in=cronogramas_visiveis(user)).select_related(
            'cronograma__ticket__empresa', 'cronograma__calendario', 'responsavel',
        ).defer(*(f'cronograma__ticket__{campo}' for campo in VALORES_TICKET)),
        **lookup,
    )
