from datetime import date, datetime

from django import forms
from django.contrib.auth import get_user_model
from django.core.exceptions import NON_FIELD_ERRORS, ValidationError

from colaborador.models import Colaborador
from .models import CalendarioTrabalho, Cronograma, DIAS_SEMANA, Etapa
from .services import validar_predecessoras


def data_widget():
    return forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date', 'class': 'form-control'})


class CronogramaBaseForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            if not isinstance(field.widget, forms.CheckboxSelectMultiple):
                field.widget.attrs.setdefault('class', 'form-control')
            if isinstance(field, forms.DateField):
                field.input_formats = ['%Y-%m-%d', '%d/%m/%Y']

    def _update_errors(self, errors):
        # A validação do modelo também pode apontar uma associação que não faz
        # parte deste formulário (por exemplo, responsável desativado).
        if hasattr(errors, 'error_dict'):
            mensagens = {}
            for field, values in errors.error_dict.items():
                destino = field if field in self.fields else NON_FIELD_ERRORS
                mensagens.setdefault(destino, []).extend(values)
            errors = ValidationError(mensagens)
        return super()._update_errors(errors)


class CronogramaForm(CronogramaBaseForm):
    class Meta:
        model = Cronograma
        fields = ['inicio_base', 'observacoes']
        widgets = {
            'inicio_base': data_widget(),
            'observacoes': forms.Textarea(attrs={'rows': 3}),
        }
        help_texts = {
            'inicio_base': 'As datas das etapas serão calculadas a partir deste dia, respeitando o calendário e as dependências.',
        }


class EtapaForm(CronogramaBaseForm):
    def __init__(self, *args, cronograma, **kwargs):
        super().__init__(*args, **kwargs)
        self.cronograma = cronograma
        self.instance.cronograma = cronograma
        empresa_id = cronograma.ticket.empresa_id
        User = get_user_model()
        self.fields['responsavel'].queryset = User.objects.filter(
            is_active=True, vinculo_empresa__empresa_id=empresa_id,
        ).exclude(groups__name__in=('assinante', 'cliente')).distinct().order_by(
            'first_name', 'last_name', 'username',
        )
        self.fields['responsavel'].label_from_instance = lambda user: user.get_full_name() or user.username
        self.fields['executores'].queryset = Colaborador.objects.filter(
            empresa_id=empresa_id, ativo=True,
        ).only('id', 'tipo_pessoa', 'nome_completo', 'razao_social').order_by('pk')
        self.fields['predecessoras'].queryset = cronograma.etapas.exclude(
            pk=self.instance.pk,
        ).order_by('ordem', 'pk')
        self.fields['executores'].widget.attrs['size'] = 5
        self.fields['predecessoras'].widget.attrs['size'] = 5

    class Meta:
        model = Etapa
        fields = [
            'titulo', 'descricao', 'ordem', 'duracao_dias', 'inicio_minimo',
            'responsavel', 'executores', 'predecessoras',
        ]
        labels = {
            'responsavel': 'Responsável pelo acompanhamento',
            'executores': 'Colaboradores executores',
            'predecessoras': 'Etapas anteriores obrigatórias',
        }
        widgets = {
            'descricao': forms.Textarea(attrs={'rows': 3}),
            'inicio_minimo': data_widget(),
            'duracao_dias': forms.NumberInput(attrs={'min': 1, 'max': 365}),
            'ordem': forms.NumberInput(attrs={'min': 0}),
        }
        help_texts = {
            'ordem': 'A ordem organiza a lista. As dependências definem quando a etapa poderá começar.',
            'duracao_dias': 'O dia de início conta como o primeiro dia útil. Máximo de 365 dias úteis por etapa.',
            'inicio_minimo': 'Opcional. A etapa também respeitará suas predecessoras e o calendário.',
            'executores': 'Selecione os colaboradores da empresa que executarão esta etapa.',
            'predecessoras': 'Esta etapa começará no próximo dia útil após o término previsto de todas as etapas selecionadas.',
        }

    def clean_predecessoras(self):
        anteriores = self.cleaned_data['predecessoras']
        validar_predecessoras(self.instance, anteriores)
        return anteriores


class AndamentoForm(CronogramaBaseForm):
    class Meta:
        model = Etapa
        fields = ['status', 'percentual', 'inicio_real', 'fim_real', 'motivo_bloqueio']
        labels = {
            'status': 'Situação da etapa', 'inicio_real': 'Início real', 'fim_real': 'Término real',
        }
        widgets = {
            'percentual': forms.NumberInput(attrs={'min': 0, 'max': 100}),
            'inicio_real': data_widget(), 'fim_real': data_widget(),
            'motivo_bloqueio': forms.Textarea(attrs={'rows': 3}),
        }
        help_texts = {
            'percentual': 'Informe de 0 a 100. Uma etapa concluída deve estar em 100%.',
            'motivo_bloqueio': 'Obrigatório quando a etapa estiver bloqueada.',
        }


class CalendarioForm(CronogramaBaseForm):
    dias_semana = forms.TypedMultipleChoiceField(
        label='Dias de trabalho', choices=DIAS_SEMANA, coerce=int,
        widget=forms.CheckboxSelectMultiple, required=True,
    )
    feriados = forms.CharField(
        label='Feriados e dias sem trabalho', required=False,
        widget=forms.Textarea(attrs={'rows': 6, 'placeholder': '25/12/2026\n01/01/2027'}),
        help_text='Informe uma data por linha, em DD/MM/AAAA ou AAAA-MM-DD. Cadastre também os feriados locais que se aplicam à empresa.',
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.is_bound:
            self.initial['feriados'] = '\n'.join(
                date.fromisoformat(valor).strftime('%d/%m/%Y') for valor in self.instance.feriados
            )

    class Meta:
        model = CalendarioTrabalho
        fields = ['dias_semana', 'feriados']

    def clean_dias_semana(self):
        dias = self.cleaned_data['dias_semana']
        if len(dias) != len(set(dias)):
            raise forms.ValidationError('Selecione cada dia de trabalho apenas uma vez.')
        return sorted(dias)

    def clean_feriados(self):
        linhas = self.cleaned_data['feriados'].splitlines()
        if len(linhas) > 3660:
            raise forms.ValidationError('Informe no máximo 3.660 feriados.')
        datas = []
        for linha in linhas:
            valor = linha.strip()
            if not valor:
                continue
            parsed = None
            for formato in ('%d/%m/%Y', '%Y-%m-%d'):
                try:
                    parsed = datetime.strptime(valor, formato).date()
                    break
                except ValueError:
                    continue
            if parsed is None:
                raise forms.ValidationError(f'Data inválida: {valor[:30]}. Use DD/MM/AAAA ou AAAA-MM-DD.')
            datas.append(parsed.isoformat())
        return sorted(set(datas))
