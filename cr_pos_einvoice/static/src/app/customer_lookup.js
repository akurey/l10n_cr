import { PosStore } from "@point_of_sale/app/services/pos_store";
import { patch } from "@web/core/utils/patch";

// the till creates and edits customers asking Hacienda for their name, type and activity
patch(PosStore.prototype, {
    editPartnerContext() {
        return { ...super.editPartnerContext(...arguments), cr_pos_lookup: true };
    },
});
