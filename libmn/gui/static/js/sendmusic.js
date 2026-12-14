// Send Music: a top-bar tab while Settings › Send Music › Show Send Music is on (`send_to_phone`, the setting's old
// name, kept). The switch at the top picks where the music goes, each in one frame of the same size under it (as Add
// Music's): Phone             sendapp.js, Send to phone as it was flacmn deck       deckapp.js, onto a deck's SD card
// (libmn/deck.py) Burn a CD         cd.js's Burn, moved here from Add Music › CD Copy to a folder  copyapp.js
// (libmn/sendout.py)

import { h, clear, partTabs } from "./ui.js";
import { mountSendApp, show as showPhone, chooseAlbums } from "./sendapp.js";
import { mountDeck, show as showDeck, hide as hideDeck } from "./deckapp.js";
import { mountBurn, showBurn } from "./cd.js";
import { mountCopy, show as showCopy } from "./copyapp.js";

const DESTS = [
  ["phone", "Phone"],
  ["deck", "Deck"],
  ["burn", "Burn a CD"],
  ["copy", "Copy to a folder"],
];
const WHAT = {
  phone: "",
  deck: "Albums to a Deck",
  burn: "An album to a CD-R",
  copy: "Albums to a drive or folder",
};
const SHOW = { phone: showPhone, deck: showDeck, burn: showBurn, copy: showCopy };
let dest = "phone",
  head = null,
  deckOn = false;
const boxes = {};

export function mountSendMusic(view) {
  view.classList.add("frame-view");
  head = h("div.frame-head");
  view.append(head);
  for (const [k] of DESTS) {
    boxes[k] = h(`div.frame.send-${k}`);
    view.append(boxes[k]);
  }
  mountSendApp(boxes.phone);
  mountDeck(boxes.deck);
  mountBurn(boxes.burn);
  mountCopy(boxes.copy);
}

/* * Settings › flacmn deck › Show flacmn deck: the deck among the choices or not. */
export function setDeck(on) {
  deckOn = !!on;
  if (!deckOn && dest === "deck") {
    dest = "phone";
    hideDeck();
  }
}

/** The tab was opened. */
export function show() {
  // a column of cards, as Tools'
  clear(
    head,
    partTabs(
      "Where the music goes",
      DESTS.filter(([k]) => deckOn || k !== "deck").map(([k, label]) => [k, label, WHAT[k]]),
      dest,
      (k) => {
        if (dest !== k) {
          dest = k;
          show();
        }
      },
    ),
  );
  for (const [k] of DESTS) boxes[k].hidden = k !== dest;
  if (dest !== "deck") hideDeck();
  return SHOW[dest]();
}

/** Albums ticked on Albums: Phone, with exactly those chosen. */
export function openPhone(folders) {
  dest = "phone";
  chooseAlbums(folders);
}
