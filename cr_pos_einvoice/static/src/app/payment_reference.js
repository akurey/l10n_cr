import { _t } from "@web/core/l10n/translation";
import { AlertDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { patch } from "@web/core/utils/patch";
import { TextInputPopup } from "@point_of_sale/app/components/popups/text_input_popup/text_input_popup";
import { makeAwaitable } from "@point_of_sale/app/utils/make_awaitable_dialog";
import OrderPaymentValidation from "@point_of_sale/app/utils/order_payment_validation";

// A SINPE reference pays one sale: it is asked for and checked before the sale is validated
patch(OrderPaymentValidation.prototype, {
    async isOrderValid(isForceValidate) {
        return (await super.isOrderValid(isForceValidate)) && (await this.crCheckReferences());
    },
    async crCheckReferences() {
        const seen = new Set();
        const lines = this.order.payment_ids.filter(
            // validateOrder drops the lines whose terminal did not finish
            (line) => line.payment_method_id.cr_unique_reference && line.amount > 0 && line.isDone()
        );
        for (const line of lines) {
            const method = line.payment_method_id;
            let reference = (line.payment_ref_no || "").trim();
            if (!reference) {
                const typed = await makeAwaitable(this.pos.dialog, TextInputPopup, {
                    title: _t("Reference number of the %s payment", method.name),
                });
                reference = (typed || "").trim();
                if (!reference) {
                    return false;
                }
            }
            const same = reference.toLowerCase();
            // a sale of this phone that did not reach the server yet
            let usedBy = this.pos.models["pos.payment"].find(
                (other) =>
                    other.pos_order_id !== this.order &&
                    other.pos_order_id?.finalized &&
                    other.payment_method_id.cr_unique_reference &&
                    (other.payment_ref_no || "").toLowerCase() === same
            )?.pos_order_id.pos_reference;
            // the answer takes a while on a phone: a second tap must not validate again
            this.pos.env.services.ui.block();
            try {
                usedBy ||= await this.pos.data.call("pos.payment", "cr_reference_used", [
                    method.id,
                    reference,
                    this.order.uuid,
                ]);
            } catch {
                // a paid sale the server refuses later would be held in the till
                this.pos.dialog.add(AlertDialog, {
                    title: _t("The reference cannot be checked"),
                    body: _t("Try again with a connection, or charge with another payment method."),
                });
                return false;
            } finally {
                this.pos.env.services.ui.unblock();
            }
            if (usedBy || seen.has(same)) {
                line.payment_ref_no = false;
                this.pos.dialog.add(AlertDialog, {
                    title: _t("Reference already used"),
                    body: usedBy
                        ? _t("The reference %(reference)s already paid %(order)s.", {
                              reference,
                              order: usedBy,
                          })
                        : _t("The reference %s is on two payments of this sale.", reference),
                });
                return false;
            }
            seen.add(same);
            line.payment_ref_no = reference;
        }
        return true;
    },
});
