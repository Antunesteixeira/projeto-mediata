from django.contrib import admin

# Register your models here.
from .models import Insumos
from .forms import InsumoForm
from core.admin_access import SuperuserOnlyAdminMixin


class InsumoAdminForm(InsumoForm):
    def __init__(self, *args, **kwargs):
        instance = kwargs.get('instance')
        composto = bool(instance and instance.pk and instance.tipo == 'C')
        if composto:
            kwargs['composicao'] = True
        super().__init__(*args, **kwargs)
        if composto:
            self.fields['tipo'].disabled = True
            self.fields['valor_unit'].disabled = True
            self.fields['valor_unit'].help_text = 'Edite os valores da composição na página Insumos.'


@admin.register(Insumos)
class InsumosAdmin(SuperuserOnlyAdminMixin, admin.ModelAdmin):
    form = InsumoAdminForm
