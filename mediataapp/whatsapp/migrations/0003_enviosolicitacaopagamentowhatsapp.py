import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('financeiro', '0002_solicitacaopagamento'),
        ('whatsapp', '0002_envioticketwhatsapp'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='EnvioSolicitacaoPagamentoWhatsApp',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('idempotencia', models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                ('solicitacao_numero', models.CharField(max_length=40)),
                ('favorecido_nome', models.CharField(max_length=200)),
                ('telefone_mascarado', models.CharField(max_length=40)),
                ('fingerprint', models.CharField(db_index=True, editable=False, max_length=64)),
                ('estado', models.CharField(choices=[('processando', 'Processando'), ('aceito', 'Aceito pelo serviço'), ('falhou', 'Não enviado'), ('incerto', 'Resultado não confirmado')], default='processando', max_length=12)),
                ('codigo_resultado', models.CharField(blank=True, default='', max_length=40)),
                ('id_provedor', models.CharField(blank=True, default='', max_length=128)),
                ('criado_em', models.DateTimeField(auto_now_add=True, db_index=True)),
                ('atualizado_em', models.DateTimeField(auto_now=True)),
                ('finalizado_em', models.DateTimeField(blank=True, null=True)),
                ('empresa', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='envios_solicitacao_pagamento_whatsapp', to='core.empresa')),
                ('favorecido', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='envios_solicitacao_pagamento_whatsapp', to='colaborador.colaborador')),
                ('solicitacao', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='envios_whatsapp', to='financeiro.solicitacaopagamento')),
                ('usuario', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='envios_solicitacao_pagamento_whatsapp', to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'verbose_name': 'Envio de solicitação de pagamento por WhatsApp',
                'verbose_name_plural': 'Envios de solicitações de pagamento por WhatsApp',
                'ordering': ['-criado_em', '-pk'],
                'constraints': [models.UniqueConstraint(condition=models.Q(estado='processando'), fields=('solicitacao',), name='wa_pagamento_processando_uniq')],
            },
        ),
    ]
