"""Integridade, histórico, escopo e concorrência da solicitação de pagamento."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import timedelta
from decimal import Decimal
from threading import Barrier

from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, close_old_connections, connection, connections, transaction
from django.db.models.deletion import ProtectedError
from django.http import Http404
from django.test import TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rolepermissions.roles import assign_role

from colaborador.models import Colaborador
from tickets.models import Pagamentos, Ticket
from usuarios.test_helpers import criar_empresa, vincular_usuario
from .models import LancamentoManual, SolicitacaoPagamento
from .solicitacoes import (
    cancelar_solicitacao, dados_favorecido, emitir_solicitacao,
    estado_origem, obter_origem,
)


class SolicitacaoFixtures:
    @classmethod
    def criar_cenario(cls):
        cls.empresa = criar_empresa('Solicitações A', '00.000.000/0000-61')
        cls.outra_empresa = criar_empresa('Solicitações B', '00.000.000/0000-62')
        cls.gerente = cls.user('gerente_solicitacao_a', 'gerente', cls.empresa)
        cls.outro_gerente = cls.user('gerente_solicitacao_b', 'gerente', cls.outra_empresa)
        cls.operador = cls.user('operador_solicitacao', 'operador', cls.empresa)
        cls.assinante = cls.user('assinante_solicitacao', 'assinante')
        cls.admin = User.objects.create_user(username='admin_solicitacao', is_superuser=True, is_staff=True)
        cls.favorecido = Colaborador.objects.create(
            empresa=cls.empresa, tipo_pessoa='PF', nome_completo='Paulo Teste',
            cpf='123.456.789-01', banco='Banco de demonstração', agencia='1234',
            conta='98765-0', tipo_conta='corrente', tipo_chave_pix='email',
            chave_pix='paulo@example.invalid', data_nascimento='1990-01-01',
            telefone='11999998888', endereco='Endereço não utilizado na solicitação',
        )
        cls.favorecido_externo = Colaborador.objects.create(
            empresa=cls.outra_empresa, tipo_pessoa='PJ', razao_social='Empresa de teste B',
            cnpj='12.345.678/0001-90', tipo_chave_pix='email', chave_pix='empresa@example.invalid',
        )

    @classmethod
    def user(cls, username, role, empresa=None):
        user = User.objects.create_user(username=username)
        assign_role(user, role)
        if empresa is not None:
            vincular_usuario(user, empresa)
        return user

    def manual(self, **kwargs):
        values = {
            'empresa': self.empresa, 'criado_por': self.gerente, 'operacao': 'debito',
            'descricao': 'Serviço de manutenção', 'contraparte': 'Texto livre anterior',
            'valor': Decimal('250.50'), 'data_vencimento': timezone.localdate() - timedelta(days=2),
        }
        values.update(kwargs)
        return LancamentoManual.objects.create(**values)

    def pagamento(self, **kwargs):
        ticket = Ticket.objects.create(
            empresa=self.empresa, usuario=self.gerente, colaborador=self.favorecido,
            descricao='Manutenção fictícia',
        )
        values = {
            'ticket_pagamento': ticket, 'tipo': 'O', 'valor_pagamento': Decimal('125.75'),
            'data_vencimento': timezone.localdate(),
        }
        values.update(kwargs)
        return Pagamentos.objects.create(**values)

    def emitir(self, origem, registro, user=None, favorecido=None, forma='pix', **kwargs):
        return emitir_solicitacao(
            user or self.gerente, origem, registro.pk,
            (favorecido or self.favorecido).pk, forma, **kwargs,
        )


@override_settings(TIME_ZONE='America/Sao_Paulo')
class SolicitacaoPagamentoDomainTests(SolicitacaoFixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.criar_cenario()

    def test_manual_vencido_emite_documento_sem_criar_ou_quitar_debito(self):
        manual = self.manual()
        before = list(LancamentoManual.objects.values())
        solicitacao, criada = self.emitir('manual', manual, observacoes='Conferir dados antes do pagamento.')
        self.assertTrue(criada)
        self.assertEqual(list(LancamentoManual.objects.values()), before)
        self.assertEqual(Pagamentos.objects.count(), 0)
        self.assertEqual(solicitacao.status, 'emitida')
        self.assertEqual(solicitacao.criado_por, self.gerente)
        self.assertEqual(solicitacao.empresa, self.empresa)
        self.assertEqual(solicitacao.favorecido, self.favorecido)
        self.assertRegex(solicitacao.numero, r'^SP-\d{4}-\d{6,}$')
        self.assertEqual(solicitacao.dados['origem']['valor'], '250.50')
        self.assertEqual(solicitacao.dados['origem']['vencimento'], manual.data_vencimento.isoformat())
        self.assertEqual(solicitacao.dados['empresa']['documento'], self.empresa.cnpj)
        self.assertEqual(solicitacao.dados['solicitante']['nome'], self.gerente.username)
        self.assertEqual(solicitacao.dados['observacoes'], 'Conferir dados antes do pagamento.')

    def test_pagamento_ticket_guarda_origem_sem_expor_outros_dados_do_cadastro(self):
        pagamento = self.pagamento()
        before = list(Pagamentos.objects.values())
        solicitacao, _ = self.emitir('ticket', pagamento)
        self.assertEqual(list(Pagamentos.objects.values()), before)
        self.assertEqual(solicitacao.pagamento_id, pagamento.pk)
        self.assertIsNone(solicitacao.lancamento_manual_id)
        self.assertEqual(solicitacao.dados['origem']['ticket_key'], str(pagamento.ticket_pagamento.key))
        self.assertEqual(solicitacao.dados['favorecido']['documento'], self.favorecido.cpf)
        self.assertEqual(set(solicitacao.dados['pagamento']), {
            'forma', 'forma_label', 'tipo_chave_pix', 'tipo_chave_pix_label', 'chave_pix',
        })
        for field in ('telefone', 'endereco', 'data_nascimento', 'banco', 'conta'):
            self.assertNotIn(field, str(solicitacao.dados))

    def test_transferencia_exige_dados_completos_e_preserva_somente_metodo_escolhido(self):
        solicitacao, _ = self.emitir('manual', self.manual(), forma='transferencia')
        self.assertEqual(solicitacao.dados['pagamento']['conta'], self.favorecido.conta)
        self.assertEqual(solicitacao.dados['pagamento']['tipo_conta_label'], 'Conta Corrente')
        self.assertNotIn('chave_pix', solicitacao.dados['pagamento'])
        self.favorecido.agencia = ''
        self.favorecido.save(update_fields=('agencia',))
        with self.assertRaises(ValidationError):
            self.emitir('manual', self.manual(), forma='transferencia')
        self.assertEqual(SolicitacaoPagamento.objects.count(), 1)

    def test_pix_formatos_validos_sao_normalizados_igualmente_na_previa_e_emissao(self):
        for tipo, valor, esperado in (
            ('cpf', '123.456.789-01', '12345678901'),
            ('cnpj', '12.345.678/0001-90', '12345678000190'),
            ('email', 'teste@example.invalid', 'teste@example.invalid'),
            ('telefone', '(11) 99999-8888', '+5511999998888'),
            ('aleatoria', 'EC384786-DC87-426D-BBF2-473B5623A991', 'ec384786-dc87-426d-bbf2-473b5623a991'),
        ):
            with self.subTest(tipo=tipo):
                self.favorecido.tipo_chave_pix = tipo
                self.favorecido.chave_pix = valor
                preview = dados_favorecido(self.favorecido, 'pix', validar=False)
                validated = dados_favorecido(self.favorecido, 'pix')
                self.assertEqual(preview, validated)
                self.assertEqual(validated['pagamento']['chave_pix'], esperado)

    def test_pix_invalido_ou_identificacao_incompleta_impede_emissao(self):
        for tipo, chave in (
            ('', ''), ('email', 'sem-arroba'), ('cpf', '123'),
            ('telefone', '000'), ('aleatoria', 'nao-e-uuid'), ('forjado', 'chave'),
        ):
            with self.subTest(tipo=tipo):
                self.favorecido.tipo_chave_pix = tipo
                self.favorecido.chave_pix = chave
                dados_favorecido(self.favorecido, 'pix', validar=False)
                with self.assertRaises(ValidationError):
                    dados_favorecido(self.favorecido, 'pix')
        self.favorecido.nome_completo = ''
        self.favorecido.cpf = ''
        with self.assertRaises(ValidationError):
            dados_favorecido(self.favorecido, 'transferencia')
        self.assertEqual(SolicitacaoPagamento.objects.count(), 0)

    def test_repetir_emissao_reaproveita_documento_inclusive_depois_da_quitacao(self):
        manual = self.manual()
        original, criada = self.emitir('manual', manual)
        repeated, criada_again = self.emitir('manual', manual)
        self.assertTrue(criada)
        self.assertFalse(criada_again)
        self.assertEqual(original.pk, repeated.pk)
        manual.liquidado = True
        manual.data_quitacao = timezone.localdate()
        manual.save()
        repeated, criada_again = self.emitir('manual', manual)
        self.assertEqual(original.pk, repeated.pk)
        self.assertFalse(criada_again)
        self.assertEqual(SolicitacaoPagamento.objects.count(), 1)

    def test_nao_emite_para_pago_valor_ausente_ou_vencimento_ausente(self):
        for kwargs in (
            {'status_pagamento': True, 'data_pagamento_realizado': timezone.localdate()},
            {'valor_pagamento': None}, {'valor_pagamento': Decimal('0')},
            {'valor_pagamento': Decimal('-1')}, {'data_vencimento': None},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValidationError):
                    self.emitir('ticket', self.pagamento(**kwargs))
        with self.assertRaises(ValidationError):
            self.emitir('manual', self.manual(liquidado=True, data_quitacao=timezone.localdate()))
        self.assertEqual(SolicitacaoPagamento.objects.count(), 0)

    def test_credito_origem_forjada_e_registro_externo_retornam_404(self):
        credit = self.manual(operacao='credito')
        foreign = self.manual(empresa=self.outra_empresa)
        for origem, registro in (('manual', credit), ('recebimento', foreign), ('manual', foreign)):
            with self.subTest(origem=origem, pk=registro.pk):
                with self.assertRaises(Http404):
                    self.emitir(origem, registro)

    def test_favorecido_precisa_estar_ativo_na_empresa_da_origem_mesmo_para_admin(self):
        manual = self.manual()
        for user in (self.gerente, self.admin):
            with self.subTest(user=user.username):
                with self.assertRaises(Http404):
                    self.emitir('manual', manual, user=user, favorecido=self.favorecido_externo)
        self.favorecido.ativo = False
        self.favorecido.save(update_fields=('ativo',))
        with self.assertRaises(Http404):
            self.emitir('manual', manual)
        self.assertEqual(SolicitacaoPagamento.objects.count(), 0)

    def test_perfis_sem_financeiro_nao_podem_ler_emitir_ou_cancelar(self):
        manual = self.manual()
        solicitacao, _ = self.emitir('manual', manual)
        for user in (self.operador, self.assinante):
            with self.subTest(user=user.username):
                with self.assertRaises(PermissionDenied):
                    obter_origem(user, 'manual', manual.pk)
                with self.assertRaises(PermissionDenied):
                    self.emitir('manual', manual, user=user)
                with self.assertRaises(PermissionDenied):
                    cancelar_solicitacao(user, solicitacao.key, 'Não autorizado')
        with self.assertRaises(Http404):
            cancelar_solicitacao(self.outro_gerente, solicitacao.key, 'Outra empresa')
        solicitacao.refresh_from_db()
        self.assertEqual(solicitacao.status, 'emitida')

    def test_origens_sem_empresa_ou_empresa_inativa_sao_404_inclusive_para_admin(self):
        pagamento = self.pagamento()
        pagamento.ticket_pagamento.empresa = None
        pagamento.ticket_pagamento.save(update_fields=('empresa',))
        with self.assertRaises(Http404):
            obter_origem(self.admin, 'ticket', pagamento.pk)
        manual = self.manual()
        self.empresa.ativo = False
        self.empresa.save(update_fields=('ativo',))
        with self.assertRaises(Http404):
            obter_origem(self.admin, 'manual', manual.pk)

    def test_sugestao_do_ticket_nao_substitui_selecao_explicita_do_favorecido(self):
        pagamento = self.pagamento()
        outro = Colaborador.objects.create(
            empresa=self.empresa, nome_completo='Outra pessoa', cpf='987.654.321-00',
            tipo_chave_pix='email', chave_pix='outra@example.invalid',
        )
        origem = obter_origem(self.gerente, 'ticket', pagamento.pk)
        self.assertEqual(origem.colaborador_sugerido_id, self.favorecido.pk)
        solicitacao, _ = self.emitir('ticket', pagamento, favorecido=outro)
        self.assertEqual(solicitacao.favorecido_id, outro.pk)
        self.assertEqual(solicitacao.dados['favorecido']['nome'], 'Outra pessoa')

    def test_alteracao_do_cadastro_nao_reescreve_documento_emitido(self):
        solicitacao, _ = self.emitir('manual', self.manual())
        original = deepcopy(solicitacao.dados)
        self.favorecido.nome_completo = 'Nome alterado após emissão'
        self.favorecido.chave_pix = 'novo@example.invalid'
        self.favorecido.save(update_fields=('nome_completo', 'chave_pix'))
        self.gerente.first_name = 'Nome posterior'
        self.gerente.save(update_fields=('first_name',))
        solicitacao.refresh_from_db()
        self.assertEqual(solicitacao.dados, original)
        self.assertFalse(estado_origem(solicitacao)['alterado'])

    def test_estado_sinaliza_quitacao_e_mudanca_no_debito_sem_expor_dados_atuais(self):
        manual = self.manual()
        solicitacao, _ = self.emitir('manual', manual)
        self.assertEqual(estado_origem(solicitacao), {'quitado': False, 'alterado': False, 'avisos': []})
        manual.valor = Decimal('400')
        manual.liquidado = True
        manual.data_quitacao = timezone.localdate()
        manual.save()
        estado = estado_origem(solicitacao)
        self.assertTrue(estado['quitado'])
        self.assertTrue(estado['alterado'])
        self.assertEqual(len(estado['avisos']), 2)
        self.assertEqual(solicitacao.dados['origem']['valor'], '250.50')

    def test_cancelar_exige_motivo_e_preserva_auditoria_sem_baixar_debito(self):
        manual = self.manual()
        solicitacao, _ = self.emitir('manual', manual)
        with self.assertRaises(ValidationError):
            cancelar_solicitacao(self.gerente, solicitacao.key, '   ')
        cancelada = cancelar_solicitacao(self.gerente, solicitacao.key, 'Dados conferidos incorretamente')
        self.assertEqual(cancelada.status, 'cancelada')
        self.assertEqual(cancelada.cancelado_por, self.gerente)
        self.assertEqual(cancelada.cancelado_por_nome, self.gerente.username)
        self.assertIsNotNone(cancelada.cancelado_em)
        self.assertIn('cancelada', estado_origem(cancelada)['avisos'][0])
        repeated = cancelar_solicitacao(self.gerente, solicitacao.key, 'Não sobrescrever motivo')
        self.assertEqual(repeated.motivo_cancelamento, 'Dados conferidos incorretamente')
        manual.refresh_from_db()
        self.assertFalse(manual.liquidado)
        self.assertIsNone(manual.data_quitacao)

    def test_cancelamento_libera_reemissao_com_novo_numero_e_preserva_ambos(self):
        manual = self.manual()
        antiga, _ = self.emitir('manual', manual)
        original = deepcopy(antiga.dados)
        cancelar_solicitacao(self.gerente, antiga.key, 'Troca dos dados de pagamento')
        self.favorecido.chave_pix = 'nova-chave@example.invalid'
        self.favorecido.save(update_fields=('chave_pix',))
        nova, criada = self.emitir('manual', manual)
        self.assertTrue(criada)
        self.assertNotEqual(nova.numero, antiga.numero)
        antiga.refresh_from_db()
        self.assertEqual(antiga.dados, original)
        self.assertEqual(nova.dados['pagamento']['chave_pix'], 'nova-chave@example.invalid')
        self.assertEqual(SolicitacaoPagamento.objects.count(), 2)

    def test_solicitacao_de_debito_quitado_nao_pode_ser_cancelada(self):
        manual = self.manual()
        solicitacao, _ = self.emitir('manual', manual)
        manual.liquidado = True
        manual.data_quitacao = timezone.localdate()
        manual.save()
        with self.assertRaises(ValidationError):
            cancelar_solicitacao(self.gerente, solicitacao.key, 'Cancelar depois de pagar')
        solicitacao.refresh_from_db()
        self.assertEqual(solicitacao.status, 'emitida')

    def test_modelo_preserva_dados_origem_favorecido_e_cancelamento_definitivo(self):
        solicitacao, _ = self.emitir('manual', self.manual())
        solicitacao.dados['favorecido']['nome'] = 'Tentativa de editar histórico'
        with self.assertRaises(ValidationError):
            solicitacao.save()
        solicitacao.refresh_from_db()
        solicitacao.empresa = self.outra_empresa
        with self.assertRaises(ValidationError):
            solicitacao.save()
        solicitacao.refresh_from_db()
        cancelada = cancelar_solicitacao(self.gerente, solicitacao.key, 'Cancelamento definitivo')
        cancelada.status = 'emitida'
        with self.assertRaises(ValidationError):
            cancelada.save()

    def test_constraints_de_banco_impedem_duas_origens_e_emissoes_ativas_duplicadas(self):
        manual = self.manual()
        solicitacao, _ = self.emitir('manual', manual)
        dados = {
            'empresa': self.empresa, 'favorecido': self.favorecido,
            'criado_por': self.gerente, 'dados': solicitacao.dados,
        }
        for fontes in (
            {'lancamento_manual': manual},
            {'lancamento_manual': manual, 'pagamento': self.pagamento()},
            {},
        ):
            with self.subTest(fontes=list(fontes)):
                with self.assertRaises(IntegrityError), transaction.atomic():
                    SolicitacaoPagamento.objects.bulk_create([SolicitacaoPagamento(**dados, **fontes)])
        self.assertEqual(SolicitacaoPagamento.objects.count(), 1)

    def test_historico_impede_exclusao_da_origem_e_favorecido(self):
        manual = self.manual()
        self.emitir('manual', manual)
        for objeto in (manual, self.favorecido, self.empresa):
            with self.subTest(modelo=type(objeto).__name__):
                with self.assertRaises(ProtectedError):
                    objeto.delete()

    def test_consulta_da_origem_nao_escreve_no_banco(self):
        pagamento = self.pagamento()
        with CaptureQueriesContext(connection) as queries:
            origem = obter_origem(self.gerente, 'ticket', pagamento.pk)
        self.assertEqual(origem.valor, Decimal('125.75'))
        self.assertTrue(queries)
        for query in queries:
            self.assertTrue(query['sql'].lstrip().upper().startswith('SELECT'), query['sql'])
        self.assertEqual(SolicitacaoPagamento.objects.count(), 0)


class SolicitacaoPagamentoConcurrencyTests(SolicitacaoFixtures, TransactionTestCase):
    def test_duas_emissoes_concorrentes_reutilizam_uma_unica_solicitacao(self):
        if connection.vendor != 'postgresql':
            self.skipTest('O cenário verifica bloqueio de linhas do PostgreSQL.')
        self.criar_cenario()
        manual = self.manual()
        barrier = Barrier(2)

        def emitir():
            close_old_connections()
            try:
                user = User.objects.get(pk=self.gerente.pk)
                barrier.wait(timeout=10)
                solicitacao, criada = emitir_solicitacao(
                    user, 'manual', manual.pk, self.favorecido.pk, 'pix',
                )
                return solicitacao.pk, criada
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.submit(emitir), pool.submit(emitir)
            results = [first.result(timeout=20), second.result(timeout=20)]
        self.assertEqual(results[0][0], results[1][0])
        self.assertEqual(sorted(created for _, created in results), [False, True])
        self.assertEqual(SolicitacaoPagamento.objects.count(), 1)
        self.assertEqual(LancamentoManual.objects.count(), 1)
        manual.refresh_from_db()
        self.assertFalse(manual.liquidado)
