"""Solicitações preservam a origem financeira, os dados conferidos e o escopo."""

from datetime import timedelta
from decimal import Decimal
import time
from unittest.mock import patch

from django.contrib.auth.models import User
from django.db import connection
from django.test import Client, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from rolepermissions.roles import assign_role

from colaborador.models import Colaborador
from tickets.models import Pagamentos, Recebimentos, Ticket
from usuarios.test_helpers import criar_empresa, vincular_usuario

from .models import LancamentoManual, SolicitacaoPagamento


@override_settings(TIME_ZONE='America/Sao_Paulo')
class SolicitacoesPagamentoIntegrationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.empresa = criar_empresa('Solicitações fictícias A', '00.000.000/0000-71')
        cls.outra_empresa = criar_empresa('Solicitações fictícias B', '00.000.000/0000-72')
        cls.gestor = cls.usuario('gestor_solicitacoes_a', 'gerente', cls.empresa)
        cls.operador = cls.usuario('operador_solicitacoes_a', 'operador', cls.empresa)
        cls.outro_gestor = cls.usuario('gestor_solicitacoes_b', 'gerente', cls.outra_empresa)
        cls.assinante = cls.usuario('assinante_solicitacoes', 'assinante')
        cls.admin = User.objects.create_superuser(
            username='admin_solicitacoes', email='admin@example.invalid', password='test-only-password',
        )
        cls.favorecido = Colaborador.objects.create(
            empresa=cls.empresa, tipo_pessoa='PF', nome_completo='João Ferreira',
            cpf='529.982.247-25', banco='Banco fictício do favorecido', agencia='1234',
            conta='000123-4', tipo_conta='corrente',
            tipo_chave_pix='cpf', chave_pix='52998224725',
        )
        cls.favorecido_pj = Colaborador.objects.create(
            empresa=cls.empresa, tipo_pessoa='PJ', razao_social='Oficina Central Serviços LTDA',
            cnpj='11.222.333/0001-81', banco='Banco fictício PJ', agencia='2345',
            conta='004567-8', tipo_conta='poupanca', tipo_chave_pix='email',
            chave_pix='pagamentos@example.invalid',
        )
        cls.incompleto = Colaborador.objects.create(
            empresa=cls.empresa, tipo_pessoa='PF', nome_completo='Cadastro incompleto',
            cpf='111.444.777-35',
        )
        cls.inativo = Colaborador.objects.create(
            empresa=cls.empresa, tipo_pessoa='PF', nome_completo='Favorecido inativo',
            cpf='123.456.789-09', ativo=False,
        )
        cls.externo = Colaborador.objects.create(
            empresa=cls.outra_empresa, tipo_pessoa='PF', nome_completo='FAVORECIDO_EXTERNO_PRIVADO',
            cpf='529.982.247-25', banco='BANCO_EXTERNO_PRIVADO', agencia='9999',
            conta='999999-9', tipo_conta='corrente', tipo_chave_pix='cpf', chave_pix='52998224725',
        )

    @classmethod
    def usuario(cls, username, role, empresa=None):
        user = User.objects.create_user(username=username)
        assign_role(user, role)
        if empresa is not None:
            vincular_usuario(user, empresa)
        return user

    def setUp(self):
        self.hoje = timezone.localdate()
        self.ticket = Ticket.objects.create(
            empresa=self.empresa, usuario=self.operador, colaborador=self.favorecido,
            descricao='Manutenção fictícia do teste de solicitação',
        )
        self.pagamento = Pagamentos.objects.create(
            ticket_pagamento=self.ticket, tipo='O', valor_pagamento=Decimal('1234.56'),
            data_vencimento=self.hoje, status_pagamento=False,
        )
        self.manual = LancamentoManual.objects.create(
            empresa=self.empresa, criado_por=self.gestor, operacao='debito',
            descricao='Despesa avulsa fictícia', contraparte='Nome digitado livremente',
            valor=Decimal('456.78'), data_vencimento=self.hoje,
        )
        self.client.force_login(self.gestor)

    def url_emitir(self, origem='ticket', registro=None):
        registro = registro or (self.pagamento if origem == 'ticket' else self.manual)
        return reverse('financeiro:solicitar-pagamento', kwargs={'origem': origem, 'pk': registro.pk})

    def url_favorecido(self, favorecido=None, origem='ticket', registro=None):
        registro = registro or (self.pagamento if origem == 'ticket' else self.manual)
        return reverse('financeiro:solicitacao-favorecido', kwargs={
            'origem': origem, 'pk': registro.pk,
            'colaborador_id': (favorecido or self.favorecido).pk,
        })

    def preview(self, favorecido=None, forma='pix', origem='ticket', registro=None):
        response = self.client.get(
            self.url_favorecido(favorecido, origem, registro), {'forma_pagamento': forma},
        )
        self.assertEqual(response.status_code, 200)
        return response.json()

    def dados(self, favorecido=None, forma='pix', origem='ticket', registro=None, **kwargs):
        favorecido = favorecido or self.favorecido
        preview = self.preview(favorecido, forma, origem, registro)
        self.assertTrue(preview['completo'], preview)
        dados = {
            'acao': 'emitir', 'favorecido': str(favorecido.pk), 'forma_pagamento': forma,
            'observacoes': 'Serviço fictício conferido pela gestão',
            'confirmar_dados': 'on', 'conferencia_token': preview['conferencia_token'],
        }
        dados.update(kwargs)
        return dados

    def emitir(self, favorecido=None, forma='pix', origem='ticket', registro=None, **kwargs):
        response = self.client.post(
            self.url_emitir(origem, registro),
            self.dados(favorecido, forma, origem, registro, **kwargs),
        )
        self.assertEqual(response.status_code, 302)
        return SolicitacaoPagamento.objects.latest('pk')

    def assert_erro_formulario(self, response):
        self.assertIn(response.status_code, (200, 400, 409))
        self.assertTrue(response.context['form'].errors)

    def test_gets_e_previa_nao_criam_registros_nem_baixam_debito(self):
        before = (SolicitacaoPagamento.objects.count(), Pagamentos.objects.count(), LancamentoManual.objects.count())
        for params in ({}, {'apresentacao': 'modal'}):
            response = self.client.get(self.url_emitir(), params)
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, self.favorecido.nome_completo)
            self.assertNotContains(response, self.externo.nome_completo)
            self.assertNotContains(response, self.externo.banco)
        with CaptureQueriesContext(connection) as queries:
            preview = self.preview()
        self.assertTrue(preview['completo'])
        for query in queries:
            sql = query['sql'].lstrip().upper()
            if sql.startswith(('INSERT', 'UPDATE', 'DELETE')):
                self.assertIn('DJANGO_SESSION', sql)
        self.assertEqual(before, (SolicitacaoPagamento.objects.count(), Pagamentos.objects.count(), LancamentoManual.objects.count()))
        self.pagamento.refresh_from_db()
        self.assertFalse(self.pagamento.status_pagamento)

    def test_emissao_pix_registra_origem_autoria_snapshot_sem_mudar_totais(self):
        before = self.client.get(reverse('financeiro:index')).context['totais'].copy()
        old_payment = Pagamentos.objects.values().get(pk=self.pagamento.pk)
        request = self.emitir()
        self.assertEqual(request.empresa_id, self.empresa.pk)
        self.assertEqual(request.favorecido_id, self.favorecido.pk)
        self.assertEqual(request.pagamento_id, self.pagamento.pk)
        self.assertIsNone(request.lancamento_manual_id)
        self.assertEqual(request.criado_por_id, self.gestor.pk)
        self.assertEqual(request.status, 'emitida')
        self.assertTrue(request.numero.startswith('SP-'))
        self.assertEqual(request.dados['favorecido']['nome'], self.favorecido.nome_completo)
        self.assertEqual(Decimal(request.dados['origem']['valor']), Decimal('1234.56'))
        self.assertEqual(request.dados['pagamento']['forma'], 'pix')
        self.assertEqual(request.dados['pagamento']['chave_pix'], self.favorecido.chave_pix)
        self.assertEqual(old_payment, Pagamentos.objects.values().get(pk=self.pagamento.pk))
        self.assertEqual(before, self.client.get(reverse('financeiro:index')).context['totais'])
        self.assertEqual(Pagamentos.objects.count(), 1)
        self.assertEqual(LancamentoManual.objects.count(), 1)

    def test_emissao_transferencia_pj_manual_preserva_lancamento_unico(self):
        before = LancamentoManual.objects.values().get(pk=self.manual.pk)
        request = self.emitir(self.favorecido_pj, 'transferencia', 'manual')
        self.assertEqual(request.lancamento_manual_id, self.manual.pk)
        self.assertIsNone(request.pagamento_id)
        self.assertEqual(request.dados['favorecido']['nome'], self.favorecido_pj.razao_social)
        self.assertEqual(request.dados['pagamento']['banco'], self.favorecido_pj.banco)
        self.assertEqual(request.dados['pagamento']['agencia'], self.favorecido_pj.agencia)
        self.assertEqual(request.dados['pagamento']['conta'], self.favorecido_pj.conta)
        self.assertNotIn('chave_pix', request.dados['pagamento'])
        self.assertEqual(before, LancamentoManual.objects.values().get(pk=self.manual.pk))

    def test_debito_vencido_pode_ser_solicitado(self):
        self.pagamento.data_vencimento = self.hoje - timedelta(days=3)
        self.pagamento.save(update_fields=['data_vencimento'])
        request = self.emitir()
        self.assertEqual(request.dados['origem']['vencimento'], self.pagamento.data_vencimento.isoformat())

    def test_duplo_post_reaproveita_solicitacao_ativa(self):
        dados = self.dados()
        first = self.client.post(self.url_emitir(), dados)
        second = self.client.post(self.url_emitir(), dados)
        self.assertEqual(first.status_code, 302)
        self.assertEqual(second.status_code, 302)
        self.assertEqual(first.url, second.url)
        self.assertEqual(SolicitacaoPagamento.objects.count(), 1)

    def test_formulario_nao_aceita_empresa_valor_autor_ou_banco_forjados(self):
        request = self.emitir(
            empresa=str(self.outra_empresa.pk), criado_por=str(self.admin.pk),
            valor='0.01', banco='BANCO_FORJADO', chave_pix='conta-forjada@example.invalid',
            dados='{"valor":"0.01","banco":"BANCO_FORJADO"}',
        )
        self.assertEqual(request.empresa_id, self.empresa.pk)
        self.assertEqual(request.criado_por_id, self.gestor.pk)
        self.assertEqual(Decimal(request.dados['origem']['valor']), Decimal('1234.56'))
        self.assertEqual(request.dados['pagamento']['chave_pix'], self.favorecido.chave_pix)
        self.assertNotIn('BANCO_FORJADO', str(request.dados))

    def test_emissao_exige_checkbox_e_token_da_previa(self):
        for modifications in ({'confirmar_dados': ''}, {'conferencia_token': ''}, {'conferencia_token': 'token-forjado'}):
            with self.subTest(modifications=modifications):
                response = self.client.post(self.url_emitir(), self.dados(**modifications))
                self.assert_erro_formulario(response)
                self.assertEqual(SolicitacaoPagamento.objects.count(), 0)

    def test_erro_de_confirmacao_preserva_previa_e_permite_corrigir_a_emissao(self):
        response = self.client.post(self.url_emitir(), self.dados(confirmar_dados=''))
        self.assertEqual(response.status_code, 400)
        self.assertTrue(response.context['form'].errors['confirmar_dados'])
        self.assertIsNotNone(response.context['preview'])
        self.assertEqual(response.context['preview']['favorecido']['nome'], self.favorecido.nome_completo)
        self.assertEqual(response.context['preview']['pagamento']['chave_pix'], self.favorecido.chave_pix)
        self.assertContains(response, 'data-payment-request-errors', status_code=400)
        self.assertContains(response, self.favorecido.chave_pix, status_code=400)
        self.assertFalse(bool(response.context['form']['confirmar_dados'].value()))
        self.assertEqual(SolicitacaoPagamento.objects.count(), 0)
        # Uma conferência posterior deve permitir concluir sem recriar o débito.
        response = self.client.post(self.url_emitir(), self.dados())
        self.assertEqual(response.status_code, 302)
        self.assertEqual(SolicitacaoPagamento.objects.count(), 1)
        self.assertEqual(Pagamentos.objects.count(), 1)
        self.pagamento.refresh_from_db()
        self.assertFalse(self.pagamento.status_pagamento)

    def test_conferir_no_post_mostra_previa_sem_emitir(self):
        response = self.client.post(self.url_emitir(), self.dados(acao='conferir'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(SolicitacaoPagamento.objects.count(), 0)
        self.assertContains(response, self.favorecido.nome_completo)

    def test_dados_bancarios_modificados_apos_previa_exigem_nova_conferencia(self):
        dados = self.dados()
        self.favorecido.chave_pix = 'nova-chave@example.invalid'
        self.favorecido.tipo_chave_pix = 'email'
        self.favorecido.save(update_fields=['chave_pix', 'tipo_chave_pix'])
        response = self.client.post(self.url_emitir(), dados)
        self.assert_erro_formulario(response)
        self.assertEqual(SolicitacaoPagamento.objects.count(), 0)

    def test_valor_modificado_apos_previa_exige_nova_conferencia(self):
        dados = self.dados()
        Pagamentos.objects.filter(pk=self.pagamento.pk).update(valor_pagamento='1500.00')
        response = self.client.post(self.url_emitir(), dados)
        self.assert_erro_formulario(response)
        self.assertEqual(SolicitacaoPagamento.objects.count(), 0)

    def test_token_vinculado_ao_usuario_e_a_origem(self):
        dados = self.dados()
        self.client.force_login(self.admin)
        response = self.client.post(self.url_emitir(), dados)
        self.assert_erro_formulario(response)
        self.client.force_login(self.gestor)
        response = self.client.post(self.url_emitir('manual'), dados)
        self.assert_erro_formulario(response)
        self.assertEqual(SolicitacaoPagamento.objects.count(), 0)

    def test_token_nao_permite_trocar_metodo_ou_favorecido_apos_conferencia(self):
        dados = self.dados()
        for changes in ({'forma_pagamento': 'transferencia'}, {'favorecido': str(self.favorecido_pj.pk)}):
            with self.subTest(changes=changes):
                response = self.client.post(self.url_emitir(), {**dados, **changes})
                self.assert_erro_formulario(response)
                self.assertEqual(SolicitacaoPagamento.objects.count(), 0)

    def test_conferencia_expira_apos_trinta_minutos(self):
        dados = self.dados()
        future = time.time() + 31 * 60
        with patch('django.core.signing.time.time', return_value=future):
            response = self.client.post(self.url_emitir(), dados)
        self.assert_erro_formulario(response)
        self.assertEqual(SolicitacaoPagamento.objects.count(), 0)

    def test_respostas_com_dados_bancarios_proibem_cache(self):
        response = self.client.get(self.url_favorecido(), {'forma_pagamento': 'pix'})
        self.assertEqual(response.status_code, 200)
        self.assertIn('no-store', response['Cache-Control'])
        request = self.emitir()
        response = self.client.get(reverse('financeiro:solicitacao-detalhe', kwargs={'key': request.key}))
        self.assertEqual(response.status_code, 200)
        self.assertIn('no-store', response['Cache-Control'])

    def test_conta_ou_pix_incompletos_aparecem_na_previa_e_bloqueiam_emissao(self):
        for forma in ('pix', 'transferencia'):
            with self.subTest(forma=forma):
                preview = self.preview(self.incompleto, forma)
                self.assertFalse(preview['completo'])
                self.assertTrue(preview['pendencias'])
                response = self.client.post(self.url_emitir(), {
                    'acao': 'emitir', 'favorecido': str(self.incompleto.pk),
                    'forma_pagamento': forma, 'confirmar_dados': 'on',
                    'conferencia_token': preview.get('conferencia_token', ''),
                })
                self.assert_erro_formulario(response)
                self.assertEqual(SolicitacaoPagamento.objects.count(), 0)

    def test_pix_invalido_nao_e_tratado_como_completo(self):
        self.favorecido.tipo_chave_pix = 'email'
        self.favorecido.chave_pix = 'email-invalido'
        self.favorecido.save(update_fields=['tipo_chave_pix', 'chave_pix'])
        preview = self.preview()
        self.assertFalse(preview['completo'])
        self.assertTrue(preview['pendencias'])

    def test_favorecido_inativo_ou_de_outra_empresa_nao_vaza_dados(self):
        for favorecido in (self.inativo, self.externo):
            with self.subTest(favorecido=favorecido.pk):
                response = self.client.get(self.url_favorecido(favorecido), {'forma_pagamento': 'pix'})
                self.assertEqual(response.status_code, 404)
                self.assertNotContains(response, self.externo.banco, status_code=404)
                response = self.client.post(self.url_emitir(), {
                    'acao': 'emitir', 'favorecido': str(favorecido.pk),
                    'forma_pagamento': 'pix', 'confirmar_dados': 'on',
                })
                self.assert_erro_formulario(response)
        self.assertEqual(SolicitacaoPagamento.objects.count(), 0)

    def test_superusuario_tambem_seleciona_favorecido_da_empresa_da_origem(self):
        self.client.force_login(self.admin)
        response = self.client.get(self.url_emitir())
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.favorecido.nome_completo)
        self.assertNotContains(response, self.externo.nome_completo)
        response = self.client.get(self.url_favorecido(self.externo), {'forma_pagamento': 'pix'})
        self.assertEqual(response.status_code, 404)

    def test_pago_credito_e_origem_sem_valor_ou_vencimento_nao_emitem(self):
        dados = self.dados()
        for fields in (
            {'status_pagamento': True, 'data_pagamento_realizado': self.hoje},
            {'valor_pagamento': None}, {'valor_pagamento': Decimal('0')},
            {'data_vencimento': None},
        ):
            with self.subTest(fields=fields):
                Pagamentos.objects.filter(pk=self.pagamento.pk).update(
                    status_pagamento=False, data_pagamento_realizado=None,
                    valor_pagamento='1234.56', data_vencimento=self.hoje,
                )
                Pagamentos.objects.filter(pk=self.pagamento.pk).update(**fields)
                response = self.client.post(self.url_emitir(), dados)
                self.assertIn(response.status_code, (200, 400, 403, 404, 409))
                self.assertEqual(SolicitacaoPagamento.objects.count(), 0)
        self.manual.operacao = 'credito'
        self.manual.save(update_fields=['operacao'])
        response = self.client.post(self.url_emitir('manual'), dados)
        self.assertIn(response.status_code, (400, 404, 409))
        self.assertEqual(SolicitacaoPagamento.objects.count(), 0)

    def test_usuario_sem_gestao_nao_acessa_formulario_previa_detalhe_pdf_ou_cancelamento(self):
        request = self.emitir()
        urls = (
            self.url_emitir(), self.url_favorecido(),
            reverse('financeiro:solicitacao-detalhe', kwargs={'key': request.key}),
            reverse('financeiro:solicitacao-pdf', kwargs={'key': request.key}),
        )
        for user in (self.operador, self.assinante):
            self.client.force_login(user)
            for url in urls:
                with self.subTest(user=user.username, url=url):
                    response = self.client.get(url)
                    self.assertEqual(response.status_code, 403)
                    self.assertNotContains(response, self.favorecido.chave_pix, status_code=403)
            response = self.client.post(self.url_emitir(), {})
            self.assertEqual(response.status_code, 403)
            response = self.client.post(
                reverse('financeiro:solicitacao-cancelar', kwargs={'key': request.key}),
                {'motivo': 'Tentativa sem permissão'},
            )
            self.assertEqual(response.status_code, 403)
        request.refresh_from_db()
        self.assertEqual(request.status, 'emitida')

    def test_outra_empresa_nao_acessa_origem_solicitacao_ou_dados_bancarios(self):
        request = self.emitir()
        self.client.force_login(self.outro_gestor)
        for url in (
            self.url_emitir(), self.url_favorecido(),
            reverse('financeiro:solicitacao-detalhe', kwargs={'key': request.key}),
            reverse('financeiro:solicitacao-pdf', kwargs={'key': request.key}),
        ):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 404)
                self.assertNotContains(response, self.favorecido.chave_pix, status_code=404)
        response = self.client.post(
            reverse('financeiro:solicitacao-cancelar', kwargs={'key': request.key}), {'motivo': 'Tentativa externa'},
        )
        self.assertEqual(response.status_code, 404)

    def test_anonimo_e_encaminhado_ao_login(self):
        request = self.emitir()
        self.client.logout()
        for url in (
            self.url_emitir(), self.url_favorecido(),
            reverse('financeiro:solicitacao-detalhe', kwargs={'key': request.key}),
            reverse('financeiro:solicitacao-pdf', kwargs={'key': request.key}),
        ):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 302)
                self.assertIn('login', response.url)

    def test_cancelamento_exige_post_motivo_e_permite_reemissao_com_historico(self):
        request = self.emitir()
        original = request.dados.copy()
        cancel_url = reverse('financeiro:solicitacao-cancelar', kwargs={'key': request.key})
        response = self.client.get(cancel_url)
        self.assertEqual(response.status_code, 405)
        response = self.client.post(cancel_url, {'motivo': ''})
        self.assertIn(response.status_code, (200, 400))
        request.refresh_from_db()
        self.assertEqual(request.status, 'emitida')
        response = self.client.post(cancel_url, {'motivo': 'Dados conferidos precisam de revisão'})
        self.assertEqual(response.status_code, 302)
        request.refresh_from_db()
        self.assertEqual(request.status, 'cancelada')
        self.assertIsNotNone(request.cancelado_em)
        self.assertEqual(request.cancelado_por_id, self.gestor.pk)
        self.assertEqual(request.dados, original)
        renewed = self.emitir(self.favorecido_pj, 'transferencia')
        self.assertNotEqual(renewed.pk, request.pk)
        self.assertNotEqual(renewed.numero, request.numero)
        self.assertEqual(SolicitacaoPagamento.objects.count(), 2)

    def test_snapshot_preserva_dados_emitidos_apos_alterar_cadastro(self):
        request = self.emitir()
        original = request.dados.copy()
        Colaborador.objects.filter(pk=self.favorecido.pk).update(
            nome_completo='Nome alterado depois', chave_pix='chave-alterada@example.invalid',
        )
        response = self.client.get(reverse('financeiro:solicitacao-detalhe', kwargs={'key': request.key}))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'João Ferreira')
        self.assertContains(response, '52998224725')
        self.assertNotContains(response, 'chave-alterada@example.invalid')
        request.refresh_from_db()
        self.assertEqual(request.dados, original)

    def test_detalhe_identifica_origem_alterada_ou_quitada_sem_reescrever_snapshot(self):
        request = self.emitir()
        original = request.dados.copy()
        Pagamentos.objects.filter(pk=self.pagamento.pk).update(valor_pagamento='2000.00')
        response = self.client.get(reverse('financeiro:solicitacao-detalhe', kwargs={'key': request.key}))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['estado_origem']['alterado'])
        Pagamentos.objects.filter(pk=self.pagamento.pk).update(
            status_pagamento=True, data_pagamento_realizado=self.hoje,
        )
        response = self.client.get(reverse('financeiro:solicitacao-detalhe', kwargs={'key': request.key}))
        self.assertTrue(response.context['estado_origem']['quitado'])
        request.refresh_from_db()
        self.assertEqual(request.dados, original)

    def test_listagem_oferece_solicitacao_para_debito_e_preserva_consulta_posterior(self):
        Recebimentos.objects.create(
            ticket_recebimento=self.ticket, valor_recebimento='100.00', data_vencimento=self.hoje,
        )
        response = self.client.get(reverse('financeiro:index'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.url_emitir())
        self.assertContains(response, self.url_emitir('manual'))
        self.assertContains(response, 'Solicitar pagamento')
        request = self.emitir()
        detail_url = reverse('financeiro:solicitacao-detalhe', kwargs={'key': request.key})
        response = self.client.get(reverse('financeiro:index'))
        self.assertContains(response, detail_url)
        self.assertContains(response, self.favorecido.nome_completo)
        Pagamentos.objects.filter(pk=self.pagamento.pk).update(
            status_pagamento=True, data_pagamento_realizado=self.hoje,
        )
        response = self.client.get(reverse('financeiro:index'))
        self.assertContains(response, detail_url)

    @patch('financeiro.solicitacao_views.HTML')
    def test_pdf_privado_usa_snapshot_download_e_bloqueador_de_recursos(self, renderer):
        request = self.emitir(observacoes='<script>alert("teste")</script>')
        renderer.return_value.write_pdf.return_value = b'%PDF-1.7 fake-test-only'
        response = self.client.get(reverse('financeiro:solicitacao-pdf', kwargs={'key': request.key}))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertIn('attachment;', response['Content-Disposition'])
        self.assertIn(request.numero, response['Content-Disposition'])
        self.assertIn('no-store', response['Cache-Control'])
        kwargs = renderer.call_args.kwargs
        self.assertIn('url_fetcher', kwargs)
        self.assertIn('João Ferreira', kwargs['string'])
        self.assertIn('&lt;script&gt;', kwargs['string'])
        self.assertNotIn('<script>alert', kwargs['string'])
        with self.assertRaises(Exception):
            kwargs['url_fetcher']('https://example.invalid/nao-carregar')

    def test_post_sem_csrf_e_negado(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.gestor)
        response = client.post(self.url_emitir(), self.dados())
        self.assertEqual(response.status_code, 403)
        self.assertEqual(SolicitacaoPagamento.objects.count(), 0)
