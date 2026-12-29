"""Build Campaign 2 proposals offline. No database, credentials or review calls.

Read academy_campaign_read and academy_quest_review_queue for campaign 2 first.
Pipe the campaign read JSON to python scripts/academy_security_campaign.py WORKER_ID.
Check the existing titles and keys, then submit each output object with the direct
academy_quest_propose tool. Verify the queue contains the matching version and
content for each skill. Give those five quest IDs to an independent reviewer.
A retry reuses the same version. Never reuse a version for changed content.
"""

import argparse
import json
from pathlib import Path
import sys


CONTENT = Path(__file__).resolve().parents[1] / "apps/academy/content/security_campaign.json"
VERSION = 423


def proposals(campaign, worker_id):
    """Bind the rewrite to existing skills, preserving their keys and prerequisites."""
    if campaign["id"] != 2 or campaign["title"].strip().casefold() != "security for ai-coded systems":
        raise ValueError("Expected Campaign 2, Security for AI-Coded Systems")
    if not worker_id.strip():
        raise ValueError("Supply the assigned worker ID")
    chapters = json.loads(CONTENT.read_text(encoding="utf-8"))
    skills = {skill["id"]: skill for skill in campaign["skills"]}
    keys = {s["skill_key"] for s in skills.values()}
    if (set(skills) != {ch["skill_id"] for ch in chapters}
            or len(keys) != len(chapters) or not all(keys)):
        raise ValueError("Expected the five existing skills 7 through 11 with distinct keys")

    result = []
    for chapter in chapters:
        skill = skills[chapter["skill_id"]]
        structured = chapter["structured"]
        lesson = "\n\n".join(slide["body"] for slide in structured["slides"])
        result.append({
            "campaign_id": campaign["id"], "worker_id": worker_id, "quest_version": VERSION,
            "skill_key": skill["skill_key"], "title": skill["title"], "goal": skill["goal"],
            "prerequisites": skill["prerequisites"], "lesson": lesson,
            "structured": structured, "sources": chapter["sources"],
            "challenge": chapter["challenge"], "simulation": chapter["simulation"],
        })
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("worker_id")
    args = parser.parse_args()
    print(json.dumps(proposals(json.load(sys.stdin)["campaign"], args.worker_id), indent=2))
