"""Mesmo documento preservado para download privado e envio ao favorecido."""

from datetime import date

from django.template.loader import render_to_string
from weasyprint import HTML

from tickets.orcamento_pdf import _logo_mediata_data_uri, bloquear_recursos_externos
from .solicitacoes import estado_origem


def gerar_pdf_solicitacao(solicitacao, *, renderer=None):
    try:
        vencimento = date.fromisoformat(solicitacao.dados['origem']['vencimento'])
    except (KeyError, TypeError, ValueError):
        vencimento = None
    contexto = {
        'solicitacao': solicitacao, 'dados': solicitacao.dados,
        'vencimento': vencimento, 'estado_origem': estado_origem(solicitacao),
        'logo_data_uri': _logo_mediata_data_uri(),
    }
    conteudo = render_to_string('financeiro/solicitacao_pdf.html', contexto)
    factory = renderer if renderer is not None else HTML
    return factory(string=conteudo, url_fetcher=bloquear_recursos_externos).write_pdf()
