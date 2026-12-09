"""Envios financeiros usam PDF privado, favorecido selecionado e transporte simulado."""

from copy import deepcopy
from datetime import timedelta
from decimal import Decimal
import time
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rolepermissions.roles import assign_role

from colaborador.models import Colaborador
from tickets.models import Pagamentos, Ticket
from usuarios.test_helpers import criar_empresa, vincular_usuario
from whatsapp.client import EvolutionError
from whatsapp.models import ConexaoWhatsApp, EnvioSolicitacaoPagamentoWhatsApp

from .models import LancamentoManual, SolicitacaoPagamento
from .solicitacoes import cancelar_solicitacao, emitir_solicitacao


@override_settings(
    TIME_ZONE='America/Sao_Paulo',
    EVOLUTION_ENABLED=True,
    EVOLUTION_API_URL='https://evolution.example.invalid/private-payment-root',
    EVOLUTION_API_KEY='chave-ficticia-payment-whatsapp-tests',
    EVOLUTION_WEBHOOK_BASE_URL='https://mediata.example.invalid',
    EVOLUTION_API_TIMEOUT=7,
    SECRET_KEY='assinatura-ficticia-payment-whatsapp-tests',
)
class SolicitacaoWhatsAppIntegrationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.empresa = criar_empresa('Solicitações WhatsApp A', '00.000.000/0000-41')
        cls.outra_empresa = criar_empresa('Solicitações WhatsApp B', '00.000.000/0000-42')
        cls.gerente = cls.usuario('gerente_payment_wa_a', 'gerente', cls.empresa)
        cls.outro_gerente = cls.usuario('gerente_payment_wa_b', 'gerente', cls.outra_empresa)
        cls.operador = cls.usuario('operador_payment_wa', 'operador', cls.empresa)
        cls.colaborador_user = cls.usuario('colaborador_payment_wa', 'colaborador', cls.empresa)
        cls.cliente_user = cls.usuario('cliente_payment_wa', 'cliente', cls.empresa)
        cls.assinante = cls.usuario('assinante_payment_wa', 'assinante')
        cls.admin = User.objects.create_superuser(
            username='admin_payment_wa', email='admin@example.invalid', password=None,
        )
        cls.responsavel_ticket = Colaborador.objects.create(
            empresa=cls.empresa, nome_completo='Responsável operacional fictício',
            cpf='123.456.789-09', telefone='11999990001', ativo=True,
        )
        cls.favorecido = Colaborador.objects.create(
            empresa=cls.empresa, nome_completo='Favorecido selecionado fictício',
            cpf='529.982.247-25', telefone='11988880002', ativo=True,
            tipo_chave_pix='cpf', chave_pix='52998224725',
            banco='BANCO_PRIVADO_DO_FAVORECIDO', agencia='1234', conta='98765-4',
            tipo_conta='corrente',
        )
        cls.externo = Colaborador.objects.create(
            empresa=cls.outra_empresa, nome_completo='FAVORECIDO_EXTERNO_PRIVADO',
            cpf='987.654.321-00', telefone='21988880003', ativo=True,
            tipo_chave_pix='email', chave_pix='externo@example.invalid',
        )
        cls.conexao = ConexaoWhatsApp.objects.create(
            empresa=cls.empresa, instancia_criada=True, estado='conectado',
            webhook_secret='a' * 64,
        )
        cls.outra_conexao = ConexaoWhatsApp.objects.create(
            empresa=cls.outra_empresa, instancia_criada=True, estado='conectado',
        )

    @classmethod
    def usuario(cls, nome, papel, empresa=None):
        user = User.objects.create_user(username=nome)
        assign_role(user, papel)
        if empresa is not None:
            vincular_usuario(user, empresa)
        return user

    def setUp(self):
        self.ticket = Ticket.objects.create(
            empresa=self.empresa, usuario=self.operador,
            colaborador=self.responsavel_ticket,
            descricao='Serviço fictício para envio financeiro',
        )
        self.pagamento = Pagamentos.objects.create(
            ticket_pagamento=self.ticket, tipo='O', valor_pagamento=Decimal('234.56'),
            data_vencimento=timezone.localdate() + timedelta(days=2),
        )
        self.solicitacao, _ = emitir_solicitacao(
            self.gerente, 'ticket', self.pagamento.pk, self.favorecido.pk, 'pix',
            observacoes='Observação fictícia preservada no documento.',
        )
        self.client.force_login(self.gerente)
        bloqueio = patch('requests.request', side_effect=AssertionError('Envio externo proibido nos testes.'))
        self.http = bloqueio.start()
        self.addCleanup(bloqueio.stop)
        provider_patch = patch('whatsapp.payment_services.EvolutionClient')
        self.provider_factory = provider_patch.start()
        self.addCleanup(provider_patch.stop)
        self.provider = self.provider_factory.return_value
        self.provider.estado_instancia.return_value = {
            'instance': {'instanceName': self.conexao.nome_instancia, 'state': 'open'},
        }
        self.provider.enviar_documento.return_value = {
            'key': {'id': 'ID_PAYMENT_FAKE_001', 'remoteJid': '5511988880002@s.whatsapp.net'},
            'status': 'PENDING',
        }
        pdf_patch = patch('financeiro.solicitacao_pdf.gerar_pdf_solicitacao')
        self.pdf = pdf_patch.start()
        self.addCleanup(pdf_patch.stop)
        self.pdf.return_value = b'%PDF-1.7 documento-ficticio-solicitacao'

    def url(self, acao, solicitacao=None):
        return reverse('financeiro:solicitacao-whatsapp-' + acao, kwargs={
            'key': (solicitacao or self.solicitacao).key,
        })

    def previa(self, solicitacao=None):
        response = self.client.get(self.url('previa', solicitacao))
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()['ok'])
        return response

    def enviar(self, token, solicitacao=None):
        return self.client.post(self.url('enviar', solicitacao), {'confirmacao': token})

    def assert_sem_segredos(self, response):
        content = response.content.decode()
        for privado in (
            settings.EVOLUTION_API_KEY, settings.EVOLUTION_API_URL,
            self.conexao.nome_instancia, self.conexao.webhook_secret,
            '5511988880002', '11988880002', 'ID_PAYMENT_FAKE_001',
            self.favorecido.chave_pix, self.favorecido.banco, self.favorecido.conta,
        ):
            self.assertNotIn(privado, content)
        self.assertIn('no-store', response['Cache-Control'])

    def test_previa_referencia_solicitacao_pdf_e_favorecido_sem_http_ou_escrita(self):
        original = deepcopy(self.solicitacao.dados)
        antes = (Pagamentos.objects.count(), SolicitacaoPagamento.objects.count())
        response = self.previa()
        data = response.json()
        self.assertEqual(data['numero_solicitacao'], self.solicitacao.numero)
        self.assertEqual(data['destinatario']['nome'], self.favorecido.nome_completo)
        self.assertIn('0002', data['destinatario']['telefone_mascarado'])
        self.assertNotIn('0001', data['destinatario']['telefone_mascarado'])
        self.assertEqual(data['arquivo_nome'], self.solicitacao.numero + '.pdf')
        self.assertIn(self.solicitacao.numero, data['mensagem'])
        self.assertTrue(data['confirmacao'])
        self.assertIsNone(data['ultimo_envio'])
        self.assertFalse(EnvioSolicitacaoPagamentoWhatsApp.objects.exists())
        self.provider.estado_instancia.assert_not_called()
        self.provider.enviar_documento.assert_not_called()
        self.pdf.assert_not_called()
        self.http.assert_not_called()
        self.assertEqual(antes, (Pagamentos.objects.count(), SolicitacaoPagamento.objects.count()))
        self.solicitacao.refresh_from_db()
        self.assertEqual(original, self.solicitacao.dados)
        self.assert_sem_segredos(response)

    def test_envio_usa_pdf_e_telefone_do_favorecido_da_solicitacao_sem_baixar_debito(self):
        token = self.previa().json()['confirmacao']
        old = Pagamentos.objects.values().get(pk=self.pagamento.pk)
        response = self.enviar(token)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()['ok'])
        self.assertEqual(response.json()['estado'], 'aceito')
        self.provider.enviar_documento.assert_called_once()
        args, kwargs = self.provider.enviar_documento.call_args
        values = list(args) + list(kwargs.values())
        self.assertIn(self.conexao.nome_instancia, values)
        self.assertIn('5511988880002', values)
        self.assertNotIn('5511999990001', values)
        self.assertIn(self.pdf.return_value, values)
        self.assertIn(self.solicitacao.numero + '.pdf', values)
        self.assertEqual(EnvioSolicitacaoPagamentoWhatsApp.objects.count(), 1)
        self.assertEqual(old, Pagamentos.objects.values().get(pk=self.pagamento.pk))
        self.assert_sem_segredos(response)

    def test_nova_previa_usa_telefone_atual_do_mesmo_favorecido(self):
        Colaborador.objects.filter(pk=self.favorecido.pk).update(telefone='(11) 97777-0004')
        token = self.previa().json()['confirmacao']
        response = self.enviar(token)
        self.assertEqual(response.status_code, 200)
        args, kwargs = self.provider.enviar_documento.call_args
        self.assertIn('5511977770004', list(args) + list(kwargs.values()))

    def test_repetir_confirmacao_nao_envia_pdf_duas_vezes(self):
        token = self.previa().json()['confirmacao']
        first = self.enviar(token)
        second = self.enviar(token)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.json()['envio_id'], second.json()['envio_id'])
        self.assertEqual(EnvioSolicitacaoPagamentoWhatsApp.objects.count(), 1)
        self.provider.enviar_documento.assert_called_once()

    def test_telefone_alterado_apos_previa_exige_nova_confirmacao(self):
        token = self.previa().json()['confirmacao']
        Colaborador.objects.filter(pk=self.favorecido.pk).update(telefone='11977770004')
        response = self.enviar(token)
        self.assertIn(response.status_code, (400, 409))
        self.assertFalse(response.json()['ok'])
        self.provider.enviar_documento.assert_not_called()

    def test_solicitacao_cancelada_apos_previa_nao_e_enviada(self):
        token = self.previa().json()['confirmacao']
        cancelar_solicitacao(self.gerente, self.solicitacao.key, 'Revisão fictícia')
        response = self.enviar(token)
        self.assertIn(response.status_code, (400, 409))
        self.provider.enviar_documento.assert_not_called()

    def test_solicitacoes_quitadas_ou_alteradas_nao_tem_previa_enviavel(self):
        for change in (
            {'status_pagamento': True, 'data_pagamento_realizado': timezone.localdate()},
            {'valor_pagamento': Decimal('999.00')},
        ):
            with self.subTest(change=change):
                Pagamentos.objects.filter(pk=self.pagamento.pk).update(**change)
                response = self.client.get(self.url('previa'))
                self.assertIn(response.status_code, (400, 409))
                self.assertFalse(response.json()['ok'])
                Pagamentos.objects.filter(pk=self.pagamento.pk).update(
                    status_pagamento=False, data_pagamento_realizado=None,
                    valor_pagamento=Decimal('234.56'),
                )
        self.assertFalse(EnvioSolicitacaoPagamentoWhatsApp.objects.exists())
        self.provider.enviar_documento.assert_not_called()

    def test_favorecido_sem_telefone_inativo_ou_movido_de_empresa_bloqueia(self):
        for change in ({'telefone': ''}, {'ativo': False}, {'empresa': self.outra_empresa}):
            with self.subTest(change=change):
                Colaborador.objects.filter(pk=self.favorecido.pk).update(**change)
                response = self.client.get(self.url('previa'))
                self.assertIn(response.status_code, (400, 409))
                self.assertFalse(response.json()['ok'])
                Colaborador.objects.filter(pk=self.favorecido.pk).update(
                    telefone='11988880002', ativo=True, empresa=self.empresa,
                )
        self.provider.enviar_documento.assert_not_called()

    def test_whatsapp_desconectado_ou_configuracao_indisponivel_informa_erro_seguro(self):
        ConexaoWhatsApp.objects.filter(pk=self.conexao.pk).update(estado='desconectado')
        response = self.client.get(self.url('previa'))
        self.assertEqual(response.status_code, 503)
        self.assertFalse(response.json()['ok'])
        ConexaoWhatsApp.objects.filter(pk=self.conexao.pk).update(estado='conectado')
        self.provider_factory.side_effect = EvolutionError('unavailable')
        response = self.client.get(self.url('previa'))
        self.assertEqual(response.status_code, 503)
        self.assert_sem_segredos(response)
        self.provider.enviar_documento.assert_not_called()

    def test_confirmacao_invalida_expirada_ou_de_outro_usuario_nao_envia(self):
        token = self.previa().json()['confirmacao']
        response = self.enviar('token-forjado')
        self.assertIn(response.status_code, (400, 409))
        with patch('django.core.signing.time.time', return_value=time.time() + 6 * 60):
            response = self.enviar(token)
        self.assertIn(response.status_code, (400, 409))
        self.client.force_login(self.admin)
        response = self.enviar(token)
        self.assertIn(response.status_code, (400, 409))
        self.provider.enviar_documento.assert_not_called()

    def test_timeout_gera_resultado_incerto_e_repeticao_nao_dispara_novo_envio(self):
        token = self.previa().json()['confirmacao']
        self.provider.enviar_documento.side_effect = EvolutionError('timeout')
        first = self.enviar(token)
        self.assertIn(first.status_code, (409, 502))
        self.assertEqual(first.json()['estado'], 'incerto')
        second = self.enviar(token)
        self.assertIn(second.status_code, (409, 502))
        self.assertEqual(second.json()['estado'], 'incerto')
        self.provider.enviar_documento.assert_called_once()
        self.assertEqual(EnvioSolicitacaoPagamentoWhatsApp.objects.count(), 1)
        self.assert_sem_segredos(first)

    def test_pdf_que_falha_nao_dispara_transporte_externo(self):
        token = self.previa().json()['confirmacao']
        self.pdf.side_effect = RuntimeError('falha fictícia ao renderizar PDF')
        response = self.enviar(token)
        self.assertIn(response.status_code, (409, 500, 502, 503))
        self.assertFalse(response.json()['ok'])
        self.provider.enviar_documento.assert_not_called()

    def test_campos_de_destinatario_forjados_no_post_sao_ignorados(self):
        token = self.previa().json()['confirmacao']
        response = self.client.post(self.url('enviar'), {
            'confirmacao': token, 'telefone': '5521988880003',
            'favorecido': str(self.externo.pk), 'empresa': str(self.outra_empresa.pk),
        })
        self.assertEqual(response.status_code, 200)
        args, kwargs = self.provider.enviar_documento.call_args
        self.assertIn('5511988880002', list(args) + list(kwargs.values()))
        self.assertNotIn('5521988880003', list(args) + list(kwargs.values()))

    def test_operador_demais_perfis_e_outra_empresa_nao_acessam_previa_ou_envio(self):
        for user, status in (
            (self.operador, 403), (self.colaborador_user, 403),
            (self.cliente_user, 403), (self.assinante, 403), (self.outro_gerente, 404),
        ):
            self.client.force_login(user)
            for action, method in (('previa', 'get'), ('enviar', 'post')):
                with self.subTest(user=user.username, action=action):
                    response = getattr(self.client, method)(self.url(action), {'confirmacao': 'forjada'})
                    self.assertEqual(response.status_code, status)
                    self.assertNotIn(self.favorecido.chave_pix, response.content.decode())
        self.assertFalse(EnvioSolicitacaoPagamentoWhatsApp.objects.exists())
        self.provider_factory.assert_not_called()
        self.http.assert_not_called()

    def test_metodos_csrf_e_login_sao_obrigatorios_no_envio(self):
        response = self.client.get(self.url('enviar'))
        self.assertEqual(response.status_code, 405)
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.gerente)
        response = client.post(self.url('enviar'), {'confirmacao': self.previa().json()['confirmacao']})
        self.assertEqual(response.status_code, 403)
        self.client.logout()
        for action in ('previa', 'enviar'):
            response = getattr(self.client, 'get' if action == 'previa' else 'post')(self.url(action), {})
            self.assertIn(response.status_code, (302, 401, 403))
        self.provider.enviar_documento.assert_not_called()

    def test_solicitacao_manual_usa_favorecido_e_empresa_do_lancamento(self):
        manual = LancamentoManual.objects.create(
            empresa=self.empresa, criado_por=self.gerente, operacao='debito',
            descricao='Serviço avulso fictício', contraparte='Texto livre anterior',
            valor=Decimal('321.00'), data_vencimento=timezone.localdate(),
        )
        request, _ = emitir_solicitacao(
            self.gerente, 'manual', manual.pk, self.favorecido.pk, 'transferencia',
        )
        token = self.previa(request).json()['confirmacao']
        response = self.enviar(token, request)
        self.assertEqual(response.status_code, 200)
        self.provider.enviar_documento.assert_called_once()
        manual.refresh_from_db()
        self.assertFalse(manual.liquidado)
        self.assertIsNone(manual.data_quitacao)
