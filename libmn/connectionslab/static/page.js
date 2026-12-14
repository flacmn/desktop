// The standalone Connections app's page (libmn-connections): the desktop's Connections tab (gui/static/js/connections.js)
// alone in its window, with its own top bar and search, light or dark as Settings › Appearance says.

import { api, connect } from "/static/js/api.js";
import { hydrateIcons } from "/static/js/ui.js";
import { setAppearance } from "/static/js/wash.js";
import { mount, show, setFilter } from "/static/js/connections.js";

hydrateIcons();
connect();
api("/settings").then((s) => setAppearance(s.appearance || "system")).catch(() => setAppearance("system"));
const search = document.getElementById("top-search");
search.addEventListener("input", () => setFilter(search.value));
mount(document.getElementById("cl-root"));
show();
