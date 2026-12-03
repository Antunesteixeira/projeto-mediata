import random
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.core.validators import DecimalValidator
from django.db import models, router, transaction


TIPOS_COMPONENTES = (
    ('M', 'Material'), ('O', 'Mão de Obra'), ('S', 'Serviço'),
    ('E', 'Equipamento'), ('T', 'Taxa'),
)
ORDEM_COMPONENTES = {tipo: posicao for posicao, (tipo, _) in enumerate(TIPOS_COMPONENTES)}
LIMITE_VALOR_INSUMO = Decimal('99999999.99')


def _soma_componentes(componentes):
    valores = [componente['valor_unit'] for componente in componentes if componente['valor_unit'] is not None]
    return sum(valores, Decimal('0')) if valores else None


def _validar_valor_componente(valor):
    if valor is None:
        return None
    try:
        valor = Decimal(str(valor))
    except (InvalidOperation, ValueError, TypeError):
        raise ValidationError('Informe um valor válido para cada tipo.')
    if not valor.is_finite() or valor < 0:
        raise ValidationError('Os valores dos tipos devem ser maiores ou iguais a zero.')
    DecimalValidator(max_digits=10, decimal_places=2)(valor)
    return valor.quantize(Decimal('0.01'))

class Insumos(models.Model):
    empresa = models.ForeignKey(
        'core.Empresa', on_delete=models.PROTECT, null=True, blank=True,
        related_name='insumos',
    )

    TIPO_CHOISES = [
        ('S', 'Serviço'), 
        ('M', 'Material'),
        ('O', 'Mão de Obra'), 
        ('E', 'Equipamento'),
        ('T', 'Taxa'),
        ('C', 'Composto'),
    ]

    UNIDADE_MEDIDA_CHOICES = [
        ('10M', '10 Metros (10M)'),
        ('18L', '18 Litros (18L)'),
        ('200KG', '200 Quilogramas (200KG)'),
        ('310ML', '310 Mililitros (310ML)'),
        ('50KG', '50 Quilogramas (50KG)'),
        ('AS', 'Atividade semanal (AS)'),
        ('BALDE', 'Balde (BALDE)'),
        ('BD', 'Balde (BD)'),
        ('BARRA', 'Barra (BARRA)'),
        ('CX', 'Caixa (CX)'),
        ('CM', 'Centímetro (CM)'),
        ('CM2', 'Centímetro quadrado (CM2)'),
        ('CENTO', 'Cento (CENTO)'),
        ('CJ', 'Conjunto (CJ)'),
        ('CHI', 'Custos horários improdutivos (CHI)'),
        ('CHP', 'Custos horários produtivos (CHP)'),
        ('DM3', 'Decímetro cúbico (DM3)'),
        ('DIA', 'Dia (DIA)'),
        ('DZ', 'Dúzia (DZ)'),
        ('FL', 'Folha (FL)'),
        ('GL', 'Galão (GL)'),
        ('G', 'Grama (G)'),
        ('HA', 'Hectare (HA)'),
        ('H', 'Hora (H)'),
        ('JG', 'Jogo (JG)'),
        ('LT', 'Latão (LT)'),
        ('L', 'Litro (L)'),
        ('MES', 'Mês (MES)'),
        ('M', 'Metro (M)'),
        ('M3', 'Metro cúbico (M3)'),
        ('M3XKM', 'Metro cúbico x quilômetro (M3XKM)'),
        ('M/MES', 'Metro por mês (M/MES)'),
        ('M2', 'Metro quadrado (M2)'),
        ('M2/MES', 'Metro quadrado por mês (M2/MES)'),
        ('MG', 'Miligrama (MG)'),
        ('MIL', 'Milheiro (MIL)'),
        ('ML', 'Mililitro (ML)'),
        ('MM', 'Milímetro (MM)'),
        # PC e SC mantêm o significado dos cadastros existentes.
        ('PCT', 'Pacote (PCT)'),
        ('PAR', 'Par (PAR)'),
        ('PC', 'Peça (PC)'),
        ('PÇ', 'Peça (PÇ)'),
        ('pp.', 'Porcentagem (pp.)'),
        ('KG', 'Quilograma (KG)'),
        ('KM', 'Quilômetro (KM)'),
        ('KW/H', 'Quilowatt por hora (KW/H)'),
        ('RL', 'Rolo (RL)'),
        ('ROLO', 'Rolo (ROLO)'),
        ('SC', 'Saca (SC)'),
        ('SACO', 'Saco (SACO)'),
        ('SC25KG', 'Saco de 25 Quilogramas (SC25KG)'),
        ('S', 'Serviço (S)'),
        ('T', 'Tonelada (T)'),
        ('T/KM', 'Tonelada por quilômetro (T/KM)'),
        ('TXKM', 'Tonelada x quilômetro (TXKM)'),
        ('TUBO', 'Tubo (TUBO)'),
        ('UN', 'Unidade (UN)'),
        ('VB', 'Valor base (VB)'),
        ('VG', 'Valor global (VG)'),
        ('V', 'Vara (V)'),
    ]


    insumo = models.CharField(max_length=255)
    codigo = models.CharField(max_length=9, blank=True)
    tipo = models.CharField(max_length=1, choices=TIPO_CHOISES)
    unidade = models.CharField(max_length=6, choices=UNIDADE_MEDIDA_CHOICES, blank=True, null=True)
    valor_unit = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    quant = models.IntegerField(null=True, blank=True, default=1)

    def __str__(self):
        return self.insumo

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=('empresa', 'codigo'), name='insumos_empresa_codigo_uniq'),
        ]

    def componentes_precos(self):
        """Preço por unidade de cada tipo; o cadastro simples segue compatível."""
        if self.tipo != 'C':
            valor = self.valor_unit
            if valor is not None and not isinstance(valor, Decimal):
                valor = Decimal(str(valor))
            return [{'tipo': self.tipo, 'valor_unit': valor}]
        if not self.pk:
            return []
        componentes = [
            {'tipo': componente.tipo, 'valor_unit': componente.valor_unit}
            for componente in self.componentes.all()
        ]
        return sorted(componentes, key=lambda componente: ORDEM_COMPONENTES.get(componente['tipo'], 99))

    @property
    def descricao_tipos(self):
        nomes = dict(self.TIPO_CHOISES)
        componentes = self.componentes_precos()
        return ' + '.join(nomes.get(componente['tipo'], componente['tipo']) for componente in componentes) or 'Composto'

    @property
    def preco_parcial(self):
        componentes = self.componentes_precos()
        return not componentes or any(componente['valor_unit'] is None for componente in componentes)

    def salvar_composicao(self, componentes):
        """Troca a composição e seu total na mesma transação, sem afetar propostas."""
        if not self.pk:
            raise ValidationError('Salve o cadastro do insumo antes de informar a composição.')
        tipos_permitidos = dict(TIPOS_COMPONENTES)
        normalizados = []
        tipos = set()
        if componentes is None:
            raise ValidationError('Informe pelo menos um tipo para o insumo.')
        for componente in componentes:
            if not isinstance(componente, dict):
                raise ValidationError('Informe um tipo e um valor válidos para cada componente.')
            tipo = componente.get('tipo')
            if tipo not in tipos_permitidos:
                raise ValidationError('Selecione um tipo válido para a composição.')
            if tipo in tipos:
                raise ValidationError('Informe cada tipo apenas uma vez na composição.')
            tipos.add(tipo)
            normalizados.append({'tipo': tipo, 'valor_unit': _validar_valor_componente(componente.get('valor_unit'))})
        if not normalizados:
            raise ValidationError('Informe pelo menos um tipo para o insumo.')
        total = _soma_componentes(normalizados)
        if total is not None and total > LIMITE_VALOR_INSUMO:
            raise ValidationError('A soma dos tipos ultrapassa o valor máximo de R$ 99.999.999,99.')
        using = self._state.db or router.db_for_write(type(self), instance=self)
        with transaction.atomic(using=using):
            type(self).objects.using(using).select_for_update().get(pk=self.pk)
            InsumoComponente.objects.using(using).filter(insumo_id=self.pk).delete()
            InsumoComponente.objects.using(using).bulk_create([
                InsumoComponente(insumo_id=self.pk, **componente) for componente in normalizados
            ])
            self.tipo = normalizados[0]['tipo'] if len(normalizados) == 1 else 'C'
            self.valor_unit = total
            type(self).objects.using(using).filter(pk=self.pk).update(tipo=self.tipo, valor_unit=total)
        self._limpar_cache_componentes()
        return self

    def _limpar_cache_componentes(self):
        getattr(self, '_prefetched_objects_cache', {}).pop('componentes', None)

    def _recalcular_componentes(self, using):
        componentes = list(InsumoComponente.objects.using(using).filter(insumo_id=self.pk).values('tipo', 'valor_unit'))
        total = _soma_componentes(componentes)
        if total is not None and abs(total) > LIMITE_VALOR_INSUMO:
            raise ValidationError('A soma dos tipos ultrapassa o valor máximo de R$ 99.999.999,99.')
        self.tipo = componentes[0]['tipo'] if len(componentes) == 1 else 'C'
        self.valor_unit = total
        type(self).objects.using(using).filter(pk=self.pk).update(tipo=self.tipo, valor_unit=total)
        self._limpar_cache_componentes()

    def save(self, *args, **kwargs):
        using = kwargs.get('using') or router.db_for_write(type(self), instance=self)
        update_fields = kwargs.get('update_fields')
        sincronizar = update_fields is None or bool({'tipo', 'valor_unit'}.intersection(update_fields))
        with transaction.atomic(using=using):
            if not self._state.adding:
                type(self).objects.using(using).select_for_update().filter(pk=self.pk).first()
            if not self.codigo:
                self.codigo = self._generate_unique_codigo()
                if update_fields is not None:
                    kwargs['update_fields'] = set(update_fields) | {'codigo'}
            super().save(*args, **kwargs)
            if sincronizar:
                if self.tipo == 'C':
                    # O formulário salva o pai antes das linhas dentro da mesma atomic.
                    if InsumoComponente.objects.using(using).filter(insumo_id=self.pk).exists():
                        self._recalcular_componentes(using)
                else:
                    componentes = InsumoComponente.objects.using(using).filter(insumo_id=self.pk)
                    componentes.exclude(tipo=self.tipo).delete()
                    if not componentes.filter(tipo=self.tipo).update(valor_unit=self.valor_unit):
                        InsumoComponente.objects.using(using).bulk_create([
                            InsumoComponente(insumo_id=self.pk, tipo=self.tipo, valor_unit=self.valor_unit),
                        ])
                    self._limpar_cache_componentes()

    def _generate_unique_codigo(self):
        while True:
            numero = f"{random.randint(0, 9999):04d}"  # número com 4 dígitos
            codigo = f"INS{numero}"  # adiciona prefixo INS
            if not Insumos.objects.filter(empresa_id=self.empresa_id, codigo=codigo).exists():
                return codigo


class InsumoComponente(models.Model):
    insumo = models.ForeignKey(Insumos, on_delete=models.CASCADE, related_name='componentes')
    tipo = models.CharField(max_length=1, choices=TIPOS_COMPONENTES)
    valor_unit = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)

    class Meta:
        ordering = ('pk',)
        constraints = [
            models.UniqueConstraint(fields=('insumo', 'tipo'), name='insumo_componente_tipo_uniq'),
        ]

    def __str__(self):
        return f'{self.insumo} — {self.get_tipo_display()}'

    def save(self, *args, **kwargs):
        if self.tipo not in dict(TIPOS_COMPONENTES):
            raise ValidationError('Selecione um tipo válido para a composição.')
        self.valor_unit = _validar_valor_componente(self.valor_unit)
        using = kwargs.get('using') or router.db_for_write(type(self), instance=self)
        with transaction.atomic(using=using):
            if self.pk is not None:
                anterior = type(self).objects.using(using).filter(pk=self.pk).values_list('insumo_id', flat=True).first()
                if anterior is not None and anterior != self.insumo_id:
                    raise ValidationError('O componente não pode ser transferido para outro insumo.')
            insumo = Insumos.objects.using(using).select_for_update().get(pk=self.insumo_id)
            super().save(*args, **kwargs)
            insumo._recalcular_componentes(using)
        if 'insumo' in self._state.fields_cache:
            self.insumo.tipo = insumo.tipo
            self.insumo.valor_unit = insumo.valor_unit
            self.insumo._limpar_cache_componentes()

    def delete(self, using=None, keep_parents=False):
        using = using or router.db_for_write(type(self), instance=self)
        with transaction.atomic(using=using):
            insumo = Insumos.objects.using(using).select_for_update().get(pk=self.insumo_id)
            resultado = super().delete(using=using, keep_parents=keep_parents)
            insumo._recalcular_componentes(using)
        if 'insumo' in self._state.fields_cache:
            self.insumo.tipo = insumo.tipo
            self.insumo.valor_unit = insumo.valor_unit
            self.insumo._limpar_cache_componentes()
        return resultado
