from datetime import date

from django.contrib.auth.models import User
from django.db import connection
from django.test import Client, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rolepermissions.roles import assign_role

from colaborador.models import Colaborador
from tickets.models import Ticket
from usuarios.test_helpers import criar_empresa, vincular_usuario
from .models import CalendarioTrabalho, Cronograma, Etapa


class CronogramaViewsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.empresa = criar_empresa('Cronograma acesso A', '00.000.000/0000-73')
        cls.outra_empresa = criar_empresa('Cronograma acesso B', '00.000.000/0000-74')
        cls.gerente = cls.usuario('crono_gerente', 'gerente', cls.empresa)
        cls.outro_gerente = cls.usuario('crono_outro_gerente', 'gerente', cls.outra_empresa)
        cls.operador = cls.usuario('crono_operador', 'operador', cls.empresa)
        cls.outro_operador = cls.usuario('crono_outro_operador', 'operador', cls.empresa)
        cls.colaborador = cls.usuario('crono_colaborador', 'colaborador', cls.empresa)
        cls.cliente = cls.usuario('crono_cliente', 'cliente', cls.empresa)
        cls.assinante = cls.usuario('crono_assinante', 'assinante')
        cls.sem_empresa = cls.usuario('crono_sem_empresa', 'operador')
        cls.admin = User.objects.create_superuser(username='crono_admin', email='crono@example.invalid', password=None)
        cls.ticket = Ticket.objects.create(ticket='CRONVIEW01', empresa=cls.empresa, usuario=cls.operador, descricao='Ticket do operador')
        cls.outro_ticket = Ticket.objects.create(ticket='CRONVIEW02', empresa=cls.empresa, usuario=cls.outro_operador, descricao='Ticket de outro operador')
        cls.estrangeiro = Ticket.objects.create(ticket='CRONVIEW03', empresa=cls.outra_empresa, usuario=cls.outro_gerente, descricao='Ticket privado')
        cls.sem_cronograma = Ticket.objects.create(ticket='CRONVIEW04', empresa=cls.empresa, usuario=cls.operador, descricao='Ticket sem planejamento')
        cls.calendario = CalendarioTrabalho.objects.create(empresa=cls.empresa)
        cls.calendario_estrangeiro = CalendarioTrabalho.objects.create(empresa=cls.outra_empresa)
        cls.cronograma = Cronograma.objects.create(ticket=cls.ticket, calendario=cls.calendario, inicio_base=date(2026, 12, 1))
        cls.outro_cronograma = Cronograma.objects.create(ticket=cls.outro_ticket, calendario=cls.calendario, inicio_base=date(2026, 12, 1))
        cls.cronograma_estrangeiro = Cronograma.objects.create(ticket=cls.estrangeiro, calendario=cls.calendario_estrangeiro, inicio_base=date(2026, 12, 1))
        cls.etapa = Etapa.objects.create(cronograma=cls.cronograma, titulo='Preparação fictícia', duracao_dias=2)
        cls.etapa_estrangeira = Etapa.objects.create(cronograma=cls.cronograma_estrangeiro, titulo='Etapa privada')
        cls.executor = Colaborador.objects.create(empresa=cls.empresa, nome_completo='Executor de teste')

    @classmethod
    def usuario(cls, nome, papel, empresa=None):
        usuario = User.objects.create_user(username=nome)
        assign_role(usuario, papel)
        if empresa:
            vincular_usuario(usuario, empresa)
        return usuario

    def setUp(self):
        self.client.force_login(self.gerente)

    def url(self, name='ticket', **kwargs):
        if name in ('ticket', 'configurar', 'etapa_criar', 'aprovar'):
            kwargs.setdefault('key', self.ticket.key)
        if name in ('etapa_editar', 'etapa_andamento', 'etapa_excluir'):
            kwargs.setdefault('pk', self.etapa.pk)
        if name == 'calendario':
            kwargs.setdefault('empresa_id', self.empresa.pk)
        return reverse('cronograma:' + name, kwargs=kwargs)

    def etapa_data(self, **overrides):
        return {'titulo': 'Execução fictícia', 'descricao': '', 'ordem': '2', 'duracao_dias': '3',
                'inicio_minimo': '', 'responsavel': str(self.gerente.pk),
                'executores': [str(self.executor.pk)], 'predecessoras': [str(self.etapa.pk)], **overrides}

    def test_login_e_empresa_ativa_sao_obrigatorios(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url()).status_code, 302)
        for user in (self.assinante, self.sem_empresa):
            self.client.force_login(user)
            self.assertEqual(self.client.get(self.url()).status_code, 403)
        self.empresa.ativo = False
        self.empresa.save(update_fields=['ativo'])
        self.client.force_login(self.gerente)
        self.assertEqual(self.client.get(self.url()).status_code, 403)

    def test_operador_so_consulta_tickets_de_sua_autoria(self):
        self.client.force_login(self.operador)
        self.assertEqual(self.client.get(self.url()).status_code, 200)
        self.assertEqual(self.client.get(self.url(key=self.outro_ticket.key)).status_code, 404)
        self.assertEqual(self.client.get(self.url(key=self.estrangeiro.key)).status_code, 404)
        response = self.client.get(self.url('index'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual([cronograma.pk for cronograma in response.context['cronogramas']], [self.cronograma.pk])

    def test_consultas_nao_leem_valores_financeiros(self):
        self.client.force_login(self.operador)
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(self.url())
        self.assertEqual(response.status_code, 200)
        sql = '\n'.join(query['sql'] for query in queries)
        for field in ('valor_material', 'valor_custo', 'valor_faturamento', 'tickets_pagamentos', 'tickets_recebimentos'):
            self.assertNotIn(field, sql)

    def test_colaborador_e_cliente_da_empresa_apenas_consultam(self):
        for user in (self.colaborador, self.cliente):
            self.client.force_login(user)
            self.assertEqual(self.client.get(self.url()).status_code, 200)
            self.assertEqual(self.client.post(self.url('etapa_criar'), self.etapa_data()).status_code, 403)

    def test_somente_gestores_podem_alterar(self):
        for user in (self.operador, self.colaborador, self.cliente, self.assinante):
            self.client.force_login(user)
            for name, data in (
                ('configurar', {'inicio_base': '2026-12-01'}),
                ('etapa_criar', self.etapa_data()), ('etapa_editar', self.etapa_data()),
                ('etapa_andamento', {'status': 'nao_iniciada', 'percentual': '0'}),
                ('etapa_excluir', {}), ('aprovar', {}),
                ('calendario', {'dias_semana': ['0'], 'feriados': ''}),
            ):
                with self.subTest(user=user.username, name=name):
                    self.assertEqual(self.client.post(self.url(name), data).status_code, 403)
        self.assertEqual(Etapa.objects.count(), 2)

    def test_ids_estrangeiros_retornam_404_para_gerente(self):
        for name in ('ticket', 'configurar', 'etapa_criar', 'aprovar'):
            self.assertEqual(self.client.get(self.url(name, key=self.estrangeiro.key)).status_code,
                             405 if name == 'aprovar' else 404)
        for name in ('etapa_editar', 'etapa_andamento'):
            self.assertEqual(self.client.get(self.url(name, pk=self.etapa_estrangeira.pk)).status_code, 404)
        self.assertEqual(self.client.post(self.url('etapa_excluir', pk=self.etapa_estrangeira.pk)).status_code, 404)
        self.assertEqual(self.client.get(self.url('calendario', empresa_id=self.outra_empresa.pk)).status_code, 404)

    def test_get_nao_cria_cronograma_ou_calendario(self):
        antes = (Cronograma.objects.count(), CalendarioTrabalho.objects.count(), Etapa.objects.count())
        self.assertEqual(self.client.get(self.url(key=self.sem_cronograma.key)).status_code, 200)
        self.assertEqual(self.client.get(self.url('configurar', key=self.sem_cronograma.key)).status_code, 200)
        self.assertEqual((Cronograma.objects.count(), CalendarioTrabalho.objects.count(), Etapa.objects.count()), antes)

    def test_configuracao_cria_apenas_para_ticket_autorizado(self):
        response = self.client.post(self.url('configurar', key=self.sem_cronograma.key), {
            'inicio_base': '2026-12-07', 'observacoes': 'Plano inicial',
            'ticket': self.estrangeiro.pk, 'calendario': self.calendario_estrangeiro.pk,
        })
        self.assertEqual(response.status_code, 302)
        cronograma = Cronograma.objects.get(ticket=self.sem_cronograma)
        self.assertEqual(cronograma.calendario.empresa_id, self.empresa.pk)
        self.assertEqual(cronograma.inicio_base, date(2026, 12, 7))

    def test_etapa_salva_com_equipe_dependencia_e_datas_calculadas(self):
        response = self.client.post(self.url('etapa_criar'), self.etapa_data())
        self.assertEqual(response.status_code, 302)
        nova = self.cronograma.etapas.exclude(pk=self.etapa.pk).get()
        self.assertEqual(set(nova.predecessoras.all()), {self.etapa})
        self.assertEqual(set(nova.executores.all()), {self.executor})
        response = self.client.get(self.url())
        linha = next(linha for linha in response.context['linhas'] if linha['etapa'].pk == nova.pk)
        self.assertEqual(linha['inicio'], date(2026, 12, 3))
        self.assertEqual(linha['fim'], date(2026, 12, 7))

    def test_ciclo_e_ids_forjados_nao_alteram_etapa(self):
        sucessora = Etapa.objects.create(cronograma=self.cronograma, titulo='Sucessora')
        sucessora.predecessoras.add(self.etapa)
        response = self.client.post(self.url('etapa_editar'), self.etapa_data(
            titulo='Título que não pode persistir', predecessoras=[str(sucessora.pk)],
        ))
        self.assertEqual(response.status_code, 200)
        self.etapa.refresh_from_db()
        self.assertEqual(self.etapa.titulo, 'Preparação fictícia')
        self.assertFalse(self.etapa.predecessoras.exists())
        response = self.client.post(self.url('etapa_criar'), self.etapa_data(predecessoras=[str(self.etapa_estrangeira.pk)]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.cronograma.etapas.count(), 2)

    def test_andamento_registra_real_sem_modificar_planejamento(self):
        response = self.client.post(self.url('etapa_andamento'), {
            'status': 'concluida', 'percentual': '100', 'inicio_real': '2026-01-01',
            'fim_real': '2026-01-02', 'motivo_bloqueio': '',
            'duracao_dias': '99', 'cronograma': self.cronograma_estrangeiro.pk,
        })
        self.assertEqual(response.status_code, 302)
        self.etapa.refresh_from_db()
        self.assertEqual(self.etapa.status, Etapa.Status.CONCLUIDA)
        self.assertEqual(self.etapa.duracao_dias, 2)
        self.assertEqual(self.etapa.cronograma_id, self.cronograma.pk)

    def test_exclusao_preserva_execucao_e_dependencias(self):
        sucessora = Etapa.objects.create(cronograma=self.cronograma, titulo='Sucessora')
        sucessora.predecessoras.add(self.etapa)
        self.client.post(self.url('etapa_excluir'))
        self.assertTrue(Etapa.objects.filter(pk=self.etapa.pk).exists())
        sucessora.predecessoras.clear()
        self.etapa.status = Etapa.Status.EM_ANDAMENTO
        self.etapa.inicio_real = date(2026, 1, 1)
        self.etapa.save()
        self.client.post(self.url('etapa_excluir'))
        self.assertTrue(Etapa.objects.filter(pk=self.etapa.pk).exists())
        self.client.post(self.url('etapa_excluir', pk=sucessora.pk))
        self.assertFalse(Etapa.objects.filter(pk=sucessora.pk).exists())

    def test_aprovacao_preserva_baseline_apos_replanejamento(self):
        self.assertEqual(self.client.post(self.url('aprovar')).status_code, 302)
        self.cronograma.refresh_from_db()
        original = self.cronograma.linha_base
        self.assertTrue(original)
        self.client.post(self.url('configurar'), {'inicio_base': '2026-12-14', 'observacoes': ''})
        self.client.post(self.url('aprovar'))
        self.cronograma.refresh_from_db()
        self.assertEqual(self.cronograma.linha_base, original)
        response = self.client.get(self.url())
        self.assertEqual(response.context['linhas'][0]['inicio_original'], date(2026, 12, 1))
        self.assertEqual(response.context['linhas'][0]['inicio'], date(2026, 12, 14))

    def test_calendario_altera_previsao_sem_sobrescrever_baseline(self):
        self.client.post(self.url('aprovar'))
        self.cronograma.refresh_from_db()
        original = self.cronograma.linha_base
        response = self.client.post(self.url('calendario'), {'dias_semana': ['0'], 'feriados': '07/12/2026'})
        self.assertEqual(response.status_code, 302)
        self.cronograma.refresh_from_db()
        self.assertEqual(self.cronograma.linha_base, original)
        self.assertEqual(self.calendario.cronogramas.count(), 2)

    def test_gantt_inclui_datas_reais_e_campos_nao_executam_html(self):
        self.etapa.titulo = '<img src=x onerror=alert(1)>'
        self.etapa.status = Etapa.Status.CONCLUIDA
        self.etapa.percentual = 100
        self.etapa.inicio_real = date(2026, 1, 1)
        self.etapa.fim_real = date(2026, 1, 2)
        self.etapa.save()
        response = self.client.get(self.url())
        self.assertEqual(response.context['gantt_inicio'], date(2026, 1, 1))
        self.assertContains(response, '&lt;img src=x onerror=alert(1)&gt;')
        self.assertNotContains(response, '<img src=x onerror=alert(1)>')
        for linha in response.context['linhas']:
            for key in ('gantt_inicio_pct', 'baseline_inicio_pct', 'real_inicio_pct'):
                value = linha[key]
                self.assertTrue(value is None or 0 <= value <= 100)

    def test_post_exige_csrf_e_metodos_de_consulta_nao_mutam(self):
        protegido = Client(enforce_csrf_checks=True)
        protegido.force_login(self.gerente)
        self.assertEqual(protegido.post(self.url('etapa_criar'), self.etapa_data()).status_code, 403)
        for name in ('etapa_excluir', 'aprovar'):
            self.assertEqual(self.client.get(self.url(name)).status_code, 405)
        for name in ('index', 'ticket'):
            self.assertEqual(self.client.post(self.url(name), {}).status_code, 405)

    def test_admin_pode_consultar_empresas_e_gerente_nao(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(self.url(key=self.estrangeiro.key)).status_code, 200)
        self.assertEqual(self.client.get(self.url('calendario', empresa_id=self.outra_empresa.pk)).status_code, 200)
