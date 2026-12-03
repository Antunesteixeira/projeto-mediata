"""Editar quantidade deve preservar vínculos e manter o total financeiro correto."""

from decimal import Decimal
from urllib.parse import urlsplit
from uuid import uuid4

from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from rolepermissions.roles import assign_role

from insumos.models import Insumos
from usuarios.test_helpers import criar_empresa, vincular_usuario
from .models import HistoricoTicket, ItemOrcamento, Orcamento, Pagamentos, Recebimentos, Ticket


@override_settings(LANGUAGE_CODE='pt-br')
class EditarQuantidadeItemTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.empresa = criar_empresa('Quantidade de teste A', '00.000.000/0000-41')
        cls.outra_empresa = criar_empresa('Quantidade de teste B', '00.000.000/0000-42')
        cls.gerente = cls.usuario('gerente_quantidade_a', 'gerente', cls.empresa)
        cls.outro_gerente = cls.usuario('gerente_quantidade_b', 'gerente', cls.outra_empresa)
        cls.operador = cls.usuario('operador_quantidade', 'operador', cls.empresa)
        cls.colaborador = cls.usuario('colaborador_quantidade', 'colaborador', cls.empresa)
        cls.cliente = cls.usuario('cliente_quantidade', 'cliente', cls.empresa)
        cls.assinante = cls.usuario('assinante_quantidade', 'assinante')
        cls.admin = User.objects.create_superuser(
            username='admin_quantidade', email='admin-quantidade@example.invalid', password=None,
        )
        cls.ticket = Ticket.objects.create(
            ticket='QTDTEST001', empresa=cls.empresa, usuario=cls.operador,
            descricao='Atendimento fictício com orçamento',
        )
        cls.outro_ticket = Ticket.objects.create(
            ticket='QTDTEST002', empresa=cls.empresa, usuario=cls.gerente,
            descricao='Outro atendimento da mesma empresa',
        )
        cls.ticket_estrangeiro = Ticket.objects.create(
            ticket='QTDTEST003', empresa=cls.outra_empresa, usuario=cls.outro_gerente,
            descricao='Atendimento privado de outra empresa',
        )
        cls.orcamento = Orcamento.objects.create(
            ticket_orcamento=cls.ticket, orcamento='Orçamento da quantidade',
            descricao='Materiais e serviço', valor_total=Decimal('37.00'),
        )
        cls.outro_orcamento = Orcamento.objects.create(
            ticket_orcamento=cls.outro_ticket, orcamento='Outro orçamento da empresa',
            descricao='Outro serviço', valor_total=Decimal('25.00'),
        )
        cls.orcamento_estrangeiro = Orcamento.objects.create(
            ticket_orcamento=cls.ticket_estrangeiro, orcamento='Orçamento privado',
            descricao='Serviço privado', valor_total=Decimal('90.00'),
        )
        cls.insumo = Insumos.objects.create(
            empresa=cls.empresa, codigo='QTDINS001', insumo='Material de teste',
            tipo='M', unidade='UN', valor_unit=Decimal('12.50'), quant=15,
        )
        cls.outro_insumo = Insumos.objects.create(
            empresa=cls.empresa, codigo='QTDINS002', insumo='Serviço de teste',
            tipo='S', unidade='UN', valor_unit=Decimal('4.00'), quant=20,
        )
        cls.insumo_estrangeiro = Insumos.objects.create(
            empresa=cls.outra_empresa, codigo='QTDINS003', insumo='Material privado',
            tipo='M', unidade='UN', valor_unit=Decimal('30.00'),
        )
        cls.item = ItemOrcamento.objects.create(
            orcamento=cls.orcamento, item=cls.insumo, quant=Decimal('2.00'),
        )
        cls.outra_linha = ItemOrcamento.objects.create(
            orcamento=cls.orcamento, item=cls.outro_insumo, quant=Decimal('3.00'),
        )
        cls.item_outro_ticket = ItemOrcamento.objects.create(
            orcamento=cls.outro_orcamento, item=cls.insumo, quant=Decimal('2.00'),
        )
        cls.item_estrangeiro = ItemOrcamento.objects.create(
            orcamento=cls.orcamento_estrangeiro, item=cls.insumo_estrangeiro,
            quant=Decimal('3.00'),
        )

    @classmethod
    def usuario(cls, nome, papel, empresa=None):
        usuario = User.objects.create_user(username=nome)
        assign_role(usuario, papel)
        if empresa is not None:
            vincular_usuario(usuario, empresa)
        return usuario

    def setUp(self):
        self.client.force_login(self.gerente)

    def url(self, item=None, ticket=None):
        return reverse('editar-quantidade-item', kwargs={
            'id': (item or self.item).pk, 'key': (ticket or self.ticket).key,
        })

    def snapshot(self):
        return {
            model._meta.label_lower: list(model.objects.order_by('pk').values())
            for model in (
                Ticket, HistoricoTicket, Orcamento, ItemOrcamento,
                Insumos, Pagamentos, Recebimentos,
            )
        }

    def assert_total(self, esperado):
        self.orcamento.refresh_from_db()
        self.assertEqual(self.orcamento.valor_total, Decimal(esperado))

    def registrar_item_com_preco(self, valor):
        """Prepara o preço antes de criar o item, como em uma nova proposta."""
        self.insumo.valor_unit = None if valor is None else Decimal(valor)
        self.insumo.save(update_fields=['valor_unit'])
        self.item.delete()
        self.item = ItemOrcamento.objects.create(
            orcamento=self.orcamento, item=self.insumo, quant=Decimal('2.00'),
        )

    def test_aceita_virgula_e_ponto_com_total_exato_sem_substituir_item(self):
        dados_antes = ItemOrcamento.objects.filter(pk=self.item.pk).values().get()
        catalogo_antes = list(Insumos.objects.order_by('pk').values())
        outra_linha_antes = ItemOrcamento.objects.filter(pk=self.outra_linha.pk).values().get()
        outros_orcamentos_antes = list(Orcamento.objects.exclude(pk=self.orcamento.pk).order_by('pk').values())
        for valor in ('2,50', '2.50'):
            with self.subTest(valor=valor):
                response = self.client.post(self.url(), {'quant': valor})
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.json()['ok'])
                destino = urlsplit(response.json()['redirect_url'])
                self.assertEqual(destino.path, reverse('exibir-ticket', kwargs={'key': self.ticket.key}))
                self.assertEqual(destino.fragment, 'itens-orcamento')
                self.assertEqual(destino.netloc, '')
                self.item.refresh_from_db()
                self.assertEqual(self.item.quant, Decimal('2.50'))
                self.assert_total('43.25')
                dados_depois = ItemOrcamento.objects.filter(pk=self.item.pk).values().get()
                self.assertEqual(dados_depois, {**dados_antes, 'quant': Decimal('2.50')})
        self.assertEqual(list(Insumos.objects.order_by('pk').values()), catalogo_antes)
        self.assertEqual(ItemOrcamento.objects.filter(pk=self.outra_linha.pk).values().get(), outra_linha_antes)
        self.assertEqual(list(Orcamento.objects.exclude(pk=self.orcamento.pk).order_by('pk').values()), outros_orcamentos_antes)

    def test_minimo_positivo_e_aceito_sem_arredondar_quantidade_para_zero(self):
        self.registrar_item_com_preco('100.00')
        response = self.client.post(self.url(), {'quant': '0,01'})
        self.assertEqual(response.status_code, 200)
        self.item.refresh_from_db()
        self.assertEqual(self.item.quant, Decimal('0.01'))
        self.assert_total('13.00')

    def test_quantidades_invalidas_retornam_erros_estruturados_sem_gravacao(self):
        antes = self.snapshot()
        for valor in (
            '', ' ', '0', '0,00', '-1', '-0,01', 'NaN', 'Infinity', '-Infinity',
            'texto', '2,501', '2.501', '0,001', '100000000,00', '100000000.00',
        ):
            with self.subTest(valor=valor):
                response = self.client.post(self.url(), {'quant': valor})
                self.assertEqual(response.status_code, 400)
                dados = response.json()
                self.assertFalse(dados['ok'])
                self.assertTrue(dados['mensagem'])
                erros = dados['errors']['quant']
                self.assertTrue(erros)
                for erro in erros:
                    self.assertTrue(erro['message'])
                    self.assertTrue(erro['code'])
                self.assertEqual(self.snapshot(), antes)

    def test_quantidade_no_limite_decimal_e_valida_quando_total_tambem_cabe(self):
        ItemOrcamento.objects.filter(pk=self.outra_linha.pk).delete()
        self.registrar_item_com_preco('1.00')
        response = self.client.post(self.url(), {'quant': '99999999,99'})
        self.assertEqual(response.status_code, 200)
        self.item.refresh_from_db()
        self.assertEqual(self.item.quant, Decimal('99999999.99'))
        self.assert_total('99999999.99')

    def test_total_acima_do_limite_reverte_quantidade_e_valor_do_orcamento(self):
        antes = self.snapshot()
        # A quantidade cabe em Decimal(10,2), mas o novo total excede 99.999.999,99.
        response = self.client.post(self.url(), {'quant': '8000000,00'})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()['ok'])
        self.assertTrue(response.json()['mensagem'])
        self.assertEqual(self.snapshot(), antes)
        self.item.refresh_from_db()
        self.assertEqual(self.item.quant, Decimal('2.00'))
        self.assert_total('37.00')

    def test_preco_ausente_e_preservado_e_total_soma_apenas_linhas_com_valor(self):
        self.registrar_item_com_preco(None)
        response = self.client.post(self.url(), {'quant': '2,50'})
        self.assertEqual(response.status_code, 200)
        self.item.refresh_from_db()
        self.insumo.refresh_from_db()
        self.assertEqual(self.item.quant, Decimal('2.50'))
        self.assertIsNone(self.insumo.valor_unit)
        self.assert_total('12.00')
        antes_get = self.snapshot()
        response = self.client.get(reverse('exibir-ticket', kwargs={'key': self.ticket.key}))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.snapshot(), antes_get)

    def test_campos_forjados_nao_alteram_catalogo_vinculos_ou_outras_informacoes(self):
        antes = self.snapshot()
        response = self.client.post(self.url(), {
            'quant': '3,20', 'id': self.item_estrangeiro.pk,
            'item': self.insumo_estrangeiro.pk, 'item_id': self.insumo_estrangeiro.pk,
            'orcamento': self.outro_orcamento.pk, 'orcamento_id': self.outro_orcamento.pk,
            'empresa': self.outra_empresa.pk, 'ticket': self.ticket_estrangeiro.pk,
            'valor_unit': '0.01', 'valor_total': '0.01', 'preco': '0.01',
            'data_cadastro': '2000-01-01', 'next': 'https://externo.example.invalid/',
        })
        self.assertEqual(response.status_code, 200)
        depois = self.snapshot()
        esperado_itens = [
            {**linha, 'quant': Decimal('3.20')} if linha['id'] == self.item.pk else linha
            for linha in antes[ItemOrcamento._meta.label_lower]
        ]
        esperado_orcamentos = [
            {**linha, 'valor_total': Decimal('52.00')} if linha['id'] == self.orcamento.pk else linha
            for linha in antes[Orcamento._meta.label_lower]
        ]
        self.assertEqual(depois, {
            **antes, ItemOrcamento._meta.label_lower: esperado_itens,
            Orcamento._meta.label_lower: esperado_orcamentos,
        })
        self.assertEqual(urlsplit(response.json()['redirect_url']).netloc, '')

    def test_apenas_gerente_e_superusuario_podem_editar_quantidade(self):
        antes = self.snapshot()
        for usuario in (self.operador, self.assinante, self.cliente, self.colaborador):
            with self.subTest(usuario=usuario.username):
                self.client.force_login(usuario)
                self.assertEqual(self.client.post(self.url(), {'quant': '9,00'}).status_code, 403)
                self.assertEqual(self.snapshot(), antes)
        self.operador.is_staff = True
        self.operador.save(update_fields=['is_staff'])
        self.client.force_login(self.operador)
        self.assertEqual(self.client.post(self.url(), {'quant': '9,00'}).status_code, 403)
        self.assertEqual(self.snapshot(), antes)
        for usuario, valor, total in (
            (self.gerente, '3,00', '49.50'), (self.admin, '4,00', '62.00'),
        ):
            with self.subTest(usuario=usuario.username):
                self.client.force_login(usuario)
                self.assertEqual(self.client.post(self.url(), {'quant': valor}).status_code, 200)
                self.assert_total(total)

    def test_ids_de_outros_tickets_empresas_e_registros_inexistentes_retornam_404(self):
        antes = self.snapshot()
        for url in (
            self.url(item=self.item_outro_ticket),
            self.url(item=self.item_estrangeiro),
            self.url(item=self.item_estrangeiro, ticket=self.ticket_estrangeiro),
            reverse('editar-quantidade-item', kwargs={'id': 99999999, 'key': self.ticket.key}),
            reverse('editar-quantidade-item', kwargs={'id': self.item.pk, 'key': uuid4()}),
        ):
            with self.subTest(url=url):
                self.assertEqual(self.client.post(url, {'quant': '9,00'}).status_code, 404)
                self.assertEqual(self.snapshot(), antes)
        self.client.force_login(self.outro_gerente)
        self.assertEqual(self.client.post(self.url(), {'quant': '9,00'}).status_code, 404)
        self.assertEqual(self.snapshot(), antes)

    def test_insumo_de_outra_empresa_ou_removido_nao_pode_ser_editado(self):
        linhas = (
            ItemOrcamento.objects.create(orcamento=self.orcamento, item=self.insumo_estrangeiro),
            ItemOrcamento.objects.create(orcamento=self.orcamento, item=None),
            ItemOrcamento.objects.create(orcamento=None, item=self.insumo),
        )
        antes = self.snapshot()
        for linha in linhas:
            with self.subTest(item=linha.pk):
                self.assertEqual(self.client.post(self.url(item=linha), {'quant': '2,50'}).status_code, 404)
                self.assertEqual(self.snapshot(), antes)
        response = self.client.get(reverse('exibir-ticket', kwargs={'key': self.ticket.key}))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, self.url(item=linhas[1]))
        self.assertNotContains(response, self.url(item=linhas[2]))
        self.assertEqual(self.snapshot(), antes)

    def test_login_post_e_csrf_sao_obrigatorios(self):
        antes = self.snapshot()
        self.client.logout()
        for metodo in ('get', 'post'):
            response = getattr(self.client, metodo)(self.url(), {'quant': '2,50'})
            self.assertEqual(response.status_code, 302)
            self.assertIn('/accounts/login/', response.url)
        self.client.force_login(self.gerente)
        self.assertEqual(self.client.get(self.url()).status_code, 405)
        protegido = Client(enforce_csrf_checks=True)
        protegido.force_login(self.gerente)
        self.assertEqual(protegido.post(self.url(), {'quant': '2,50'}).status_code, 403)
        self.assertEqual(self.snapshot(), antes)
        response = protegido.get(reverse('exibir-ticket', kwargs={'key': self.ticket.key}))
        self.assertEqual(response.status_code, 200)
        self.assertIn('csrftoken', protegido.cookies)
        response = protegido.post(self.url(), {
            'quant': '2,50', 'csrfmiddlewaretoken': protegido.cookies['csrftoken'].value,
        })
        self.assertEqual(response.status_code, 200)
        self.assert_total('43.25')

    def test_total_permanece_consistente_ao_adicionar_editar_e_excluir_itens(self):
        response = self.client.post(reverse('exibir-ticket', kwargs={'key': self.ticket.key}), {
            'form_type': 'itemorcamento', 'item': self.outro_insumo.pk, 'quant': '1,50',
        })
        self.assertEqual(response.status_code, 302)
        adicionada = ItemOrcamento.objects.filter(orcamento=self.orcamento).exclude(
            pk__in=(self.item.pk, self.outra_linha.pk),
        ).get()
        self.assertEqual(adicionada.quant, Decimal('1.50'))
        self.assert_total('43.00')
        self.assertEqual(self.client.post(self.url(), {'quant': '2,50'}).status_code, 200)
        self.assert_total('49.25')
        response = self.client.post(reverse('deletar-item', kwargs={
            'id': adicionada.pk, 'key': self.ticket.key,
        }))
        self.assertEqual(response.status_code, 302)
        self.assertFalse(ItemOrcamento.objects.filter(pk=adicionada.pk).exists())
        self.assert_total('43.25')
