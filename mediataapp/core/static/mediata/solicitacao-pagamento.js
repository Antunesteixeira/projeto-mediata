(function () {
    'use strict';

    function textElement(tag, text, className) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        node.textContent = text;
        return node;
    }

    function setupForm(form) {
        if (form.dataset.paymentRequestReady === 'true') return;
        form.dataset.paymentRequestReady = 'true';
        const favored = form.elements.namedItem('favorecido');
        const method = form.elements.namedItem('forma_pagamento');
        const confirmation = form.elements.namedItem('confirmar_dados');
        const token = form.elements.namedItem('conferencia_token');
        const preview = form.querySelector('[data-payment-preview]');
        const submit = form.querySelector('[data-payment-request-submit]');
        if (!favored || !method || !preview || !submit || !token) return;
        const errors = form.querySelector('[data-payment-request-errors]');
        if (errors) window.requestAnimationFrame(function () { errors.focus(); });
        let controller;
        let sequence = 0;

        function clearConfirmation() {
            token.value = '';
            if (confirmation) confirmation.checked = false;
            submit.disabled = true;
            preview.dataset.completo = 'false';
        }

        function notice(message, error) {
            preview.replaceChildren(textElement('p', message, error ? 'payment-request-preview-error' : 'payment-request-preview-empty'));
        }

        function renderPreview(data) {
            const party = data.favorecido || {};
            const payment = data.pagamento || {};
            const title = textElement('div', '', 'payment-request-preview-title');
            title.append(textElement('h4', 'Dados do favorecido'));
            const details = textElement('dl', '', 'payment-request-data');
            const fields = [['Nome / razão social', party.nome], ['CPF / CNPJ', party.documento]];
            if (method.value === 'pix') {
                fields.push(['Tipo de chave PIX', payment.tipo_chave_pix_label], ['Chave PIX', payment.chave_pix]);
            } else {
                fields.push(['Banco', payment.banco], ['Agência', payment.agencia], ['Conta', payment.conta], ['Tipo de conta', payment.tipo_conta_label]);
            }
            fields.forEach(function (field) {
                const item = document.createElement('div');
                item.append(textElement('dt', field[0]), textElement('dd', field[1] || 'Não informado'));
                details.append(item);
            });
            preview.replaceChildren(title, details);
            const missing = Array.isArray(data.pendencias) ? data.pendencias : [];
            if (missing.length) {
                const warning = textElement('div', '', 'payment-request-incomplete');
                warning.append(textElement('strong', 'Complete o cadastro antes de emitir:'));
                const list = document.createElement('ul');
                missing.forEach(function (item) { list.append(textElement('li', String(item))); });
                warning.append(list);
                preview.append(warning);
            }
            const complete = data.completo === true && typeof data.conferencia_token === 'string' && data.conferencia_token.length > 0;
            token.value = complete ? data.conferencia_token : '';
            preview.dataset.completo = complete ? 'true' : 'false';
            submit.disabled = !complete || form.dataset.origemInvalida === 'true';
        }

        async function updatePreview() {
            sequence += 1;
            const requestSequence = sequence;
            if (controller) controller.abort();
            clearConfirmation();
            preview.setAttribute('aria-busy', 'false');
            if (!favored.value || !method.value) {
                notice('Selecione o favorecido e a forma de pagamento para conferir o cadastro.');
                return;
            }
            let url;
            try {
                url = new URL(form.dataset.favorecidoUrl.replace('__id__', encodeURIComponent(favored.value)), window.location.origin);
                if (url.origin !== window.location.origin) throw new Error('invalid origin');
            } catch (_) {
                notice('Não foi possível carregar os dados. Use “Conferir dados” novamente ou abra a solicitação pela página completa.', true);
                return;
            }
            url.searchParams.set('forma_pagamento', method.value);
            controller = new AbortController();
            preview.setAttribute('aria-busy', 'true');
            notice('Consultando os dados do favorecido…');
            try {
                const response = await fetch(url, {credentials: 'same-origin', cache: 'no-store', headers: {'Accept': 'application/json'}, signal: controller.signal});
                if (!response.ok) throw new Error('preview unavailable');
                const data = await response.json();
                if (requestSequence !== sequence) return;
                renderPreview(data);
            } catch (error) {
                if (error.name === 'AbortError' || requestSequence !== sequence) return;
                notice('Não foi possível conferir o cadastro. Atualize a página e tente novamente.', true);
            } finally {
                if (requestSequence === sequence) preview.setAttribute('aria-busy', 'false');
            }
        }

        favored.addEventListener('change', updatePreview);
        method.addEventListener('change', updatePreview);
        form.addEventListener('submit', function (event) {
            if (event.submitter && event.submitter.value === 'conferir') {
                event.preventDefault();
                updatePreview();
            }
        });
        submit.disabled = preview.dataset.completo !== 'true' || !token.value || form.dataset.origemInvalida === 'true';
        if (favored.value && method.value && (!token.value || preview.dataset.completo !== 'true')) updatePreview();
    }

    document.querySelectorAll('[data-payment-request-form]').forEach(setupForm);
    const modal = document.getElementById('solicitacaoPagamentoModal');
    if (!modal || !window.bootstrap || !window.bootstrap.Modal) return;
    const body = modal.querySelector('[data-payment-request-modal-body]');
    let pending;
    let opener;
    const dialog = window.bootstrap.Modal.getOrCreateInstance(modal);

    document.querySelectorAll('[data-payment-request-open]').forEach(function (link) {
        link.addEventListener('click', async function (event) {
            if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || event.button !== 0) return;
            const url = new URL(link.href, window.location.origin);
            if (url.origin !== window.location.origin) return;
            event.preventDefault();
            opener = link;
            if (pending) pending.abort();
            pending = new AbortController();
            const current = pending;
            url.searchParams.set('apresentacao', 'modal');
            body.replaceChildren(textElement('p', 'Carregando solicitação…', 'payment-request-loading'));
            dialog.show();
            try {
                const response = await fetch(url, {credentials: 'same-origin', cache: 'no-store', headers: {'Accept': 'text/html'}, signal: current.signal});
                if (current !== pending) return;
                if (response.redirected) {
                    const destination = new URL(response.url, window.location.href);
                    if (destination.origin !== window.location.origin) throw new Error('redirect unavailable');
                    window.location.assign(destination.href);
                    return;
                }
                if (!response.ok) throw new Error('form unavailable');
                const html = await response.text();
                if (current !== pending) return;
                const fragment = new DOMParser().parseFromString(html, 'text/html');
                const form = fragment.querySelector('[data-payment-request-form]');
                if (!form) throw new Error('form unavailable');
                const warning = fragment.querySelector('.payment-request-alert');
                const children = warning ? [document.importNode(warning, true), document.importNode(form, true)] : [document.importNode(form, true)];
                body.replaceChildren.apply(body, children);
                setupForm(body.querySelector('[data-payment-request-form]'));
                const close = body.querySelector('[data-payment-request-close]');
                if (close) close.addEventListener('click', function (closeEvent) { closeEvent.preventDefault(); dialog.hide(); });
                const first = body.querySelector('[name="favorecido"]');
                if (first) first.focus();
            } catch (error) {
                if (error.name === 'AbortError' || current !== pending) return;
                body.replaceChildren(textElement('p', 'Não foi possível abrir a solicitação nesta janela.', 'payment-request-preview-error'));
                const fallback = textElement('a', 'Abrir página da solicitação', 'btn btn-outline-primary');
                fallback.href = link.href;
                body.append(fallback);
            }
        });
    });
    modal.addEventListener('hidden.bs.modal', function () {
        if (pending) pending.abort();
        pending = null;
        body.replaceChildren();
        if (opener && document.contains(opener)) opener.focus();
    });
}());
