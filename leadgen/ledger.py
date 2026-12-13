"""Cross-run deduplication ledger for delivered leads.

A JSON-lines file (kept under the git-ignored data directory) with one entry
per delivered lead: its match keys, batch and delivery time. A lead matches a
ledger entry when any key (phone, website domain, name+ZIP, source id) is
shared, so the same business is never delivered twice across runs.
"""

import datetime as dt
import json
import os

from .lead import Lead, name_key
from .net import registrable_domain


def lead_keys(lead: Lead) -> list[str]:
    keys = [f"phone:{lead.phone}"] if lead.phone else []
    nk = name_key(lead.name)
    if nk:
        keys.append(f"name:{nk}|{lead.zip or lead.city.lower()}")
    if lead.source_id:
        keys.append(f"id:{lead.source_id}")
    site = lead.website_url or lead.listed_website
    if site:
        dom = registrable_domain(site)
        if dom:
            keys.append(f"domain:{dom}")
    return keys


class Ledger:
    def __init__(self, path: str):
        self.path = path
        self.keys: dict[str, dict] = {}
        if os.path.exists(path):
            with open(path) as f:
                for line in f:
                    entry = json.loads(line)
                    for k in entry["keys"]:
                        self.keys[k] = entry

    def match(self, lead: Lead) -> dict | None:
        """The earlier delivery of this business, or None."""
        return next((self.keys[k] for k in lead_keys(lead) if k in self.keys), None)

    def record(self, leads: list[Lead], batch: str, destination: str) -> int:
        """Append delivered leads; returns how many were new."""
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        added = 0
        with open(self.path, "a") as f:
            for lead in leads:
                if self.match(lead):
                    continue
                entry = {
                    "keys": lead_keys(lead),
                    "batch": batch,
                    "destination": destination,
                    "delivered_at": now,
                }
                f.write(json.dumps(entry) + "\n")
                for k in entry["keys"]:
                    self.keys[k] = entry
                added += 1
        return added
