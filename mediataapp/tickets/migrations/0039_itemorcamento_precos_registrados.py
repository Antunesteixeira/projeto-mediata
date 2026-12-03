"""Registra os valores disponíveis na atualização, sem presumir preços passados."""
from decimal import Decimal, ROUND_HALF_UP

from django.db import migrations, models


LIMITE = Decimal('99999999.99')
CENTAVOS = Decimal('0.01')


def registrar_precos_disponiveis(apps, schema_editor):
    Item = apps.get_model('tickets', 'ItemOrcamento')
    Orcamento = apps.get_model('tickets', 'Orcamento')
    Componente = apps.get_model('insumos', 'InsumoComponente')
    using = schema_editor.connection.alias
    componentes_por_insumo = {}
    for componente in Componente.objects.using(using).order_by('pk').values('insumo_id', 'tipo', 'valor_unit').iterator(chunk_size=1000):
        componentes_por_insumo.setdefault(componente['insumo_id'], []).append({
            'tipo': componente['tipo'], 'valor_unit': componente['valor_unit'],
        })
    totais = {}
    lote = []
    itens = Item.objects.using(using).select_related('item', 'orcamento__ticket_orcamento').order_by('pk')
    for item in itens.iterator(chunk_size=500):
        item.dados_insumo = None
        item.valor_unitario = None
        catalogo = item.item
        if item.orcamento_id is not None and catalogo is not None:
            empresa_id = item.orcamento.ticket_orcamento.empresa_id
            if catalogo.empresa_id == empresa_id:
                componentes = componentes_por_insumo.get(catalogo.pk, []) if catalogo.tipo == 'C' else [
                    {'tipo': catalogo.tipo, 'valor_unit': catalogo.valor_unit},
                ]
                valores = [componente['valor_unit'] for componente in componentes if componente['valor_unit'] is not None]
                preco = sum(valores, Decimal('0')) if valores else None
                if preco is not None and abs(preco) > LIMITE:
                    raise RuntimeError(f'O preço do item de orçamento ID {item.pk} excede o limite monetário; revise o cadastro antes de migrar.')
                item.valor_unitario = preco
                item.dados_insumo = {
                    'nome': catalogo.insumo, 'codigo': catalogo.codigo,
                    'unidade': catalogo.unidade or '', 'empresa_id': empresa_id,
                    'componentes': [
                        {'tipo': componente['tipo'], 'valor_unit': str(componente['valor_unit']) if componente['valor_unit'] is not None else None}
                        for componente in componentes
                    ],
                }
        if item.orcamento_id is not None and item.valor_unitario is not None:
            totais[item.orcamento_id] = totais.get(item.orcamento_id, Decimal('0')) + item.quant * item.valor_unitario
        lote.append(item)
        if len(lote) == 500:
            Item.objects.using(using).bulk_update(lote, ['dados_insumo', 'valor_unitario'], batch_size=500)
            lote = []
    if lote:
        Item.objects.using(using).bulk_update(lote, ['dados_insumo', 'valor_unitario'], batch_size=500)
    lote = []
    for orcamento in Orcamento.objects.using(using).order_by('pk').iterator(chunk_size=500):
        total = totais.get(orcamento.pk, Decimal('0')).quantize(CENTAVOS, rounding=ROUND_HALF_UP)
        if abs(total) > LIMITE:
            # A migration é atômica: não publique totais truncados nem uma migração parcial.
            raise RuntimeError(f'O total do orçamento ID {orcamento.pk} excede o limite monetário; revise seus valores antes de migrar.')
        orcamento.valor_total = total
        lote.append(orcamento)
        if len(lote) == 500:
            Orcamento.objects.using(using).bulk_update(lote, ['valor_total'], batch_size=500)
            lote = []
    if lote:
        Orcamento.objects.using(using).bulk_update(lote, ['valor_total'], batch_size=500)


class Migration(migrations.Migration):
    dependencies = [
        ('insumos', '0010_insumo_composicao'),
        ('tickets', '0038_pagamentos_datas_financeiras'),
    ]

    operations = [
        migrations.AddField(
            model_name='itemorcamento', name='valor_unitario',
            field=models.DecimalField(blank=True, decimal_places=2, editable=False, max_digits=10, null=True),
        ),
        migrations.AddField(
            model_name='itemorcamento', name='dados_insumo',
            field=models.JSONField(blank=True, editable=False, null=True),
        ),
        migrations.RunPython(registrar_precos_disponiveis, migrations.RunPython.noop),
    ]
