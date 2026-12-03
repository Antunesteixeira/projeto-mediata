from copy import deepcopy
from datetime import date
from unittest.mock import patch

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.test import TestCase

from .models import Cronograma, Etapa
from .services import aprovar_linha_base, calcular_cronograma, proximo_dia_util, somar_dias_uteis
from .test_models import criar_contexto_cronograma


class CronogramaServicesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        for nome, valor in criar_contexto_cronograma().items():
            setattr(cls, nome, valor)

    def etapa(self, titulo='Etapa fictícia', **dados):
        return Etapa.objects.create(cronograma=self.cronograma, titulo=titulo, **dados)

    def snapshot(self):
        return {
            model._meta.label_lower: list(model.objects.order_by('pk').values())
            for model in (Cronograma, Etapa)
        }

    def test_duracao_inclui_inicio_e_pula_fim_de_semana_e_feriados(self):
        self.calendario.feriados = ['2026-12-07']
        self.calendario.save()
        self.cronograma.calendario = self.calendario
        self.assertEqual(proximo_dia_util(date(2026, 12, 5), self.calendario), date(2026, 12, 8))
        self.assertEqual(somar_dias_uteis(date(2026, 12, 4), 1, self.calendario), date(2026, 12, 4))
        self.assertEqual(somar_dias_uteis(date(2026, 12, 4), 2, self.calendario), date(2026, 12, 8))
        self.etapa(duracao_dias=2)
        plano = calcular_cronograma(self.cronograma)
        self.assertEqual(plano['inicio'], date(2026, 12, 4))
        self.assertEqual(plano['fim'], date(2026, 12, 8))

    def test_ordem_visual_nao_sequencia_etapas_paralelas(self):
        self.etapa('Compra fictícia', ordem=1, duracao_dias=1)
        self.etapa('Preparação fictícia', ordem=2, duracao_dias=3)
        plano = calcular_cronograma(self.cronograma)
        self.assertEqual([linha['inicio'] for linha in plano['linhas']], [date(2026, 12, 4)] * 2)
        self.assertEqual(plano['fim'], date(2026, 12, 8))

    def test_varias_predecessoras_usam_maior_termino_e_proximo_dia_util(self):
        compra = self.etapa('Compra fictícia', ordem=3, duracao_dias=1)
        preparacao = self.etapa('Preparação fictícia', ordem=2, duracao_dias=3)
        execucao = self.etapa('Execução fictícia', ordem=1, duracao_dias=2)
        execucao.predecessoras.add(compra, preparacao)
        plano = calcular_cronograma(self.cronograma)
        linha = plano['linhas'][0]
        self.assertEqual(linha['etapa'].pk, execucao.pk)
        self.assertEqual(linha['inicio'], date(2026, 12, 9))
        self.assertEqual(linha['fim'], date(2026, 12, 10))
        self.assertEqual({etapa.pk for etapa in linha['aguardando']}, {compra.pk, preparacao.pk})

    def test_inicio_minimo_e_calendario_customizado(self):
        self.calendario.dias_semana = [0, 1, 2, 3, 4, 5]
        self.calendario.save()
        self.cronograma.calendario = self.calendario
        self.etapa(inicio_minimo=date(2026, 12, 5), duracao_dias=2)
        linha = calcular_cronograma(self.cronograma)['linhas'][0]
        self.assertEqual(linha['inicio'], date(2026, 12, 5))
        self.assertEqual(linha['fim'], date(2026, 12, 7))

    def test_motor_rejeita_grafo_inconsistente_mesmo_se_m2m_foi_gravado_diretamente(self):
        primeira = self.etapa()
        segunda = self.etapa(ordem=2)
        through = Etapa.predecessoras.through
        through.objects.bulk_create([
            through(from_etapa_id=primeira.pk, to_etapa_id=segunda.pk),
            through(from_etapa_id=segunda.pk, to_etapa_id=primeira.pk),
        ])
        with self.assertRaises(ValidationError):
            calcular_cronograma(self.cronograma)

    def test_motor_nao_aceita_etapas_de_outro_ticket(self):
        estrangeira = Etapa.objects.create(cronograma=self.outro_cronograma, titulo='Estrangeira fictícia')
        with self.assertRaises(ValidationError):
            calcular_cronograma(self.cronograma, etapas=[estrangeira])

    def test_calculo_nao_grava_e_mantem_real_separado_do_planejamento(self):
        etapa = self.etapa()
        antes = self.snapshot()
        with patch('cronograma.services.timezone.localdate', return_value=date(2026, 12, 10)):
            plano = calcular_cronograma(self.cronograma)
        self.assertTrue(plano['linhas'][0]['atrasada'])
        self.assertTrue(plano['alertas'])
        etapa.refresh_from_db()
        self.assertIsNone(etapa.inicio_real)
        self.assertIsNone(etapa.fim_real)
        self.assertEqual(self.snapshot(), antes)

    def test_aprovacao_preserva_linha_base_ao_replanejar(self):
        etapa = self.etapa(duracao_dias=1)
        aprovado = aprovar_linha_base(self.cronograma, self.gerente)
        original = deepcopy(aprovado.linha_base)
        etapa.duracao_dias = 3
        etapa.save()
        self.cronograma.refresh_from_db()
        plano = calcular_cronograma(self.cronograma)
        self.assertEqual(plano['linhas'][0]['fim_original'], date(2026, 12, 4))
        self.assertEqual(plano['linhas'][0]['fim'], date(2026, 12, 8))
        self.assertEqual(self.cronograma.linha_base, original)
        with self.assertRaises(ValidationError):
            aprovar_linha_base(self.cronograma, self.gerente)
        self.cronograma.linha_base = {}
        with self.assertRaises(ValidationError):
            self.cronograma.save()

    def test_aprovacao_exige_etapas_e_gerente_da_empresa(self):
        with self.assertRaises(ValidationError):
            aprovar_linha_base(self.cronograma, self.gerente)
        self.etapa()
        with self.assertRaises(PermissionDenied):
            aprovar_linha_base(self.cronograma, self.outro_gerente)
        from django.contrib.auth.models import User
        from rolepermissions.roles import assign_role
        from usuarios.test_helpers import vincular_usuario
        operador = User.objects.create_user(username='operador_calendario_fixture')
        assign_role(operador, 'operador')
        vincular_usuario(operador, self.empresa)
        with self.assertRaises(PermissionDenied):
            aprovar_linha_base(self.cronograma, operador)

    def test_percentual_usa_duracao_e_exclui_canceladas(self):
        self.etapa(duracao_dias=1)
        etapa = self.etapa(ordem=2, duracao_dias=3)
        Etapa.objects.filter(pk=etapa.pk).update(status=Etapa.Status.CONCLUIDA, percentual=100,
                                               inicio_real=date(2026, 1, 1), fim_real=date(2026, 1, 2))
        self.etapa(ordem=3, duracao_dias=10, status=Etapa.Status.CANCELADA)
        self.assertEqual(calcular_cronograma(self.cronograma)['percentual'], 75)

    def test_calendario_extremo_tem_limite_de_busca(self):
        self.calendario.feriados = [date(2026, 12, 4).isoformat()]
        with patch('cronograma.services.MAX_DIAS_BUSCA', 1):
            with self.assertRaises(ValidationError):
                proximo_dia_util(date(2026, 12, 4), self.calendario)

    def test_excluir_etapa_planejada_preserva_definicao_aprovada(self):
        etapa = self.etapa()
        aprovar_linha_base(self.cronograma, self.gerente)
        identificador = str(etapa.pk)
        etapa.delete()
        self.cronograma.refresh_from_db()
        plano = calcular_cronograma(self.cronograma)
        self.assertIn(identificador, self.cronograma.linha_base['etapas'])
        self.assertTrue(any('removidas' in alerta for alerta in plano['alertas']))
