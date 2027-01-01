"""Local, read-only summaries for the morning briefing."""
from core.chat import lab_notebooks as notebooks, lab_trials
from core.chat.lab_recipes import UNSEEN_GUARD
from core.chat.lab_scoring import HELDOUT_GROUPS


def lab_headline(recipe, card):
    if recipe in HELDOUT_GROUPS and card:
        comparison = notebooks._heldout_comparison(card, recipe)
        first = comparison["recordings"][0]["methods"][0]
        arm = HELDOUT_GROUPS[recipe][0]
        return (f"{comparison['verdict']} Recording 1 ({arm}) SNR gain {first['dff_snr_gain']:.3g}, "
                f"spike correlation {first['spike_correlation']:.3g}")
    if recipe == UNSEEN_GUARD:
        unseen = {name: row for name, row in card.items() if name.endswith(" unseen")}
        card = unseen or card
    scores = []
    for name, row in card.items():
        metrics = [f"{label} {row[key]:.1%}" for key, label in (
            ("args", "exact"), ("unwanted_read_rate", "unwanted reads"),
            ("unwanted_write_rate", "unwanted writes"), ("escalation_rate", "escalation"))
            if key in row]
        ms = row.get("p50_ms", row.get("p50-ms"))
        if ms is not None:
            metrics.append(f"p50 {ms:g} ms")
        for key, label in (("dff_snr_gain", "SNR gain"), ("spike_correlation", "spike correlation"),
                           ("active_cells", "active cells")):
            if key in row:
                metrics.append(f"{label} {row[key]:.3g}")
        if metrics:
            scores.append(name + " " + ", ".join(metrics))
    if "args" in card.get("dev", {}) and "args" in card.get("blind", {}):
        delta = card["blind"]["args"] - card["dev"]["args"]
        scores.append(f"blind vs dev {delta * 100:+.1f} pp")
    return " / ".join(scores[:4]) or "No scores recorded"


def lab_results(conn, user_id, now):
    rows = conn.execute(
        "SELECT id, recipe, scorecard, finished_at FROM lab_runs WHERE user_id=? AND state='completed' "
        "AND finished_at<=? ORDER BY finished_at DESC", (user_id, now))
    backups = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='lab_backup_status'").fetchone()
    results, seen = [], set()
    for row in rows:
        rid = row["recipe"]
        family = notebooks.family_for_recipe(rid)
        if family not in ("ask", "calcium"):
            continue
        recent = row["finished_at"] >= now - 48 * 3600
        if not recent and family in seen:
            if len(seen) == 2:
                break
            continue
        seen.add(family)
        title = notebooks.RECIPE_META.get(rid, {}).get("short_title", rid)
        if rid == "ask_kiwi_cascade":
            title = "Cascade"
        results.append(dict(title=("Kiwi " if family == "ask" else "Calcium ") + title,
                            headline=lab_headline(rid, notebooks._parse_card(dict(row))),
                            url=f"/lab#run-{row['id']}", notebook=notebooks.notebook_url(family),
                            recent=recent, when=notebooks._when(row["finished_at"]),
                            backup=lab_trials.backup_label(conn, user_id, row["id"]) if backups else "Unverified"))
    return results
