"""Exercita os backfills com modelos históricos, sem rebaixar o schema do banco."""
from decimal import Decimal
from importlib import import_module
from types import SimpleNamespace

from django.db import connection, transaction
from django.db.migrations.loader import MigrationLoader
from django.test import TestCase


class MigracaoComposicaoEPrecosTests(TestCase):
    def setUp(self):
        loader = MigrationLoader(connection)
        self.legado = loader.project_state([
            ('insumos', '0009_insumos_empresa'),
            ('tickets', '0038_pagamentos_datas_financeiras'),
        ]).apps
        self.atual = loader.project_state([
            ('insumos', '0010_insumo_composicao'),
            ('tickets', '0039_itemorcamento_precos_registrados'),
        ]).apps
        self.schema_editor = SimpleNamespace(connection=connection)
        Empresa = self.legado.get_model('core', 'Empresa')
        self.empresa = Empresa.objects.create(nome_fantasia='Migração fictícia A', razao_social='Migração A', cnpj='00.000.000/0000-81')
        self.outra_empresa = Empresa.objects.create(nome_fantasia='Migração fictícia B', razao_social='Migração B', cnpj='00.000.000/0000-82')
        Ticket = self.legado.get_model('tickets', 'Ticket')
        self.ticket = Ticket.objects.create(ticket='COMPMIG001', empresa_id=self.empresa.pk, descricao='Atendimento legado fictício')
        Orcamento = self.legado.get_model('tickets', 'Orcamento')
        self.orcamento = Orcamento.objects.create(
            ticket_orcamento_id=self.ticket.pk, orcamento='Proposta legada fictícia',
            descricao='Escopo legado', valor_total=Decimal('999.99'),
        )
        self.Insumo = self.legado.get_model('insumos', 'Insumos')
        self.Item = self.legado.get_model('tickets', 'ItemOrcamento')

    def migrar_componentes(self):
        import_module('insumos.migrations.0010_insumo_composicao').criar_componentes_legados(self.atual, self.schema_editor)

    def migrar_precos(self):
        import_module('tickets.migrations.0039_itemorcamento_precos_registrados').registrar_precos_disponiveis(self.atual, self.schema_editor)

    def test_preserva_precos_disponiveis_zero_ausentes_e_tipo_legado_sem_vazar_outra_empresa(self):
        ids = {}
        for codigo, tipo, preco, quantidade in (
            ('LEGAM001', 'M', Decimal('12.50'), Decimal('2.50')),
            ('LEGAO001', 'O', None, Decimal('3.00')),
            ('LEGAE001', 'E', Decimal('0.00'), Decimal('1.00')),
            ('LEGAZ001', 'Z', Decimal('7.00'), Decimal('2.00')),
        ):
            insumo = self.Insumo.objects.create(
                empresa_id=self.empresa.pk, insumo=f'Legado fictício {codigo}', codigo=codigo,
                tipo=tipo, unidade='M2', valor_unit=preco,
            )
            ids[codigo] = self.Item.objects.create(orcamento_id=self.orcamento.pk, item_id=insumo.pk, quant=quantidade).pk
        estrangeiro = self.Insumo.objects.create(
            empresa_id=self.outra_empresa.pk, insumo='Preço privado legado', codigo='LEGAP001',
            tipo='M', unidade='UN', valor_unit=Decimal('98765.43'),
        )
        item_estrangeiro = self.Item.objects.create(orcamento_id=self.orcamento.pk, item_id=estrangeiro.pk)
        removido = self.Item.objects.create(orcamento_id=self.orcamento.pk, item=None)
        self.migrar_componentes()
        self.migrar_precos()
        Componente = self.atual.get_model('insumos', 'InsumoComponente')
        Item = self.atual.get_model('tickets', 'ItemOrcamento')
        Orcamento = self.atual.get_model('tickets', 'Orcamento')
        self.assertEqual(Componente.objects.count(), 5)
        material = Item.objects.get(pk=ids['LEGAM001'])
        self.assertEqual(material.valor_unitario, Decimal('12.50'))
        self.assertEqual(material.dados_insumo['componentes'], [{'tipo': 'M', 'valor_unit': '12.50'}])
        self.assertEqual(material.dados_insumo['empresa_id'], self.empresa.pk)
        self.assertEqual(material.dados_insumo['unidade'], 'M2')
        ausente = Item.objects.get(pk=ids['LEGAO001'])
        self.assertIsNone(ausente.valor_unitario)
        self.assertEqual(ausente.dados_insumo['componentes'], [{'tipo': 'O', 'valor_unit': None}])
        self.assertEqual(Item.objects.get(pk=ids['LEGAE001']).valor_unitario, Decimal('0.00'))
        self.assertEqual(Item.objects.get(pk=ids['LEGAZ001']).dados_insumo['componentes'], [{'tipo': 'Z', 'valor_unit': '7.00'}])
        for pk in (item_estrangeiro.pk, removido.pk):
            item = Item.objects.get(pk=pk)
            self.assertIsNone(item.valor_unitario)
            self.assertIsNone(item.dados_insumo)
        self.assertEqual(Orcamento.objects.get(pk=self.orcamento.pk).valor_total, Decimal('45.25'))

    def test_total_gravado_arredonda_apenas_a_soma_em_centavos(self):
        insumo = self.Insumo.objects.create(
            empresa_id=self.empresa.pk, insumo='Fracionário legado', codigo='LEGAF001',
            tipo='M', unidade='UN', valor_unit=Decimal('0.50'),
        )
        self.Item.objects.create(orcamento_id=self.orcamento.pk, item_id=insumo.pk, quant=Decimal('0.01'))
        self.migrar_componentes()
        self.migrar_precos()
        Orcamento = self.atual.get_model('tickets', 'Orcamento')
        self.assertEqual(Orcamento.objects.get(pk=self.orcamento.pk).valor_total, Decimal('0.01'))

    def test_overflow_legado_interrompe_sem_truncar_preco_ou_publicar_totais_parciais(self):
        insumo = self.Insumo.objects.create(
            empresa_id=self.empresa.pk, insumo='Limite monetário legado', codigo='LEGAL001',
            tipo='M', unidade='UN', valor_unit=Decimal('12.50'),
        )
        item = self.Item.objects.create(orcamento_id=self.orcamento.pk, item_id=insumo.pk, quant=Decimal('8000000.00'))
        self.migrar_componentes()
        with self.assertRaisesRegex(RuntimeError, f'orçamento ID {self.orcamento.pk}'):
            with transaction.atomic():
                self.migrar_precos()
        Item = self.atual.get_model('tickets', 'ItemOrcamento')
        Orcamento = self.atual.get_model('tickets', 'Orcamento')
        self.assertIsNone(Item.objects.get(pk=item.pk).valor_unitario)
        self.assertIsNone(Item.objects.get(pk=item.pk).dados_insumo)
        self.assertEqual(Orcamento.objects.get(pk=self.orcamento.pk).valor_total, Decimal('999.99'))
