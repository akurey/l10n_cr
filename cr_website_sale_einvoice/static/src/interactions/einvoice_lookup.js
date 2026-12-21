import { Interaction } from '@web/public/interaction';
import { registry } from '@web/core/registry';
import { rpc } from '@web/core/network/rpc';

const LOOKUP_DELAY = 400;
// Digits that complete each identification type (cédula física, jurídica, NITE): the lookup starts by itself there; a
// DIMEX (11 or 12 digits) and any other length start it when the field is left. Each lookup counts towards the limit.
const COMPLETE_LENGTH = {'01': 9, '02': 10, '04': 10};

/**
 * Invoice form at checkout: Hacienda's name (and the activities to choose from) appear under the number as it is
 * typed, instead of after "Guardar". The server asks Hacienda again for nothing: saving reuses this answer, and
 * checks everything itself (this is only a help to read).
 */
export class CrEinvoiceLookup extends Interaction {
    static selector = '.o_cr_einvoice_lookup';
    dynamicContent = {
        '#cr_einvoice_vat': { 't-on-input': this.onInput, 't-on-change': this.onLeave },
        '#cr_einvoice_type': { 't-on-change': this.onInput },
    };

    setup() {
        this.vat = this.el.querySelector('#cr_einvoice_vat');
        this.type = this.el.querySelector('#cr_einvoice_type');
        this.save = this.el.querySelector('.o_cr_einvoice_save');
        this.result = this.el.querySelector('.o_cr_einvoice_result');
        this.current = this.el.querySelector('.o_cr_einvoice_current');
        this.texts = {};
        for (const span of this.el.querySelectorAll('[data-msg]')) {
            this.texts[span.dataset.msg] = span.textContent;
        }
        this.timer = null;
        this.sequence = 0;
    }

    destroy() {
        clearTimeout(this.timer);
    }

    onInput() {
        clearTimeout(this.timer);
        this.sequence++;
        this.current.replaceChildren();
        this.result.replaceChildren();
        this.save.disabled = false;
        const digits = this.vat.value.replace(/\D/g, '');
        if (digits.length === COMPLETE_LENGTH[this.type.value]) {
            this.timer = setTimeout(() => this.lookup(), LOOKUP_DELAY);
        }
    }

    onLeave() {
        const digits = this.vat.value.replace(/\D/g, '');
        if (digits.length >= 9 && !this.result.hasChildNodes()) {
            this.lookup();
        }
    }

    async lookup() {
        const sequence = ++this.sequence;
        this.show([this.line(this.texts.loading, 'text-muted')]);
        this.save.disabled = true;
        let answer;
        try {
            answer = await rpc('/cr/einvoice/lookup', {id_code: this.type.value, number: this.vat.value});
        } catch {
            answer = {failed: true};
        }
        if (sequence !== this.sequence || !this.el.isConnected) {
            return;  // the number changed meanwhile
        }
        this.save.disabled = false;
        if (answer.failed) {
            this.show([this.line(this.texts.failed, 'text-warning-emphasis')]);
        } else if (answer.error) {
            this.show([this.line(answer.error, 'text-danger')]);
        } else if (!answer.confirmed) {
            this.show([this.line(this.texts.unconfirmed, 'text-warning-emphasis')]);
        } else {
            const nodes = [this.nameLine(answer.name)];
            if (answer.choices.length > 1) {
                nodes.push(this.activityPicker(answer.choices));
            }
            this.show(nodes);
        }
    }

    show(nodes) {
        this.result.replaceChildren(...nodes);
    }

    line(text, cssClass) {
        const p = document.createElement('p');
        p.className = `small mb-1 ${cssClass}`;
        p.textContent = text;
        return p;
    }

    nameLine(name) {
        const p = document.createElement('p');
        p.className = 'mb-1';
        const strong = document.createElement('strong');
        strong.textContent = name;
        p.append(`${this.texts.name} `, strong);
        return p;
    }

    activityPicker(choices) {
        const wrapper = document.createElement('div');
        const label = document.createElement('label');
        label.className = 'form-label';
        label.htmlFor = 'cr_einvoice_activity';
        label.textContent = this.texts.activity;
        const select = document.createElement('select');
        select.className = 'form-select';
        select.id = 'cr_einvoice_activity';
        select.name = 'activity';
        select.required = true;
        select.append(new Option(this.texts.choose, ''));
        for (const [code, description] of choices) {
            select.append(new Option(`${code} - ${description}`, code));
        }
        wrapper.append(label, select);
        return wrapper;
    }
}

registry.category('public.interactions').add('cr_website_sale_einvoice.einvoice_lookup', CrEinvoiceLookup);
