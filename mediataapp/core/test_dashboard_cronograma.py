"""Datas, visibilidade e custo de consulta dos cronogramas no dashboard."""

from copy import deepcopy
from datetime import date, datetime, timedelta, timezone as datetime_timezone
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rolepermissions.roles import assign_role

from colaborador.models import Colaborador
from cronograma.dashboard import build_schedule_summary
from cronograma.models import CalendarioTrabalho, Cronograma, Etapa
from cronograma.services import aprovar_linha_base
from tickets.models import Ticket
from usuarios.test_helpers import criar_empresa, vincular_usuario

from .dashboard import build_dashboard_context
from .tenancy import tickets_da_empresa


@override_settings(TIME_ZONE='America/Sao_Paulo')
class DashboardCronogramaTests(TestCase):
    today = date(2026, 12, 7)
    now = datetime(2026, 12, 7, 12, tzinfo=ZoneInfo('America/Sao_Paulo'))

    @classmethod
    def setUpTestData(cls):
        cls.company = criar_empresa('Dashboard cronograma A', '00.000.000/0000-91')
        cls.other_company = criar_empresa('Dashboard cronograma B', '00.000.000/0000-92')
        cls.operator = cls.user('dashboard_crono_operador', 'operador', cls.company)
        cls.other_operator = cls.user('dashboard_crono_outro_autor', 'operador', cls.company)
        cls.manager = cls.user('dashboard_crono_gerente', 'gerente', cls.company)
        cls.foreign_manager = cls.user('dashboard_crono_externo', 'gerente', cls.other_company)
        cls.admin = User.objects.create_superuser(
            username='dashboard_crono_admin', email='admin@example.invalid', password='test-only-password',
        )
        cls.calendar = CalendarioTrabalho.objects.create(empresa=cls.company)
        cls.foreign_calendar = CalendarioTrabalho.objects.create(empresa=cls.other_company)

    @classmethod
    def user(cls, username, role, company):
        user = User.objects.create_user(username=username)
        assign_role(user, role)
        vincular_usuario(user, company)
        return user

    def setUp(self):
        self.sequence = 0

    def ticket(self, **kwargs):
        self.sequence += 1
        values = {
            'ticket': f'DSC{self.sequence:06d}', 'empresa': self.company,
            'usuario': self.operator, 'descricao': 'Serviço fictício do painel',
        }
        values.update(kwargs)
        return Ticket.objects.create(**values)

    def schedule(self, ticket=None, **kwargs):
        values = {
            'ticket': ticket or self.ticket(), 'calendario': self.calendar,
            'inicio_base': self.today,
        }
        values.update(kwargs)
        return Cronograma.objects.create(**values)

    def stage(self, schedule, title='Etapa fictícia', **kwargs):
        values = {'cronograma': schedule, 'titulo': title}
        values.update(kwargs)
        if values.get('status') == Etapa.Status.CONCLUIDA:
            values.update(percentual=100, inicio_real=date(2026, 11, 1), fim_real=date(2026, 11, 2))
        elif values.get('status') == Etapa.Status.EM_ANDAMENTO:
            values.setdefault('inicio_real', date(2026, 11, 1))
        return Etapa.objects.create(**values)

    def summary(self, *tickets, today=None):
        return build_schedule_summary(tickets, today=today or self.today)

    def dashboard(self, user):
        self.client.force_login(user)
        with patch('core.views.timezone.now', return_value=self.now):
            response = self.client.get(reverse('dashboard'))
        self.assertEqual(response.status_code, 200)
        return response

    def test_sem_tickets_tem_resumo_vazio_sem_consultas(self):
        with self.assertNumQueries(0):
            summary = self.summary()
        self.assertEqual(summary, {
            'total': 0, 'late_stages': 0, 'upcoming_count': 0,
            'without_schedule': 0, 'window_start': self.today,
            'window_end': self.today + timedelta(days=6),
            'invalid_count': 0, 'progress': [], 'upcoming': [],
        })

    def test_janela_inclui_hoje_e_sexto_dia_e_exclui_encerradas(self):
        self.calendar.dias_semana = list(range(7))
        self.calendar.save()
        ticket = self.ticket()
        schedule = self.schedule(ticket, inicio_base=self.today - timedelta(days=1))
        self.stage(schedule, 'Atrasada', inicio_minimo=self.today - timedelta(days=1))
        self.stage(schedule, 'Hoje', inicio_minimo=self.today, responsavel=self.operator)
        self.stage(schedule, 'Último dia da janela', inicio_minimo=self.today + timedelta(days=6))
        self.stage(schedule, 'Depois da janela', inicio_minimo=self.today + timedelta(days=7))
        for status in (Etapa.Status.CONCLUIDA, Etapa.Status.CANCELADA):
            for offset in (-1, 0):
                self.stage(schedule, f'Ignorar {status} {offset}', status=status,
                           inicio_minimo=self.today + timedelta(days=offset))
        # O relógio interno do motor não altera o dia de referência do painel.
        with patch('cronograma.services.timezone.localdate', return_value=date(2099, 1, 1)):
            summary = self.summary(ticket)
        self.assertEqual(summary['late_stages'], 1)
        self.assertEqual(summary['upcoming_count'], 2)
        self.assertEqual([row['titulo'] for row in summary['upcoming']], ['Hoje', 'Último dia da janela'])
        self.assertEqual(summary['upcoming'][0]['responsavel_nome'], self.operator.username)
        self.assertEqual(summary['upcoming'][1]['responsavel_nome'], 'Não definido')
        self.assertEqual(summary['progress'][0]['late_stages'], 1)

    def test_usa_feriados_dependencias_e_percentual_ponderado_do_motor(self):
        self.calendar.feriados = ['2026-12-07']
        self.calendar.save()
        ticket = self.ticket()
        schedule = self.schedule(ticket, inicio_base=date(2026, 12, 4))
        first = self.stage(schedule, 'Preparação concluída', ordem=2, duracao_dias=2,
                           status=Etapa.Status.CONCLUIDA)
        second = self.stage(schedule, 'Execução dependente', ordem=1, duracao_dias=2,
                            status=Etapa.Status.EM_ANDAMENTO, percentual=50)
        second.predecessoras.add(first)
        self.stage(schedule, 'Cancelada fora do peso', duracao_dias=1, status=Etapa.Status.CANCELADA)
        summary = self.summary(ticket)
        self.assertEqual(summary['late_stages'], 0)
        self.assertEqual(summary['upcoming_count'], 1)
        self.assertEqual(summary['upcoming'][0]['titulo'], second.titulo)
        self.assertEqual(summary['upcoming'][0]['fim'], date(2026, 12, 10))
        self.assertEqual(summary['upcoming'][0]['status_label'], 'Em andamento')
        self.assertEqual(summary['progress'][0]['percentual'], 75)
        self.assertEqual(summary['progress'][0]['fim_previsto'], date(2026, 12, 10))

    def test_contexto_usa_dia_local_do_now_recebido(self):
        ticket = self.ticket()
        self.stage(self.schedule(ticket), 'Entrega no dia local')
        context = build_dashboard_context(
            Ticket.objects.filter(pk=ticket.pk), self.company, False,
            now=datetime(2026, 12, 8, 1, tzinfo=datetime_timezone.utc),
            can_view_financial=False,
        )
        self.assertEqual(context['dashboard_schedule']['window_start'], self.today)
        self.assertEqual(context['dashboard_schedule']['upcoming_count'], 1)
        self.assertEqual(context['dashboard_schedule']['late_stages'], 0)

    def test_conta_sem_cronograma_somente_tickets_ativos_com_empresa(self):
        active = self.ticket()
        finalized = self.ticket(status='F')
        rejected = self.ticket(status='R')
        unassigned = self.ticket(empresa=None, usuario=None)
        planned = self.ticket()
        self.schedule(planned)
        summary = self.summary(active, finalized, rejected, unassigned, planned)
        self.assertEqual(summary['without_schedule'], 1)
        self.assertEqual(summary['total'], 1)
        row = summary['progress'][0]
        self.assertTrue(row['sem_etapas'])
        self.assertFalse(row['revisao'])
        self.assertFalse(row['encerrado'])
        self.assertIsNone(row['fim_previsto'])
        self.assertEqual(row['total_etapas'], 0)
        self.assertEqual(row['percentual'], 0)

    def test_cronograma_invalido_nao_oculta_os_demais(self):
        invalid_ticket, empty_ticket, healthy_ticket = self.ticket(), self.ticket(), self.ticket()
        invalid = self.schedule(invalid_ticket)
        first = self.stage(invalid, 'Ciclo A')
        second = self.stage(invalid, 'Ciclo B')
        through = Etapa.predecessoras.through
        through.objects.bulk_create([
            through(from_etapa_id=first.pk, to_etapa_id=second.pk),
            through(from_etapa_id=second.pk, to_etapa_id=first.pk),
        ])
        self.schedule(empty_ticket)
        self.stage(self.schedule(healthy_ticket), 'Etapa válida')
        summary = self.summary(invalid_ticket, empty_ticket, healthy_ticket)
        self.assertEqual(summary['total'], 3)
        self.assertEqual(summary['invalid_count'], 1)
        self.assertEqual(summary['upcoming_count'], 1)
        rows = {row['key']: row for row in summary['progress']}
        self.assertTrue(rows[invalid_ticket.key]['revisao'])
        self.assertIsNone(rows[invalid_ticket.key]['percentual'])
        self.assertIsNone(rows[invalid_ticket.key]['fim_previsto'])
        self.assertTrue(rows[empty_ticket.key]['sem_etapas'])
        self.assertEqual(summary['upcoming'][0]['titulo'], 'Etapa válida')

    def test_calendario_invalido_aparece_para_revisao_sem_erro_no_painel(self):
        ticket = self.ticket()
        self.stage(self.schedule(ticket), 'Calendário a revisar')
        CalendarioTrabalho.objects.filter(pk=self.calendar.pk).update(dias_semana=[])
        summary = self.summary(ticket)
        self.assertEqual(summary['invalid_count'], 1)
        self.assertEqual(summary['upcoming'], [])
        self.assertTrue(summary['progress'][0]['revisao'])

    def test_prioriza_atrasos_e_proximas_entregas_e_limita_a_cinco(self):
        tickets = []
        for label, offset, status in (
            ('Encerrada', -10, Etapa.Status.CONCLUIDA),
            ('Futura', 20, Etapa.Status.NAO_INICIADA),
            ('Próxima 2', 2, Etapa.Status.NAO_INICIADA),
            ('Próxima 1', 1, Etapa.Status.NAO_INICIADA),
            ('Atraso 1', -1, Etapa.Status.NAO_INICIADA),
            ('Atraso 2', -3, Etapa.Status.NAO_INICIADA),
        ):
            ticket = self.ticket()
            tickets.append(ticket)
            self.stage(self.schedule(ticket, inicio_base=self.today + timedelta(days=offset)), label, status=status)
        self.calendar.dias_semana = list(range(7))
        self.calendar.save()
        summary = self.summary(*tickets)
        self.assertEqual(len(summary['progress']), 5)
        self.assertEqual([row['key'] for row in summary['progress']], [
            tickets[5].key, tickets[4].key, tickets[3].key, tickets[2].key, tickets[1].key,
        ])
        self.assertEqual([row['titulo'] for row in summary['upcoming']], ['Próxima 1', 'Próxima 2'])

    def test_proximas_ordenadas_por_fim_ordem_e_id_com_total_sem_limite(self):
        ticket = self.ticket()
        schedule = self.schedule(ticket)
        for title, order in (('A', 3), ('B', 1), ('C', 2), ('D', 1), ('E', 2), ('F', 4), ('G', 5)):
            self.stage(schedule, title, ordem=order)
        summary = self.summary(ticket)
        self.assertEqual(summary['upcoming_count'], 7)
        self.assertEqual([row['titulo'] for row in summary['upcoming']], ['B', 'D', 'C', 'E', 'A'])

    def test_dashboard_respeita_autoria_empresa_e_visao_global(self):
        own, colleague = self.ticket(), self.ticket(usuario=self.other_operator)
        foreign = self.ticket(empresa=self.other_company, usuario=self.foreign_manager)
        for ticket, calendar, title in (
            (own, self.calendar, 'Etapa própria visível'),
            (colleague, self.calendar, 'ETAPA_OUTRO_AUTOR_PRIVADA'),
            (foreign, self.foreign_calendar, 'ETAPA_OUTRA_EMPRESA_PRIVADA'),
        ):
            self.stage(self.schedule(ticket, calendario=calendar), title)
        for user, expected in (
            (self.operator, {own.key}),
            (self.manager, {own.key, colleague.key}),
            (self.admin, {own.key, colleague.key, foreign.key}),
        ):
            with self.subTest(user=user.username):
                response = self.dashboard(user)
                summary = response.context['dashboard_schedule']
                self.assertEqual(summary['total'], len(expected))
                self.assertEqual({row['key'] for row in summary['progress']}, expected)
                self.assertEqual({row['key'] for row in summary['upcoming']}, expected)
                if colleague.key not in expected:
                    self.assertNotContains(response, 'ETAPA_OUTRO_AUTOR_PRIVADA')
                if foreign.key not in expected:
                    self.assertNotContains(response, 'ETAPA_OUTRA_EMPRESA_PRIVADA')

    def test_resumo_nao_consulta_financeiro_executores_ou_dados_privados(self):
        ticket = self.ticket(valor_material='98765.43')
        schedule = self.schedule(ticket)
        stage = self.stage(schedule, responsavel=self.operator)
        executor = Colaborador.objects.create(
            empresa=self.company, nome_completo='Executor fictício',
            banco='BANCO_PRIVADO_DO_EXECUTOR', conta='CONTA_PRIVADA',
        )
        stage.executores.add(executor)
        self.client.force_login(self.operator)
        with patch('core.views.timezone.now', return_value=self.now):
            with CaptureQueriesContext(connection) as queries:
                response = self.client.get(reverse('dashboard'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['dashboard_schedule']['total'], 1)
        self.assertNotContains(response, 'BANCO_PRIVADO_DO_EXECUTOR')
        self.assertNotContains(response, '98765')
        sql = ' '.join(query['sql'].lower() for query in queries)
        for forbidden in (
            'tickets_orcamento', 'tickets_pagamentos', 'tickets_recebimentos',
            'financeiro_lancamentomanual', 'cronograma_etapa_executores',
            '"valor_material"', '"valor_faturamento"', '"banco"', '"conta"', '"chave_pix"',
        ):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, sql)

    def test_consulta_nao_grava_nem_modifica_linha_base_aprovada(self):
        ticket = self.ticket()
        schedule = self.schedule(ticket)
        stage = self.stage(schedule)
        aprovar_linha_base(schedule, self.manager)
        original = deepcopy(schedule.linha_base)
        stage.duracao_dias = 3
        stage.save()
        before = {
            model: list(model.objects.order_by('pk').values())
            for model in (CalendarioTrabalho, Cronograma, Etapa)
        }
        with CaptureQueriesContext(connection) as queries:
            summary = self.summary(ticket)
        self.assertEqual(summary['total'], 1)
        for query in queries:
            self.assertTrue(query['sql'].lstrip().upper().startswith('SELECT'), query['sql'])
        after = {model: list(model.objects.order_by('pk').values()) for model in before}
        self.assertEqual(before, after)
        schedule.refresh_from_db()
        self.assertEqual(schedule.linha_base, original)

    def test_tres_consultas_constantes_com_varios_planos_e_dependencias(self):
        tickets = []
        for _ in range(7):
            ticket = self.ticket()
            tickets.append(ticket)
            schedule = self.schedule(ticket)
            first = self.stage(schedule, 'Primeira', responsavel=self.operator)
            second = self.stage(schedule, 'Dependente', responsavel=self.manager)
            second.predecessoras.add(first)
        for selected in (tickets[:1], tickets):
            with self.subTest(planos=len(selected)):
                with self.assertNumQueries(3):
                    summary = self.summary(*selected)
                self.assertEqual(summary['total'], len(selected))

    def test_aceita_exatamente_a_lista_autorizada_sem_reconsultar_a_empresa(self):
        own = self.ticket()
        other = self.ticket(usuario=self.other_operator)
        for ticket in (own, other):
            self.stage(self.schedule(ticket))
        scoped = list(tickets_da_empresa(self.operator).only(
            'id', 'ticket', 'key', 'empresa_id', 'status', 'data_finalizar',
        ))
        with self.assertNumQueries(3):
            summary = build_schedule_summary(scoped, today=self.today)
        self.assertEqual(summary['total'], 1)
        self.assertEqual(summary['progress'][0]['key'], own.key)
