import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('financeiro', '0001_initial'),
        ('tickets', '0039_itemorcamento_precos_registrados'),
        ('colaborador', '0007_colaborador_empresa'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='SolicitacaoPagamento',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('key', models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                ('criado_em', models.DateTimeField(auto_now_add=True)),
                ('status', models.CharField(choices=[('emitida', 'Emitida'), ('cancelada', 'Cancelada')], default='emitida', max_length=9)),
                ('dados', models.JSONField(editable=False)),
                ('cancelado_por_nome', models.CharField(blank=True, default='', editable=False, max_length=301)),
                ('cancelado_em', models.DateTimeField(blank=True, editable=False, null=True)),
                ('motivo_cancelamento', models.CharField(blank=True, default='', max_length=1000)),
                ('cancelado_por', models.ForeignKey(blank=True, editable=False, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='solicitacoes_pagamento_canceladas', to=settings.AUTH_USER_MODEL)),
                ('criado_por', models.ForeignKey(editable=False, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='solicitacoes_pagamento_criadas', to=settings.AUTH_USER_MODEL)),
                ('empresa', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='solicitacoes_pagamento', to='core.empresa')),
                ('favorecido', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='solicitacoes_pagamento', to='colaborador.colaborador')),
                ('lancamento_manual', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='solicitacoes_pagamento', to='financeiro.lancamentomanual')),
                ('pagamento', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='solicitacoes_pagamento', to='tickets.pagamentos')),
            ],
            options={
                'verbose_name': 'Solicitação de pagamento',
                'verbose_name_plural': 'Solicitações de pagamento',
                'ordering': ('-criado_em', '-pk'),
                'constraints': [
                    models.CheckConstraint(
                        condition=(models.Q(pagamento__isnull=False, lancamento_manual__isnull=True)
                                   | models.Q(pagamento__isnull=True, lancamento_manual__isnull=False)),
                        name='solicitacao_pagamento_uma_origem',
                    ),
                    models.UniqueConstraint(fields=('pagamento',), condition=models.Q(status='emitida'), name='solicitacao_pagamento_emitida_uniq'),
                    models.UniqueConstraint(fields=('lancamento_manual',), condition=models.Q(status='emitida'), name='solicitacao_manual_emitida_uniq'),
                    models.CheckConstraint(
                        condition=(
                            models.Q(status='emitida', cancelado_em__isnull=True, cancelado_por__isnull=True, cancelado_por_nome='', motivo_cancelamento='')
                            | (models.Q(status='cancelada', cancelado_em__isnull=False) & ~models.Q(motivo_cancelamento=''))
                        ), name='solicitacao_cancelamento_coerente',
                    ),
                ],
            },
        ),
    ]
