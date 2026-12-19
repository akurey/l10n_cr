import { phoneConfig } from "@contacts_phone/phones/phones";

// Costa Rica first: numbers typed without a country code are Costa Rican; the +1 countries follow.
phoneConfig.defaultCountry = "CR";
phoneConfig.first = ["CR", "US", "CA"];
