from datetime import date, timedelta

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import transaction
from django.test import TestCase
from django.utils import timezone
from rolepermissions.roles import assign_role

from colaborador.models import Colaborador
from tickets.models import Ticket
from usuarios.test_helpers import criar_empresa, vincular_usuario
from .models import CalendarioTrabalho, Cronograma, Etapa


def criar_contexto_cronograma():
    empresa = criar_empresa('Empresa fictícia do cronograma', '00.000.000/0000-71')
    outra_empresa = criar_empresa('Outra empresa fictícia do cronograma', '00.000.000/0000-72')
    gerente = User.objects.create_user(username='gerente_cronograma_modelo')
    assign_role(gerente, 'gerente')
    vincular_usuario(gerente, empresa)
    outro_gerente = User.objects.create_user(username='gerente_cronograma_estrangeiro')
    assign_role(outro_gerente, 'gerente')
    vincular_usuario(outro_gerente, outra_empresa)
    ticket = Ticket.objects.create(
        ticket='CRONOT001', empresa=empresa, usuario=gerente, descricao='Serviço fictício de planejamento',
    )
    outro_ticket = Ticket.objects.create(
        ticket='CRONOT002', empresa=outra_empresa, usuario=outro_gerente,
        descricao='Outro serviço fictício de planejamento',
    )
    calendario = CalendarioTrabalho.objects.create(empresa=empresa)
    outro_calendario = CalendarioTrabalho.objects.create(empresa=outra_empresa)
    cronograma = Cronograma.objects.create(
        ticket=ticket, calendario=calendario, inicio_base=date(2026, 12, 4),
    )
    outro_cronograma = Cronograma.objects.create(
        ticket=outro_ticket, calendario=outro_calendario, inicio_base=date(2026, 12, 4),
    )
    return locals()


class CronogramaModelsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        for nome, valor in criar_contexto_cronograma().items():
            setattr(cls, nome, valor)

    def etapa(self, **dados):
        return Etapa.objects.create(cronograma=self.cronograma, titulo='Preparação fictícia', **dados)

    def test_calendario_padrao_e_semana_util_com_feriados_canonicos(self):
        self.assertEqual(self.calendario.dias_semana, [0, 1, 2, 3, 4])
        self.calendario.feriados = ['2026-12-25', '2026-12-07', '2026-12-25']
        self.calendario.save()
        self.calendario.refresh_from_db()
        self.assertEqual(self.calendario.feriados, ['2026-12-07', '2026-12-25'])

    def test_calendario_rejeita_semana_vazia_repetida_ou_datas_invalidas(self):
        for dias in ([], [0, 0], [7], ['0'], [True], [{}]):
            with self.subTest(dias=dias), self.assertRaises(ValidationError):
                self.calendario.dias_semana = dias
                self.calendario.full_clean()
        self.calendario.dias_semana = [0, 1, 2, 3, 4]
        for feriados in (['2026-02-30'], ['03/12/2026'], ['20261203'], {}, [None]):
            with self.subTest(feriados=feriados), self.assertRaises(ValidationError):
                self.calendario.feriados = feriados
                self.calendario.full_clean()

    def test_cronograma_nao_aceita_calendario_estrangeiro_ou_ticket_sem_empresa(self):
        self.cronograma.calendario = self.outro_calendario
        with self.assertRaises(ValidationError):
            self.cronograma.save()
        sem_empresa = Ticket.objects.create(ticket='CRONOT003', descricao='Ticket ainda disponível')
        with self.assertRaises(ValidationError):
            Cronograma.objects.create(ticket=sem_empresa, calendario=self.calendario, inicio_base=date(2026, 12, 4))

    def test_responsavel_precisa_ser_usuario_ativo_da_mesma_empresa(self):
        etapa = self.etapa(responsavel=self.gerente)
        etapa.responsavel = self.outro_gerente
        with self.assertRaises(ValidationError):
            etapa.save()
        cliente = User.objects.create_user(username='cliente_cronograma_modelo')
        assign_role(cliente, 'cliente')
        vincular_usuario(cliente, self.empresa)
        etapa.responsavel = cliente
        with self.assertRaises(ValidationError):
            etapa.save()

    def test_executores_nao_podem_ser_de_outra_empresa(self):
        etapa = self.etapa()
        proprio = Colaborador.objects.create(empresa=self.empresa, nome_completo='Executor fictício', cpf='00000000071')
        estrangeiro = Colaborador.objects.create(empresa=self.outra_empresa, nome_completo='Executor estrangeiro fictício', cpf='00000000072')
        etapa.executores.add(proprio)
        with self.assertRaises(ValidationError), transaction.atomic():
            etapa.executores.add(estrangeiro)
        self.assertEqual(list(etapa.executores.values_list('pk', flat=True)), [proprio.pk])
        with self.assertRaises(ValidationError), transaction.atomic():
            estrangeiro.etapas_cronograma.add(etapa)

    def test_dependencias_rejeitam_self_ciclo_e_outro_cronograma(self):
        primeira = self.etapa()
        segunda = self.etapa(ordem=2)
        terceira = self.etapa(ordem=3)
        segunda.predecessoras.add(primeira)
        terceira.predecessoras.add(segunda)
        for etapa, anterior in (
            (primeira, primeira), (primeira, terceira),
            (primeira, Etapa.objects.create(cronograma=self.outro_cronograma, titulo='Estrangeira fictícia')),
        ):
            with self.subTest(etapa=etapa.pk, anterior=anterior.pk):
                with self.assertRaises(ValidationError), transaction.atomic():
                    etapa.predecessoras.add(anterior)
        self.assertEqual(primeira.predecessoras.count(), 0)
        with self.assertRaises(ValidationError), transaction.atomic():
            terceira.sucessoras.add(primeira)

    def test_datas_reais_status_e_execucao_sao_validados_sem_preenchimento_automatico(self):
        hoje = timezone.localdate()
        etapa = self.etapa()
        etapa.status = Etapa.Status.EM_ANDAMENTO
        with self.assertRaises(ValidationError):
            etapa.save()
        etapa.inicio_real = hoje
        etapa.percentual = 25
        etapa.save()
        etapa.status = Etapa.Status.CONCLUIDA
        etapa.percentual = 100
        with self.assertRaises(ValidationError):
            etapa.save()
        etapa.fim_real = hoje
        etapa.save()
        etapa.refresh_from_db()
        self.assertEqual(etapa.percentual, 100)
        self.assertEqual(etapa.fim_real, hoje)
        etapa.fim_real = hoje + timedelta(days=1)
        with self.assertRaises(ValidationError):
            etapa.save()

    def test_nao_iniciada_bloqueada_e_percentual_exigem_dados_coerentes(self):
        etapa = self.etapa()
        etapa.percentual = 10
        with self.assertRaises(ValidationError):
            etapa.save()
        etapa.percentual = 0
        etapa.status = Etapa.Status.BLOQUEADA
        with self.assertRaises(ValidationError):
            etapa.save()
        etapa.motivo_bloqueio = 'Aguardando liberação fictícia'
        etapa.save()
        self.assertIsNone(etapa.inicio_real)
        self.assertIsNone(etapa.fim_real)
        etapa.duracao_dias = 0
        with self.assertRaises(ValidationError):
            etapa.save()

    def test_nao_exclui_execucao_ou_etapa_usada_como_predecessora(self):
        primeira = self.etapa()
        segunda = self.etapa(ordem=2)
        segunda.predecessoras.add(primeira)
        with self.assertRaises(ValidationError):
            primeira.delete()
        segunda.predecessoras.clear()
        primeira.status = Etapa.Status.EM_ANDAMENTO
        primeira.inicio_real = timezone.localdate()
        primeira.save()
        with self.assertRaises(ValidationError):
            primeira.delete()
        segunda.delete()
        self.assertTrue(Etapa.objects.filter(pk=primeira.pk).exists())

    def test_nao_transfere_etapas_ou_cronogramas_entre_tickets(self):
        etapa = self.etapa()
        etapa.cronograma = self.outro_cronograma
        with self.assertRaises(ValidationError):
            etapa.save()
        self.cronograma.ticket = self.outro_ticket
        self.cronograma.calendario = self.outro_calendario
        with self.assertRaises(ValidationError):
            self.cronograma.save()
