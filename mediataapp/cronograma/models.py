from datetime import date

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models.signals import m2m_changed
from django.dispatch import receiver
from django.utils import timezone


DIAS_SEMANA = (
    (0, 'Segunda-feira'), (1, 'Terça-feira'), (2, 'Quarta-feira'),
    (3, 'Quinta-feira'), (4, 'Sexta-feira'), (5, 'Sábado'), (6, 'Domingo'),
)


def dias_semana_padrao():
    return [0, 1, 2, 3, 4]


class CalendarioTrabalho(models.Model):
    empresa = models.OneToOneField(
        'core.Empresa', on_delete=models.CASCADE, related_name='calendario_trabalho',
    )
    dias_semana = models.JSONField('Dias de trabalho', default=dias_semana_padrao)
    feriados = models.JSONField(default=list, blank=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Calendário de trabalho'
        verbose_name_plural = 'Calendários de trabalho'

    def __str__(self):
        return f'Calendário de {self.empresa}'

    def clean(self):
        super().clean()
        erros = {}
        dias = self.dias_semana
        if (
            not isinstance(dias, list) or not dias or len(dias) > 7
            or any(type(dia) is not int or dia < 0 or dia > 6 for dia in dias)
            or len(dias) != len(set(dias))
        ):
            erros['dias_semana'] = 'Selecione pelo menos um dia de trabalho, sem repetir dias.'
        else:
            self.dias_semana = sorted(dias)
        if not isinstance(self.feriados, list) or len(self.feriados) > 3660:
            erros['feriados'] = 'Informe uma lista de até 3.660 feriados.'
        else:
            datas = []
            for valor in self.feriados:
                try:
                    if not isinstance(valor, str) or date.fromisoformat(valor).isoformat() != valor:
                        raise ValueError
                except (TypeError, ValueError):
                    erros['feriados'] = 'Informe feriados válidos no formato AAAA-MM-DD.'
                    break
                datas.append(valor)
            if 'feriados' not in erros:
                self.feriados = sorted(set(datas))
        if erros:
            raise ValidationError(erros)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)


class Cronograma(models.Model):
    ticket = models.OneToOneField(
        'tickets.Ticket', on_delete=models.CASCADE, related_name='cronograma',
    )
    calendario = models.ForeignKey(
        CalendarioTrabalho, on_delete=models.PROTECT, related_name='cronogramas',
    )
    inicio_base = models.DateField('Início do planejamento')
    observacoes = models.TextField(blank=True)
    linha_base = models.JSONField(default=dict, blank=True, editable=False)
    aprovado_em = models.DateTimeField(null=True, blank=True, editable=False)
    aprovado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, blank=True, editable=False, related_name='cronogramas_aprovados',
    )
    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ('inicio_base', 'pk')

    def __str__(self):
        return f'Cronograma do ticket {self.ticket}'

    def clean(self):
        super().clean()
        erros = {}
        if self.ticket_id and self.calendario_id:
            try:
                empresa_id = self.ticket.empresa_id
                if empresa_id is None:
                    erros['ticket'] = 'Atribua o ticket a uma empresa antes de criar o cronograma.'
                elif self.calendario.empresa_id != empresa_id:
                    erros['calendario'] = 'O calendário precisa pertencer à empresa do ticket.'
            except ObjectDoesNotExist:
                pass  # A validação dos campos informa referências inexistentes.
        if not isinstance(self.linha_base, dict):
            erros['linha_base'] = 'A linha de base precisa ser um registro válido do planejamento.'
        elif bool(self.linha_base) != bool(self.aprovado_em):
            erros['linha_base'] = 'A linha de base e a data de aprovação precisam ser registradas juntas.'
        if erros:
            raise ValidationError(erros)

    def save(self, *args, **kwargs):
        self.full_clean()
        if self.pk:
            anterior = type(self).objects.filter(pk=self.pk).values(
                'ticket_id', 'linha_base', 'aprovado_em', 'aprovado_por_id',
            ).first()
            if anterior:
                if anterior['ticket_id'] != self.ticket_id:
                    raise ValidationError('O cronograma não pode ser transferido para outro ticket.')
                if anterior['linha_base'] and any((
                    anterior['linha_base'] != self.linha_base,
                    anterior['aprovado_em'] != self.aprovado_em,
                    anterior['aprovado_por_id'] != self.aprovado_por_id,
                )):
                    raise ValidationError('O planejamento aprovado está preservado e não pode ser sobrescrito.')
        return super().save(*args, **kwargs)


class Etapa(models.Model):
    class Status(models.TextChoices):
        NAO_INICIADA = 'nao_iniciada', 'Não iniciada'
        EM_ANDAMENTO = 'em_andamento', 'Em andamento'
        BLOQUEADA = 'bloqueada', 'Bloqueada'
        CONCLUIDA = 'concluida', 'Concluída'
        CANCELADA = 'cancelada', 'Cancelada'

    cronograma = models.ForeignKey(Cronograma, on_delete=models.CASCADE, related_name='etapas')
    titulo = models.CharField('Etapa', max_length=200)
    descricao = models.TextField(blank=True)
    ordem = models.PositiveIntegerField('Ordem de apresentação', default=1)
    duracao_dias = models.PositiveSmallIntegerField(
        'Duração em dias úteis', default=1,
        validators=[MinValueValidator(1), MaxValueValidator(365)],
    )
    inicio_minimo = models.DateField('Não iniciar antes de', null=True, blank=True)
    responsavel = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, blank=True, related_name='etapas_responsavel',
    )
    executores = models.ManyToManyField('colaborador.Colaborador', blank=True, related_name='etapas_cronograma')
    predecessoras = models.ManyToManyField(
        'self', symmetrical=False, blank=True, related_name='sucessoras',
    )
    status = models.CharField(max_length=15, choices=Status.choices, default=Status.NAO_INICIADA)
    percentual = models.PositiveSmallIntegerField(
        'Percentual executado', default=0, validators=[MaxValueValidator(100)],
    )
    inicio_real = models.DateField(null=True, blank=True)
    fim_real = models.DateField(null=True, blank=True)
    motivo_bloqueio = models.TextField('Motivo do bloqueio', blank=True)
    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ('ordem', 'pk')
        constraints = [
            models.CheckConstraint(
                condition=models.Q(duracao_dias__gte=1, duracao_dias__lte=365),
                name='cronograma_etapa_duracao_valida',
            ),
            models.CheckConstraint(
                condition=models.Q(percentual__gte=0, percentual__lte=100),
                name='cronograma_etapa_percentual_valido',
            ),
        ]

    def __str__(self):
        return self.titulo

    def clean(self):
        super().clean()
        erros = {}
        self.titulo = str(self.titulo or '').strip()
        if not self.titulo:
            erros['titulo'] = 'Informe o nome da etapa.'
        if self.responsavel_id and self.cronograma_id:
            try:
                usuario = self.responsavel
                vinculo = usuario.vinculo_empresa
                empresa_id = self.cronograma.ticket.empresa_id
                if (
                    empresa_id is None or vinculo.empresa_id != empresa_id
                    or not usuario.is_active
                    or usuario.groups.filter(name__in=('assinante', 'cliente')).exists()
                ):
                    erros['responsavel'] = 'Selecione um usuário ativo da empresa do ticket.'
            except ObjectDoesNotExist:
                erros['responsavel'] = 'O responsável precisa estar vinculado à empresa do ticket.'
        hoje = timezone.localdate()
        for campo in ('inicio_real', 'fim_real'):
            valor = getattr(self, campo)
            if isinstance(valor, date) and valor > hoje:
                erros[campo] = 'A data real não pode ser futura.'
        if isinstance(self.inicio_real, date) and isinstance(self.fim_real, date) and self.fim_real < self.inicio_real:
            erros['fim_real'] = 'O término real não pode ocorrer antes do início real.'
        if self.fim_real and not self.inicio_real:
            erros['inicio_real'] = 'Informe o início real antes de registrar o término.'
        if self.status == self.Status.NAO_INICIADA:
            if self.percentual != 0:
                erros['percentual'] = 'Uma etapa não iniciada deve ter execução de 0%.'
            if self.inicio_real or self.fim_real:
                erros['inicio_real'] = 'Uma etapa não iniciada não possui datas reais.'
        elif self.status == self.Status.CONCLUIDA:
            if self.percentual != 100:
                erros['percentual'] = 'Uma etapa concluída deve ter execução de 100%.'
            if not self.inicio_real:
                erros['inicio_real'] = 'Informe o início real da etapa concluída.'
            if not self.fim_real:
                erros['fim_real'] = 'Informe o término real da etapa concluída.'
        else:
            if self.percentual == 100:
                erros['percentual'] = 'Use a situação Concluída ao registrar execução de 100%.'
            if self.status == self.Status.EM_ANDAMENTO and not self.inicio_real:
                erros['inicio_real'] = 'Informe o início real da etapa em andamento.'
            if self.status in (self.Status.EM_ANDAMENTO, self.Status.BLOQUEADA) and self.fim_real:
                erros['fim_real'] = 'Registre o término real ao concluir ou cancelar a etapa.'
            if self.percentual and not self.inicio_real:
                erros['inicio_real'] = 'Informe o início real para registrar execução parcial.'
        if self.status == self.Status.BLOQUEADA and not str(self.motivo_bloqueio or '').strip():
            erros['motivo_bloqueio'] = 'Informe o motivo do bloqueio.'
        if erros:
            raise ValidationError(erros)

    def save(self, *args, **kwargs):
        self.full_clean()
        if self.pk:
            anterior = type(self).objects.filter(pk=self.pk).values_list('cronograma_id', flat=True).first()
            if anterior is not None and anterior != self.cronograma_id:
                raise ValidationError('Uma etapa não pode ser transferida para outro cronograma.')
        elif self.cronograma_id and type(self).objects.filter(cronograma_id=self.cronograma_id).count() >= 1000:
            raise ValidationError('O cronograma permite até 1.000 etapas.')
        return super().save(*args, **kwargs)

    @property
    def possui_execucao(self):
        return bool(
            self.inicio_real or self.fim_real or self.percentual
            or self.status in (self.Status.EM_ANDAMENTO, self.Status.CONCLUIDA)
        )

    def delete(self, *args, **kwargs):
        if self.possui_execucao:
            raise ValidationError('Uma etapa com execução registrada deve ser cancelada, em vez de excluída.')
        if self.sucessoras.exists():
            raise ValidationError('Remova as dependências desta etapa antes de excluí-la.')
        return super().delete(*args, **kwargs)


@receiver(m2m_changed, sender=Etapa.predecessoras.through)
def validar_vinculo_predecessoras(sender, instance, action, reverse, pk_set, **kwargs):
    if action != 'pre_add' or not pk_set:
        return
    from .services import validar_predecessoras

    if reverse:
        etapas = list(Etapa.objects.filter(pk__in=pk_set))
        if len(etapas) != len(pk_set):
            raise ValidationError('Uma das etapas dependentes não existe.')
        for etapa in etapas:
            predecessoras = list(etapa.predecessoras.all())
            predecessoras.append(instance)
            validar_predecessoras(etapa, predecessoras)
    else:
        predecessoras = list(Etapa.objects.filter(pk__in=pk_set))
        if len(predecessoras) != len(pk_set):
            raise ValidationError('Uma das etapas predecessoras não existe.')
        predecessoras.extend(instance.predecessoras.exclude(pk__in=pk_set))
        validar_predecessoras(instance, predecessoras)


@receiver(m2m_changed, sender=Etapa.executores.through)
def validar_vinculo_executores(sender, instance, action, reverse, pk_set, **kwargs):
    if action != 'pre_add' or not pk_set:
        return
    from colaborador.models import Colaborador

    if reverse:
        etapas = list(Etapa.objects.filter(pk__in=pk_set).select_related('cronograma__ticket'))
        if len(etapas) != len(pk_set) or any(
            etapa.cronograma.ticket.empresa_id != instance.empresa_id for etapa in etapas
        ) or not instance.ativo:
            raise ValidationError('Os executores precisam estar ativos e pertencer à empresa do ticket.')
    else:
        empresa_id = instance.cronograma.ticket.empresa_id
        validos = Colaborador.objects.filter(pk__in=pk_set, empresa_id=empresa_id, ativo=True)
        if empresa_id is None or validos.count() != len(pk_set):
            raise ValidationError('Selecione apenas colaboradores ativos da empresa do ticket.')
