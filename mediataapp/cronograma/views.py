from datetime import timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from core.models import Empresa
from core.tenancy import empresa_do_usuario, pode_gerenciar_empresa
from tickets.models import Ticket
from .access import (
    VALORES_TICKET, cronogramas_visiveis, etapa_visivel, exigir_gestao,
    ticket_visivel, tickets_visiveis,
)
from .forms import AndamentoForm, CalendarioForm, CronogramaForm, EtapaForm
from .models import CalendarioTrabalho, Cronograma, Etapa
from .services import aprovar_linha_base, calcular_cronograma


def _erros_form(form, error):
    if hasattr(error, 'error_dict'):
        for field, values in error.error_dict.items():
            form.add_error(field if field in form.fields else None, values)
    else:
        form.add_error(None, error.messages)


def _formulario(request, form, ticket, titulo, *, descricao='', submit_label='Salvar', cronograma=None):
    return render(request, 'cronograma/formulario.html', {
        'form': form, 'ticket': ticket, 'cronograma': cronograma,
        'titulo': titulo, 'descricao': descricao, 'submit_label': submit_label,
        'acao': request.path, 'voltar_url': reverse('cronograma:ticket', kwargs={'key': ticket.key}),
        'pode_gerenciar': True,
    })


def _cronograma_do_ticket(user, ticket):
    return get_object_or_404(cronogramas_visiveis(user), ticket=ticket)


def _gantt(planejamento):
    datas = []
    for linha in planejamento['linhas']:
        datas.extend(filter(None, (
            linha['inicio'], linha['fim'], linha['inicio_original'], linha['fim_original'],
            linha['etapa'].inicio_real, linha['etapa'].fim_real,
        )))
    if not datas:
        return {'gantt_marcas': [], 'gantt_hoje_pct': None, 'gantt_inicio': None, 'gantt_fim': None}
    inicio, fim = min(datas), max(datas)
    total = (fim - inicio).days + 1

    def posicao(dia):
        return round((dia - inicio).days * 100 / total, 5)

    def barra(comeco, termino):
        if comeco is None:
            return None, None
        termino = termino or comeco
        return posicao(comeco), round(((termino - comeco).days + 1) * 100 / total, 5)

    for linha in planejamento['linhas']:
        linha['gantt_inicio_pct'], linha['gantt_largura_pct'] = barra(linha['inicio'], linha['fim'])
        linha['baseline_inicio_pct'], linha['baseline_largura_pct'] = barra(linha['inicio_original'], linha['fim_original'])
        linha['real_inicio_pct'], linha['real_largura_pct'] = barra(linha['etapa'].inicio_real, linha['etapa'].fim_real)
        linha['real_aberto'] = bool(linha['etapa'].inicio_real and not linha['etapa'].fim_real)
    quantidade = min(7, total)
    offsets = sorted({round(index * (total - 1) / max(quantidade - 1, 1)) for index in range(quantidade)})
    marcas = [{
        'posicao_pct': posicao(inicio + timedelta(days=offset)),
        'rotulo': (inicio + timedelta(days=offset)).strftime('%d/%m/%Y'),
    } for offset in offsets]
    hoje = timezone.localdate()
    return {
        'gantt_marcas': marcas, 'gantt_hoje_pct': posicao(hoje) if inicio <= hoje <= fim else None,
        'gantt_inicio': inicio, 'gantt_fim': fim,
    }


@login_required
@never_cache
@require_http_methods(['GET', 'HEAD'])
def index(request):
    consulta = cronogramas_visiveis(request.user)
    q = request.GET.get('q', '').strip()[:200]
    if q:
        consulta = consulta.filter(Q(ticket__ticket__icontains=q) | Q(ticket__descricao__icontains=q))
    pagina = Paginator(consulta.order_by('-inicio_base', '-pk'), 20).get_page(request.GET.get('page'))
    cronogramas = list(pagina.object_list)
    for cronograma in cronogramas:
        try:
            cronograma.planejamento = calcular_cronograma(cronograma)
            cronograma.fim_previsto = cronograma.planejamento['fim']
            cronograma.percentual = cronograma.planejamento['percentual']
        except ValidationError as error:
            cronograma.planejamento = {'alertas': error.messages, 'linhas': []}
            cronograma.fim_previsto = None
            cronograma.percentual = 0
    pode_gerenciar = pode_gerenciar_empresa(request.user)
    sem_cronograma = tickets_visiveis(request.user).filter(
        empresa__isnull=False, empresa__ativo=True, cronograma__isnull=True,
    ).select_related('empresa') if pode_gerenciar else Ticket.objects.none()
    if q:
        sem_cronograma = sem_cronograma.filter(Q(ticket__icontains=q) | Q(descricao__icontains=q))
    return render(request, 'cronograma/index.html', {
        'cronogramas': cronogramas, 'page_obj': pagina, 'paginator': pagina.paginator,
        'tickets_sem_cronograma': sem_cronograma[:50], 'q': q,
        'pode_gerenciar': pode_gerenciar, 'empresa': empresa_do_usuario(request.user),
    })


@login_required
@never_cache
@require_http_methods(['GET', 'HEAD'])
def ticket(request, key):
    ticket_obj = ticket_visivel(request.user, key=key)
    cronograma = cronogramas_visiveis(request.user).filter(ticket=ticket_obj).first()
    pode_gerenciar = pode_gerenciar_empresa(request.user)
    plano = {'linhas': [], 'alertas': [], 'percentual': 0, 'inicio': None, 'fim': None}
    if cronograma is not None:
        try:
            plano = calcular_cronograma(cronograma)
        except ValidationError as error:
            plano['alertas'] = error.messages
    form = CronogramaForm(
        instance=cronograma or Cronograma(ticket=ticket_obj),
        initial={'inicio_base': timezone.localdate()} if cronograma is None else None,
    ) if pode_gerenciar and ticket_obj.empresa_id is not None else None
    context = {
        'ticket': ticket_obj, 'cronograma': cronograma,
        'planejamento': plano, 'linhas': plano['linhas'],
        'form_configuracao': form, 'pode_gerenciar': pode_gerenciar,
        'pode_configurar_calendario': pode_gerenciar and ticket_obj.empresa_id is not None,
    }
    context.update(_gantt(plano))
    return render(request, 'cronograma/ticket.html', context)


@login_required
@never_cache
@require_http_methods(['GET', 'HEAD', 'POST'])
def configurar(request, key):
    exigir_gestao(request.user)
    ticket_obj = ticket_visivel(request.user, key=key)
    if ticket_obj.empresa_id is None:
        messages.error(request, 'Atribua o ticket a uma empresa antes de planejar as etapas.')
        return redirect('cronograma:ticket', key=key)
    cronograma = cronogramas_visiveis(request.user).filter(ticket=ticket_obj).first()
    novo = cronograma is None
    instance = cronograma or Cronograma(ticket=ticket_obj)
    form = CronogramaForm(
        request.POST if request.method == 'POST' else None, instance=instance,
        initial={'inicio_base': timezone.localdate()} if novo else None,
    )
    if request.method == 'POST':
        try:
            with transaction.atomic():
                ticket_obj = get_object_or_404(
                    tickets_visiveis(request.user).select_for_update(), pk=ticket_obj.pk,
                )
                atual = Cronograma.objects.select_for_update().filter(ticket=ticket_obj).first()
                instance = atual or Cronograma(ticket=ticket_obj)
                form = CronogramaForm(request.POST, instance=instance)
                if form.is_valid():
                    get_object_or_404(Empresa.objects.select_for_update().only('pk'), pk=ticket_obj.empresa_id, ativo=True)
                    calendario, _ = CalendarioTrabalho.objects.get_or_create(empresa_id=ticket_obj.empresa_id)
                    instance.calendario = calendario
                    instance.save()
                    calcular_cronograma(instance)
                    messages.success(request, 'Planejamento do ticket salvo com sucesso.')
                    return redirect('cronograma:ticket', key=key)
        except ValidationError as error:
            _erros_form(form, error)
            if novo:
                form.instance.pk = None
                form.instance._state.adding = True
    return _formulario(
        request, form, ticket_obj, 'Configurar cronograma', cronograma=cronograma,
        descricao='Defina o início do planejamento. As etapas respeitarão o calendário de trabalho da empresa.',
    )


def _salvar_etapa(request, *, ticket_obj, cronograma, etapa=None, andamento=False):
    novo = etapa is None
    form_class = AndamentoForm if andamento else EtapaForm
    instance = etapa or Etapa(cronograma=cronograma)
    kwargs = {} if andamento else {'cronograma': cronograma}
    form = form_class(request.POST if request.method == 'POST' else None, instance=instance, **kwargs)
    if request.method == 'POST':
        try:
            with transaction.atomic():
                cronograma = get_object_or_404(
                    cronogramas_visiveis(request.user).select_for_update(of=('self',)), pk=cronograma.pk,
                )
                instance = get_object_or_404(Etapa, pk=etapa.pk, cronograma=cronograma) if etapa else Etapa(cronograma=cronograma)
                ticket_obj = cronograma.ticket
                kwargs = {} if andamento else {'cronograma': cronograma}
                form = form_class(request.POST, instance=instance, **kwargs)
                if form.is_valid():
                    form.save()
                    calcular_cronograma(cronograma)
                    messages.success(request, 'Andamento da etapa atualizado.' if andamento else 'Etapa salva com sucesso.')
                    return redirect('cronograma:ticket', key=ticket_obj.key)
        except ValidationError as error:
            _erros_form(form, error)
            if novo:
                form.instance.pk = None
                form.instance._state.adding = True
    return _formulario(
        request, form, ticket_obj,
        'Atualizar andamento' if andamento else 'Nova etapa' if novo else 'Editar etapa',
        descricao='Registre a execução sem alterar as datas do planejamento.' if andamento else 'Informe duração, equipe e dependências. Etapas sem dependências podem acontecer em paralelo.',
        cronograma=cronograma,
    )


@login_required
@never_cache
@require_http_methods(['GET', 'HEAD', 'POST'])
def etapa_criar(request, key):
    exigir_gestao(request.user)
    ticket_obj = ticket_visivel(request.user, key=key)
    return _salvar_etapa(request, ticket_obj=ticket_obj, cronograma=_cronograma_do_ticket(request.user, ticket_obj))


@login_required
@never_cache
@require_http_methods(['GET', 'HEAD', 'POST'])
def etapa_editar(request, pk):
    exigir_gestao(request.user)
    etapa = etapa_visivel(request.user, pk=pk)
    return _salvar_etapa(request, ticket_obj=etapa.cronograma.ticket, cronograma=etapa.cronograma, etapa=etapa)


@login_required
@never_cache
@require_http_methods(['GET', 'HEAD', 'POST'])
def etapa_andamento(request, pk):
    exigir_gestao(request.user)
    etapa = etapa_visivel(request.user, pk=pk)
    return _salvar_etapa(request, ticket_obj=etapa.cronograma.ticket, cronograma=etapa.cronograma, etapa=etapa, andamento=True)


@login_required
@never_cache
@require_POST
def etapa_excluir(request, pk):
    exigir_gestao(request.user)
    etapa = etapa_visivel(request.user, pk=pk)
    try:
        with transaction.atomic():
            get_object_or_404(
                cronogramas_visiveis(request.user).select_for_update(of=('self',)), pk=etapa.cronograma_id,
            )
            atual = get_object_or_404(Etapa, pk=etapa.pk, cronograma_id=etapa.cronograma_id)
            atual.delete()
            messages.success(request, 'Etapa excluída do planejamento atual.')
    except ValidationError as error:
        messages.error(request, ' '.join(error.messages))
    return redirect('cronograma:ticket', key=etapa.cronograma.ticket.key)


@login_required
@never_cache
@require_POST
def aprovar(request, key):
    exigir_gestao(request.user)
    ticket_obj = ticket_visivel(request.user, key=key)
    cronograma = _cronograma_do_ticket(request.user, ticket_obj)
    try:
        aprovar_linha_base(cronograma, request.user)
        messages.success(request, 'Planejamento aprovado. A linha de base foi preservada para comparação.')
    except ValidationError as error:
        messages.error(request, ' '.join(error.messages))
    return redirect('cronograma:ticket', key=key)


@login_required
@never_cache
@require_http_methods(['GET', 'HEAD', 'POST'])
def calendario(request, empresa_id):
    exigir_gestao(request.user)
    empresas = Empresa.objects.filter(ativo=True)
    if not request.user.is_superuser:
        empresas = empresas.filter(pk=empresa_do_usuario(request.user).pk)
    empresa = get_object_or_404(empresas, pk=empresa_id)
    instance = CalendarioTrabalho.objects.filter(empresa=empresa).first() or CalendarioTrabalho(empresa=empresa)
    form = CalendarioForm(request.POST if request.method == 'POST' else None, instance=instance)
    if request.method == 'POST':
        try:
            with transaction.atomic():
                get_object_or_404(Empresa.objects.select_for_update(), pk=empresa.pk)
                instance = CalendarioTrabalho.objects.select_for_update().filter(empresa=empresa).first() or CalendarioTrabalho(empresa=empresa)
                form = CalendarioForm(request.POST, instance=instance)
                if form.is_valid():
                    calendario_obj = form.save()
                    for cronograma in calendario_obj.cronogramas.select_related('ticket').defer(
                        *(f'ticket__{campo}' for campo in VALORES_TICKET),
                    ):
                        cronograma.calendario = calendario_obj
                        calcular_cronograma(cronograma)
                    messages.success(request, 'Calendário atualizado. As previsões utilizam os novos dias de trabalho; os planos aprovados permanecem preservados.')
                    return redirect('cronograma:calendario', empresa_id=empresa.pk)
        except ValidationError as error:
            _erros_form(form, error)
    return render(request, 'cronograma/calendario.html', {
        'form': form, 'empresa': empresa, 'pode_gerenciar': True,
    })
