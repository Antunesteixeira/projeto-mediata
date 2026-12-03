"""Navegação e limites de acesso do cronograma integrado ao sistema."""

from datetime import date
from decimal import Decimal

from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rolepermissions.roles import assign_role

from colaborador.models import Colaborador
from tickets.models import Ticket
from usuarios.test_helpers import criar_empresa, vincular_usuario
from .models import CalendarioTrabalho, Cronograma, Etapa


class CronogramaIntegrationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.empresa = criar_empresa('Cronograma integração A', '00.000.000/0000-81')
        cls.outra_empresa = criar_empresa('Cronograma integração B', '00.000.000/0000-82')
        cls.gerente = cls.usuario('crono_menu_gerente', 'gerente', cls.empresa)
        cls.operador = cls.usuario('crono_menu_operador', 'operador', cls.empresa)
        cls.outro_operador = cls.usuario('crono_menu_outro_operador', 'operador', cls.empresa)
        cls.colaborador = cls.usuario('crono_menu_colaborador', 'colaborador', cls.empresa)
        cls.cliente = cls.usuario('crono_menu_cliente', 'cliente', cls.empresa)
        cls.gerente_estrangeiro = cls.usuario('crono_menu_estrangeiro', 'gerente', cls.outra_empresa)
        cls.assinante = cls.usuario('crono_menu_assinante', 'assinante')
        cls.calendario = CalendarioTrabalho.objects.create(empresa=cls.empresa)
        cls.ticket = Ticket.objects.create(
            ticket='CRONOM001', usuario=cls.operador, empresa=cls.empresa,
            descricao='Serviço próprio fictício', valor_material=Decimal('98765.43'),
        )
        cls.outro_ticket = Ticket.objects.create(
            ticket='CRONOM002', usuario=cls.outro_operador, empresa=cls.empresa,
            descricao='Serviço de outro autor',
        )
        cls.ticket_assinante = Ticket.objects.create(
            ticket='CRONOM003', usuario=cls.assinante, empresa=cls.empresa,
            descricao='Serviço solicitado por assinante',
        )
        for ticket, titulo in (
            (cls.ticket, 'Etapa do próprio ticket'),
            (cls.outro_ticket, 'ETAPA_PRIVADA_OUTRO_AUTOR'),
            (cls.ticket_assinante, 'Etapa do solicitante'),
        ):
            cronograma = Cronograma.objects.create(
                ticket=ticket, calendario=cls.calendario, inicio_base=date(2026, 12, 7),
            )
            Etapa.objects.create(cronograma=cronograma, titulo=titulo, duracao_dias=2)
        executor = Colaborador.objects.create(
            empresa=cls.empresa, nome_completo='Executor de demonstração',
            banco='BANCO_PRIVADO_DO_EXECUTOR', conta='CONTA_PRIVADA',
        )
        Etapa.objects.get(cronograma__ticket=cls.ticket).executores.add(executor)

    @classmethod
    def usuario(cls, nome, papel, empresa=None):
        user = User.objects.create_user(username=nome)
        assign_role(user, papel)
        if empresa:
            vincular_usuario(user, empresa)
        return user

    def ticket_url(self, ticket=None):
        return reverse('cronograma:ticket', kwargs={'key': (ticket or self.ticket).key})

    def test_menu_e_ticket_abrem_cronograma_para_os_perfis_de_consulta(self):
        for user in (self.gerente, self.operador, self.colaborador, self.cliente):
            with self.subTest(user=user.username):
                self.client.force_login(user)
                response = self.client.get(reverse('exibir-ticket', kwargs={'key': self.ticket.key}))
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, self.ticket_url())
                self.assertContains(response, reverse('cronograma:index'))
                self.assertEqual(self.client.get(self.ticket_url()).status_code, 200)

    def test_operador_so_encontra_o_cronograma_dos_tickets_que_cadastrou(self):
        self.client.force_login(self.operador)
        response = self.client.get(reverse('cronograma:index'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.ticket.ticket)
        self.assertNotContains(response, self.outro_ticket.ticket)
        self.assertEqual(self.client.get(self.ticket_url(self.outro_ticket)).status_code, 404)

    def test_consulta_operacional_nao_carrega_tabelas_ou_colunas_financeiras(self):
        self.client.force_login(self.operador)
        for url in (reverse('cronograma:index'), self.ticket_url()):
            with self.subTest(url=url):
                with CaptureQueriesContext(connection) as consultas:
                    response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertNotContains(response, '98765')
                self.assertNotContains(response, 'BANCO_PRIVADO_DO_EXECUTOR')
                sql = ' '.join(consulta['sql'].lower() for consulta in consultas)
                for nome in (
                    'tickets_orcamento', 'tickets_pagamentos', 'tickets_recebimentos',
                    'financeiro_lancamentomanual', '"valor_material"', '"valor_faturamento"',
                    '"banco"', '"conta"', '"chave_pix"',
                ):
                    self.assertNotIn(nome, sql)

    def test_assinante_nao_recebe_link_nem_acesso_ao_modulo_nesta_etapa(self):
        self.client.force_login(self.assinante)
        response = self.client.get(reverse('exibir-ticket', kwargs={'key': self.ticket_assinante.key}))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, reverse('cronograma:index'))
        self.assertEqual(self.client.get(self.ticket_url(self.ticket_assinante)).status_code, 403)
        self.assertEqual(self.client.get(reverse('cronograma:index')).status_code, 403)

    def test_outra_empresa_nao_encontra_o_planejamento_por_url_conhecida(self):
        self.client.force_login(self.gerente_estrangeiro)
        self.assertEqual(self.client.get(self.ticket_url()).status_code, 404)
