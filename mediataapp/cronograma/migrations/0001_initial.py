import cronograma.models
import django.core.validators
import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ('core', '0001_initial'),
        ('colaborador', '0007_colaborador_empresa'),
        ('tickets', '0039_itemorcamento_precos_registrados'),
    ]

    operations = [
        migrations.CreateModel(
            name='CalendarioTrabalho',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('dias_semana', models.JSONField(default=cronograma.models.dias_semana_padrao, verbose_name='Dias de trabalho')),
                ('feriados', models.JSONField(blank=True, default=list)),
                ('atualizado_em', models.DateTimeField(auto_now=True)),
                ('empresa', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name='calendario_trabalho', to='core.empresa')),
            ],
            options={
                'verbose_name': 'Calendário de trabalho',
                'verbose_name_plural': 'Calendários de trabalho',
            },
        ),
        migrations.CreateModel(
            name='Cronograma',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('inicio_base', models.DateField(verbose_name='Início do planejamento')),
                ('observacoes', models.TextField(blank=True)),
                ('linha_base', models.JSONField(blank=True, default=dict, editable=False)),
                ('aprovado_em', models.DateTimeField(blank=True, editable=False, null=True)),
                ('criado_em', models.DateTimeField(auto_now_add=True)),
                ('atualizado_em', models.DateTimeField(auto_now=True)),
                ('aprovado_por', models.ForeignKey(blank=True, editable=False, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='cronogramas_aprovados', to=settings.AUTH_USER_MODEL)),
                ('calendario', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='cronogramas', to='cronograma.calendariotrabalho')),
                ('ticket', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name='cronograma', to='tickets.ticket')),
            ],
            options={'ordering': ('inicio_base', 'pk')},
        ),
        migrations.CreateModel(
            name='Etapa',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('titulo', models.CharField(max_length=200, verbose_name='Etapa')),
                ('descricao', models.TextField(blank=True)),
                ('ordem', models.PositiveIntegerField(default=1, verbose_name='Ordem de apresentação')),
                ('duracao_dias', models.PositiveSmallIntegerField(default=1, validators=[django.core.validators.MinValueValidator(1), django.core.validators.MaxValueValidator(365)], verbose_name='Duração em dias úteis')),
                ('inicio_minimo', models.DateField(blank=True, null=True, verbose_name='Não iniciar antes de')),
                ('status', models.CharField(choices=[('nao_iniciada', 'Não iniciada'), ('em_andamento', 'Em andamento'), ('bloqueada', 'Bloqueada'), ('concluida', 'Concluída'), ('cancelada', 'Cancelada')], default='nao_iniciada', max_length=15)),
                ('percentual', models.PositiveSmallIntegerField(default=0, validators=[django.core.validators.MaxValueValidator(100)], verbose_name='Percentual executado')),
                ('inicio_real', models.DateField(blank=True, null=True)),
                ('fim_real', models.DateField(blank=True, null=True)),
                ('motivo_bloqueio', models.TextField(blank=True, verbose_name='Motivo do bloqueio')),
                ('criado_em', models.DateTimeField(auto_now_add=True)),
                ('atualizado_em', models.DateTimeField(auto_now=True)),
                ('cronograma', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='etapas', to='cronograma.cronograma')),
                ('executores', models.ManyToManyField(blank=True, related_name='etapas_cronograma', to='colaborador.colaborador')),
                ('predecessoras', models.ManyToManyField(blank=True, related_name='sucessoras', to='cronograma.etapa')),
                ('responsavel', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='etapas_responsavel', to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'ordering': ('ordem', 'pk'),
                'constraints': [
                    models.CheckConstraint(condition=models.Q(duracao_dias__gte=1, duracao_dias__lte=365), name='cronograma_etapa_duracao_valida'),
                    models.CheckConstraint(condition=models.Q(percentual__gte=0, percentual__lte=100), name='cronograma_etapa_percentual_valido'),
                ],
            },
        ),
    ]
