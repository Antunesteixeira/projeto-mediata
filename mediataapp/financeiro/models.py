from decimal import Decimal
import uuid

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone


class LancamentoManual(models.Model):
    class Operacao(models.TextChoices):
        CREDITO = 'credito', 'Crédito'
        DEBITO = 'debito', 'Débito'

    empresa = models.ForeignKey(
        'core.Empresa',
        on_delete=models.PROTECT,
        related_name='lancamentos_financeiros_manuais',
        verbose_name='Empresa',
    )
    criado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        editable=False,
        verbose_name='Criado por',
    )
    operacao = models.CharField('Operação', max_length=7, choices=Operacao.choices)
    descricao = models.CharField('Descrição', max_length=255)
    contraparte = models.CharField(
        'Cliente/Favorecido', max_length=255, blank=True, default='',
    )
    valor = models.DecimalField(
        'Valor',
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(Decimal('0.01'))],
    )
    data_vencimento = models.DateField('Vencimento', db_index=True)
    liquidado = models.BooleanField('Quitado', default=False)
    data_quitacao = models.DateField('Data da quitação', null=True, blank=True)
    criado_em = models.DateTimeField('Criado em', auto_now_add=True)
    atualizado_em = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Lançamento manual'
        verbose_name_plural = 'Lançamentos manuais'
        ordering = ['data_vencimento', 'id']
        constraints = [
            models.CheckConstraint(
                condition=models.Q(valor__gt=0),
                name='financeiro_manual_valor_positivo',
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(liquidado=False, data_quitacao__isnull=True)
                    | models.Q(liquidado=True, data_quitacao__isnull=False)
                ),
                name='financeiro_manual_quitacao_coerente',
            ),
        ]

    def __str__(self):
        return self.descricao

    def clean(self):
        super().clean()
        errors = {}
        if self.liquidado:
            if self.data_quitacao is None:
                errors['data_quitacao'] = 'Informe a data da quitação.'
            elif self.data_quitacao > timezone.localdate():
                errors['data_quitacao'] = 'A data da quitação não pode ser futura.'
        elif self.data_quitacao is not None:
            errors['data_quitacao'] = (
                'Marque o lançamento como quitado ou remova a data da quitação.'
            )
        if errors:
            raise ValidationError(errors)


class SolicitacaoPagamento(models.Model):
    """Documento emitido para um débito, sem representar sua quitação."""

    class Status(models.TextChoices):
        EMITIDA = 'emitida', 'Emitida'
        CANCELADA = 'cancelada', 'Cancelada'

    key = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    empresa = models.ForeignKey(
        'core.Empresa', on_delete=models.PROTECT,
        related_name='solicitacoes_pagamento',
    )
    pagamento = models.ForeignKey(
        'tickets.Pagamentos', on_delete=models.PROTECT,
        null=True, blank=True, related_name='solicitacoes_pagamento',
    )
    lancamento_manual = models.ForeignKey(
        LancamentoManual, on_delete=models.PROTECT,
        null=True, blank=True, related_name='solicitacoes_pagamento',
    )
    favorecido = models.ForeignKey(
        'colaborador.Colaborador', on_delete=models.PROTECT,
        related_name='solicitacoes_pagamento',
    )
    criado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, editable=False, related_name='solicitacoes_pagamento_criadas',
    )
    criado_em = models.DateTimeField(auto_now_add=True)
    status = models.CharField(max_length=9, choices=Status.choices, default=Status.EMITIDA)
    dados = models.JSONField(editable=False)
    cancelado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, blank=True, editable=False,
        related_name='solicitacoes_pagamento_canceladas',
    )
    cancelado_por_nome = models.CharField(max_length=301, blank=True, default='', editable=False)
    cancelado_em = models.DateTimeField(null=True, blank=True, editable=False)
    motivo_cancelamento = models.CharField(max_length=1000, blank=True, default='')

    class Meta:
        verbose_name = 'Solicitação de pagamento'
        verbose_name_plural = 'Solicitações de pagamento'
        ordering = ('-criado_em', '-pk')
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(pagamento__isnull=False, lancamento_manual__isnull=True)
                    | models.Q(pagamento__isnull=True, lancamento_manual__isnull=False)
                ), name='solicitacao_pagamento_uma_origem',
            ),
            models.UniqueConstraint(
                fields=('pagamento',), condition=models.Q(status='emitida'),
                name='solicitacao_pagamento_emitida_uniq',
            ),
            models.UniqueConstraint(
                fields=('lancamento_manual',), condition=models.Q(status='emitida'),
                name='solicitacao_manual_emitida_uniq',
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(status='emitida', cancelado_em__isnull=True,
                             cancelado_por__isnull=True, cancelado_por_nome='', motivo_cancelamento='')
                    | (models.Q(status='cancelada', cancelado_em__isnull=False)
                       & ~models.Q(motivo_cancelamento=''))
                ), name='solicitacao_cancelamento_coerente',
            ),
        ]

    @property
    def numero(self):
        if self.pk is None:
            return ''
        criado = self.criado_em or timezone.now()
        if timezone.is_aware(criado):
            criado = timezone.localtime(criado)
        return f'SP-{criado.year}-{self.pk:06d}'

    def __str__(self):
        return self.numero or 'Nova solicitação de pagamento'

    def clean(self):
        super().clean()
        errors = []
        if bool(self.pagamento_id) == bool(self.lancamento_manual_id):
            errors.append('Selecione exatamente um débito de origem.')
        if not isinstance(self.dados, dict) or self.dados.get('versao') != 1 or any(
            not isinstance(self.dados.get(chave), dict)
            for chave in ('empresa', 'origem', 'favorecido', 'pagamento', 'solicitante')
        ):
            errors.append('Os dados da solicitação precisam conter um registro válido da emissão.')
        elif (
            self.dados['empresa'].get('id') != self.empresa_id
            or self.dados['favorecido'].get('id') != self.favorecido_id
            or self.dados['origem'].get('tipo') != ('ticket' if self.pagamento_id else 'manual')
            or self.dados['origem'].get('id') != (self.pagamento_id or self.lancamento_manual_id)
        ):
            errors.append('O registro da emissão precisa corresponder à origem e ao favorecido selecionados.')
        if self.status == self.Status.EMITIDA:
            if self.cancelado_em or self.cancelado_por_id or self.cancelado_por_nome or self.motivo_cancelamento:
                errors.append('Uma solicitação emitida não possui dados de cancelamento.')
        elif self.status == self.Status.CANCELADA:
            if not self.cancelado_em or not self.motivo_cancelamento.strip():
                errors.append('Informe a data e o motivo do cancelamento.')
        if self._state.adding and bool(self.pagamento_id) != bool(self.lancamento_manual_id):
            try:
                if self.pagamento_id:
                    origem = self.pagamento
                    empresa_id = origem.ticket_pagamento.empresa_id
                    quitado = origem.status_pagamento
                else:
                    origem = self.lancamento_manual
                    empresa_id = origem.empresa_id
                    quitado = origem.liquidado
                    if origem.operacao != LancamentoManual.Operacao.DEBITO:
                        errors.append('Solicitações de pagamento são permitidas somente para débitos.')
                if empresa_id is None or empresa_id != self.empresa_id:
                    errors.append('O débito precisa pertencer à empresa da solicitação.')
                if self.favorecido_id and (
                    self.favorecido.empresa_id != self.empresa_id or not self.favorecido.ativo
                ):
                    errors.append('Selecione um favorecido ativo da mesma empresa do débito.')
                if quitado:
                    errors.append('O débito já está quitado.')
            except ObjectDoesNotExist:
                errors.append('Selecione uma origem e um favorecido cadastrados.')
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self._state.adding:
            anterior = type(self).objects.get(pk=self.pk)
            imutaveis = (
                'key', 'empresa_id', 'pagamento_id', 'lancamento_manual_id',
                'favorecido_id', 'criado_por_id', 'criado_em', 'dados',
            )
            if any(getattr(anterior, campo) != getattr(self, campo) for campo in imutaveis):
                raise ValidationError('Os dados de uma solicitação emitida são preservados no histórico.')
            if anterior.status == self.Status.CANCELADA and any(
                getattr(anterior, campo) != getattr(self, campo) for campo in (
                    'status', 'cancelado_por_id', 'cancelado_por_nome',
                    'cancelado_em', 'motivo_cancelamento',
                )
            ):
                raise ValidationError('Uma solicitação cancelada não pode ser reativada nem alterada.')
        self.full_clean()
        return super().save(*args, **kwargs)
