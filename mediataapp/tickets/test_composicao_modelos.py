"""Composição do catálogo e preços registrados nas propostas são independentes."""
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase

from insumos.models import InsumoComponente, Insumos
from usuarios.test_helpers import criar_empresa
from .models import ItemOrcamento, Orcamento, Ticket


class ComposicaoEPrecosRegistradosTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.empresa = criar_empresa('Composição fictícia A', '00.000.000/0000-71')
        cls.outra_empresa = criar_empresa('Composição fictícia B', '00.000.000/0000-72')
        cls.ticket = Ticket.objects.create(empresa=cls.empresa, ticket='COMPDOM001', descricao='Proposta fictícia')
        cls.orcamento = Orcamento.objects.create(ticket_orcamento=cls.ticket, orcamento='Composição fictícia', descricao='Escopo fictício')

    def insumo(self, valor='20.00', tipo='M', empresa=None):
        return Insumos.objects.create(
            empresa=empresa or self.empresa, insumo='Pintura fictícia', tipo=tipo,
            unidade='M2', valor_unit=Decimal(valor) if valor is not None else None,
        )

    def test_cadastro_simples_preserva_tipo_preco_ausente_zero_e_componente(self):
        for valor in ('20.00', '0.00', None):
            with self.subTest(valor=valor):
                insumo = self.insumo(valor)
                componente = insumo.componentes.get()
                self.assertEqual(componente.tipo, 'M')
                self.assertEqual(componente.valor_unit, insumo.valor_unit)
                self.assertEqual(insumo.componentes_precos(), [{'tipo': 'M', 'valor_unit': insumo.valor_unit}])
                self.assertEqual(insumo.preco_parcial, valor is None)

    def test_composicao_soma_por_unidade_e_pode_voltar_a_um_tipo(self):
        insumo = self.insumo()
        insumo.salvar_composicao([
            {'tipo': 'O', 'valor_unit': Decimal('30.00')},
            {'tipo': 'M', 'valor_unit': Decimal('20.00')},
            {'tipo': 'E', 'valor_unit': Decimal('5.00')},
        ])
        insumo.refresh_from_db()
        self.assertEqual(insumo.tipo, 'C')
        self.assertEqual(insumo.valor_unit, Decimal('55.00'))
        self.assertEqual(insumo.descricao_tipos, 'Material + Mão de Obra + Equipamento')
        self.assertEqual(len(insumo.componentes_precos()), 3)
        self.assertFalse(insumo.preco_parcial)
        insumo.salvar_composicao([{'tipo': 'S', 'valor_unit': Decimal('12.50')}])
        insumo.refresh_from_db()
        self.assertEqual(insumo.tipo, 'S')
        self.assertEqual(insumo.valor_unit, Decimal('12.50'))
        self.assertEqual(insumo.componentes.count(), 1)

    def test_composicoes_invalidas_nao_deixam_alteracoes_parciais(self):
        insumo = self.insumo()
        invalidos = [
            [], [{'tipo': 'C', 'valor_unit': '10'}],
            [{'tipo': 'M', 'valor_unit': '1'}, {'tipo': 'M', 'valor_unit': '2'}],
            [{'tipo': 'M', 'valor_unit': '-0.01'}],
            [{'tipo': 'M', 'valor_unit': 'NaN'}],
            [{'tipo': 'M', 'valor_unit': 'Infinity'}],
            [{'tipo': 'M', 'valor_unit': '1.001'}],
            [{'tipo': 'M', 'valor_unit': '100000000.00'}],
            [{'tipo': 'M', 'valor_unit': '99999999.99'}, {'tipo': 'O', 'valor_unit': '0.01'}],
        ]
        for componentes in invalidos:
            with self.subTest(componentes=componentes):
                with self.assertRaises(ValidationError):
                    insumo.salvar_composicao(componentes)
                insumo.refresh_from_db()
                self.assertEqual(insumo.tipo, 'M')
                self.assertEqual(insumo.valor_unit, Decimal('20.00'))
                self.assertEqual(insumo.componentes.count(), 1)
                self.assertEqual(insumo.componentes.get().valor_unit, Decimal('20.00'))

    def test_alteracao_simples_por_save_sincroniza_o_componente(self):
        insumo = self.insumo()
        insumo.tipo = 'O'
        insumo.valor_unit = Decimal('45.50')
        insumo.save(update_fields=['tipo', 'valor_unit'])
        self.assertEqual(list(insumo.componentes.values_list('tipo', 'valor_unit')), [('O', Decimal('45.50'))])

    def test_edicao_direta_dos_componentes_recalcula_tipo_e_total(self):
        insumo = self.insumo()
        mao_obra = InsumoComponente.objects.create(insumo=insumo, tipo='O', valor_unit=Decimal('30.00'))
        insumo.refresh_from_db()
        self.assertEqual((insumo.tipo, insumo.valor_unit), ('C', Decimal('50.00')))
        mao_obra.valor_unit = Decimal('35.00')
        mao_obra.save(update_fields=['valor_unit'])
        insumo.refresh_from_db()
        self.assertEqual(insumo.valor_unit, Decimal('55.00'))
        mao_obra.delete()
        insumo.refresh_from_db()
        self.assertEqual((insumo.tipo, insumo.valor_unit), ('M', Decimal('20.00')))

    def test_componente_nao_pode_ser_transferido_de_insumo(self):
        insumo = self.insumo()
        outro = self.insumo('15.00')
        componente = insumo.componentes.get()
        componente.insumo = outro
        with self.assertRaises(ValidationError):
            componente.save()
        insumo.refresh_from_db()
        outro.refresh_from_db()
        self.assertEqual(insumo.valor_unit, Decimal('20.00'))
        self.assertEqual(outro.valor_unit, Decimal('15.00'))

    def test_total_de_composicao_nao_pode_ser_sobrescrito_sem_trocar_componentes(self):
        insumo = self.insumo()
        insumo.salvar_composicao([{'tipo': 'M', 'valor_unit': '20'}, {'tipo': 'O', 'valor_unit': '30'}])
        insumo.valor_unit = Decimal('1.00')
        insumo.save()
        insumo.refresh_from_db()
        self.assertEqual(insumo.valor_unit, Decimal('50.00'))
        self.assertEqual(insumo.tipo, 'C')

    def test_item_registra_composicao_e_editar_quantidade_preserva_preco(self):
        insumo = self.insumo()
        insumo.salvar_composicao([{'tipo': 'M', 'valor_unit': '20'}, {'tipo': 'O', 'valor_unit': '30'}])
        item = ItemOrcamento.objects.create(orcamento=self.orcamento, item=insumo, quant=Decimal('2.50'))
        dados_originais = item.dados_insumo
        self.assertEqual(item.valor_unitario, Decimal('50.00'))
        self.assertEqual(item.subtotal_orcado, Decimal('125.0000'))
        insumo.salvar_composicao([{'tipo': 'M', 'valor_unit': '100'}, {'tipo': 'O', 'valor_unit': '200'}])
        item.quant = Decimal('3.00')
        item.save(update_fields=['quant'])
        item.refresh_from_db()
        self.assertEqual(item.dados_insumo, dados_originais)
        self.assertEqual(item.valor_unitario, Decimal('50.00'))
        self.assertEqual(item.subtotal_orcado, Decimal('150.0000'))
        atual = ItemOrcamento.objects.create(orcamento=self.orcamento, item=insumo)
        self.assertEqual(atual.valor_unitario, Decimal('300.00'))

    def test_exclusao_do_catalogo_preserva_descricao_unidade_e_preco_da_proposta(self):
        insumo = self.insumo()
        item = ItemOrcamento.objects.create(orcamento=self.orcamento, item=insumo, quant=Decimal('2.00'))
        codigo = insumo.codigo
        insumo.delete()
        item.refresh_from_db()
        dados = item.dados_para_orcamento()
        self.assertTrue(dados['valido'])
        self.assertTrue(dados['removido'])
        self.assertEqual(dados['descricao'], 'Pintura fictícia')
        self.assertEqual(dados['codigo'], codigo)
        self.assertEqual(dados['unidade'], 'M2')
        self.assertEqual(item.subtotal_orcado, Decimal('40.0000'))

    def test_preco_zero_e_composicao_parcial_sao_distintos(self):
        insumo = self.insumo('0.00')
        zero = ItemOrcamento.objects.create(orcamento=self.orcamento, item=insumo)
        self.assertEqual(zero.valor_unitario, Decimal('0.00'))
        self.assertFalse(zero.dados_para_orcamento()['parcial'])
        insumo.salvar_composicao([{'tipo': 'M', 'valor_unit': '20'}, {'tipo': 'O', 'valor_unit': None}])
        parcial = ItemOrcamento.objects.create(orcamento=self.orcamento, item=insumo, quant=Decimal('2.00'))
        self.assertTrue(parcial.dados_para_orcamento()['parcial'])
        self.assertEqual(parcial.valor_unitario, Decimal('20.00'))
        self.assertEqual(parcial.subtotal_orcado, Decimal('40.0000'))
        self.assertEqual(parcial.dados_para_orcamento()['componentes'][1]['valor_unit'], None)

    def test_catalogo_estrangeiro_ou_item_sem_orcamento_nao_exporta_dados(self):
        estrangeiro = self.insumo('98765.43', empresa=self.outra_empresa)
        for orcamento, catalogo in ((self.orcamento, estrangeiro), (None, estrangeiro), (self.orcamento, None)):
            with self.subTest(orcamento=orcamento, catalogo=catalogo):
                item = ItemOrcamento.objects.create(orcamento=orcamento, item=catalogo)
                dados = item.dados_para_orcamento()
                self.assertFalse(dados['valido'])
                self.assertEqual(dados['descricao'], '')
                self.assertEqual(dados['componentes'], [])
                self.assertIsNone(item.valor_unitario)
                self.assertIsNone(item.subtotal_orcado)

    def test_troca_explicita_do_catalogo_registra_preco_do_novo_item(self):
        insumo = self.insumo()
        outro = self.insumo('75.00', tipo='S')
        item = ItemOrcamento.objects.create(orcamento=self.orcamento, item=insumo)
        item.item = outro
        item.save(update_fields=['item'])
        item.refresh_from_db()
        self.assertEqual(item.valor_unitario, Decimal('75.00'))
        self.assertEqual(item.dados_para_orcamento()['tipo'], 'S')

    def test_troca_de_orcamento_na_mesma_empresa_preserva_preco(self):
        insumo = self.insumo()
        item = ItemOrcamento.objects.create(orcamento=self.orcamento, item=insumo)
        insumo.valor_unit = Decimal('100.00')
        insumo.save(update_fields=['valor_unit'])
        outro = Orcamento.objects.create(ticket_orcamento=self.ticket, orcamento='Outro orçamento', descricao='Outro escopo')
        item.orcamento = outro
        item.save(update_fields=['orcamento'])
        item.refresh_from_db()
        self.assertEqual(item.valor_unitario, Decimal('20.00'))
        self.assertTrue(item.dados_para_orcamento()['valido'])

    def test_troca_de_orcamento_para_outra_empresa_nao_transporta_dados(self):
        insumo = self.insumo()
        item = ItemOrcamento.objects.create(orcamento=self.orcamento, item=insumo)
        ticket = Ticket.objects.create(empresa=self.outra_empresa, ticket='COMPDOM002', descricao='Outro atendimento')
        outro = Orcamento.objects.create(ticket_orcamento=ticket, orcamento='Outra empresa', descricao='Outro escopo')
        item.orcamento = outro
        item.save(update_fields=['orcamento'])
        item.refresh_from_db()
        self.assertIsNone(item.dados_insumo)
        self.assertIsNone(item.valor_unitario)
        self.assertFalse(item.dados_para_orcamento()['valido'])

    def test_tipo_legado_desconhecido_preserva_o_valor_sem_reclassificacao(self):
        insumo = self.insumo('7.00', tipo='Z')
        item = ItemOrcamento.objects.create(orcamento=self.orcamento, item=insumo)
        dados = item.dados_para_orcamento()
        self.assertEqual(dados['tipo'], 'Z')
        self.assertEqual(dados['componentes'], [{'tipo': 'Z', 'valor_unit': Decimal('7.00')}])
        self.assertEqual(item.subtotal_orcado, Decimal('7.0000'))
