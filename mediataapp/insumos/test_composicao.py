"""Cadastro composto valida preços e mantém a empresa e a composição consistentes."""

from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse
from rolepermissions.roles import assign_role

from usuarios.test_helpers import criar_empresa, vincular_usuario
from .admin import InsumoAdminForm
from .models import InsumoComponente, Insumos


@override_settings(LANGUAGE_CODE='pt-br')
class InsumoComposicaoCadastroTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.empresa = criar_empresa('Composição A', '00.000.000/0000-61')
        cls.outra_empresa = criar_empresa('Composição B', '00.000.000/0000-62')
        cls.gerente = User.objects.create_user(username='gestor_composicao_cadastro')
        assign_role(cls.gerente, 'gerente')
        vincular_usuario(cls.gerente, cls.empresa)
        cls.operador = User.objects.create_user(username='operador_composicao_cadastro')
        assign_role(cls.operador, 'operador')
        vincular_usuario(cls.operador, cls.empresa)
        cls.admin = User.objects.create_superuser(username='admin_composicao_cadastro', email='', password=None)
        cls.estrangeiro = Insumos.objects.create(
            empresa=cls.outra_empresa, insumo='Composição privada', tipo='M',
            unidade='M2', valor_unit=Decimal('77.00'),
        )

    def setUp(self):
        self.client.force_login(self.gerente)
        self.url = reverse('index-insumos')

    def payload(self, componentes, **extra):
        dados = {
            'insumo': 'Pintura composta', 'unidade': 'M2', 'quant': '1',
            'tipo': 'T', 'valor_unit': '0.01',
            'componentes-TOTAL_FORMS': str(len(componentes)),
            'componentes-INITIAL_FORMS': '0',
        }
        for indice, (tipo, valor) in enumerate(componentes):
            dados[f'componentes-{indice}-tipo'] = tipo
            dados[f'componentes-{indice}-valor_unit'] = valor
        return {**dados, **extra}

    def snapshot(self):
        return {
            'insumos': list(Insumos.objects.order_by('pk').values()),
            'componentes': list(InsumoComponente.objects.order_by('pk').values()),
        }

    def test_cadastra_tres_tipos_com_soma_exata_e_ignora_total_enviado(self):
        response = self.client.post(self.url, self.payload([('M', '20,10'), ('O', '30.20'), ('E', '5,00')]))
        self.assertEqual(response.status_code, 302)
        insumo = Insumos.objects.get(insumo='Pintura composta')
        self.assertEqual(insumo.empresa_id, self.empresa.pk)
        self.assertEqual(insumo.tipo, 'C')
        self.assertEqual(insumo.valor_unit, Decimal('55.30'))
        self.assertEqual(insumo.componentes.count(), 3)
        self.assertFalse(insumo.preco_parcial)
        self.assertEqual(insumo.descricao_tipos, 'Material + Mão de Obra + Equipamento')
        response = self.client.get(self.url)
        self.assertContains(response, 'Composição do valor unitário')
        self.assertContains(response, 'Adicionar tipo')
        self.assertContains(response, 'Material + Mão de Obra + Equipamento')
        self.assertContains(response, '55,30')

    def test_edicao_carrega_valores_existentes_e_remove_tipo_sem_duplicar_linhas(self):
        insumo = Insumos.objects.create(empresa=self.empresa, insumo='Pintura', tipo='M', valor_unit=Decimal('20.00'))
        insumo.salvar_composicao([{'tipo': 'M', 'valor_unit': Decimal('20.00')}, {'tipo': 'O', 'valor_unit': Decimal('30.00')}])
        url = reverse('editar-insumos', kwargs={'id': insumo.pk})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['composicao_formset'].initial, [
            {'tipo': 'M', 'valor_unit': Decimal('20.00')},
            {'tipo': 'O', 'valor_unit': Decimal('30.00')},
        ])
        payload = self.payload([('M', '25.00'), ('O', '30.00'), ('E', '5.00')])
        payload['componentes-1-DELETE'] = 'on'
        response = self.client.post(url, payload)
        self.assertEqual(response.status_code, 302)
        insumo.refresh_from_db()
        self.assertEqual(insumo.valor_unit, Decimal('30.00'))
        self.assertEqual(insumo.componentes_precos(), [
            {'tipo': 'M', 'valor_unit': Decimal('25.00')},
            {'tipo': 'E', 'valor_unit': Decimal('5.00')},
        ])
        response = self.client.post(url, self.payload([('M', '25.00')]))
        self.assertEqual(response.status_code, 302)
        insumo.refresh_from_db()
        self.assertEqual(insumo.tipo, 'M')
        self.assertEqual(insumo.valor_unit, Decimal('25.00'))
        self.assertEqual(insumo.componentes.count(), 1)

    def test_precos_e_tipos_invalidos_nao_gravam_nenhuma_parte_do_cadastro(self):
        antes = self.snapshot()
        casos = [
            [('M', '10.00'), ('M', '20.00')], [('C', '10.00')], [('X', '10.00')],
            [('M', '')], [('M', '-0,01')], [('M', '1.001')], [('M', '1,001')],
            [('M', 'NaN')], [('M', 'Infinity')], [('M', '-Infinity')],
            [('M', '100000000.00')], [('M', '99999999.99'), ('O', '0.01')],
        ]
        for componentes in casos:
            with self.subTest(componentes=componentes):
                response = self.client.post(self.url, self.payload(componentes))
                self.assertEqual(response.status_code, 200)
                self.assertFalse(response.context['composicao_formset'].is_valid())
                self.assertEqual(self.snapshot(), antes)

    def test_zero_real_e_valido_em_cada_componente(self):
        response = self.client.post(self.url, self.payload([('M', '0,00'), ('O', '0.00')]))
        self.assertEqual(response.status_code, 302)
        insumo = Insumos.objects.get(insumo='Pintura composta')
        self.assertEqual(insumo.valor_unit, Decimal('0.00'))
        self.assertFalse(insumo.preco_parcial)
        self.assertEqual(insumo.componentes.count(), 2)

    def test_formulario_exige_management_form_e_ao_menos_um_tipo(self):
        antes = self.snapshot()
        payloads = [
            {'insumo': 'Inválido', 'unidade': 'M2', 'componentes-0-tipo': 'M', 'componentes-0-valor_unit': '10'},
            self.payload([]),
            {**self.payload([('M', '10')]), 'componentes-0-DELETE': 'on'},
            self.payload([('M', '10')] * 11),
        ]
        for dados in payloads:
            with self.subTest(dados=dados):
                response = self.client.post(self.url, dados)
                self.assertEqual(response.status_code, 200)
                self.assertFalse(response.context['composicao_formset'].is_valid())
                self.assertEqual(self.snapshot(), antes)

    def test_ids_e_empresa_forjados_nao_alteram_componente_estrangeiro(self):
        antes_estrangeiro = list(self.estrangeiro.componentes.values())
        dados = self.payload([('M', '10.00'), ('O', '20.00')], empresa=str(self.outra_empresa.pk))
        componente = self.estrangeiro.componentes.get()
        dados.update({'componentes-0-id': componente.pk, 'componentes-0-insumo': self.estrangeiro.pk})
        response = self.client.post(self.url, dados)
        self.assertEqual(response.status_code, 302)
        insumo = Insumos.objects.get(insumo='Pintura composta')
        self.assertEqual(insumo.empresa_id, self.empresa.pk)
        self.assertEqual(insumo.valor_unit, Decimal('30.00'))
        self.assertEqual(list(self.estrangeiro.componentes.values()), antes_estrangeiro)
        self.assertEqual(self.client.get(reverse('editar-insumos', kwargs={'id': self.estrangeiro.pk})).status_code, 404)
        self.assertEqual(self.client.post(reverse('editar-insumos', kwargs={'id': self.estrangeiro.pk}), dados).status_code, 404)

    def test_somente_gestao_pode_cadastrar_e_superusuario_escolhe_empresa(self):
        antes = self.snapshot()
        self.client.force_login(self.operador)
        self.assertEqual(self.client.post(self.url, self.payload([('M', '10')])).status_code, 403)
        self.assertEqual(self.snapshot(), antes)
        self.client.force_login(self.admin)
        dados = self.payload([('M', '10'), ('O', '20')], empresa=str(self.outra_empresa.pk))
        self.assertEqual(self.client.post(self.url, dados).status_code, 302)
        self.assertEqual(Insumos.objects.get(insumo='Pintura composta').empresa_id, self.outra_empresa.pk)

    def test_falha_na_composicao_reverte_cadastro_inteiro_e_mantem_erros_visiveis(self):
        antes = self.snapshot()
        with patch.object(Insumos, 'salvar_composicao', side_effect=ValidationError('Falha fictícia da composição.')):
            response = self.client.post(self.url, self.payload([('M', '10'), ('O', '20')]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Falha fictícia da composição.')
        self.assertEqual(self.snapshot(), antes)

    def test_post_simples_legado_continua_cadastrando_um_unico_tipo(self):
        response = self.client.post(self.url, {
            'insumo': 'Insumo simples legado', 'tipo': 'O', 'unidade': 'UN',
            'valor_unit': '18,50', 'quant': '1',
        })
        self.assertEqual(response.status_code, 302)
        insumo = Insumos.objects.get(insumo='Insumo simples legado')
        self.assertEqual(insumo.tipo, 'O')
        self.assertEqual(insumo.valor_unit, Decimal('18.50'))
        self.assertEqual(insumo.componentes.count(), 1)

    def test_admin_preserva_composicao_ao_editar_apenas_metadados(self):
        insumo = Insumos.objects.create(empresa=self.empresa, insumo='Composto original', tipo='M', valor_unit=Decimal('10.00'))
        insumo.salvar_composicao([{'tipo': 'M', 'valor_unit': Decimal('10.00')}, {'tipo': 'O', 'valor_unit': Decimal('20.00')}])
        form = InsumoAdminForm(data={
            'insumo': 'Nome ajustado', 'unidade': 'M2', 'quant': '1',
            'tipo': 'T', 'valor_unit': '0.01',
        }, instance=insumo)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        insumo.refresh_from_db()
        self.assertEqual(insumo.insumo, 'Nome ajustado')
        self.assertEqual(insumo.tipo, 'C')
        self.assertEqual(insumo.valor_unit, Decimal('30.00'))
        self.assertEqual(insumo.componentes_precos(), [
            {'tipo': 'M', 'valor_unit': Decimal('10.00')},
            {'tipo': 'O', 'valor_unit': Decimal('20.00')},
        ])
