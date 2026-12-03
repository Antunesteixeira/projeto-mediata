"""O cadastro composto deve manter os mesmos valores em todo o orçamento."""

from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from rolepermissions.roles import assign_role

from insumos.models import Insumos
from usuarios.test_helpers import criar_empresa, vincular_usuario
from .models import ItemOrcamento, Orcamento, Pagamentos, Recebimentos, Ticket


class ComposicaoTicketIntegrationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.empresa = criar_empresa('Composição de integração', '00.000.000/0000-61')
        cls.gerente = User.objects.create_user(username='gerente_composicao_integracao')
        assign_role(cls.gerente, 'gerente')
        vincular_usuario(cls.gerente, cls.empresa)
        cls.ticket = Ticket.objects.create(
            ticket='COMPINT001', empresa=cls.empresa, usuario=cls.gerente,
            descricao='Atendimento fictício de composição',
        )
        cls.orcamento = Orcamento.objects.create(
            ticket_orcamento=cls.ticket, orcamento='Orçamento composto fictício',
            descricao='Composição e valores registrados',
        )
        cls.insumo = Insumos.objects.create(
            empresa=cls.empresa, tipo='M', insumo='Pintura de demonstração',
            unidade='M2', valor_unit=Decimal('20.00'),
        )
        cls.insumo.salvar_composicao([
            {'tipo': 'M', 'valor_unit': Decimal('20.00')},
            {'tipo': 'O', 'valor_unit': Decimal('30.00')},
            {'tipo': 'E', 'valor_unit': Decimal('5.00')},
        ])

    def setUp(self):
        self.client.force_login(self.gerente)
        self.url = reverse('exibir-ticket', kwargs={'key': self.ticket.key})

    def adicionar(self, quantidade='10'):
        response = self.client.post(self.url, {
            'form_type': 'itemorcamento', 'item': self.insumo.pk, 'quant': quantidade,
        })
        self.assertEqual(response.status_code, 302)
        return ItemOrcamento.objects.get(orcamento=self.orcamento)

    def test_composicao_e_multiplicada_uma_vez_e_totais_ficam_coerentes(self):
        self.adicionar()
        self.orcamento.refresh_from_db()
        self.assertEqual(self.orcamento.valor_total, Decimal('550.00'))
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['total_itens'], Decimal('550.00'))
        resumo = response.context['resumo_pagamentos']
        for tipo, esperado in (('M', '200.00'), ('O', '300.00'), ('E', '50.00')):
            self.assertEqual(resumo[tipo]['total_orcado'], Decimal(esperado))
        self.assertEqual(response.context['resumo_geral']['total_orcado'], Decimal('550.00'))
        self.assertContains(response, 'Pintura de demonstração')
        self.assertContains(response, 'Mão de Obra')
        dashboard = self.client.get(reverse('dashboard'))
        self.assertEqual(dashboard.status_code, 200)
        self.assertContains(dashboard, '550,00')
        relatorio = self.client.get(reverse('relatorios'))
        self.assertEqual(relatorio.status_code, 200)
        self.assertContains(relatorio, '550,00')
        self.assertEqual(Pagamentos.objects.count(), 0)
        self.assertEqual(Recebimentos.objects.count(), 0)

    def test_editar_catalogo_nao_altera_preco_e_quantidade_usa_valor_registrado(self):
        item = self.adicionar()
        dados_originais = item.dados_insumo
        self.insumo.salvar_composicao([
            {'tipo': 'M', 'valor_unit': Decimal('100.00')},
            {'tipo': 'O', 'valor_unit': Decimal('200.00')},
        ])
        response = self.client.get(self.url)
        self.assertEqual(response.context['total_itens'], Decimal('550.00'))
        response = self.client.post(reverse('editar-quantidade-item', kwargs={
            'id': item.pk, 'key': self.ticket.key,
        }), {'quant': '12,50'})
        self.assertEqual(response.status_code, 200)
        item.refresh_from_db()
        self.assertEqual(item.dados_insumo, dados_originais)
        self.assertEqual(item.valor_unitario, Decimal('55.00'))
        self.orcamento.refresh_from_db()
        self.assertEqual(self.orcamento.valor_total, Decimal('687.50'))
        self.client.post(self.url, {'form_type': 'itemorcamento', 'item': self.insumo.pk, 'quant': '1'})
        novo = ItemOrcamento.objects.filter(orcamento=self.orcamento).exclude(pk=item.pk).get()
        self.assertEqual(novo.valor_unitario, Decimal('300.00'))
        self.orcamento.refresh_from_db()
        self.assertEqual(self.orcamento.valor_total, Decimal('987.50'))

    def test_excluir_catalogo_preserva_item_e_permite_ajustar_quantidade(self):
        item = self.adicionar()
        self.insumo.delete()
        response = self.client.get(self.url)
        self.assertContains(response, 'Pintura de demonstração')
        self.assertEqual(response.context['total_itens'], Decimal('550.00'))
        response = self.client.post(reverse('editar-quantidade-item', kwargs={
            'id': item.pk, 'key': self.ticket.key,
        }), {'quant': '2'})
        self.assertEqual(response.status_code, 200)
        self.orcamento.refresh_from_db()
        self.assertEqual(self.orcamento.valor_total, Decimal('110.00'))

    def test_busca_retorna_tipos_e_valores_da_composicao(self):
        response = self.client.get(reverse('buscar-itens'), {'term': 'Pintura'})
        self.assertEqual(response.status_code, 200)
        dados = response.json()[0]
        self.assertEqual(dados['tipo'], 'C')
        self.assertEqual(Decimal(dados['valor_unit']), Decimal('55.00'))
        self.assertIn('Material', dados['tipo_display'])
        self.assertIn('Mão de Obra', dados['tipo_display'])
        self.assertEqual(len(dados['componentes']), 3)

    def test_categoria_legada_desconhecida_e_preservada_em_outros_no_resumo(self):
        legado = Insumos.objects.create(
            empresa=self.empresa, tipo='Z', insumo='Categoria antiga preservada',
            unidade='UN', valor_unit=Decimal('7.00'),
        )
        self.client.post(self.url, {'form_type': 'itemorcamento', 'item': legado.pk, 'quant': '2'})
        response = self.client.get(self.url)
        self.assertEqual(response.context['total_itens'], Decimal('14.00'))
        self.assertEqual(response.context['resumo_geral']['total_orcado'], Decimal('14.00'))
        self.assertEqual(response.context['resumo_pagamentos']['outros']['total_orcado'], Decimal('14.00'))
        self.assertContains(response, 'Outros')

    def test_quantidade_invalida_ou_total_acima_do_limite_nao_salvam_item(self):
        for quantidade in ('0', '-1', 'NaN', 'Infinity', '1.001', '99999999.99'):
            with self.subTest(quantidade=quantidade):
                response = self.client.post(self.url, {
                    'form_type': 'itemorcamento', 'item': self.insumo.pk, 'quant': quantidade,
                })
                self.assertEqual(response.status_code, 302)
                self.assertEqual(ItemOrcamento.objects.filter(orcamento=self.orcamento).count(), 0)
                self.orcamento.refresh_from_db()
                self.assertEqual(self.orcamento.valor_total, Decimal('0.00'))
