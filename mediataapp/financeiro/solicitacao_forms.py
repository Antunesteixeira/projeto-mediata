"""Conferência dos dados cadastrados para uma solicitação de pagamento."""

from django import forms

from colaborador.models import Colaborador


class SolicitacaoPagamentoForm(forms.Form):
    favorecido = forms.ModelChoiceField(
        label='Colaborador / favorecido', queryset=Colaborador.objects.none(),
        empty_label='Selecione o favorecido',
        widget=forms.Select(attrs={'class': 'form-select'}),
    )
    forma_pagamento = forms.ChoiceField(
        label='Forma de pagamento',
        choices=(('pix', 'PIX'), ('transferencia', 'Transferência bancária')),
        widget=forms.Select(attrs={'class': 'form-select'}),
    )
    observacoes = forms.CharField(
        label='Observações', required=False, max_length=2000,
        widget=forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
    )
    confirmar_dados = forms.BooleanField(
        label='Conferi o favorecido, a titularidade e os dados para pagamento.',
        error_messages={'required': 'Confira os dados e marque a confirmação antes de emitir.'},
        widget=forms.CheckboxInput(attrs={'class': 'form-check-input'}),
    )
    conferencia_token = forms.CharField(
        label='Conferência dos dados', required=False, widget=forms.HiddenInput(),
    )

    def __init__(self, *args, empresa, conferir=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['favorecido'].queryset = Colaborador.objects.filter(
            empresa=empresa, ativo=True,
        ).only('id', 'tipo_pessoa', 'nome_completo', 'razao_social').order_by(
            'nome_completo', 'razao_social', 'pk',
        )
        if conferir:
            self.fields['confirmar_dados'].required = False


class CancelarSolicitacaoForm(forms.Form):
    motivo = forms.CharField(
        label='Motivo do cancelamento', max_length=1000,
        widget=forms.Textarea(attrs={
            'class': 'form-control', 'rows': 2,
            'placeholder': 'Informe o motivo para manter o histórico da solicitação.',
        }),
    )
