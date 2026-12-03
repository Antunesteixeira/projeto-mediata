"""Cálculos de calendário e dependências sem alterações durante consultas."""

from collections import deque
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Prefetch
from django.utils import timezone

from colaborador.models import Colaborador
from core.tenancy import empresa_do_usuario, pode_gerenciar_empresa
from .models import CalendarioTrabalho, Cronograma, Etapa


MAX_DIAS_BUSCA = 3660
MAX_HORIZONTE_DIAS = 36600
MAX_ETAPAS = 1000


def _regras_calendario(calendario):
    calendario.clean()
    return set(calendario.dias_semana), {date.fromisoformat(valor) for valor in calendario.feriados}


def _avancar(dia):
    try:
        return dia + timedelta(days=1)
    except OverflowError:
        raise ValidationError('O planejamento ultrapassa o intervalo de datas permitido.')


def _proximo_util(dia, dias_semana, feriados):
    for _ in range(MAX_DIAS_BUSCA):
        if dia.weekday() in dias_semana and dia not in feriados:
            return dia
        dia = _avancar(dia)
    raise ValidationError('Não foi encontrado um dia útil no calendário para esse planejamento.')


def proximo_dia_util(dia, calendario):
    dias_semana, feriados = _regras_calendario(calendario)
    return _proximo_util(dia, dias_semana, feriados)


def somar_dias_uteis(inicio, duracao_dias, calendario):
    if type(duracao_dias) is not int or not 1 <= duracao_dias <= 365:
        raise ValidationError('Informe uma duração entre 1 e 365 dias úteis.')
    dias_semana, feriados = _regras_calendario(calendario)
    dia = _proximo_util(inicio, dias_semana, feriados)
    for _ in range(duracao_dias - 1):
        dia = _proximo_util(_avancar(dia), dias_semana, feriados)
    return dia


def _grafo(etapas, substituir=None):
    if len(etapas) > MAX_ETAPAS:
        raise ValidationError('O cronograma permite até 1.000 etapas.')
    por_id = {etapa.pk: etapa for etapa in etapas}
    if None in por_id or len(por_id) != len(etapas):
        raise ValidationError('Salve as etapas antes de calcular o cronograma.')
    predecessoras_por_id = {}
    for etapa in etapas:
        if substituir is not None and etapa.pk == substituir[0]:
            predecessoras = substituir[1]
        else:
            predecessoras = list(etapa.predecessoras.all())
        predecessoras = {etapa_previa.pk: etapa_previa for etapa_previa in predecessoras}
        if etapa.pk in predecessoras:
            raise ValidationError('Uma etapa não pode depender de si mesma.')
        if any(
            identificador not in por_id or anterior.cronograma_id != etapa.cronograma_id
            for identificador, anterior in predecessoras.items()
        ):
            raise ValidationError('As dependências precisam pertencer ao mesmo cronograma.')
        predecessoras_por_id[etapa.pk] = list(predecessoras)
    entradas = {identificador: len(anteriores) for identificador, anteriores in predecessoras_por_id.items()}
    sucessoras = {identificador: [] for identificador in por_id}
    for identificador, anteriores in predecessoras_por_id.items():
        for anterior in anteriores:
            sucessoras[anterior].append(identificador)
    fila = deque(identificador for identificador in por_id if entradas[identificador] == 0)
    ordenadas = []
    while fila:
        identificador = fila.popleft()
        ordenadas.append(identificador)
        for seguinte in sucessoras[identificador]:
            entradas[seguinte] -= 1
            if entradas[seguinte] == 0:
                fila.append(seguinte)
    if len(ordenadas) != len(etapas):
        raise ValidationError('As dependências formam um ciclo. Revise a sequência das etapas.')
    return por_id, predecessoras_por_id, ordenadas


def validar_predecessoras(etapa, predecessoras):
    predecessoras = list(predecessoras)
    if any(anterior.cronograma_id != etapa.cronograma_id for anterior in predecessoras):
        raise ValidationError('As dependências precisam pertencer ao mesmo cronograma.')
    if etapa.pk is None:
        return
    etapas = list(Etapa.objects.filter(cronograma_id=etapa.cronograma_id).prefetch_related('predecessoras'))
    _grafo(etapas, substituir=(etapa.pk, predecessoras))


def _data_original(valor):
    try:
        return date.fromisoformat(valor) if isinstance(valor, str) else None
    except ValueError:
        return None


def calcular_cronograma(cronograma, etapas=None):
    """Calcula término→início em dias úteis, sem deduzir duração de percentuais."""
    cronograma.clean()
    if not isinstance(cronograma.inicio_base, date):
        raise ValidationError('Informe a data de início do planejamento.')
    dias_semana, feriados = _regras_calendario(cronograma.calendario)
    if etapas is None:
        etapas = list(cronograma.etapas.select_related('responsavel').prefetch_related(
            'predecessoras',
            Prefetch('executores', queryset=Colaborador.objects.only(
                'id', 'tipo_pessoa', 'nome_completo', 'razao_social',
            )),
        ).order_by('ordem', 'pk'))
    else:
        etapas = list(etapas)
    if any(etapa.cronograma_id != cronograma.pk for etapa in etapas):
        raise ValidationError('As etapas precisam pertencer ao cronograma informado.')
    por_id, predecessoras, ordem_calculo = _grafo(etapas)
    datas = {}
    for identificador in ordem_calculo:
        etapa = por_id[identificador]
        if type(etapa.duracao_dias) is not int or not 1 <= etapa.duracao_dias <= 365:
            raise ValidationError('Informe uma duração entre 1 e 365 dias úteis para cada etapa.')
        inicio = max(cronograma.inicio_base, etapa.inicio_minimo or cronograma.inicio_base)
        if predecessoras[identificador]:
            fim_anterior = max(datas[anterior][1] for anterior in predecessoras[identificador])
            inicio = max(inicio, _avancar(fim_anterior))
        inicio = _proximo_util(inicio, dias_semana, feriados)
        fim = inicio
        for _ in range(etapa.duracao_dias - 1):
            fim = _proximo_util(_avancar(fim), dias_semana, feriados)
        if (fim - cronograma.inicio_base).days > MAX_HORIZONTE_DIAS:
            raise ValidationError('O planejamento ultrapassa o horizonte máximo de 100 anos.')
        datas[identificador] = (inicio, fim)
    hoje = timezone.localdate()
    linha_base = cronograma.linha_base.get('etapas', {}) if isinstance(cronograma.linha_base, dict) else {}
    if not isinstance(linha_base, dict):
        linha_base = {}
    linhas = []
    for etapa in sorted(etapas, key=lambda atual: (atual.ordem, atual.pk)):
        inicio, fim = datas[etapa.pk]
        original = linha_base.get(str(etapa.pk), {})
        if not isinstance(original, dict):
            original = {}
        anteriores = [por_id[identificador] for identificador in predecessoras[etapa.pk]]
        aguardando = [anterior for anterior in anteriores if anterior.status not in (
            Etapa.Status.CONCLUIDA, Etapa.Status.CANCELADA,
        )]
        linhas.append({
            'etapa': etapa, 'inicio': inicio, 'fim': fim,
            'inicio_original': _data_original(original.get('inicio')),
            'fim_original': _data_original(original.get('fim')),
            'atrasada': fim < hoje and etapa.status not in (Etapa.Status.CONCLUIDA, Etapa.Status.CANCELADA),
            'predecessoras': anteriores, 'aguardando': aguardando,
            'concluida_com_atraso': bool(etapa.fim_real and etapa.fim_real > fim),
        })
    inicio = min((linha['inicio'] for linha in linhas), default=None)
    fim = max((linha['fim'] for linha in linhas), default=None)
    ativas = [etapa for etapa in etapas if etapa.status != Etapa.Status.CANCELADA]
    peso = sum(etapa.duracao_dias for etapa in ativas)
    percentual = int((
        Decimal(sum(etapa.duracao_dias * etapa.percentual for etapa in ativas)) / peso
    ).quantize(Decimal('1'), rounding=ROUND_HALF_UP)) if peso else 0
    alertas = []
    atrasadas = sum(linha['atrasada'] for linha in linhas)
    if atrasadas:
        alertas.append(f'{atrasadas} etapa(s) possuem término previsto vencido e ainda não foram concluídas.')
    prazo = cronograma.ticket.data_finalizar
    if fim and prazo and fim > prazo:
        alertas.append(f'A previsão de término ultrapassa o prazo do ticket ({prazo:%d/%m/%Y}).')
    removidas = len(set(linha_base) - {str(etapa.pk) for etapa in etapas})
    if removidas:
        alertas.append(f'{removidas} etapa(s) do planejamento aprovado foram removidas da previsão atual.')
    return {
        'linhas': linhas, 'inicio': inicio, 'fim': fim,
        'percentual': percentual, 'alertas': alertas,
        'quantidade_etapas': len(etapas), 'quantidade_atrasadas': atrasadas,
        'quantidade_concluidas': sum(etapa.status == Etapa.Status.CONCLUIDA for etapa in etapas),
    }


def aprovar_linha_base(cronograma, usuario):
    if not pode_gerenciar_empresa(usuario):
        raise PermissionDenied('A aprovação do planejamento é restrita aos gerentes.')
    with transaction.atomic():
        atual = Cronograma.objects.select_for_update().select_related('ticket', 'calendario').get(pk=cronograma.pk)
        if not usuario.is_superuser:
            empresa = empresa_do_usuario(usuario)
            if empresa is None or atual.ticket.empresa_id != empresa.pk:
                raise PermissionDenied('O cronograma precisa pertencer à sua empresa.')
        if atual.linha_base or atual.aprovado_em:
            raise ValidationError('O planejamento já foi aprovado e sua linha de base está preservada.')
        calendario = CalendarioTrabalho.objects.select_for_update().get(pk=atual.calendario_id)
        atual.calendario = calendario
        plano = calcular_cronograma(atual)
        if not plano['linhas']:
            raise ValidationError('Cadastre pelo menos uma etapa antes de aprovar o planejamento.')
        atual.linha_base = {
            'versao': 1, 'inicio_base': atual.inicio_base.isoformat(),
            'calendario': {'dias_semana': list(calendario.dias_semana), 'feriados': list(calendario.feriados)},
            'etapas': {
                str(linha['etapa'].pk): {
                    'titulo': linha['etapa'].titulo, 'ordem': linha['etapa'].ordem,
                    'duracao_dias': linha['etapa'].duracao_dias,
                    'inicio': linha['inicio'].isoformat(), 'fim': linha['fim'].isoformat(),
                    'inicio_minimo': linha['etapa'].inicio_minimo.isoformat() if linha['etapa'].inicio_minimo else None,
                    'responsavel_id': linha['etapa'].responsavel_id,
                    'executores_ids': [executor.pk for executor in linha['etapa'].executores.all()],
                    'predecessoras_ids': [etapa.pk for etapa in linha['predecessoras']],
                } for linha in plano['linhas']
            },
        }
        atual.aprovado_em = timezone.now()
        atual.aprovado_por = usuario
        atual.save(update_fields=['linha_base', 'aprovado_em', 'aprovado_por', 'atualizado_em'])
        cronograma.linha_base = atual.linha_base
        cronograma.aprovado_em = atual.aprovado_em
        cronograma.aprovado_por = usuario
        return atual
