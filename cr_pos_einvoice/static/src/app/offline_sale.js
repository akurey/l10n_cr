import { PosData } from "@point_of_sale/app/services/data_service";
import { PosStore } from "@point_of_sale/app/services/pos_store";
import { browser } from "@web/core/browser/browser";
import { serializeDateTime } from "@web/core/l10n/dates";
import { ConnectionLostError } from "@web/core/network/rpc";
import { patch } from "@web/core/utils/patch";

// The sales the till tried to send, each with whether it had no signal then. Kept in the phone: a till closed
// without signal still knows it when it is opened again.
const STORAGE_KEY = "cr_no_signal_orders";

function signalOfSales() {
    try {
        return new Map(JSON.parse(browser.localStorage.getItem(STORAGE_KEY) || "[]"));
    } catch {
        return new Map();
    }
}

// only the first attempt says how the sale was charged: one that fails later was made with signal
function noteSignal(orders, noSignal) {
    const sales = signalOfSales();
    for (const { uuid } of orders) {
        if (!sales.has(uuid)) {
            sales.set(uuid, noSignal);
        }
    }
    try {
        browser.localStorage.setItem(STORAGE_KEY, JSON.stringify([...sales].slice(-500)));
    } catch {
        // a phone with its storage full must still send its sales
    }
}

// On a network with no internet the till does not know it is offline: only the failed sending tells
patch(PosData.prototype, {
    async call(model, method, args) {
        if (model !== "pos.order" || method !== "sync_from_ui") {
            return super.call(...arguments);
        }
        const sent = new Set(args[0].map((o) => o.uuid));
        const paid = this.models["pos.order"].filter((o) => sent.has(o.uuid) && o.isUnsyncedPaid);
        try {
            return await super.call(...arguments);
        } catch (error) {
            noteSignal(paid, error instanceof ConnectionLostError);
            throw error;
        }
    },
});

patch(PosStore.prototype, {
    async syncAllOrders() {
        if (this.data.network.offline) {
            noteSignal(this.models["pos.order"].filter((o) => o.isUnsyncedPaid), true);
        }
        return super.syncAllOrders(...arguments);
    },
    getSyncAllOrdersContext(orders) {
        const sales = signalOfSales();
        return {
            ...super.getSyncAllOrdersContext(...arguments),
            cr_phone_now: serializeDateTime(luxon.DateTime.now()),
            cr_no_signal: orders.map((o) => o.uuid).filter((uuid) => sales.get(uuid)),
        };
    },
});
