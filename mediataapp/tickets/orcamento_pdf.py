"""Contexto da planilha de orçamento, calculado sem alterar dados."""

import base64
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.utils import timezone
from weasyprint import default_url_fetcher

from .models import ItemOrcamento


GRUPOS = (
    ('M', 'Materiais', 'material'),
    ('O', 'Mão de obra', 'mao_obra'),
    ('S', 'Serviços', 'outros'),
    ('E', 'Equipamentos', 'outros'),
    ('T', 'Taxas', 'outros'),
    ('C', 'Composições', None),
    ('outros', 'Outros', 'outros'),
)
TIPOS = {tipo for tipo, _, _ in GRUPOS if tipo != 'outros'}


def bloquear_recursos_externos(url):
    """Permite a logo PNG incorporada, sem buscar URLs ou arquivos externos."""
    if url.startswith('data:image/png;base64,'):
        return default_url_fetcher(url)
    raise ValueError('O orçamento não permite carregar recursos externos.')


def _logo_mediata_data_uri():
    caminho = Path(settings.BASE_DIR) / 'tickets' / 'assets' / 'logo-mediata.png'
    try:
        conteudo = caminho.read_bytes()
    except OSError:
        return None
    return 'data:image/png;base64,' + base64.b64encode(conteudo).decode('ascii')


def _totais_vazios():
    return {
        'total_material': Decimal('0'), 'total_mao_obra': Decimal('0'),
        'total_outros': Decimal('0'), 'total': Decimal('0'),
    }


def _texto(value):
    return str(value).strip() if value is not None else ''


def _nome_responsavel(ticket):
    if ticket.empresa_id is None:
        return ''
    for usuario, autor in ((ticket.assumido_por, False), (ticket.usuario, True)):
        if usuario is None:
            continue
        if not usuario.is_superuser:
            grupos = set(usuario.groups.values_list('name', flat=True))
            if 'assinante' in grupos or (autor and not grupos.intersection({'gerente', 'operador'})):
                continue
            try:
                empresa_id = usuario.vinculo_empresa.empresa_id
            except ObjectDoesNotExist:
                continue
            if empresa_id != ticket.empresa_id:
                continue
        return _texto(usuario.get_full_name()) or _texto(usuario.username)
    return ''


def _endereco_cliente(ticket):
    cliente = ticket.cliente if ticket.cliente_id is not None else None
    if cliente is None or ticket.empresa_id is None or cliente.empresa_id != ticket.empresa_id:
        return ''
    logradouro = ', '.join(filter(None, (
        _texto(cliente.endereco), _texto(cliente.numero), _texto(cliente.complemento),
    )))
    cidade_estado = '/'.join(filter(None, (_texto(cliente.cidade), _texto(cliente.estado))))
    cep = f'CEP {_texto(cliente.cep)}' if _texto(cliente.cep) else ''
    return ' - '.join(filter(None, (logradouro, _texto(cliente.bairro), cidade_estado, cep)))


def montar_contexto_orcamento_pdf(ticket, orcamento):
    if orcamento.ticket_orcamento_id != ticket.pk:
        raise ValueError('O orçamento não pertence ao ticket informado.')
    empresa = ticket.empresa if ticket.empresa_id is not None else None
    cadastro = orcamento.data_criacao
    if cadastro is not None and timezone.is_aware(cadastro):
        cadastro = timezone.localtime(cadastro)
    grupos_por_tipo = {
        tipo: {'titulo': titulo, 'categoria': categoria, 'linhas': [], 'parcial': False, **_totais_vazios()}
        for tipo, titulo, categoria in GRUPOS
    }
    itens = ItemOrcamento.objects.filter(orcamento=orcamento).select_related(
        'item', 'orcamento__ticket_orcamento',
    ).order_by('pk')
    for item in itens:
        dados = item.dados_para_orcamento()
        valido = dados['valido']
        componentes = dados['componentes'] if valido else []
        tipo = dados['tipo'] if valido and dados['tipo'] in TIPOS else 'outros'
        grupo = grupos_por_tipo[tipo]
        linha = {
            'descricao': _texto(dados['descricao']) if valido else '',
            'unidade': _texto(dados['unidade']) if valido else '',
            'quantidade': item.quant,
            'unit_material': None, 'unit_mao_obra': None, 'unit_outros': None,
            'subtotal_material': None, 'subtotal_mao_obra': None, 'subtotal_outros': None,
            'total': None, 'preco_ausente': dados['parcial'] or not valido,
            'removido': dados['removido'],
        }
        for componente in componentes:
            preco = componente['valor_unit']
            if preco is None:
                linha['preco_ausente'] = True
                continue
            categoria = {'M': 'material', 'O': 'mao_obra'}.get(componente['tipo'], 'outros')
            campo = f'unit_{categoria}'
            linha[campo] = (linha[campo] or Decimal('0')) + preco
        for categoria in ('material', 'mao_obra', 'outros'):
            preco = linha[f'unit_{categoria}']
            if preco is not None:
                subtotal = item.quant * preco
                linha[f'subtotal_{categoria}'] = subtotal
                linha['total'] = (linha['total'] or Decimal('0')) + subtotal
                grupo[f'total_{categoria}'] += subtotal
        grupo['linhas'].append(linha)
        grupo['parcial'] = grupo['parcial'] or linha['preco_ausente']
        if linha['total'] is not None:
            grupo['total'] += linha['total']
    grupos = []
    totais = _totais_vazios()
    for tipo, _, _ in GRUPOS:
        grupo = grupos_por_tipo[tipo]
        if not grupo['linhas']:
            continue
        grupo['numero'] = len(grupos) + 1
        for numero, linha in enumerate(grupo['linhas'], start=1):
            linha['numero'] = f'{grupo["numero"]}.{numero}'
        for campo in totais:
            totais[campo] += grupo[campo]
        grupos.append(grupo)
    return {
        'pdf_cabecalho': {
            'obra': _texto(orcamento.orcamento),
            'local': _endereco_cliente(ticket),
            'fornecedor': (_texto(empresa.razao_social) or _texto(empresa.nome_fantasia)) if empresa else '',
            'data_base': cadastro.date() if cadastro is not None else None,
            'data_base_rotulo': 'Data de cadastro do orçamento',
            'area_construida': '', 'area_salao': '',
        },
        'pdf_grupos': grupos,
        'pdf_totais': totais,
        'pdf_parcial': any(grupo['parcial'] for grupo in grupos),
        'pdf_orcamento_descricao': _texto(orcamento.descricao),
        'referencia_orcamento': {'id': orcamento.pk, 'nome': _texto(orcamento.orcamento)},
    }


def montar_contexto_orcamentos_pdf(ticket, orcamentos):
    """Cada orçamento mantém o próprio cabeçalho, agrupamento e total."""
    return {
        'ticket': ticket,
        'pdf_ticket_numero': ticket.ticket,
        'pdf_logo_data_uri': _logo_mediata_data_uri(),
        'pdf_responsavel_nome': _nome_responsavel(ticket),
        'pdf_orcamentos': [montar_contexto_orcamento_pdf(ticket, orcamento) for orcamento in orcamentos],
    }
