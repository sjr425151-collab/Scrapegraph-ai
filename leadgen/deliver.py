"""Email the day's CSV to the sales team via Resend (optional).

Needs RESEND_API_KEY, LEADGEN_EMAIL_TO (comma-separated) and LEADGEN_EMAIL_FROM
(an address on a domain verified in Resend). Only internal recipients - this
never contacts prospects.

Usage: python -m leadgen.deliver path/to/leads.csv
"""

import base64
import csv
import html
import os
import sys

import requests


def main(path: str) -> None:
    key, to, sender = (
        os.getenv("RESEND_API_KEY"),
        os.getenv("LEADGEN_EMAIL_TO"),
        os.getenv("LEADGEN_EMAIL_FROM"),
    )
    if not (key and to and sender):
        print("email delivery not configured; skipping")
        return
    with open(path, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    top = "".join(
        f"<tr><td>{r['Opportunity Score']}</td><td>{html.escape(r['Company Name'])}</td>"
        f"<td>{html.escape(r['City'])}</td><td>{r['Phone']}</td>"
        f"<td>{html.escape(r['Website Status'])}</td></tr>"
        for r in rows[:15]
    )
    with open(path, "rb") as f:
        attachment = base64.b64encode(f.read()).decode()
    r = requests.post(
        "https://api.resend.com/emails",
        headers={"Authorization": f"Bearer {key}"},
        json={
            "from": sender,
            "to": [a.strip() for a in to.split(",")],
            "subject": f"{len(rows)} new Michigan contractor leads - {os.path.basename(path)[-14:-4]}",
            "html": (
                f"<p>{len(rows)} verified leads attached (GoHighLevel-ready CSV).</p>"
                "<table border=1 cellpadding=4><tr><th>Score</th><th>Business</th>"
                f"<th>City</th><th>Phone</th><th>Website</th></tr>{top}</table>"
            ),
            "attachments": [
                {"filename": os.path.basename(path), "content": attachment}
            ],
        },
        timeout=30,
    )
    r.raise_for_status()
    print("emailed", path, "to", to)


if __name__ == "__main__":
    main(sys.argv[1])
