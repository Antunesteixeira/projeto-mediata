from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DataError, IntegrityError, transaction
from django.db.models import ProtectedError
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from core.tenancy import dados_da_empresa, pode_gerenciar_empresa
from .forms import ComposicaoFormSet, InsumoForm
from .models import Insumos


def _exigir_gestao(user):
    if not pode_gerenciar_empresa(user):
        raise PermissionDenied('Seu acesso não permite gerenciar insumos da empresa.')


def _formularios(request, instance=None):
    post = request.POST if request.method == 'POST' else None
    tem_composicao = post is not None and any(chave.startswith('componentes-') for chave in post)
    if tem_composicao:
        formset = ComposicaoFormSet(post, prefix='componentes')
        componentes = formset.componentes_validos if formset.is_valid() else None
        form = InsumoForm(
            post, instance=instance, actor=request.user,
            componentes=componentes, composicao=True,
        )
    else:
        form = InsumoForm(post, instance=instance, actor=request.user)
        if post is not None:
            initial = [{'tipo': post.get('tipo', ''), 'valor_unit': post.get('valor_unit', '')}]
        else:
            initial = instance.componentes_precos() if instance is not None else [{}]
        formset = ComposicaoFormSet(prefix='componentes', initial=initial)
    return form, formset, tem_composicao


def _salvar_insumo(form, componentes=None):
    novo = form.instance.pk is None
    try:
        with transaction.atomic():
            insumo = form.save()
            if componentes is not None:
                insumo.salvar_composicao(componentes)
            return insumo
    except ValidationError as error:
        form.add_error(None, error.messages)
    except IntegrityError:
        form.add_error(None, 'Já existe um cadastro com estes dados na empresa. Verifique os campos informados.')
    except DataError:
        form.add_error(None, 'O valor informado ultrapassa o limite permitido para o insumo.')
    if novo:
        form.instance.pk = None
        form.instance._state.adding = True
    return None


def _contexto(form, formset, insumos, instance=None):
    if formset.is_bound:
        componentes = formset.componentes_validos if formset.is_valid() else []
    else:
        componentes = formset.initial
    valores = [item.get('valor_unit') for item in componentes]
    try:
        total = None
        if valores and all(valor not in (None, '') for valor in valores):
            total = sum((Decimal(str(valor)) for valor in valores), Decimal('0'))
        if total is not None and not total.is_finite():
            total = None
    except (InvalidOperation, TypeError, ValueError):
        total = None
    return {
        'form': form, 'composicao_formset': formset, 'total_composicao': total,
        'insumos': insumos, 'insumo': instance,
    }


@login_required
def insumos(request):
    _exigir_gestao(request.user)
    insumos_obj = dados_da_empresa(request.user, Insumos.objects.all()).prefetch_related('componentes')
    form, formset, tem_composicao = _formularios(request)
    if request.method == 'POST':
        valido = form.is_valid()
        if tem_composicao:
            valido = formset.is_valid() and valido
        if valido:
            componentes = formset.componentes_validos if tem_composicao else None
            if _salvar_insumo(form, componentes) is not None:
                messages.success(request, 'Insumo cadastrado com sucesso!')
                return redirect('index-insumos')
        messages.error(request, 'Não foi possível cadastrar o insumo, revise os dados.')
    return render(request, 'insumos/index-insumos.html', _contexto(form, formset, insumos_obj))


@login_required
def editar_insumos(request, id):
    _exigir_gestao(request.user)
    insumos_obj = dados_da_empresa(request.user, Insumos.objects.all()).prefetch_related('componentes')
    insumo = get_object_or_404(insumos_obj, id=id)
    form, formset, tem_composicao = _formularios(request, insumo)
    if request.method == 'POST':
        valido = form.is_valid()
        if tem_composicao:
            valido = formset.is_valid() and valido
        if valido:
            componentes = formset.componentes_validos if tem_composicao else None
            if _salvar_insumo(form, componentes) is not None:
                messages.success(request, f'Insumo {insumo.codigo.upper()} — {insumo.insumo} atualizado com sucesso!')
                return redirect('index-insumos')
        messages.error(request, 'Não foi possível atualizar o insumo, revise os dados.')
    return render(request, 'insumos/index-insumos.html', _contexto(form, formset, insumos_obj, insumo))


@login_required
@require_POST
def deletar_insumo(request, id):
    _exigir_gestao(request.user)
    insumo = get_object_or_404(dados_da_empresa(request.user, Insumos.objects.all()), id=id)
    try:
        insumo.delete()
        messages.success(request, f'O Insumo #{insumo.insumo} foi deletado com sucesso!')
    except ProtectedError:
        messages.error(request, 'Não foi possível excluir o insumo porque há registros relacionados protegendo-o.')
    return redirect('index-insumos')
