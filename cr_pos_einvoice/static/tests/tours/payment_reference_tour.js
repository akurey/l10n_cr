import * as Chrome from "@point_of_sale/../tests/pos/tours/utils/chrome_util";
import * as PaymentScreen from "@point_of_sale/../tests/pos/tours/utils/payment_screen_util";
import * as ProductScreen from "@point_of_sale/../tests/pos/tours/utils/product_screen_util";
import * as ReceiptScreen from "@point_of_sale/../tests/pos/tours/utils/receipt_screen_util";
import * as Dialog from "@point_of_sale/../tests/generic_helpers/dialog_util";
import * as TextInputPopup from "@point_of_sale/../tests/generic_helpers/text_input_popup_util";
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
