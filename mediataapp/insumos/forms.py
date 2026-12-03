from decimal import Decimal

from django import forms
from django.forms import BaseFormSet, formset_factory

from clientes.forms import EmpresaCadastroForm
from .models import Insumos


TIPOS_COMPONENTE = [(tipo, nome) for tipo, nome in Insumos.TIPO_CHOISES if tipo != 'C']
VALOR_MAXIMO = Decimal('99999999.99')


class ValorComponenteField(forms.DecimalField):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault('max_digits', 10)
        kwargs.setdefault('decimal_places', 2)
        kwargs.setdefault('min_value', Decimal('0'))
        kwargs.setdefault('localize', True)
        kwargs.setdefault('widget', forms.TextInput(attrs={
            'class': 'form-control', 'inputmode': 'decimal', 'placeholder': '0,00',
        }))
        kwargs.setdefault('error_messages', {
            'required': 'Informe o valor deste tipo.',
            'invalid': 'Informe um valor válido, como 25,50.',
            'min_value': 'O valor não pode ser negativo.',
            'max_decimal_places': 'Use no máximo duas casas decimais.',
        })
        super().__init__(*args, **kwargs)


class ComponenteInsumoForm(forms.Form):
    tipo = forms.ChoiceField(
        choices=[('', 'Selecione o tipo'), *TIPOS_COMPONENTE], label='Tipo',
        widget=forms.Select(attrs={'class': 'form-select'}),
    )
    valor_unit = ValorComponenteField(label='Valor por unidade')


class BaseComposicaoFormSet(BaseFormSet):
    def clean(self):
        super().clean()
        if any(self.errors):
            return
        componentes = []
        tipos = set()
        for form in self.forms:
            dados = form.cleaned_data
            if not dados or dados.get('DELETE'):
                continue
            tipo = dados['tipo']
            if tipo in tipos:
                form.add_error('tipo', 'Este tipo já está na composição. Informe um valor por tipo.')
            tipos.add(tipo)
            componentes.append({'tipo': tipo, 'valor_unit': dados['valor_unit']})
        if not componentes:
            raise forms.ValidationError('Adicione ao menos um tipo à composição.')
        if sum((item['valor_unit'] for item in componentes), Decimal('0')) > VALOR_MAXIMO:
            raise forms.ValidationError('O valor unitário final não pode ultrapassar R$ 99.999.999,99.')
        self.componentes_validos = componentes


ComposicaoFormSet = formset_factory(
    ComponenteInsumoForm, formset=BaseComposicaoFormSet,
    extra=0, min_num=1, validate_min=True, max_num=5, validate_max=True,
    absolute_max=10, can_delete=True,
)


class InsumoForm(EmpresaCadastroForm):
    valor_unit = ValorComponenteField(label='Valor unitário', required=False)

    def __init__(self, *args, componentes=None, composicao=False, **kwargs):
        # Campos derivados são definidos pelo servidor; o total enviado não é usado.
        composicao = composicao or componentes is not None
        if composicao:
            dados = kwargs.get('data') if 'data' in kwargs else args[0] if args else None
            if dados is not None:
                dados = dados.copy()
                instance = kwargs.get('instance')
                if componentes:
                    dados['tipo'] = componentes[0]['tipo'] if len(componentes) == 1 else 'C'
                    dados['valor_unit'] = str(sum((c['valor_unit'] for c in componentes), Decimal('0')))
                else:
                    dados['tipo'] = getattr(instance, 'tipo', None) or 'M'
                    dados['valor_unit'] = getattr(instance, 'valor_unit', None)
                if 'quant' not in dados:
                    dados['quant'] = getattr(instance, 'quant', 1)
                if args:
                    args = (dados, *args[1:])
                else:
                    kwargs['data'] = dados
        super().__init__(*args, **kwargs)
        if not composicao:
            self.fields['tipo'].choices = TIPOS_COMPONENTE

    class Meta:
        model = Insumos
        fields = ['insumo', 'tipo', 'unidade', 'valor_unit', 'quant']
        labels = {
            'insumo': 'Insumo', 'tipo': 'Tipo', 'valor_unit': 'Valor unitário',
            'unidade': 'Unidade', 'quant': 'Quantidade',
        }
        widgets = {
            'insumo': forms.TextInput(attrs={
                'class': 'form-control', 'placeholder': 'Ex: Pintura de parede',
            }),
            'quant': forms.NumberInput(attrs={'class': 'form-control', 'placeholder': 'Ex: 10'}),
            'tipo': forms.Select(attrs={'class': 'form-select'}),
            'unidade': forms.Select(attrs={'class': 'form-select'}),
        }
