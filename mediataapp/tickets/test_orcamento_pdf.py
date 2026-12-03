"""A planilha PDF usa os dados cadastrados, sem inventar preços ou etapas."""

import base64
from datetime import date, datetime, timezone as datetime_timezone
from decimal import Decimal
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.models import User
from django.template.loader import render_to_string
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rolepermissions.roles import assign_role
from weasyprint import HTML

from clientes.models import Cliente
from insumos.models import Insumos
from usuarios.test_helpers import criar_empresa, vincular_usuario
from .models import ItemOrcamento, Orcamento, Pagamentos, Ticket
from .orcamento_pdf import (
    bloquear_recursos_externos, montar_contexto_orcamento_pdf,
    montar_contexto_orcamentos_pdf,
)
from .reports import ticket_report


class LinhasPlanilha(HTMLParser):
    def __init__(self):
        super().__init__()
        self.linhas = []
        self.linha = None
        self.celula = None

    def handle_starttag(self, tag, attrs):
        if tag == 'tr' and 'item-orcamento' in dict(attrs).get('class', '').split():
            self.linha = []
        elif tag == 'td' and self.linha is not None:
            self.celula = []

    def handle_data(self, data):
        if self.celula is not None:
            self.celula.append(data)

    def handle_endtag(self, tag):
        if tag == 'td' and self.celula is not None:
            self.linha.append(' '.join(''.join(self.celula).split()))
            self.celula = None
        elif tag == 'tr' and self.linha is not None:
            self.linhas.append(self.linha)
            self.linha = None


@override_settings(TIME_ZONE='America/Sao_Paulo', LANGUAGE_CODE='pt-br')
class OrcamentoPDFTests(TestCase):
    moedas_linha = (
        'unit_material', 'unit_mao_obra', 'unit_outros', 'subtotal_material',
        'subtotal_mao_obra', 'subtotal_outros', 'total',
    )

    @classmethod
    def setUpTestData(cls):
        # A primeira empresa e a primeira na ordem alfabética são deliberadamente outras.
        cls.outra_empresa = criar_empresa('AAA Fornecedor que não atende este ticket', '00.000.000/0000-31')
        cls.empresa = criar_empresa('ZZZ Fornecedor correto do ticket', '00.000.000/0000-32')
        cls.gerente = cls.usuario('gerente_planilha_pdf', 'gerente', cls.empresa)
        cls.outro_gerente = cls.usuario('gerente_planilha_estrangeira', 'gerente', cls.outra_empresa)
        cls.operador = cls.usuario('operador_planilha_pdf', 'operador', cls.empresa)
        cls.assinante = cls.usuario('assinante_planilha_pdf', 'assinante')
        cls.cliente_user = cls.usuario('cliente_planilha_pdf', 'cliente', cls.empresa)
        cls.colaborador_user = cls.usuario('colaborador_planilha_pdf', 'colaborador', cls.empresa)
        cls.admin = User.objects.create_superuser(
            username='admin_planilha_pdf', email='admin-planilha@example.invalid', password=None,
        )
        cls.cliente = Cliente.objects.create(
            empresa=cls.empresa, nome_razao_social='Cliente fictício da obra', cpf_cnpj='00000000031',
            endereco='Rua fictícia da obra', numero='25', complemento='Sala 3',
            bairro='Centro fictício', cidade='Olinda', estado='PE', cep='50000-000',
        )
        cls.cliente_estrangeiro = Cliente.objects.create(
            empresa=cls.outra_empresa, nome_razao_social='Cliente privado de outra empresa',
            cpf_cnpj='00000000032', endereco='ENDERECO-PRIVADO-OUTRA-EMPRESA', numero='99',
        )
        cls.ticket = Ticket.objects.create(
            ticket='ORCPDF001', empresa=cls.empresa, usuario=cls.operador,
            cliente=cls.cliente, descricao='Atendimento fictício para planilha',
        )
        cls.ticket_estrangeiro = Ticket.objects.create(
            ticket='ORCPDF002', empresa=cls.outra_empresa, usuario=cls.outro_gerente,
            descricao='Atendimento privado de outra empresa',
        )
        cls.sem_orcamento = Ticket.objects.create(
            ticket='ORCPDF003', empresa=cls.empresa, usuario=cls.operador,
            descricao='Atendimento sem orçamento',
        )
        cls.orcamento = Orcamento.objects.create(
            ticket_orcamento=cls.ticket, orcamento='Reforma fictícia da unidade',
            descricao='Escopo cadastrado do orçamento', valor_total=Decimal('999.99'),
        )
        cadastro = datetime(2026, 10, 1, 1, 30, tzinfo=datetime_timezone.utc)
        Orcamento.objects.filter(pk=cls.orcamento.pk).update(data_criacao=cadastro)
        cls.orcamento.refresh_from_db()
        cls.itens = {}
        for codigo, tipo, preco, quantidade in (
            ('MAT001', 'M', '12.50', '2.50'),
            ('MAO001', 'O', '40.00', '1.50'),
            ('SER001', 'S', '8.10', '3.00'),
            ('EQU001', 'E', '5.00', '2.00'),
            ('TAX001', 'T', '2.50', '1.00'),
            ('MAT002', 'M', '0.29', '0.33'),
            ('ZERO001', 'M', '0.00', '1.00'),
        ):
            catalogo = Insumos.objects.create(
                empresa=cls.empresa, codigo=codigo, insumo=f'Insumo fictício {codigo}',
                tipo=tipo, unidade='UN', valor_unit=Decimal(preco),
            )
            cls.itens[codigo] = ItemOrcamento.objects.create(
                orcamento=cls.orcamento, item=catalogo, quant=Decimal(quantidade),
            )

    @classmethod
    def usuario(cls, nome, papel, empresa=None):
        usuario = User.objects.create_user(username=nome)
        assign_role(usuario, papel)
        if empresa is not None:
            vincular_usuario(usuario, empresa)
        return usuario

    def setUp(self):
        local = timezone.override('America/Sao_Paulo')
        local.__enter__()
        self.addCleanup(local.__exit__, None, None, None)
        self.client.force_login(self.gerente)
        self.url = reverse('gerar_pdf_orcamento', kwargs={'ticket_id': self.ticket.pk})

    def contexto(self, orcamento=None):
        return montar_contexto_orcamento_pdf(self.ticket, orcamento or self.orcamento)

    def html(self, orcamentos=None):
        context = montar_contexto_orcamentos_pdf(self.ticket, orcamentos or [self.orcamento])
        return render_to_string('tickets/orcamento_pdf.html', context)

    def linhas(self, context):
        return [linha for grupo in context['pdf_grupos'] for linha in grupo['linhas']]

    def snapshot(self):
        return {
            model._meta.label_lower: list(model.objects.order_by('pk').values())
            for model in (Ticket, Orcamento, ItemOrcamento, Insumos, Cliente)
        }

    def test_totais_decimal_separam_materiais_mao_de_obra_e_outros_sem_alterar_dados(self):
        antes = self.snapshot()
        context = self.contexto()
        self.assertEqual(context['pdf_totais'], {
            'total_material': Decimal('31.3457'), 'total_mao_obra': Decimal('60.00'),
            'total_outros': Decimal('36.80'), 'total': Decimal('128.1457'),
        })
        self.assertFalse(context['pdf_parcial'])
        for valor in context['pdf_totais'].values():
            self.assertIsInstance(valor, Decimal)
        por_descricao = {linha['descricao']: linha for linha in self.linhas(context)}
        fracionario = por_descricao['Insumo fictício MAT002']
        self.assertEqual(fracionario['quantidade'], Decimal('0.33'))
        self.assertEqual(fracionario['unit_material'], Decimal('0.29'))
        self.assertEqual(fracionario['subtotal_material'], Decimal('0.0957'))
        self.assertIsNone(fracionario['unit_mao_obra'])
        self.assertIsNone(fracionario['subtotal_mao_obra'])
        for codigo, esperado in (('SER001', '24.30'), ('EQU001', '10.00'), ('TAX001', '2.50')):
            linha = por_descricao[f'Insumo fictício {codigo}']
            self.assertEqual(linha['subtotal_outros'], Decimal(esperado))
            self.assertEqual(linha['total'], Decimal(esperado))
            self.assertIsNone(linha['unit_material'])
            self.assertIsNone(linha['unit_mao_obra'])
            self.assertIsNone(linha['subtotal_material'])
            self.assertIsNone(linha['subtotal_mao_obra'])
        self.assertEqual(self.snapshot(), antes)

    def test_grupos_e_enumeracao_seguem_tipo_financeiro_e_ordem_dos_itens(self):
        grupos = self.contexto()['pdf_grupos']
        self.assertEqual([grupo['numero'] for grupo in grupos], [1, 2, 3, 4, 5])
        self.assertEqual([grupo['titulo'] for grupo in grupos], [
            'Materiais', 'Mão de obra', 'Serviços', 'Equipamentos', 'Taxas',
        ])
        self.assertEqual([linha['numero'] for linha in grupos[0]['linhas']], ['1.1', '1.2', '1.3'])
        self.assertEqual([linha['descricao'] for linha in grupos[0]['linhas']], [
            'Insumo fictício MAT001', 'Insumo fictício MAT002', 'Insumo fictício ZERO001',
        ])
        self.assertEqual([grupo['linhas'][0]['numero'] for grupo in grupos[1:]], ['2.1', '3.1', '4.1', '5.1'])
        for grupo in grupos:
            self.assertEqual(grupo['total'], sum((linha['total'] for linha in grupo['linhas']), Decimal('0')))

    def test_total_exibido_na_planilha_corresponde_ao_total_exibido_no_ticket(self):
        context = self.contexto()
        antes = self.snapshot()
        response = self.client.get(reverse('exibir-ticket', kwargs={'key': self.ticket.key}))
        self.assertEqual(response.status_code, 200)
        centavos = Decimal('0.01')
        self.assertEqual(context['pdf_totais']['total'].quantize(centavos),
                         response.context['total_itens'].quantize(centavos))
        resumo = response.context['resumo_pagamentos']
        self.assertEqual(context['pdf_totais']['total_material'].quantize(centavos),
                         resumo['M']['total_orcado'].quantize(centavos))
        self.assertEqual(context['pdf_totais']['total_mao_obra'].quantize(centavos),
                         resumo['O']['total_orcado'].quantize(centavos))
        outros = sum((resumo[tipo]['total_orcado'] for tipo in ('S', 'E', 'T')), Decimal('0'))
        self.assertEqual(context['pdf_totais']['total_outros'].quantize(centavos), outros.quantize(centavos))
        self.assertEqual(self.snapshot(), antes)

    def test_pdf_completo_arredonda_fracoes_de_centavo_como_planilha(self):
        report = ticket_report(self.ticket)
        self.assertEqual(report['budgets'][0]['total'], 'R$ 128,15')
        self.assertEqual(report['summary'][0][1], 'R$ 128,15')
        item = next(linha for linha in report['budgets'][0]['items']
                    if linha['name'] == 'Insumo fictício MAT002')
        self.assertEqual(item['subtotal'], 'R$ 0,10')

    def test_cabecalho_usa_orcamento_empresa_do_ticket_endereco_do_cliente_e_data_local(self):
        cabecalho = self.contexto()['pdf_cabecalho']
        self.assertEqual(cabecalho['obra'], self.orcamento.orcamento)
        self.assertEqual(cabecalho['fornecedor'], self.empresa.razao_social)
        for parte in ('Rua fictícia da obra', '25', 'Sala 3', 'Olinda/PE', '50000-000'):
            self.assertIn(parte, cabecalho['local'])
        self.assertEqual(cabecalho['data_base'], date(2026, 9, 30))
        self.assertEqual(cabecalho['area_construida'], '')
        self.assertEqual(cabecalho['area_salao'], '')
        html = self.html()
        self.assertIn(self.empresa.razao_social, html)
        self.assertIn('30/09/2026', html)
        self.assertNotIn(self.outra_empresa.razao_social, html)
        self.assertNotIn(self.cliente_estrangeiro.endereco, html)

    def test_local_sem_cliente_ou_com_cliente_estrangeiro_fica_vazio_sem_fallback(self):
        for cliente in (None, self.cliente_estrangeiro):
            with self.subTest(cliente=cliente.pk if cliente else None):
                self.ticket.cliente = cliente
                cabecalho = self.contexto()['pdf_cabecalho']
                self.assertEqual(cabecalho['local'], '')
                self.assertEqual(cabecalho['area_construida'], '')
                self.assertEqual(cabecalho['area_salao'], '')
                self.assertNotIn(self.cliente_estrangeiro.endereco, self.html())

    def test_preco_ausente_e_item_removido_ficam_vazios_e_marcam_total_parcial(self):
        sem_preco = Insumos.objects.create(
            empresa=self.empresa, codigo='SEMPR001', insumo='Material ainda sem preço',
            tipo='M', unidade='UN', valor_unit=None,
        )
        ItemOrcamento.objects.create(orcamento=self.orcamento, item=sem_preco, quant=Decimal('2.00'))
        ItemOrcamento.objects.create(orcamento=self.orcamento, item=None, quant=Decimal('3.00'))
        context = self.contexto()
        linhas = self.linhas(context)
        ausente = next(linha for linha in linhas if linha['descricao'] == sem_preco.insumo)
        removida = next(linha for linha in linhas if linha['removido'])
        for linha in (ausente, removida):
            self.assertTrue(linha['preco_ausente'])
            self.assertTrue(all(linha[campo] is None for campo in self.moedas_linha))
        self.assertEqual(removida['descricao'], '')
        self.assertEqual(removida['unidade'], '')
        self.assertTrue(context['pdf_parcial'])
        self.assertEqual(context['pdf_totais']['total'], Decimal('128.1457'))
        html = self.html()
        self.assertIn('ORÇAMENTO PARCIAL', html)
        self.assertIn('TOTAL PARCIAL', html)
        parser = LinhasPlanilha()
        parser.feed(html)
        for numero in (ausente['numero'], removida['numero']):
            celulas = next(linha for linha in parser.linhas if linha[0] == numero)
            self.assertEqual(len(celulas), 11)
            self.assertEqual(celulas[4:], [''] * 7)

    def test_zero_real_e_renderizado_como_zero_e_nao_confundido_com_preco_ausente(self):
        context = self.contexto()
        linha = next(linha for linha in self.linhas(context) if linha['descricao'] == 'Insumo fictício ZERO001')
        self.assertFalse(linha['preco_ausente'])
        self.assertEqual(linha['unit_material'], Decimal('0'))
        self.assertEqual(linha['total'], Decimal('0'))
        parser = LinhasPlanilha()
        parser.feed(self.html())
        celulas = next(item for item in parser.linhas if item[0] == linha['numero'])
        self.assertIn('0,00', celulas[4])
        self.assertIn('0,00', celulas[10])
        self.assertEqual(celulas[5], '')
        self.assertEqual(celulas[6], '')

    def test_catalogo_estrangeiro_nao_exporta_descricao_unidade_ou_preco(self):
        insumo = Insumos.objects.create(
            empresa=self.outra_empresa, codigo='PRIV001', insumo='DESCRICAO-PRIVADA-OUTRA-EMPRESA',
            tipo='M', unidade='UN', valor_unit=Decimal('98765.43'),
        )
        ItemOrcamento.objects.create(orcamento=self.orcamento, item=insumo)
        context = self.contexto()
        linha = next(linha for linha in self.linhas(context) if linha['preco_ausente'])
        self.assertFalse(linha['removido'])
        self.assertEqual(linha['descricao'], '')
        self.assertEqual(linha['unidade'], '')
        self.assertIsNone(linha['total'])
        self.assertTrue(context['pdf_parcial'])
        self.assertNotIn(insumo.insumo, self.html())
        report = ticket_report(self.ticket)
        self.assertNotIn(insumo.insumo, str(report['budgets']))
        self.assertEqual(report['budgets'][0]['total'], 'R$ 128,15')

    def test_textos_do_orcamento_e_insumos_sao_escapados_no_html(self):
        self.orcamento.orcamento = '<script>alert("obra")</script>'
        self.orcamento.descricao = '<img src=x onerror=alert(1)>'
        catalogo = self.itens['MAT001'].item
        catalogo.insumo = '<script>alert("insumo")</script>'
        catalogo.save(update_fields=['insumo'])
        # O texto do catálogo só é copiado quando o item entra no orçamento.
        ItemOrcamento.objects.create(orcamento=self.orcamento, item=catalogo)
        html = self.html()
        self.assertNotIn('<script>', html)
        self.assertNotIn('<img src=x', html)
        self.assertIn('&lt;script&gt;', html)
        self.assertIn('&lt;img', html)

    def test_orcamentos_multiplos_mantem_cada_cabecalho_e_total_sem_descartar_itens(self):
        segundo = Orcamento.objects.create(
            ticket_orcamento=self.ticket, orcamento='Complemento fictício da obra',
            descricao='Escopo próprio do segundo orçamento', valor_total=Decimal('777.77'),
        )
        ItemOrcamento.objects.create(orcamento=segundo, item=self.itens['MAT001'].item, quant=Decimal('2.00'))
        antes = self.snapshot()
        context = montar_contexto_orcamentos_pdf(self.ticket, [self.orcamento, segundo])
        documentos = context['pdf_orcamentos']
        self.assertEqual([doc['referencia_orcamento']['id'] for doc in documentos], [self.orcamento.pk, segundo.pk])
        self.assertEqual([doc['pdf_cabecalho']['obra'] for doc in documentos], [self.orcamento.orcamento, segundo.orcamento])
        self.assertEqual([doc['pdf_totais']['total'] for doc in documentos], [Decimal('128.1457'), Decimal('25.00')])
        html = render_to_string('tickets/orcamento_pdf.html', context)
        self.assertIn(segundo.orcamento, html)
        self.assertIn(self.orcamento.orcamento, html)
        self.assertIn('25,00', html)
        self.assertEqual(self.snapshot(), antes)
        with patch('tickets.views.HTML') as renderer:
            renderer.return_value.write_pdf.return_value = b'%PDF-simulado'
            response = self.client.get(self.url)
            self.assertEqual(response.status_code, 200)
            exportado = renderer.call_args.kwargs['string']
            self.assertIn(segundo.orcamento, exportado)
            self.assertIn(self.orcamento.orcamento, exportado)

    def test_builder_rejeita_orcamento_de_outro_ticket(self):
        orcamento = Orcamento.objects.create(
            ticket_orcamento=self.ticket_estrangeiro, orcamento='Privado', descricao='Privado',
        )
        with self.assertRaises(ValueError):
            self.contexto(orcamento)

    @patch('tickets.views.HTML')
    def test_exportacao_exige_login_perfil_financeiro_e_ticket_da_empresa(self, renderer):
        renderer.return_value.write_pdf.return_value = b'%PDF-simulado'
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)
        for usuario in (self.operador, self.assinante, self.cliente_user, self.colaborador_user):
            self.client.force_login(usuario)
            self.assertEqual(self.client.get(self.url).status_code, 403)
        self.client.force_login(self.outro_gerente)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        renderer.assert_not_called()
        for usuario in (self.gerente, self.admin):
            self.client.force_login(usuario)
            self.assertEqual(self.client.get(self.url).status_code, 200)

    @patch('tickets.views.HTML')
    def test_pdf_sem_orcamento_retorna_404_e_post_e_rejeitado(self, renderer):
        sem_orcamento = reverse('gerar_pdf_orcamento', kwargs={'ticket_id': self.sem_orcamento.pk})
        self.assertEqual(self.client.get(sem_orcamento).status_code, 404)
        self.assertEqual(self.client.post(self.url).status_code, 405)
        renderer.assert_not_called()

    def test_pdf_real_e_a4_paisagem_com_todos_os_orcamentos_e_sem_alterar_dados(self):
        segundo = Orcamento.objects.create(
            ticket_orcamento=self.ticket, orcamento='Segunda planilha fictícia', descricao='Escopo complementar',
        )
        ItemOrcamento.objects.create(orcamento=segundo, item=self.itens['MAT001'].item)
        antes = self.snapshot()
        html = self.html([self.orcamento, segundo])
        self.assertIn('src="data:image/png;base64,', html)
        self.assertEqual(html.count('Responsável / Operador'), 2)
        documento = HTML(
            string=html, url_fetcher=bloquear_recursos_externos,
        ).render()
        self.assertGreaterEqual(len(documento.pages), 2)
        for pagina in documento.pages:
            self.assertGreater(pagina.width, pagina.height)
            self.assertAlmostEqual(pagina.width, 297 / 25.4 * 96, places=1)
            self.assertAlmostEqual(pagina.height, 210 / 25.4 * 96, places=1)
        self.assertTrue(documento.write_pdf().startswith(b'%PDF-'))
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.content.startswith(b'%PDF-'))
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertIn('attachment;', response['Content-Disposition'])
        self.assertIn('private', response['Cache-Control'])
        self.assertIn('no-store', response['Cache-Control'])
        self.assertIn('Cookie', response['Vary'])
        head = self.client.head(self.url)
        self.assertEqual(head.status_code, 200)
        self.assertEqual(head.content, b'')
        self.assertEqual(head['Content-Type'], 'application/pdf')
        self.assertIn('no-store', head['Cache-Control'])
        self.assertEqual(self.snapshot(), antes)

    def test_assinatura_identifica_autor_operacional_pelo_nome_completo_ou_usuario(self):
        self.ticket.usuario = self.operador
        self.operador.first_name = 'Ana'
        self.operador.last_name = 'Operadora'
        context = montar_contexto_orcamentos_pdf(self.ticket, [self.orcamento])
        self.assertEqual(context['pdf_responsavel_nome'], 'Ana Operadora')
        self.assertIn('Ana Operadora', self.html())
        self.operador.first_name = ''
        self.operador.last_name = ''
        context = montar_contexto_orcamentos_pdf(self.ticket, [self.orcamento])
        self.assertEqual(context['pdf_responsavel_nome'], self.operador.username)

    def test_assinatura_prefere_responsavel_que_assumiu_ticket_ao_autor(self):
        self.gerente.first_name = 'Amanda'
        self.gerente.last_name = 'Responsável'
        self.ticket.assumido_por = self.gerente
        self.ticket.usuario = self.operador
        context = montar_contexto_orcamentos_pdf(self.ticket, [self.orcamento])
        self.assertEqual(context['pdf_responsavel_nome'], 'Amanda Responsável')
        html = self.html()
        self.assertIn('Amanda Responsável', html)
        self.assertNotIn(self.operador.username, html)

    def test_assinatura_fica_em_branco_para_autor_sem_responsabilidade_operacional(self):
        sem_empresa = self.usuario('operador_sem_empresa_planilha', 'operador')
        self.ticket.assumido_por = None
        for autor in (
            None, self.assinante, self.cliente_user, self.colaborador_user,
            self.outro_gerente, sem_empresa,
        ):
            with self.subTest(autor=autor.username if autor else None):
                self.ticket.usuario = autor
                context = montar_contexto_orcamentos_pdf(self.ticket, [self.orcamento])
                self.assertEqual(context['pdf_responsavel_nome'], '')
                html = self.html()
                self.assertIn('Responsável / Operador', html)
                if autor is not None:
                    self.assertNotIn(autor.username, html)

    def test_assinatura_nao_expoe_responsavel_de_outra_empresa(self):
        self.ticket.assumido_por = self.outro_gerente
        self.ticket.usuario = self.operador
        context = montar_contexto_orcamentos_pdf(self.ticket, [self.orcamento])
        self.assertEqual(context['pdf_responsavel_nome'], self.operador.username)
        self.assertNotIn(self.outro_gerente.username, self.html())
        self.ticket.usuario = self.assinante
        context = montar_contexto_orcamentos_pdf(self.ticket, [self.orcamento])
        self.assertEqual(context['pdf_responsavel_nome'], '')

    def test_assinatura_aceita_superusuario_autor_do_ticket(self):
        self.admin.first_name = 'Administrador'
        self.admin.last_name = 'Responsável'
        self.ticket.usuario = self.admin
        context = montar_contexto_orcamentos_pdf(self.ticket, [self.orcamento])
        self.assertEqual(context['pdf_responsavel_nome'], 'Administrador Responsável')

    @patch('tickets.views.HTML')
    def test_assinatura_na_exportacao_nao_e_substituida_por_quem_baixou_pdf(self, renderer):
        renderer.return_value.write_pdf.return_value = b'%PDF-simulado'
        self.operador.first_name = 'Operador'
        self.operador.last_name = 'Do Ticket'
        self.operador.save(update_fields=['first_name', 'last_name'])
        self.gerente.first_name = 'Gerente Que Apenas'
        self.gerente.last_name = 'Exportou'
        self.gerente.save(update_fields=['first_name', 'last_name'])
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        html = renderer.call_args.kwargs['string']
        self.assertIn('Operador Do Ticket', html)
        self.assertNotIn('Gerente Que Apenas Exportou', html)

    def test_cada_orcamento_tem_local_de_assinatura_e_nome_e_escapado(self):
        segundo = Orcamento.objects.create(
            ticket_orcamento=self.ticket, orcamento='Complemento com assinatura',
            descricao='Escopo complementar fictício',
        )
        self.operador.first_name = '<img src=x onerror=alert(1)>'
        self.operador.last_name = 'Operador'
        self.ticket.usuario = self.operador
        html = self.html([self.orcamento, segundo])
        self.assertEqual(html.count('Responsável / Operador'), 2)
        self.assertEqual(html.count('&lt;img src=x onerror=alert(1)&gt; Operador'), 2)
        self.assertNotIn('<img src=x onerror=alert(1)>', html)

    def test_logo_mediata_e_incorporada_no_cabecalho_sem_url_externa(self):
        context = montar_contexto_orcamentos_pdf(self.ticket, [self.orcamento])
        uri = context['pdf_logo_data_uri']
        self.assertTrue(uri.startswith('data:image/png;base64,'))
        imagem = base64.b64decode(uri.partition(',')[2], validate=True)
        self.assertTrue(imagem.startswith(b'\x89PNG\r\n\x1a\n'))
        self.assertEqual(
            imagem,
            (Path(settings.BASE_DIR) / 'tickets' / 'assets' / 'logo-mediata.png').read_bytes(),
        )
        html = render_to_string('tickets/orcamento_pdf.html', context)
        self.assertIn(f'src="{uri}"', html)
        recurso = bloquear_recursos_externos(uri)
        try:
            self.assertEqual(recurso['mime_type'], 'image/png')
            self.assertEqual(recurso['file_obj'].read(), imagem)
        finally:
            recurso['file_obj'].close()

    def test_logo_ausente_ou_ilegivel_nao_impede_orcamento_nem_cria_imagem_quebrada(self):
        with TemporaryDirectory(prefix='mediata-pdf-sem-logo-') as diretorio:
            with override_settings(BASE_DIR=Path(diretorio)):
                context = montar_contexto_orcamentos_pdf(self.ticket, [self.orcamento])
                self.assertIsNone(context['pdf_logo_data_uri'])
                html = render_to_string('tickets/orcamento_pdf.html', context)
                self.assertNotIn('<img ', html)
                self.assertIn('Responsável / Operador', html)
                self.assertIn(self.orcamento.orcamento, html)
        with patch('tickets.orcamento_pdf.Path.read_bytes', side_effect=PermissionError):
            context = montar_contexto_orcamentos_pdf(self.ticket, [self.orcamento])
            self.assertIsNone(context['pdf_logo_data_uri'])

    @patch('tickets.orcamento_pdf.default_url_fetcher')
    def test_logo_embutida_nao_libera_leitura_de_arquivos_ou_requisicoes_externas(self, fetcher):
        for url in (
            'https://example.invalid/logo.png', 'http://127.0.0.1/logo.png',
            'file:///tmp/logo.png', 'data:image/svg+xml,<svg></svg>',
        ):
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    bloquear_recursos_externos(url)
        fetcher.assert_not_called()

    def novo_orcamento_composto(self):
        orcamento = Orcamento.objects.create(
            ticket_orcamento=self.ticket, orcamento='Pintura composta fictícia',
            descricao='Materiais, execução e custos de apoio por unidade',
        )
        insumo = Insumos.objects.create(
            empresa=self.empresa, codigo='COMP001', insumo='Pintura composta cadastrada',
            tipo='M', unidade='M2', valor_unit=Decimal('20.00'),
        )
        insumo.salvar_composicao([
            {'tipo': 'M', 'valor_unit': Decimal('20.00')},
            {'tipo': 'O', 'valor_unit': Decimal('30.00')},
            {'tipo': 'S', 'valor_unit': Decimal('4.00')},
            {'tipo': 'E', 'valor_unit': Decimal('5.00')},
            {'tipo': 'T', 'valor_unit': Decimal('1.00')},
        ])
        item = ItemOrcamento.objects.create(
            orcamento=orcamento, item=insumo, quant=Decimal('2.50'),
        )
        return orcamento, insumo, item

    def test_composicao_distribui_categorias_na_mesma_linha_sem_duplicar_total(self):
        orcamento, _, _ = self.novo_orcamento_composto()
        context = self.contexto(orcamento)
        self.assertFalse(context['pdf_parcial'])
        self.assertEqual(context['pdf_totais'], {
            'total_material': Decimal('50.00'), 'total_mao_obra': Decimal('75.00'),
            'total_outros': Decimal('25.00'), 'total': Decimal('150.00'),
        })
        self.assertEqual(len(context['pdf_grupos']), 1)
        self.assertEqual(context['pdf_grupos'][0]['titulo'], 'Composições')
        linhas = self.linhas(context)
        self.assertEqual(len(linhas), 1)
        linha = linhas[0]
        self.assertEqual(linha['unit_material'], Decimal('20.00'))
        self.assertEqual(linha['unit_mao_obra'], Decimal('30.00'))
        self.assertEqual(linha['unit_outros'], Decimal('10.00'))
        self.assertEqual(linha['total'], Decimal('150.00'))
        parser = LinhasPlanilha()
        parser.feed(self.html([orcamento]))
        self.assertEqual(len(parser.linhas), 1)
        self.assertEqual(parser.linhas[0][4:], [
            '20,00', '30,00', '10,00', '50,00', '75,00', '25,00', '150,00',
        ])

    def test_pdfs_preservam_composicao_preco_nome_e_unidade_apos_editar_ou_excluir_catalogo(self):
        orcamento, insumo, item = self.novo_orcamento_composto()
        context_antes = self.contexto(orcamento)
        report_antes = next(budget for budget in ticket_report(self.ticket)['budgets']
                            if budget['name'] == orcamento.orcamento)
        for excluir in (False, True):
            if excluir:
                insumo.delete()
            else:
                insumo.salvar_composicao([
                    {'tipo': 'M', 'valor_unit': Decimal('100.00')},
                    {'tipo': 'O', 'valor_unit': Decimal('200.00')},
                ])
                insumo.insumo = 'Nome novo do catálogo'
                insumo.unidade = 'UN'
                insumo.save(update_fields=['insumo', 'unidade'])
            item.refresh_from_db()
            context = self.contexto(orcamento)
            report = next(budget for budget in ticket_report(self.ticket)['budgets']
                          if budget['name'] == orcamento.orcamento)
            self.assertEqual(context['pdf_totais'], context_antes['pdf_totais'])
            linha = self.linhas(context)[0]
            self.assertEqual(linha['descricao'], 'Pintura composta cadastrada')
            self.assertEqual(linha['unidade'], 'M2')
            self.assertEqual(linha['unit_material'], Decimal('20.00'))
            self.assertEqual(linha['unit_mao_obra'], Decimal('30.00'))
            self.assertFalse(context['pdf_parcial'])
            self.assertEqual(report['items'], report_antes['items'])
            self.assertEqual(report['total'], 'R$ 150,00')
            self.assertFalse(report['partial'])
            if excluir:
                self.assertIsNone(item.item_id)

    def test_pdf_completo_detalha_componentes_e_preserva_pagamentos_reais(self):
        orcamento, _, _ = self.novo_orcamento_composto()
        Pagamentos.objects.create(
            ticket_pagamento=self.ticket, tipo='M', valor_pagamento=Decimal('7.00'),
            status_pagamento=True,
        )
        Pagamentos.objects.create(
            ticket_pagamento=self.ticket, tipo='O', valor_pagamento=Decimal('3.00'),
            status_pagamento=False,
        )
        context = ticket_report(self.ticket)
        report = next(budget for budget in context['budgets'] if budget['name'] == orcamento.orcamento)
        self.assertEqual(report['items'][0]['price'], 'R$ 60,00')
        self.assertEqual(report['items'][0]['components'], [
            {'type': 'Material', 'price': 'R$ 20,00'},
            {'type': 'Mão de Obra', 'price': 'R$ 30,00'},
            {'type': 'Serviço', 'price': 'R$ 4,00'},
            {'type': 'Equipamento', 'price': 'R$ 5,00'},
            {'type': 'Taxa', 'price': 'R$ 1,00'},
        ])
        self.assertEqual(context['summary'][1][1], 'R$ 7,00')
        self.assertEqual(context['summary'][2][1], 'R$ 3,00')
        html = render_to_string('tickets/ticket_pdf.html', context)
        for label in ('Material: R$ 20,00', 'Mão de Obra: R$ 30,00', 'Equipamento: R$ 5,00'):
            self.assertIn(label, html)
        self.assertTrue(HTML(string=html).write_pdf().startswith(b'%PDF-'))

    def test_composicao_legada_parcial_soma_so_valores_conhecidos_sem_inventar_precos(self):
        orcamento = Orcamento.objects.create(
            ticket_orcamento=self.ticket, orcamento='Composição legada sem todos os preços',
            descricao='Custos ainda incompletos',
        )
        insumo = Insumos.objects.create(
            empresa=self.empresa, codigo='PARC001', insumo='Insumo composto parcial',
            tipo='M', unidade='UN', valor_unit=Decimal('20.00'),
        )
        insumo.salvar_composicao([
            {'tipo': 'M', 'valor_unit': Decimal('20.00')},
            {'tipo': 'O', 'valor_unit': None},
            {'tipo': 'S', 'valor_unit': None},
            {'tipo': 'E', 'valor_unit': Decimal('5.00')},
            {'tipo': 'T', 'valor_unit': Decimal('0.00')},
        ])
        ItemOrcamento.objects.create(orcamento=orcamento, item=insumo, quant=Decimal('2.50'))
        context = self.contexto(orcamento)
        linha = self.linhas(context)[0]
        self.assertTrue(context['pdf_parcial'])
        self.assertEqual(linha['unit_material'], Decimal('20.00'))
        self.assertIsNone(linha['unit_mao_obra'])
        self.assertEqual(linha['unit_outros'], Decimal('5.00'))
        self.assertEqual(linha['total'], Decimal('62.50'))
        self.assertEqual(context['pdf_totais']['total'], Decimal('62.50'))
        self.assertIn('TOTAL PARCIAL', self.html([orcamento]))
        report = next(budget for budget in ticket_report(self.ticket)['budgets']
                      if budget['name'] == orcamento.orcamento)
        self.assertTrue(report['partial'])
        self.assertEqual(report['total'], 'R$ 62,50')
        self.assertIn({'type': 'Mão de Obra', 'price': 'Não informado'}, report['items'][0]['components'])
        self.assertIn({'type': 'Taxa', 'price': 'R$ 0,00'}, report['items'][0]['components'])
