from django.db import migrations, models
import django.db.models.deletion


TIPOS = [
    ('M', 'Material'), ('O', 'Mão de Obra'), ('S', 'Serviço'),
    ('E', 'Equipamento'), ('T', 'Taxa'),
]


def criar_componentes_legados(apps, schema_editor):
    Insumos = apps.get_model('insumos', 'Insumos')
    Componente = apps.get_model('insumos', 'InsumoComponente')
    using = schema_editor.connection.alias
    lote = []
    for insumo in Insumos.objects.using(using).order_by('pk').iterator(chunk_size=500):
        # O valor atual é preservado inclusive quando ainda não foi informado.
        lote.append(Componente(insumo_id=insumo.pk, tipo=insumo.tipo, valor_unit=insumo.valor_unit))
        if len(lote) == 500:
            Componente.objects.using(using).bulk_create(lote, batch_size=500)
            lote = []
    if lote:
        Componente.objects.using(using).bulk_create(lote, batch_size=500)


class Migration(migrations.Migration):
    dependencies = [
        ('insumos', '0009_insumos_empresa'),
    ]

    operations = [
        migrations.AlterField(
            model_name='insumos', name='tipo',
            field=models.CharField(
                max_length=1,
                choices=[('S', 'Serviço'), ('M', 'Material'), ('O', 'Mão de Obra'),
                         ('E', 'Equipamento'), ('T', 'Taxa'), ('C', 'Composto')],
            ),
        ),
        migrations.CreateModel(
            name='InsumoComponente',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('tipo', models.CharField(choices=TIPOS, max_length=1)),
                ('valor_unit', models.DecimalField(blank=True, decimal_places=2, max_digits=10, null=True)),
                ('insumo', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='componentes', to='insumos.insumos')),
            ],
            options={
                'ordering': ('pk',),
                'constraints': [models.UniqueConstraint(fields=('insumo', 'tipo'), name='insumo_componente_tipo_uniq')],
            },
        ),
        migrations.RunPython(criar_componentes_legados, migrations.RunPython.noop),
    ]
