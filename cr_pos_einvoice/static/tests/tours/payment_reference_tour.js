import * as Chrome from "@point_of_sale/../tests/pos/tours/utils/chrome_util";
import * as PaymentScreen from "@point_of_sale/../tests/pos/tours/utils/payment_screen_util";
import * as ProductScreen from "@point_of_sale/../tests/pos/tours/utils/product_screen_util";
import * as ReceiptScreen from "@point_of_sale/../tests/pos/tours/utils/receipt_screen_util";
import * as Dialog from "@point_of_sale/../tests/generic_helpers/dialog_util";
import * as TextInputPopup from "@point_of_sale/../tests/generic_helpers/text_input_popup_util";
import * as OfflineUtil from "@point_of_sale/../tests/generic_helpers/offline_util";
import { registry } from "@web/core/registry";

const sell = (reference) => [
    ProductScreen.clickDisplayedProduct("Producto con referencia"),
    ProductScreen.clickPayButton(),
    PaymentScreen.clickPaymentMethod("SINPE de prueba"),
    PaymentScreen.clickValidate(),
    Dialog.is({ title: "Reference number of the SINPE de prueba payment" }),
    TextInputPopup.inputText(reference),
    Dialog.confirm(),
];
const done = () => [ReceiptScreen.clickNextOrder()];

registry.category("web_tour.tours").add("cr_pos_einvoice_customer_lookup", {
    steps: () =>
        [
            Chrome.startPoS(),
            Dialog.confirm("Open Register"),
            {
                trigger: ".pos",
                run() {
                    if (!window.posmodel.editPartnerContext().cr_pos_lookup) {
                        throw new Error("The till does not ask Hacienda for the customer");
                    }
                },
            },
        ].flat(Infinity),
});

registry.category("web_tour.tours").add("cr_pos_einvoice_offline_sale", {
    steps: () =>
        [
            Chrome.startPoS(),
            Dialog.confirm("Open Register"),
            OfflineUtil.setOfflineMode(),
            ProductScreen.clickDisplayedProduct("Producto sin señal"),
            ProductScreen.clickPayButton(),
            PaymentScreen.clickPaymentMethod("Efectivo de prueba"),
            PaymentScreen.clickValidate(),
            ReceiptScreen.isShown(),
            {
                trigger: "body",
                run() {
                    const pos = window.posmodel;
                    const pending = pos.models["pos.order"].filter((o) => o.isUnsyncedPaid);
                    const marked = pos.getSyncAllOrdersContext(pending).cr_no_signal;
                    if (pending.length !== 1 || marked[0] !== pending[0].uuid) {
                        throw new Error("The sale charged without signal is not named as such");
                    }
                },
            },
            OfflineUtil.setOnlineMode(),
            {
                trigger: "body",
                async run() {
                    await window.posmodel.syncAllOrders();
                },
            },
        ].flat(Infinity),
});

registry.category("web_tour.tours").add("cr_pos_einvoice_payment_reference", {
    steps: () =>
        [
            Chrome.startPoS(),
            Dialog.confirm("Open Register"),
            sell("SINPE123"),
            done(),
            sell("sinpe123"),
            Dialog.is({ title: "Reference already used" }),
            Dialog.confirm(),
            // the rejected number is dropped: it is asked for again
            PaymentScreen.clickValidate(),
            Dialog.is({ title: "Reference number" }),
            TextInputPopup.inputText("SINPE124"),
            Dialog.confirm(),
            done(),
        ].flat(Infinity),
});
