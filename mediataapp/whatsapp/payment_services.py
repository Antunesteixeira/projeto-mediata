"""Envio confirmado do PDF ao favorecido da solicitação de pagamento."""

import json
import re
import uuid
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, transaction
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.crypto import salted_hmac

from colaborador.models import Colaborador
from core.tenancy import dados_da_empresa, pode_acessar_financeiro
from financeiro.models import SolicitacaoPagamento
from financeiro.solicitacoes import _fonte_da_solicitacao, estado_origem
from .client import EvolutionClient, EvolutionError
from .models import ConexaoWhatsApp, EnvioSolicitacaoPagamentoWhatsApp
from .ticket_services import TicketWhatsAppError, mascarar_telefone, normalizar_telefone


CONFIRMACAO_SALT = 'whatsapp.solicitacao-pagamento.envio.v1'
CONFIRMACAO_MAX_AGE = 5 * 60
CONTEUDO_RECENTE = timedelta(minutes=2)
PROCESSAMENTO_MAXIMO = timedelta(minutes=5)
MAX_PDF_BYTES = 8 * 1024 * 1024
MENSAGENS_ESTADO = {
    'processando': 'O envio está em processamento. Aguarde e confira antes de tentar novamente.',
    'aceito': 'Solicitação aceita pelo serviço WhatsApp. Isso não confirma entrega ou leitura.',
    'falhou': 'A solicitação não foi enviada. Revise os dados e a conexão antes de abrir uma nova prévia.',
    'incerto': 'Não foi possível confirmar o envio. Confira a conversa com o favorecido no WhatsApp da empresa antes de tentar novamente.',
}


class PaymentWhatsAppError(Exception):
    def __init__(self, mensagem, *, status_code=400):
        self.mensagem = mensagem
        self.status_code = status_code
        super().__init__(mensagem)


def _solicitacao_atual(solicitacao, usuario, *, bloquear=False):
    if not pode_acessar_financeiro(usuario):
        raise PermissionDenied('Seu perfil não permite enviar solicitações de pagamento pelo WhatsApp.')
    fonte = dados_da_empresa(usuario, SolicitacaoPagamento.objects.all())
    if bloquear:
        referencia = get_object_or_404(fonte, key=solicitacao.key)
        # Cancelar a solicitação também bloqueia a fonte antes do documento.
        _fonte_da_solicitacao(referencia, for_update=True)
        fonte = fonte.select_for_update(of=('self',))
    atual = get_object_or_404(fonte.select_related('empresa', 'favorecido'), key=solicitacao.key)
    if bloquear:
        atual.favorecido = get_object_or_404(
            Colaborador.objects.select_for_update(of=('self',)), pk=atual.favorecido_id,
        )
    return atual


def _mensagem(solicitacao):
    try:
        origem = solicitacao.dados['origem']
        valor = Decimal(origem['valor'])
        if not valor.is_finite() or valor <= 0:
            raise ValueError
        vencimento = date.fromisoformat(origem['vencimento'])
        nome = str(solicitacao.dados['favorecido']['nome']).strip()
        descricao = str(origem['descricao']).strip()
        if not nome or not descricao:
            raise ValueError
    except (KeyError, TypeError, ValueError, InvalidOperation):
        raise PaymentWhatsAppError('Os dados da solicitação precisam ser revisados antes do envio.', status_code=409) from None
    moeda = format(valor, ',.2f').replace(',', '_').replace('.', ',').replace('_', '.')
    linhas = [
        f'Solicitação de pagamento {solicitacao.numero}',
        f'Favorecido: {nome}', f'Valor: R$ {moeda}',
        f'Vencimento: {vencimento:%d/%m/%Y}', f'Descrição: {descricao}',
    ]
    if origem.get('ticket_codigo'):
        linhas.append(f'Ticket #{origem["ticket_codigo"]}')
    linhas.extend(('', 'Segue em anexo o PDF da solicitação de pagamento.'))
    mensagem = '\n'.join(linhas)
    if len(mensagem) > 1024:
        raise PaymentWhatsAppError('A descrição da solicitação precisa ser revisada antes do envio.', status_code=409)
    return mensagem


def _snapshot(solicitacao):
    if not solicitacao.empresa.ativo:
        raise PaymentWhatsAppError('A empresa da solicitação precisa estar ativa.', status_code=409)
    if solicitacao.status != SolicitacaoPagamento.Status.EMITIDA:
        raise PaymentWhatsAppError('Uma solicitação cancelada não pode ser enviada.', status_code=409)
    estado = estado_origem(solicitacao)
    if estado['quitado']:
        raise PaymentWhatsAppError('O lançamento já foi quitado. Consulte a solicitação no histórico.', status_code=409)
    if estado['alterado']:
        raise PaymentWhatsAppError('O lançamento foi alterado após a emissão. Revise e reemita a solicitação antes de enviar.', status_code=409)
    favorecido = solicitacao.favorecido
    if not favorecido.ativo or favorecido.empresa_id != solicitacao.empresa_id:
        raise PaymentWhatsAppError('O favorecido precisa estar ativo e pertencer à empresa da solicitação.', status_code=409)
    try:
        numero = normalizar_telefone(favorecido.telefone)
    except TicketWhatsAppError as error:
        raise PaymentWhatsAppError(error.mensagem) from None
    conexao = ConexaoWhatsApp.objects.filter(empresa_id=solicitacao.empresa_id).first()
    if (
        conexao is None or not conexao.instancia_criada
        or conexao.estado != ConexaoWhatsApp.Estado.CONECTADO
        or conexao.operacao_id is not None
    ):
        raise PaymentWhatsAppError('O WhatsApp da empresa precisa estar conectado antes do envio.', status_code=503)
    nome = str(favorecido)
    mensagem = _mensagem(solicitacao)
    arquivo_nome = f'{solicitacao.numero}.pdf'
    conteudo = {
        'documento_versao': 1, 'solicitacao': str(solicitacao.key),
        'empresa': solicitacao.empresa_id, 'dados': solicitacao.dados,
        'favorecido': favorecido.pk, 'nome': nome, 'telefone': numero,
        'conexao': str(conexao.identificador), 'mensagem': mensagem,
        'arquivo_nome': arquivo_nome,
    }
    fingerprint = salted_hmac(
        'whatsapp.solicitacao-pagamento.snapshot',
        json.dumps(conteudo, sort_keys=True, ensure_ascii=False, separators=(',', ':')),
        algorithm='sha256',
    ).hexdigest()
    return {
        'solicitacao': solicitacao, 'favorecido': favorecido, 'conexao': conexao,
        'numero': numero, 'nome': nome, 'mensagem': mensagem,
        'fingerprint': fingerprint, 'arquivo_nome': arquivo_nome,
        'telefone_mascarado': mascarar_telefone(numero),
    }


def _registros(solicitacao):
    return EnvioSolicitacaoPagamentoWhatsApp.objects.filter(
        solicitacao_id=solicitacao.pk, empresa_id=solicitacao.empresa_id,
    )


def _resumo(registro):
    if registro is None:
        return None
    estado = registro.estado
    if estado == 'processando' and registro.atualizado_em <= timezone.now() - PROCESSAMENTO_MAXIMO:
        estado = 'incerto'  # Apenas apresentação; o GET não grava o resultado.
    usuario = registro.usuario
    return {
        'estado': estado, 'mensagem': MENSAGENS_ESTADO[estado],
        'criado_em': registro.criado_em.isoformat(),
        'usuario': (usuario.get_full_name().strip() or usuario.get_username()) if usuario else 'Usuário removido',
    }


def montar_previa_pagamento(solicitacao, usuario):
    solicitacao = _solicitacao_atual(solicitacao, usuario)
    snap = _snapshot(solicitacao)
    EvolutionClient()  # Confere a configuração local, sem requisição HTTP.
    confirmacao = signing.dumps({
        'nonce': str(uuid.uuid4()), 'solicitacao': str(solicitacao.key),
        'usuario': usuario.pk, 'fingerprint': snap['fingerprint'],
    }, salt=CONFIRMACAO_SALT)
    ultimo = _registros(solicitacao).select_related('usuario').first()
    return {
        'ok': True, 'numero_solicitacao': solicitacao.numero,
        'destinatario': {'nome': snap['nome'], 'telefone_mascarado': snap['telefone_mascarado']},
        'mensagem': snap['mensagem'], 'confirmacao': confirmacao,
        'arquivo_nome': snap['arquivo_nome'], 'ultimo_envio': _resumo(ultimo),
    }


def _ler_confirmacao(confirmacao, solicitacao, usuario):
    if not isinstance(confirmacao, str) or not confirmacao or len(confirmacao) > 2048:
        raise PaymentWhatsAppError('Abra a prévia e confirme os dados antes de enviar.')
    expired = False
    try:
        try:
            valores = signing.loads(confirmacao, salt=CONFIRMACAO_SALT, max_age=CONFIRMACAO_MAX_AGE)
        except signing.SignatureExpired:
            valores = signing.loads(confirmacao, salt=CONFIRMACAO_SALT)
            expired = True
        if (
            not isinstance(valores, dict) or valores.get('solicitacao') != str(solicitacao.key)
            or valores.get('usuario') != usuario.pk
            or not isinstance(valores.get('fingerprint'), str)
            or not re.fullmatch(r'[0-9a-f]{64}', valores['fingerprint'])
        ):
            raise ValueError
        valores['nonce'] = uuid.UUID(valores['nonce'])
    except (signing.BadSignature, TypeError, ValueError, KeyError, AttributeError):
        raise PaymentWhatsAppError('A confirmação não é válida. Abra uma nova prévia.') from None
    return valores, expired


def _resultado(registro, *, http_status=None):
    estado = registro.estado
    body = {
        'ok': estado == 'aceito', 'estado': estado, 'envio_id': registro.pk,
        'mensagem': MENSAGENS_ESTADO[estado], 'ultimo_envio': _resumo(registro),
    }
    status = 200 if body['ok'] else 409 if estado in ('processando', 'incerto') else 502
    return body, http_status or status


def _resultado_incerto(registro):
    return {
        'ok': False, 'estado': 'incerto', 'envio_id': registro.pk,
        'mensagem': MENSAGENS_ESTADO['incerto'],
    }, 502


def _recuperar_processamento(registro, agora):
    if registro.estado != 'processando' or registro.atualizado_em > agora - PROCESSAMENTO_MAXIMO:
        return
    EnvioSolicitacaoPagamentoWhatsApp.objects.filter(
        pk=registro.pk, estado='processando', atualizado_em=registro.atualizado_em,
    ).update(
        estado='incerto', codigo_resultado='resultado_nao_confirmado',
        atualizado_em=agora, finalizado_em=agora,
    )
    registro.refresh_from_db()


def _reservar_envio(solicitacao, usuario, valores, expirado):
    with transaction.atomic():
        solicitacao = _solicitacao_atual(solicitacao, usuario, bloquear=True)
        agora = timezone.now()
        existente = EnvioSolicitacaoPagamentoWhatsApp.objects.filter(idempotencia=valores['nonce']).first()
        if existente is not None:
            if (
                existente.solicitacao_id != solicitacao.pk or existente.empresa_id != solicitacao.empresa_id
                or existente.usuario_id != usuario.pk or existente.fingerprint != valores['fingerprint']
            ):
                raise PaymentWhatsAppError('A confirmação não corresponde a este envio.')
            _recuperar_processamento(existente, agora)
            return None, existente, _resultado(existente)
        if expirado:
            raise PaymentWhatsAppError('A prévia expirou. Abra uma nova prévia antes de enviar.')
        snap = _snapshot(solicitacao)
        if snap['fingerprint'] != valores['fingerprint']:
            raise PaymentWhatsAppError('Os dados da solicitação, do favorecido ou da conexão mudaram. Atualize a prévia.', status_code=409)
        pendente = _registros(solicitacao).filter(estado='processando').first()
        if pendente is not None:
            _recuperar_processamento(pendente, agora)
            return None, pendente, _resultado(pendente, http_status=409)
        recente = _registros(solicitacao).filter(
            fingerprint=snap['fingerprint'], estado__in=('aceito', 'incerto'),
            atualizado_em__gte=agora - CONTEUDO_RECENTE,
        ).first()
        if recente is not None:
            data, status = _resultado(recente, http_status=409)
            data['mensagem'] = (
                'Este documento já teve envio aceito nos últimos dois minutos. Confira a conversa no WhatsApp da empresa.'
                if recente.estado == 'aceito' else
                'Existe uma tentativa recente sem confirmação. Confira a conversa com o favorecido e aguarde dois minutos antes de tentar novamente.'
            )
            return None, recente, (data, status)
        registro = EnvioSolicitacaoPagamentoWhatsApp.objects.create(
            idempotencia=valores['nonce'], empresa_id=solicitacao.empresa_id,
            solicitacao=solicitacao, favorecido=snap['favorecido'], usuario=usuario,
            solicitacao_numero=solicitacao.numero, favorecido_nome=snap['nome'],
            telefone_mascarado=snap['telefone_mascarado'], fingerprint=snap['fingerprint'],
        )
        return snap, registro, None


def _finalizar_envio(registro, estado, codigo, *, id_provedor=''):
    try:
        agora = timezone.now()
        changed = EnvioSolicitacaoPagamentoWhatsApp.objects.filter(
            pk=registro.pk, idempotencia=registro.idempotencia, estado='processando',
        ).update(
            estado=estado, codigo_resultado=codigo, id_provedor=id_provedor,
            atualizado_em=agora, finalizado_em=agora,
        )
        if changed:
            registro.estado, registro.codigo_resultado = estado, codigo
            registro.id_provedor = id_provedor
            registro.atualizado_em = registro.finalizado_em = agora
        else:
            registro.refresh_from_db()
        return registro
    except DatabaseError:
        return None


def _concluir(registro, estado, codigo, *, http_status=None, id_provedor=''):
    atual = _finalizar_envio(registro, estado, codigo, id_provedor=id_provedor)
    if atual is None:
        return _resultado_incerto(registro)
    return _resultado(atual, http_status=http_status)


def enviar_pagamento(solicitacao, usuario, confirmacao):
    # Revalida o escopo antes até da leitura de uma confirmação antiga.
    solicitacao = _solicitacao_atual(solicitacao, usuario)
    valores, expirado = _ler_confirmacao(confirmacao, solicitacao, usuario)
    snap, registro, resultado = _reservar_envio(solicitacao, usuario, valores, expirado)
    if resultado is not None:
        return resultado
    try:
        client = EvolutionClient()
    except EvolutionError:
        return _concluir(registro, 'falhou', 'configuracao_indisponivel', http_status=503)
    try:
        remoto = client.estado_instancia(snap['conexao'].nome_instancia)
        instancia = remoto.get('instance') if isinstance(remoto, dict) else None
        if not isinstance(instancia, dict) or instancia.get('state') != 'open' or (
            instancia.get('instanceName') is not None and instancia['instanceName'] != snap['conexao'].nome_instancia
        ):
            return _concluir(registro, 'falhou', 'conexao_inativa', http_status=503)
    except Exception:
        return _concluir(registro, 'falhou', 'status_nao_confirmado', http_status=503)
    try:
        from financeiro.solicitacao_pdf import gerar_pdf_solicitacao
        documento = gerar_pdf_solicitacao(snap['solicitacao'])
        if not isinstance(documento, bytes) or not documento.startswith(b'%PDF-') or len(documento) > MAX_PDF_BYTES:
            raise ValueError
    except Exception:
        return _concluir(registro, 'falhou', 'documento_indisponivel', http_status=503)
    try:
        with transaction.atomic():
            atual = _solicitacao_atual(solicitacao, usuario, bloquear=True)
            snap_atual = _snapshot(atual)
            registro_atual = EnvioSolicitacaoPagamentoWhatsApp.objects.get(pk=registro.pk)
            if registro_atual.estado != 'processando':
                return _resultado(registro_atual)
            if snap_atual['fingerprint'] != registro.fingerprint:
                return _concluir(registro, 'falhou', 'dados_alterados', http_status=409)
    except (PaymentWhatsAppError, PermissionDenied, Http404):
        return _concluir(registro, 'falhou', 'dados_alterados', http_status=409)
    except DatabaseError:
        return _resultado_incerto(registro)
    try:
        resposta = client.enviar_documento(
            snap['conexao'].nome_instancia, snap['numero'], documento,
            snap['arquivo_nome'], snap['mensagem'],
        )
    except EvolutionError as error:
        definitivo = error.provider_status is not None and 400 <= error.provider_status < 500 and error.provider_status != 408
        return _concluir(
            registro, 'falhou' if definitivo else 'incerto',
            'recusado_pelo_servico' if definitivo else 'resultado_nao_confirmado', http_status=502,
        )
    except Exception:
        return _concluir(registro, 'incerto', 'resultado_nao_confirmado', http_status=502)
    key = resposta.get('key') if isinstance(resposta, dict) else None
    identificador = key.get('id') if isinstance(key, dict) else None
    if (
        not isinstance(identificador, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', identificador)
        or identificador in (
            getattr(client, 'api_key', None), getattr(settings, 'EVOLUTION_API_KEY', None),
            snap['conexao'].webhook_secret, snap['conexao'].nome_instancia, snap['numero'],
        )
    ):
        return _concluir(registro, 'incerto', 'resposta_nao_confirmada', http_status=502)
    return _concluir(registro, 'aceito', 'aceito_pelo_servico', id_provedor=identificador)
