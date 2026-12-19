// Display names for the tracked profiles. A record saved under a profile that no longer exists keeps its name.
const NAMES = { ext: ["Structure", "STR"] };
export const profileName = (k) => (NAMES[k] ?? [k ? k[0].toUpperCase() + k.slice(1) : "", k ? k.toUpperCase() : ""])[0];
export const profileTag = (k) => (NAMES[k] ?? [k, k ? k.toUpperCase() : ""])[1];
