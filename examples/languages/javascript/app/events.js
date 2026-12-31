"use strict";
// Keep the earliest payload for each distinct event ID in arrival order.
const fs = require("node:fs");
const events = JSON.parse(fs.readFileSync(0, "utf8"));
const seen = new Set();
const unique = [];
for (const event of events) {
  if (seen.has(event.id)) continue;
  seen.add(event.id);
  unique.push(event);
}
console.log(JSON.stringify(unique));
