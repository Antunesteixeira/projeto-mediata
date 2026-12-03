from datetime import date

from django.contrib.auth.models import User
from django.test import TestCase
from rolepermissions.roles import assign_role

from colaborador.models import Colaborador
from tickets.models import Ticket
from usuarios.test_helpers import criar_empresa, vincular_usuario
from .forms import AndamentoForm, CalendarioForm, EtapaForm
from .models import CalendarioTrabalho, Cronograma, Etapa


class CronogramaFormsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.empresa = criar_empresa('Cronograma formulários', '00.000.000/0000-71')
        cls.outra_empresa = criar_empresa('Cronograma formulários outra', '00.000.000/0000-72')
        cls.gerente = User.objects.create_user(username='form_cronograma_gerente')
        assign_role(cls.gerente, 'gerente')
        vincular_usuario(cls.gerente, cls.empresa)
        cls.estrangeiro = User.objects.create_user(username='form_cronograma_estrangeiro')
        assign_role(cls.estrangeiro, 'gerente')
        vincular_usuario(cls.estrangeiro, cls.outra_empresa)
        cls.cliente = User.objects.create_user(username='form_cronograma_cliente')
        assign_role(cls.cliente, 'cliente')
        vincular_usuario(cls.cliente, cls.empresa)
        cls.executor = Colaborador.objects.create(empresa=cls.empresa, nome_completo='Executor fictício')
        cls.executor_estrangeiro = Colaborador.objects.create(empresa=cls.outra_empresa, nome_completo='Executor privado')
        cls.ticket = Ticket.objects.create(ticket='CRONFORM01', empresa=cls.empresa, usuario=cls.gerente, descricao='Planejamento fictício')
        cls.calendario = CalendarioTrabalho.objects.create(empresa=cls.empresa)
        cls.cronograma = Cronograma.objects.create(ticket=cls.ticket, calendario=cls.calendario, inicio_base=date(2026, 12, 1))
        cls.etapa = Etapa.objects.create(cronograma=cls.cronograma, titulo='Etapa inicial')
        cls.seguinte = Etapa.objects.create(cronograma=cls.cronograma, titulo='Etapa seguinte')
        cls.seguinte.predecessoras.add(cls.etapa)

    def dados_etapa(self, **overrides):
        return {
            'titulo': 'Preparação', 'descricao': '', 'ordem': '1', 'duracao_dias': '2',
            'inicio_minimo': '', 'responsavel': str(self.gerente.pk),
            'executores': [str(self.executor.pk)], 'predecessoras': [], **overrides,
        }

    def test_calendario_converte_datas_e_elimina_feriados_repetidos(self):
        form = CalendarioForm({
            'dias_semana': ['0', '2', '4'],
            'feriados': '25/12/2026\n2027-01-01\n25/12/2026\n',
        }, instance=self.calendario)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data['dias_semana'], [0, 2, 4])
        self.assertEqual(form.cleaned_data['feriados'], ['2026-12-25', '2027-01-01'])

    def test_calendario_rejeita_dias_ausentes_repetidos_e_datas_invalidas(self):
        for dias, feriados in (([], ''), (['0', '0'], ''), (['7'], ''), (['0'], '31/02/2026')):
            with self.subTest(dias=dias, feriados=feriados):
                form = CalendarioForm({'dias_semana': dias, 'feriados': feriados}, instance=self.calendario)
                self.assertFalse(form.is_valid())

    def test_formulario_oferece_apenas_pessoas_e_dependencias_do_escopo(self):
        form = EtapaForm(instance=self.etapa, cronograma=self.cronograma)
        self.assertEqual(set(form.fields['responsavel'].queryset), {self.gerente})
        self.assertEqual(set(form.fields['executores'].queryset), {self.executor})
        self.assertNotIn(self.etapa, form.fields['predecessoras'].queryset)
        self.assertIn(self.seguinte, form.fields['predecessoras'].queryset)

    def test_ids_de_outra_empresa_e_clientes_nao_sao_aceitos(self):
        for overrides in (
            {'responsavel': str(self.estrangeiro.pk)},
            {'responsavel': str(self.cliente.pk)},
            {'executores': [str(self.executor_estrangeiro.pk)]},
        ):
            with self.subTest(overrides=overrides):
                form = EtapaForm(self.dados_etapa(**overrides), cronograma=self.cronograma)
                self.assertFalse(form.is_valid())

    def test_ciclo_de_dependencias_e_rejeitado_antes_de_salvar(self):
        form = EtapaForm(
            self.dados_etapa(predecessoras=[str(self.seguinte.pk)]),
            instance=self.etapa, cronograma=self.cronograma,
        )
        self.assertFalse(form.is_valid())
        self.assertIn('predecessoras', form.errors)
        self.assertEqual(self.etapa.predecessoras.count(), 0)

    def test_campos_de_execucao_nao_sao_alterados_pelo_planejamento(self):
        form = EtapaForm(self.dados_etapa(status='concluida', percentual='100'), cronograma=self.cronograma)
        self.assertTrue(form.is_valid(), form.errors)
        etapa = form.save()
        self.assertEqual(etapa.status, Etapa.Status.NAO_INICIADA)
        self.assertEqual(etapa.percentual, 0)

    def test_andamento_valida_conclusao_e_bloqueio(self):
        for dados in (
            {'status': 'concluida', 'percentual': '100', 'inicio_real': '', 'fim_real': ''},
            {'status': 'bloqueada', 'percentual': '0', 'motivo_bloqueio': ''},
        ):
            with self.subTest(dados=dados):
                form = AndamentoForm(dados, instance=self.etapa)
                self.assertFalse(form.is_valid())

    def test_andamento_apresenta_erro_de_associacao_sem_excecao_de_formulario(self):
        self.etapa.responsavel = self.estrangeiro
        form = AndamentoForm({'status': 'nao_iniciada', 'percentual': '0'}, instance=self.etapa)
        self.assertFalse(form.is_valid())
        self.assertTrue(form.non_field_errors())
