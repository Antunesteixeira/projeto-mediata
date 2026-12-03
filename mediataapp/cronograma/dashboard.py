"""Resumo operacional dos cronogramas dos tickets já autorizados no painel."""

from datetime import date, timedelta

from django.core.exceptions import ValidationError
from django.db.models import Prefetch

from .models import Cronograma, Etapa
from .services import calcular_cronograma


STATUS_ENCERRADOS = (Etapa.Status.CONCLUIDA, Etapa.Status.CANCELADA)


def build_schedule_summary(tickets, *, today):
    """Calcula previsões sem ampliar o escopo recebido nem alterar os registros.

    As datas do resumo seguem o dia local do dashboard, inclusive em consultas
    com data controlada. Os alertas do motor usam seu próprio relógio; por isso
    atraso e entregas próximas são apurados aqui a partir das datas calculadas.
    """
    window_end = today + timedelta(days=6)
    summary = {
        'total': 0, 'late_stages': 0, 'upcoming_count': 0,
        'without_schedule': 0, 'window_start': today, 'window_end': window_end,
        'invalid_count': 0, 'progress': [], 'upcoming': [],
    }
    ticket_map = {ticket.pk: ticket for ticket in tickets}
    if not ticket_map:
        return summary

    # O motor só precisa das referências das predecessoras. Não carregamos
    # executores, dados financeiros ou informações bancárias dos colaboradores.
    etapas = Etapa.objects.select_related('responsavel').only(
        'id', 'cronograma_id', 'titulo', 'ordem', 'duracao_dias',
        'inicio_minimo', 'responsavel_id', 'status', 'percentual', 'fim_real',
        'responsavel__id', 'responsavel__username',
        'responsavel__first_name', 'responsavel__last_name',
    ).prefetch_related(Prefetch(
        'predecessoras', queryset=Etapa.objects.only('id', 'cronograma_id'),
    )).order_by('ordem', 'pk')
    cronogramas = list(Cronograma.objects.filter(
        ticket_id__in=ticket_map,
    ).select_related('calendario').prefetch_related(Prefetch(
        'etapas', queryset=etapas, to_attr='etapas_dashboard',
    )))
    summary['total'] = len(cronogramas)
    com_cronograma = {cronograma.ticket_id for cronograma in cronogramas}
    summary['without_schedule'] = sum(
        ticket.empresa_id is not None and ticket.status not in ('F', 'R')
        and ticket.pk not in com_cronograma
        for ticket in ticket_map.values()
    )

    progress = []
    upcoming = []
    for cronograma in cronogramas:
        ticket = ticket_map[cronograma.ticket_id]
        # Reutiliza o ticket autorizado, inclusive seus campos deferidos na
        # visão do operador. A validação do motor não consulta outro ticket.
        cronograma.ticket = ticket
        stages = cronograma.etapas_dashboard
        row = {
            'ticket_codigo': str(ticket.ticket or ticket.pk), 'key': ticket.key,
            'percentual': None, 'total_etapas': len(stages),
            'late_stages': 0, 'fim_previsto': None,
            'sem_etapas': not stages, 'revisao': False,
            'encerrado': ticket.status in ('F', 'R'),
        }
        try:
            plan = calcular_cronograma(cronograma, etapas=stages)
        except ValidationError:
            # Um planejamento inconsistente não impede os demais indicadores.
            row['revisao'] = True
            summary['invalid_count'] += 1
            priority, relevant_end = 2, date.max
        else:
            pending = [
                line for line in plan['linhas']
                if line['etapa'].status not in STATUS_ENCERRADOS
            ]
            late = sum(line['fim'] < today for line in pending)
            near = [line for line in pending if today <= line['fim'] <= window_end]
            row.update(
                percentual=plan['percentual'], late_stages=late,
                fim_previsto=plan['fim'],
                encerrado=row['encerrado'] or bool(stages and not pending),
            )
            summary['late_stages'] += late
            summary['upcoming_count'] += len(near)
            for line in near:
                stage = line['etapa']
                responsible = stage.responsavel
                name = (
                    responsible.get_full_name().strip() or responsible.username
                    if responsible is not None else 'Não definido'
                )
                upcoming.append(((line['fim'], stage.ordem, stage.pk), {
                    'titulo': stage.titulo, 'responsavel_nome': name,
                    'ticket_codigo': row['ticket_codigo'], 'key': ticket.key,
                    'fim': line['fim'], 'status_label': stage.get_status_display(),
                }))
            priority = 0 if late else 1 if near else 3 if pending else 4 if not stages else 5
            relevant_end = min((line['fim'] for line in pending), default=plan['fim'] or date.max)
        progress.append(((
            row['encerrado'], priority, relevant_end, row['ticket_codigo'], cronograma.pk,
        ), row))

    summary['progress'] = [row for _, row in sorted(progress, key=lambda item: item[0])[:5]]
    summary['upcoming'] = [row for _, row in sorted(upcoming, key=lambda item: item[0])[:5]]
    return summary
