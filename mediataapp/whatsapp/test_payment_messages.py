"""Solicitações usam o favorecido escolhido e nenhum envio real nos testes."""

from copy import deepcopy
from datetime import timedelta
from decimal import Decimal
from queue import Queue
from threading import Event, Thread
import time
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied
from django.db import connection, connections
from django.http import Http404
from django.test import TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rolepermissions.roles import assign_role

from colaborador.models import Colaborador
from financeiro.models import LancamentoManual, SolicitacaoPagamento
from financeiro.solicitacoes import cancelar_solicitacao, emitir_solicitacao
from tickets.models import Pagamentos, Ticket
from usuarios.test_helpers import criar_empresa, vincular_usuario
from .client import EvolutionError
from .models import ConexaoWhatsApp, EnvioSolicitacaoPagamentoWhatsApp
from .payment_services import (
    PaymentWhatsAppError, enviar_pagamento, montar_previa_pagamento,
)


WHATSAPP_SETTINGS = {
    'EVOLUTION_ENABLED': True,
    'EVOLUTION_API_URL': 'https://evolution.example.invalid/payment-only',
    'EVOLUTION_API_KEY': 'chave-ficticia-solicitacao-pagamento',
    'EVOLUTION_API_TIMEOUT': 7,
    'SECRET_KEY': 'assinatura-de-confirmacao-ficticia-para-pagamento',
    'TIME_ZONE': 'America/Sao_Paulo',
}
PDF_FICTICIO = b'%PDF-1.7 documento-ficticio-apenas-para-teste'
NOVO_TOKEN = object()


class PaymentWhatsAppFixtures:
    @classmethod
    def usuario(cls, nome, role, empresa=None):
        user = User.objects.create_user(username=nome)
        assign_role(user, role)
        if empresa is not None:
            vincular_usuario(user, empresa)
        return user

    @classmethod
    def criar_cenario(cls):
        cls.empresa = criar_empresa('WhatsApp pagamentos A', '00.000.000/0000-41')
        cls.outra_empresa = criar_empresa('WhatsApp pagamentos B', '00.000.000/0000-42')
        cls.gestor = cls.usuario('gestor_wa_pagamento', 'gerente', cls.empresa)
        cls.operador = cls.usuario('operador_wa_pagamento', 'operador', cls.empresa)
        cls.outro_gestor = cls.usuario('gestor_wa_pagamento_b', 'gerente', cls.outra_empresa)
        cls.assinante = cls.usuario('assinante_wa_pagamento', 'assinante')
        cls.admin = User.objects.create_superuser(username='admin_wa_pagamento', password=None)
        cls.favorecido = Colaborador.objects.create(
            empresa=cls.empresa, nome_completo='Favorecido escolhido da solicitação',
            cpf='529.982.247-25', telefone='11999990001',
            tipo_chave_pix='email', chave_pix='favorecido@example.invalid',
            banco='BANCO_PRIVADO_DO_FAVORECIDO', agencia='1234',
            conta='123456-7', tipo_conta='corrente',
        )
        cls.outro_colaborador = Colaborador.objects.create(
            empresa=cls.empresa, nome_completo='Responsável diferente do ticket',
            cpf='111.444.777-35', telefone='21999990002',
        )
        cls.externo = Colaborador.objects.create(
            empresa=cls.outra_empresa, nome_completo='Favorecido externo',
            cpf='123.456.789-09', telefone='31999990003',
        )
        cls.ticket = Ticket.objects.create(
            empresa=cls.empresa, usuario=cls.gestor, colaborador=cls.outro_colaborador,
            descricao='Serviço fictício do teste de WhatsApp financeiro',
        )
        cls.pagamento = Pagamentos.objects.create(
            ticket_pagamento=cls.ticket, tipo='O', valor_pagamento=Decimal('1234.56'),
            data_vencimento=timezone.localdate() + timedelta(days=2),
        )
        cls.solicitacao, _ = emitir_solicitacao(
            cls.gestor, 'ticket', cls.pagamento.pk, cls.favorecido.pk, 'pix',
            observacoes='Observação preservada no PDF, sem adicionar à legenda.',
        )
        cls.conexao = ConexaoWhatsApp.objects.create(
            empresa=cls.empresa, instancia_criada=True,
            estado=ConexaoWhatsApp.Estado.CONECTADO, webhook_secret='a' * 64,
        )
        ConexaoWhatsApp.objects.create(
            empresa=cls.outra_empresa, instancia_criada=True,
            estado=ConexaoWhatsApp.Estado.CONECTADO,
        )


@override_settings(**WHATSAPP_SETTINGS)
class PaymentWhatsAppTests(PaymentWhatsAppFixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.criar_cenario()

    def setUp(self):
        http = patch('requests.request', side_effect=AssertionError('Envios reais são proibidos nos testes.'))
        self.http = http.start()
        self.addCleanup(http.stop)
        factory = patch('whatsapp.payment_services.EvolutionClient')
        self.factory = factory.start()
        self.addCleanup(factory.stop)
        self.provider = self.factory.return_value
        self.provider.api_key = settings.EVOLUTION_API_KEY
        self.provider.estado_instancia.return_value = {
            'instance': {'instanceName': self.conexao.nome_instancia, 'state': 'open'},
        }
        self.provider.enviar_documento.return_value = {
            'key': {'id': 'ID-DOCUMENTO-FICTICIO', 'remoteJid': '5511999990001@s.whatsapp.net'},
            'status': 'PENDING',
        }
        pdf = patch('financeiro.solicitacao_pdf.gerar_pdf_solicitacao', return_value=PDF_FICTICIO)
        self.pdf = pdf.start()
        self.addCleanup(pdf.stop)

    def previa(self, solicitacao=None, user=None):
        return montar_previa_pagamento(solicitacao or self.solicitacao, user or self.gestor)

    def enviar(self, token=NOVO_TOKEN, solicitacao=None, user=None):
        solicitacao = solicitacao or self.solicitacao
        user = user or self.gestor
        if token is NOVO_TOKEN:
            token = self.previa(solicitacao, user)['confirmacao']
        return enviar_pagamento(solicitacao, user, token)

    def test_previa_usa_favorecido_da_solicitacao_e_nao_responsavel_do_ticket(self):
        with CaptureQueriesContext(connection) as queries:
            dados = self.previa()
        self.assertTrue(dados['ok'])
        self.assertEqual(dados['numero_solicitacao'], self.solicitacao.numero)
        self.assertEqual(dados['arquivo_nome'], self.solicitacao.numero + '.pdf')
        self.assertEqual(dados['destinatario'], {
            'nome': self.favorecido.nome_completo, 'telefone_mascarado': '+55 ** *****-0001',
        })
        self.assertNotIn(self.outro_colaborador.nome_completo, dados['mensagem'])
        self.assertIn('R$ 1.234,56', dados['mensagem'])
        self.assertIn('Mão de Obra', dados['mensagem'])
        self.assertLessEqual(len(dados['mensagem']), 1024)
        for privado in (self.favorecido.cpf, self.favorecido.chave_pix, self.favorecido.banco, self.favorecido.conta):
            self.assertNotIn(privado, dados['mensagem'])
        for privado in ('11999990001', '5511999990001', self.conexao.nome_instancia, self.conexao.webhook_secret, settings.EVOLUTION_API_KEY):
            self.assertNotIn(privado, str(dados))
        self.assertIsNone(dados['ultimo_envio'])
        self.assertEqual(EnvioSolicitacaoPagamentoWhatsApp.objects.count(), 0)
        self.provider.estado_instancia.assert_not_called()
        self.provider.enviar_documento.assert_not_called()
        self.pdf.assert_not_called()
        self.http.assert_not_called()
        for query in queries:
            self.assertTrue(query['sql'].lstrip().upper().startswith('SELECT'), query['sql'])

    def test_envia_pdf_ao_telefone_selecionado_com_legenda_e_sem_baixar_debito(self):
        before = Pagamentos.objects.values().get(pk=self.pagamento.pk)
        snapshot = deepcopy(self.solicitacao.dados)
        body, status = self.enviar()
        self.assertEqual(status, 200)
        self.assertTrue(body['ok'])
        self.assertEqual(body['estado'], 'aceito')
        self.provider.enviar_documento.assert_called_once()
        instancia, numero, pdf, arquivo, legenda = self.provider.enviar_documento.call_args.args
        self.assertEqual(instancia, self.conexao.nome_instancia)
        self.assertEqual(numero, '5511999990001')
        self.assertNotEqual(numero, '5521999990002')
        self.assertEqual(pdf, PDF_FICTICIO)
        self.assertEqual(arquivo, self.solicitacao.numero + '.pdf')
        self.assertIn(self.solicitacao.numero, legenda)
        self.assertEqual(self.pdf.call_args.args[0].pk, self.solicitacao.pk)
        self.assertEqual(Pagamentos.objects.values().get(pk=self.pagamento.pk), before)
        self.solicitacao.refresh_from_db()
        self.assertEqual(self.solicitacao.dados, snapshot)
        registro = EnvioSolicitacaoPagamentoWhatsApp.objects.get()
        self.assertEqual(registro.empresa_id, self.empresa.pk)
        self.assertEqual(registro.favorecido_id, self.favorecido.pk)
        self.assertEqual(registro.usuario_id, self.gestor.pk)
        self.assertEqual(registro.estado, 'aceito')
        for privado in ('11999990001', '5511999990001', self.favorecido.chave_pix, self.favorecido.banco):
            self.assertNotIn(privado, str(EnvioSolicitacaoPagamentoWhatsApp.objects.values().get()))
        self.assertNotIn('ID-DOCUMENTO-FICTICIO', str(body))
        self.http.assert_not_called()

    def test_lancamento_manual_tambem_envia_documento_do_favorecido_escolhido(self):
        manual = LancamentoManual.objects.create(
            empresa=self.empresa, criado_por=self.gestor, operacao='debito',
            descricao='Despesa avulsa fictícia', valor='70.00',
            data_vencimento=timezone.localdate(),
        )
        solicitacao, _ = emitir_solicitacao(
            self.gestor, 'manual', manual.pk, self.favorecido.pk, 'transferencia',
        )
        body, status = self.enviar(solicitacao=solicitacao)
        self.assertEqual(status, 200)
        self.assertTrue(body['ok'])
        manual.refresh_from_db()
        self.assertFalse(manual.liquidado)
        self.assertEqual(LancamentoManual.objects.count(), 1)

    def test_perfis_sem_financeiro_nao_podem_preparar_ou_enviar(self):
        for user in (self.operador, self.assinante):
            with self.subTest(user=user.username):
                with self.assertRaises(PermissionDenied):
                    self.previa(user=user)
                with self.assertRaises(PermissionDenied):
                    self.enviar('token', user=user)
        self.provider.enviar_documento.assert_not_called()
        self.pdf.assert_not_called()

    def test_outra_empresa_nao_pode_preparar_ou_enviar(self):
        with self.assertRaises(Http404):
            self.previa(user=self.outro_gestor)
        with self.assertRaises(Http404):
            self.enviar('token', user=self.outro_gestor)
        self.provider.enviar_documento.assert_not_called()
        self.assertEqual(EnvioSolicitacaoPagamentoWhatsApp.objects.count(), 0)

    def test_favorecido_inativo_externo_ou_sem_telefone_bloqueia_previa(self):
        for fields in (
            {'ativo': False}, {'telefone': None}, {'telefone': '000'},
            {'empresa_id': self.outra_empresa.pk},
        ):
            with self.subTest(fields=fields):
                Colaborador.objects.filter(pk=self.favorecido.pk).update(ativo=True, telefone='11999990001', empresa=self.empresa)
                Colaborador.objects.filter(pk=self.favorecido.pk).update(**fields)
                with self.assertRaises(PaymentWhatsAppError):
                    self.previa()
        self.provider.enviar_documento.assert_not_called()

    def test_solicitacao_cancelada_quitada_ou_origem_alterada_nao_enviam(self):
        token = self.previa()['confirmacao']
        cancelar_solicitacao(self.gestor, self.solicitacao.key, 'Revisão de dados')
        with self.assertRaises(PaymentWhatsAppError):
            self.enviar(token)
        self.solicitacao.status = 'emitida'
        # Atualização direta apenas para exercitar outros estados na fixture.
        SolicitacaoPagamento.objects.filter(pk=self.solicitacao.pk).update(
            status='emitida', cancelado_por=None, cancelado_por_nome='',
            cancelado_em=None, motivo_cancelamento='',
        )
        for changes in (
            {'status_pagamento': True, 'data_pagamento_realizado': timezone.localdate()},
            {'valor_pagamento': Decimal('999.00')},
        ):
            with self.subTest(changes=changes):
                Pagamentos.objects.filter(pk=self.pagamento.pk).update(status_pagamento=False, data_pagamento_realizado=None)
                Pagamentos.objects.filter(pk=self.pagamento.pk).update(**changes)
                with self.assertRaises(PaymentWhatsAppError):
                    self.enviar(token)
        self.provider.enviar_documento.assert_not_called()
        self.assertEqual(EnvioSolicitacaoPagamentoWhatsApp.objects.count(), 0)

    def test_conexao_desconectada_ocupada_ou_inexistente_bloqueia_previa(self):
        for changes in ({'estado': 'desconectado'}, {'instancia_criada': False}, {'operacao_id': '9c33411f-281b-4716-a52d-a3fd8c9e2566'}):
            with self.subTest(changes=changes):
                ConexaoWhatsApp.objects.filter(pk=self.conexao.pk).update(estado='conectado', instancia_criada=True, operacao_id=None)
                ConexaoWhatsApp.objects.filter(pk=self.conexao.pk).update(**changes)
                with self.assertRaises(PaymentWhatsAppError):
                    self.previa()
        self.conexao.delete()
        with self.assertRaises(PaymentWhatsAppError):
            self.previa()
        self.provider.estado_instancia.assert_not_called()

    def test_token_expirado_forjado_ou_de_outro_usuario_nao_faz_envio(self):
        token = self.previa()['confirmacao']
        for bad in ('', 'forjado', token + 'x', None, 'x' * 3000):
            with self.subTest(bad=str(bad)[:20]):
                with self.assertRaises(PaymentWhatsAppError):
                    self.enviar(bad)
        with self.assertRaises(PaymentWhatsAppError):
            self.enviar(token, user=self.admin)
        with patch('django.core.signing.time.time', return_value=time.time() + 6 * 60):
            with self.assertRaises(PaymentWhatsAppError):
                self.enviar(token)
        self.assertEqual(EnvioSolicitacaoPagamentoWhatsApp.objects.count(), 0)
        self.provider.enviar_documento.assert_not_called()

    def test_mudanca_de_telefone_ou_conexao_apos_previa_exige_nova_confirmacao(self):
        token = self.previa()['confirmacao']
        Colaborador.objects.filter(pk=self.favorecido.pk).update(telefone='11999990009')
        with self.assertRaises(PaymentWhatsAppError):
            self.enviar(token)
        Colaborador.objects.filter(pk=self.favorecido.pk).update(telefone='11999990001')
        token = self.previa()['confirmacao']
        ConexaoWhatsApp.objects.filter(pk=self.conexao.pk).update(identificador='37e6adf5-3927-45c8-b9e2-c2f213c432f7')
        with self.assertRaises(PaymentWhatsAppError):
            self.enviar(token)
        self.provider.enviar_documento.assert_not_called()

    def test_cadastro_bancario_alterado_nao_muda_documento_emitido(self):
        token = self.previa()['confirmacao']
        Colaborador.objects.filter(pk=self.favorecido.pk).update(chave_pix='nova-chave@example.invalid', banco='Outro banco')
        body, status = self.enviar(token)
        self.assertEqual(status, 200)
        self.assertTrue(body['ok'])
        self.assertEqual(self.pdf.call_args.args[0].dados['pagamento']['chave_pix'], 'favorecido@example.invalid')

    def test_repetir_token_aceito_nao_envia_documento_novamente(self):
        token = self.previa()['confirmacao']
        first = self.enviar(token)
        with override_settings(EVOLUTION_ENABLED=False):
            second = self.enviar(token)
        self.assertEqual(first, second)
        self.provider.enviar_documento.assert_called_once()
        self.pdf.assert_called_once()
        self.assertEqual(EnvioSolicitacaoPagamentoWhatsApp.objects.count(), 1)

    def test_previa_nova_nao_duplica_envio_aceito_recente(self):
        self.enviar()
        body, status = self.enviar()
        self.assertEqual(status, 409)
        self.assertEqual(body['estado'], 'aceito')
        self.provider.enviar_documento.assert_called_once()
        self.assertEqual(EnvioSolicitacaoPagamentoWhatsApp.objects.count(), 1)

    def test_estado_remoto_desconectado_nao_envia_documento(self):
        token = self.previa()['confirmacao']
        self.provider.estado_instancia.return_value = {'instance': {'state': 'close'}}
        body, status = self.enviar(token)
        self.assertEqual(status, 503)
        self.assertEqual(body['estado'], 'falhou')
        self.provider.enviar_documento.assert_not_called()

    def test_erro_de_status_remoto_nao_envia_documento(self):
        self.provider.estado_instancia.side_effect = EvolutionError('timeout')
        body, status = self.enviar()
        self.assertEqual(status, 503)
        self.assertEqual(body['estado'], 'falhou')
        self.provider.enviar_documento.assert_not_called()

    def test_pdf_invalido_ou_falha_de_render_nao_inicia_envio(self):
        for value in (b'arquivo-invalido', b'%PDF-' + b'x' * (8 * 1024 * 1024), RuntimeError('Detalhe privado')):
            with self.subTest(value=type(value).__name__):
                self.pdf.side_effect = value if isinstance(value, Exception) else None
                self.pdf.return_value = value if isinstance(value, bytes) else PDF_FICTICIO
                body, status = self.enviar()
                self.assertEqual(status, 503)
                self.assertEqual(body['estado'], 'falhou')
        self.provider.enviar_documento.assert_not_called()

    def test_dados_alterados_durante_renderizacao_impedem_envio(self):
        def gerar(_):
            Colaborador.objects.filter(pk=self.favorecido.pk).update(telefone='11999990009')
            return PDF_FICTICIO
        self.pdf.side_effect = gerar
        body, status = self.enviar()
        self.assertEqual(status, 409)
        self.assertEqual(body['estado'], 'falhou')
        self.provider.enviar_documento.assert_not_called()

    def test_registro_ja_existe_antes_de_renderizar_e_enviar_sem_transaction_http(self):
        def gerar(_):
            self.assertEqual(EnvioSolicitacaoPagamentoWhatsApp.objects.get().estado, 'processando')
            return PDF_FICTICIO
        def enviar(*_):
            self.assertEqual(EnvioSolicitacaoPagamentoWhatsApp.objects.get().estado, 'processando')
            return {'key': {'id': 'ID-ACEITO-DEPOIS-DA-RESERVA'}}
        self.pdf.side_effect = gerar
        self.provider.enviar_documento.side_effect = enviar
        self.assertEqual(self.enviar()[1], 200)

    def test_recusa_http_definitiva_registra_falha_sem_retry(self):
        self.provider.enviar_documento.side_effect = EvolutionError(provider_status=400)
        token = self.previa()['confirmacao']
        body, status = self.enviar(token)
        self.assertEqual(status, 502)
        self.assertEqual(body['estado'], 'falhou')
        self.enviar(token)
        self.provider.enviar_documento.assert_called_once()

    def test_timeout_ou_resposta_ambigua_preserva_incerto_e_nao_reenvia(self):
        self.provider.enviar_documento.side_effect = EvolutionError('timeout')
        token = self.previa()['confirmacao']
        body, status = self.enviar(token)
        self.assertEqual(status, 502)
        self.assertEqual(body['estado'], 'incerto')
        self.assertEqual(self.enviar(token)[0]['estado'], 'incerto')
        self.assertEqual(self.enviar()[1], 409)
        self.provider.enviar_documento.assert_called_once()

    def test_resposta_sem_identificador_nao_e_apresentada_como_aceita(self):
        self.provider.enviar_documento.return_value = {'status': 'PENDING'}
        body, status = self.enviar()
        self.assertEqual(status, 502)
        self.assertEqual(body['estado'], 'incerto')
        self.assertEqual(EnvioSolicitacaoPagamentoWhatsApp.objects.get().estado, 'incerto')

    def test_previa_mostra_processamento_antigo_sem_gravar_e_post_recupera_como_incerto(self):
        token = self.previa()['confirmacao']
        # Simula interrupção do processo após a reserva durável.
        with patch('whatsapp.payment_services.EvolutionClient', side_effect=RuntimeError('Interrupção fictícia')):
            with self.assertRaises(RuntimeError):
                self.enviar(token)
        registro = EnvioSolicitacaoPagamentoWhatsApp.objects.get()
        EnvioSolicitacaoPagamentoWhatsApp.objects.filter(pk=registro.pk).update(atualizado_em=timezone.now() - timedelta(minutes=6))
        preview = self.previa()
        self.assertEqual(preview['ultimo_envio']['estado'], 'incerto')
        registro.refresh_from_db()
        self.assertEqual(registro.estado, 'processando')
        body, status = self.enviar(token)
        self.assertEqual(status, 409)
        self.assertEqual(body['estado'], 'incerto')
        registro.refresh_from_db()
        self.assertEqual(registro.estado, 'incerto')
        self.provider.enviar_documento.assert_not_called()


@override_settings(**WHATSAPP_SETTINGS)
class PaymentWhatsAppConcurrencyTests(PaymentWhatsAppFixtures, TransactionTestCase):
    def test_segundo_post_durante_http_nao_repete_documento(self):
        if connection.vendor != 'postgresql':
            self.skipTest('Verifica bloqueios de linha do PostgreSQL.')
        self.criar_cenario()
        started, release = Event(), Event()
        results = Queue()

        def provider_send(*_):
            if connection.in_atomic_block:
                raise AssertionError('A chamada externa não pode segurar transação de banco.')
            started.set()
            if not release.wait(timeout=15):
                raise RuntimeError('Teste sem liberação do envio fictício.')
            return {'key': {'id': 'ID-ENVIO-CONCORRENTE-FICTICIO'}}

        def primeiro(token):
            try:
                user = User.objects.get(pk=self.gestor.pk)
                solicitacao = SolicitacaoPagamento.objects.get(pk=self.solicitacao.pk)
                results.put(enviar_pagamento(solicitacao, user, token))
            except Exception as error:
                results.put(error)
            finally:
                connections.close_all()

        with patch('requests.request', side_effect=AssertionError('Proibido envio real.')), patch('whatsapp.payment_services.EvolutionClient') as factory, patch('financeiro.solicitacao_pdf.gerar_pdf_solicitacao', return_value=PDF_FICTICIO):
            provider = factory.return_value
            provider.estado_instancia.return_value = {'instance': {'state': 'open'}}
            provider.enviar_documento.side_effect = provider_send
            token = montar_previa_pagamento(self.solicitacao, self.gestor)['confirmacao']
            thread = Thread(target=primeiro, args=(token,), daemon=True)
            thread.start()
            try:
                self.assertTrue(started.wait(timeout=10))
                body, status = enviar_pagamento(self.solicitacao, self.gestor, token)
                self.assertEqual(status, 409)
                self.assertEqual(body['estado'], 'processando')
                self.assertEqual(EnvioSolicitacaoPagamentoWhatsApp.objects.count(), 1)
            finally:
                release.set()
                thread.join(timeout=10)
            result = results.get(timeout=5)
            if isinstance(result, Exception):
                raise result
            self.assertEqual(result[1], 200)
            self.assertEqual(result[0]['estado'], 'aceito')
            provider.enviar_documento.assert_called_once()
