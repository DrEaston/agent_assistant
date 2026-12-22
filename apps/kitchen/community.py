"""Private-by-default policy and storage for recipe community contributions."""

import hashlib
import json
import secrets
import time

from core.connector.proposals import line_diff


SCHEMA = """
CREATE TABLE IF NOT EXISTS recipe_author_tips (
 id TEXT PRIMARY KEY, recipe_kind TEXT NOT NULL, recipe_id INTEGER NOT NULL,
 author_user_id INTEGER NOT NULL REFERENCES users(id), text TEXT NOT NULL,
 visibility TEXT NOT NULL DEFAULT 'private', moderation_state TEXT NOT NULL DEFAULT 'visible',
 created_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS recipe_author_tips_recipe ON recipe_author_tips(recipe_kind,recipe_id);
CREATE TABLE IF NOT EXISTS recipe_improvement_proposals (
 id TEXT PRIMARY KEY, recipe_kind TEXT NOT NULL, recipe_id INTEGER NOT NULL,
 author_user_id INTEGER NOT NULL REFERENCES users(id), field TEXT NOT NULL,
 before_text TEXT NOT NULL, after_text TEXT NOT NULL, reason TEXT NOT NULL,
 base_fingerprint TEXT NOT NULL, bake_post_id TEXT, visibility TEXT NOT NULL DEFAULT 'private',
 status TEXT NOT NULL DEFAULT 'open', decision_reason TEXT NOT NULL DEFAULT '',
 moderation_state TEXT NOT NULL DEFAULT 'visible', created_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS recipe_improvements_recipe ON recipe_improvement_proposals(recipe_kind,recipe_id);
CREATE TABLE IF NOT EXISTS recipe_improvement_endorsements (
 proposal_id TEXT NOT NULL REFERENCES recipe_improvement_proposals(id), user_id INTEGER NOT NULL REFERENCES users(id),
 endorsed INTEGER NOT NULL, updated_at REAL NOT NULL, PRIMARY KEY(proposal_id,user_id)
);
CREATE TABLE IF NOT EXISTS recipe_improvement_results (
 proposal_id TEXT NOT NULL REFERENCES recipe_improvement_proposals(id), user_id INTEGER NOT NULL REFERENCES users(id),
 helped INTEGER NOT NULL, updated_at REAL NOT NULL, PRIMARY KEY(proposal_id,user_id)
);
CREATE TABLE IF NOT EXISTS recipe_community_replies (
 id TEXT PRIMARY KEY, parent_kind TEXT NOT NULL, parent_id TEXT NOT NULL,
 author_user_id INTEGER NOT NULL REFERENCES users(id), text TEXT NOT NULL,
 moderation_state TEXT NOT NULL DEFAULT 'visible', deleted_at REAL, created_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS recipe_community_replies_parent ON recipe_community_replies(parent_kind,parent_id);
CREATE TABLE IF NOT EXISTS recipe_community_notification_preferences (
 owner_user_id INTEGER PRIMARY KEY REFERENCES users(id), delivery TEXT NOT NULL DEFAULT 'immediate', updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS recipe_community_events (
 event_key TEXT PRIMARY KEY, event_kind TEXT NOT NULL, contribution_id TEXT NOT NULL,
 owner_user_id INTEGER NOT NULL REFERENCES users(id), created_at REAL NOT NULL
);
"""

FIELDS = {
    "title": ("edited_title", "title", "Title"),
    "ingredients_text": ("edited_ingredients_text", "ingredients_text", "Ingredients"),
    "instructions_text": ("edited_instructions_text", "instructions_text", "Instructions"),
}


class CommunityError(Exception):
    pass


class CommunityConflict(CommunityError):
    pass


class RecipeCommunity:
    """One authorization boundary for tips, proposals, reactions and replies."""
    DAILY_LIMIT = 20

    def __init__(self, db, cookbooks, public_shares=None, bakes=None, notifications=None):
        self.db, self.cookbooks, self.public_shares, self.bakes = db, cookbooks, public_shares, bakes
        self.notifications = notifications
        self._ready = False

    def _conn(self):
        if not self._ready:
            self.db.run_schema_once("kitchen_community", SCHEMA)
            self._ready = True
        return self.db.connect()

    def _check_daily_limit(self, user_id, kind, recipe_id):
        if self.cookbooks.is_owner(kind, recipe_id, user_id):
            return
        row = self.db.connect().execute("SELECT role FROM users WHERE id=?", (user_id,)).fetchone()
        if row and row["role"] == "admin":
            return
        cutoff = time.time() - 86400
        proposals = self._conn().execute(
            "SELECT COUNT(*) FROM recipe_improvement_proposals WHERE author_user_id=? AND created_at>=?",
            (user_id, cutoff),
        ).fetchone()[0]
        replies = self._conn().execute(
            "SELECT COUNT(*) FROM recipe_community_replies WHERE author_user_id=? AND created_at>=?",
            (user_id, cutoff),
        ).fetchone()[0]
        if proposals + replies >= self.DAILY_LIMIT:
            raise CommunityError("You've reached today's community post limit. Try again tomorrow.")

    @staticmethod
    def _id(prefix):
        return f"{prefix}-{secrets.token_urlsafe(12)}"

    @staticmethod
    def _text(value, limit):
        return " ".join(str(value or "").split())[:limit]

    def _owner_id(self, kind, recipe_id):
        owner = self.cookbooks.owner(kind, recipe_id)
        return owner and owner["owner_user_id"]

    def _require_view(self, kind, recipe_id, user_id):
        if user_id is None or not self.cookbooks.can_view(kind, recipe_id, user_id):
            raise CommunityError("You cannot view that recipe.")

    def _require_owner(self, kind, recipe_id, user_id):
        if user_id is None or not self.cookbooks.is_owner(kind, recipe_id, user_id):
            raise CommunityError("Only the recipe owner can do that.")

    def require_owner(self, kind, recipe_id, user_id):
        self._require_owner(kind, recipe_id, user_id)

    def _recipe(self, recipe_id):
        row = self.db.get_recipe_complete_meal(recipe_id)
        if not row:
            raise CommunityError("That recipe is not available.")
        row = dict(row)
        return {name: str(row.get(edited) or row.get(original) or "") for name, (edited, original, _) in FIELDS.items()}

    @staticmethod
    def fingerprint(recipe):
        body = json.dumps({field: recipe[field] for field in FIELDS}, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(body.encode()).hexdigest()

    def create_tip(self, kind, recipe_id, text, user_id):
        self._require_owner(kind, recipe_id, user_id)
        text = self._text(text, 600)
        if not text:
            raise CommunityError("Write a tip first.")
        now, tip_id = time.time(), self._id("tip")
        self._conn().execute(
            "INSERT INTO recipe_author_tips VALUES(?,?,?,?,?,'private','visible',?,?)",
            (tip_id, kind, recipe_id, user_id, text, now, now),
        )
        self.db._commit()
        return self._tip(tip_id, user_id)

    def _tip(self, tip_id, user_id):
        row = self._conn().execute("SELECT * FROM recipe_author_tips WHERE id=?", (str(tip_id),)).fetchone()
        if not row or not self.cookbooks.can_view(row["recipe_kind"], row["recipe_id"], user_id):
            raise CommunityError("That tip is not available.")
        return dict(row)

    def set_tip_visibility(self, tip_id, visibility, user_id):
        tip = self._tip(tip_id, user_id)
        self._require_owner(tip["recipe_kind"], tip["recipe_id"], user_id)
        if visibility not in {"private", "public"}:
            raise CommunityError("Choose private or public visibility.")
        self._conn().execute("UPDATE recipe_author_tips SET visibility=?,updated_at=? WHERE id=?", (visibility, time.time(), tip_id))
        self.db._commit()
        return self._tip(tip_id, user_id)

    def signed_in_for_recipe(self, kind, recipe_id, user_id):
        """Build the authorized recipe-page projection; never used by public routes."""
        self._require_view(kind, recipe_id, user_id)
        conn = self._conn()
        tips = [dict(row) for row in conn.execute(
            """SELECT id,text,visibility FROM recipe_author_tips
               WHERE recipe_kind=? AND recipe_id=? AND moderation_state='visible' ORDER BY created_at""",
            (kind, recipe_id),
        ).fetchall()]
        proposals = []
        rows = conn.execute(
            """SELECT id FROM recipe_improvement_proposals
               WHERE recipe_kind=? AND recipe_id=? AND moderation_state='visible' ORDER BY created_at DESC""",
            (kind, recipe_id),
        ).fetchall()
        owner_id = self._owner_id(kind, recipe_id)
        for row in rows:
            item = self.proposal(row["id"], user_id)
            item["is_author"] = item["author_user_id"] == user_id
            item["is_owner"] = owner_id == user_id
            if item["is_owner"] and item["status"] == "open":
                item["acceptance"] = self.preview_acceptance(item["id"], user_id)
            item["replies"] = [dict(reply) for reply in conn.execute(
                """SELECT id,text,author_user_id FROM recipe_community_replies
                   WHERE parent_kind='proposal' AND parent_id=? AND moderation_state='visible'
                   AND deleted_at IS NULL ORDER BY created_at""", (item["id"],)
            ).fetchall()]
            proposals.append(item)
        preference = "immediate"
        if owner_id == user_id:
            row = conn.execute(
                "SELECT delivery FROM recipe_community_notification_preferences WHERE owner_user_id=?", (user_id,)
            ).fetchone()
            preference = row["delivery"] if row else preference
        return {"tips": tips if owner_id == user_id else [], "proposals": proposals,
                "is_owner": owner_id == user_id, "notification_delivery": preference}

    def create_proposal(self, kind, recipe_id, field, after_text, reason, user_id, bake_post_id=None):
        self._require_view(kind, recipe_id, user_id)
        self._check_daily_limit(user_id, kind, recipe_id)
        if kind != "meal" or field not in FIELDS:
            raise CommunityError("Choose one recipe title, ingredient, or instruction change.")
        recipe = self._recipe(recipe_id)
        after = str(after_text or "").strip()[:8000]
        if not after or after == recipe[field]:
            raise CommunityError("The proposal must make one non-empty change.")
        why = self._text(reason, 600)
        if not why:
            raise CommunityError("Explain why this would improve the recipe.")
        if bake_post_id:
            visible = self.bakes.list_for_user(kind, recipe_id, user_id) if self.bakes else []
            if not any(post["id"] == str(bake_post_id) and post["author_user_id"] == user_id for post in visible):
                raise CommunityError("Choose one of your kept bake posts from this recipe.")
        now, proposal_id = time.time(), self._id("improvement")
        self._conn().execute(
            """INSERT INTO recipe_improvement_proposals
               (id,recipe_kind,recipe_id,author_user_id,field,before_text,after_text,reason,base_fingerprint,
                bake_post_id,visibility,status,decision_reason,moderation_state,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,'private','open','','visible',?,?)""",
            (proposal_id, kind, recipe_id, user_id, field, recipe[field], after, why,
             self.fingerprint(recipe), str(bake_post_id) if bake_post_id else None, now, now),
        )
        self.db._commit()
        proposal = self.proposal(proposal_id, user_id)
        self.notify_contribution("proposal", proposal_id, kind, recipe_id, user_id)
        return proposal

    def proposal(self, proposal_id, user_id):
        row = self._conn().execute("SELECT * FROM recipe_improvement_proposals WHERE id=?", (str(proposal_id),)).fetchone()
        if not row or not self.cookbooks.can_view(row["recipe_kind"], row["recipe_id"], user_id):
            raise CommunityError("That proposal is not available.")
        value = dict(row)
        value["diff"] = {"label": FIELDS[value["field"]][2], "lines": line_diff(value["before_text"], value["after_text"])}
        counts = self._conn().execute(
            """SELECT (SELECT COUNT(*) FROM recipe_improvement_endorsements WHERE proposal_id=? AND endorsed=1) endorsements,
                      (SELECT COUNT(*) FROM recipe_improvement_results WHERE proposal_id=?) tried,
                      (SELECT COUNT(*) FROM recipe_improvement_results WHERE proposal_id=? AND helped=1) helped""",
            (proposal_id, proposal_id, proposal_id),
        ).fetchone()
        value["counts"] = dict(counts)
        return value

    def publish_proposal(self, proposal_id, visibility, user_id):
        proposal = self.proposal(proposal_id, user_id)
        if user_id not in {proposal["author_user_id"], self._owner_id(proposal["recipe_kind"], proposal["recipe_id"])}:
            raise CommunityError("Only the author or recipe owner can publish this proposal.")
        if visibility not in {"private", "public"}:
            raise CommunityError("Choose private or public visibility.")
        self._conn().execute("UPDATE recipe_improvement_proposals SET visibility=?,updated_at=? WHERE id=?", (visibility, time.time(), proposal_id))
        self.db._commit()
        return self.proposal(proposal_id, user_id)

    def react(self, proposal_id, user_id, *, endorsed=None, helped=None):
        proposal = self.proposal(proposal_id, user_id)
        if proposal["status"] != "open" or proposal["moderation_state"] != "visible":
            raise CommunityError("That proposal is not open.")
        now = time.time()
        if endorsed is not None:
            self._conn().execute(
                """INSERT INTO recipe_improvement_endorsements VALUES(?,?,?,?)
                   ON CONFLICT(proposal_id,user_id) DO UPDATE SET endorsed=excluded.endorsed,updated_at=excluded.updated_at""",
                (proposal_id, user_id, bool(endorsed), now),
            )
        if helped is not None:
            self._conn().execute(
                """INSERT INTO recipe_improvement_results VALUES(?,?,?,?)
                   ON CONFLICT(proposal_id,user_id) DO UPDATE SET helped=excluded.helped,updated_at=excluded.updated_at""",
                (proposal_id, user_id, bool(helped), now),
            )
        self.db._commit()
        return self.proposal(proposal_id, user_id)

    def add_reply(self, parent_kind, parent_id, text, user_id):
        if parent_kind != "proposal":
            raise CommunityError("That contribution cannot receive replies yet.")
        parent = self.proposal(parent_id, user_id)
        self._check_daily_limit(user_id, parent["recipe_kind"], parent["recipe_id"])
        if user_id not in {parent["author_user_id"], self._owner_id(parent["recipe_kind"], parent["recipe_id"])}:
            raise CommunityError("Only the contributor and recipe owner can reply.")
        text = self._text(text, 600)
        if not text:
            raise CommunityError("Write a reply first.")
        now, reply_id = time.time(), self._id("reply")
        self._conn().execute(
            "INSERT INTO recipe_community_replies VALUES(?,?,?,?,?,'visible',NULL,?,?)",
            (reply_id, parent_kind, parent_id, user_id, text, now, now),
        )
        self.db._commit()
        return reply_id

    def moderate(self, contribution_kind, contribution_id, user_id):
        table = {"tip": "recipe_author_tips", "proposal": "recipe_improvement_proposals"}.get(contribution_kind)
        if not table:
            raise CommunityError("That contribution is not available.")
        row = self._conn().execute(f"SELECT recipe_kind,recipe_id FROM {table} WHERE id=?", (contribution_id,)).fetchone()
        if not row:
            raise CommunityError("That contribution is not available.")
        self._require_owner(row["recipe_kind"], row["recipe_id"], user_id)
        self._conn().execute(f"UPDATE {table} SET moderation_state='removed',updated_at=? WHERE id=?", (time.time(), contribution_id))
        self.db._commit()
        if contribution_kind == "proposal":
            self.dismiss_contribution("proposal", contribution_id)

    def preview_acceptance(self, proposal_id, user_id):
        proposal = self.proposal(proposal_id, user_id)
        self._require_owner(proposal["recipe_kind"], proposal["recipe_id"], user_id)
        recipe = self._recipe(proposal["recipe_id"])
        return {
            "stale": self.fingerprint(recipe) != proposal["base_fingerprint"],
            "base": proposal["diff"],
            "current": {"label": FIELDS[proposal["field"]][2], "lines": line_diff(recipe[proposal["field"]], proposal["after_text"])},
        }

    def decide(self, proposal_id, decision, reason, user_id, *, update_public=False, attribution=""):
        proposal = self.proposal(proposal_id, user_id)
        self._require_owner(proposal["recipe_kind"], proposal["recipe_id"], user_id)
        if proposal["status"] != "open" or decision not in {"accepted", "declined"}:
            raise CommunityError("That proposal is not open for this decision.")
        reason = self._text(reason, 600)
        if not reason:
            raise CommunityError("Record a reason for the decision.")
        conn, now = self._conn(), time.time()
        if decision == "declined":
            conn.execute("UPDATE recipe_improvement_proposals SET status='declined',decision_reason=?,updated_at=? WHERE id=?", (reason, now, proposal_id))
            self.db._commit()
            return self.proposal(proposal_id, user_id)
        recipe = self._recipe(proposal["recipe_id"])
        if self.fingerprint(recipe) != proposal["base_fingerprint"]:
            raise CommunityConflict("The recipe changed since this proposal was made.")
        field, after = proposal["field"], proposal["after_text"]
        edited_column = FIELDS[field][0]
        try:
            conn.execute("BEGIN")
            conn.execute(f"UPDATE recipe_complete_meals SET {edited_column}=?,updated_at=CURRENT_TIMESTAMP WHERE id=? AND user_id=?", (after, proposal["recipe_id"], user_id))
            conn.execute(
                """INSERT INTO recipe_change_log
                   (recipe_kind,recipe_id,user_message,summary,changed_fields_json,before_json,after_json,model,user_id)
                   VALUES('meal',?,?,?,?,?,?,?,?)""",
                (proposal["recipe_id"], proposal["reason"], f"Accepted community improvement: {reason}",
                 json.dumps([field]), json.dumps({field: recipe[field]}), json.dumps({field: after}),
                 f"community:{proposal['author_user_id']}", user_id),
            )
            conn.execute("UPDATE recipe_improvement_proposals SET status='accepted',decision_reason=?,updated_at=? WHERE id=?", (reason, now, proposal_id))
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        self.db._commit()
        if update_public and self.public_shares:
            self.public_shares.update_snapshot(proposal["recipe_id"], attribution, user_id)
        return self.proposal(proposal_id, user_id)

    def public_for_recipe(self, kind, recipe_id, public_share_active, public_bake_posts=()):
        """Return a strict anonymous allowlist; anonymous reads do not initialize schema."""
        if not public_share_active:
            return {"tips": [], "proposals": []}
        try:
            conn = self.db.connect()
            tips = conn.execute(
                """SELECT id,text FROM recipe_author_tips WHERE recipe_kind=? AND recipe_id=?
                   AND visibility='public' AND moderation_state='visible' ORDER BY created_at""", (kind, recipe_id)
            ).fetchall()
            proposals = conn.execute(
                """SELECT id,author_user_id,field,after_text,reason,status,bake_post_id FROM recipe_improvement_proposals
                   WHERE recipe_kind=? AND recipe_id=? AND visibility='public' AND moderation_state='visible'
                   ORDER BY created_at""", (kind, recipe_id)
            ).fetchall()
        except Exception as exc:
            if "no such table" in str(exc).lower():
                return {"tips": [], "proposals": []}
            raise
        public_bakes = {post["id"]: post for post in public_bake_posts}
        display_proposals = []
        owner_id = self._owner_id(kind, recipe_id)
        for row in proposals:
            counts = conn.execute(
                """SELECT (SELECT COUNT(*) FROM recipe_improvement_endorsements
                              WHERE proposal_id=? AND endorsed=1) support,
                          (SELECT COUNT(*) FROM recipe_improvement_results
                              WHERE proposal_id=?) tried,
                          (SELECT COUNT(*) FROM recipe_improvement_results
                              WHERE proposal_id=? AND helped=1) helped""",
                (row["id"], row["id"], row["id"]),
            ).fetchone()
            replies = conn.execute(
                """SELECT text,author_user_id FROM recipe_community_replies
                   WHERE parent_kind='proposal' AND parent_id=? AND moderation_state='visible'
                   AND deleted_at IS NULL ORDER BY created_at""", (row["id"],),
            ).fetchall()
            item = {
                "id": row["id"], "field_label": FIELDS[row["field"]][2],
                "after_text": row["after_text"], "reason": row["reason"], "status": row["status"],
                "attribution": "Recipe author" if row["author_user_id"] == owner_id else "Community cook",
                "counts": dict(counts),
                "replies": [{
                    "text": reply["text"],
                    "attribution": "Recipe author" if reply["author_user_id"] == owner_id else "Contributor",
                } for reply in replies],
            }
            if row["bake_post_id"] in public_bakes:
                bake = public_bakes[row["bake_post_id"]]
                item["bake"] = {"image_url": bake["image_url"], "caption": bake.get("caption", "")}
            display_proposals.append(item)
        return {"tips": [dict(row) for row in tips], "proposals": display_proposals}

    def set_notification_preference(self, delivery, user_id):
        if delivery not in {"immediate", "digest", "off"}:
            raise CommunityError("Choose immediate, digest, or off.")
        self._conn().execute(
            """INSERT INTO recipe_community_notification_preferences VALUES(?,?,?)
               ON CONFLICT(owner_user_id) DO UPDATE SET delivery=excluded.delivery,updated_at=excluded.updated_at""",
            (user_id, delivery, time.time()),
        )
        self.db._commit()
        if delivery == "off" and self.notifications:
            for item in self.notifications.posted(user_id):
                if item["key"].startswith("recipe-community:"):
                    self.notifications.dismiss(user_id, item["id"])

    def record_event(self, event_key, event_kind, contribution_id, owner_user_id):
        cursor = self._conn().execute(
            "INSERT OR IGNORE INTO recipe_community_events VALUES(?,?,?,?,?)",
            (str(event_key), str(event_kind), str(contribution_id), owner_user_id, time.time()),
        )
        self.db._commit()
        return cursor.rowcount == 1

    def notify_contribution(self, event_kind, contribution_id, recipe_kind, recipe_id, author_user_id):
        """Post one safe, retry-proof owner action without copying contribution text into the alert."""
        owner_id = self._owner_id(recipe_kind, recipe_id)
        if not owner_id or owner_id == author_user_id:
            return False
        event_key = f"recipe-community:{event_kind}:{contribution_id}"
        if not self.record_event(event_key, event_kind, contribution_id, owner_id):
            return False
        row = self._conn().execute(
            "SELECT delivery FROM recipe_community_notification_preferences WHERE owner_user_id=?", (owner_id,)
        ).fetchone()
        delivery = row["delivery"] if row else "immediate"
        if delivery == "off" or not self.notifications:
            return True
        label = "bake post" if event_kind == "bake" else "recipe improvement"
        anchor = f"bake-{contribution_id}" if event_kind == "bake" else f"proposal-{contribution_id}"
        self.notifications.post(
            owner_id, "kitchen", event_key, f"New {label} on your recipe",
            url=f"/apps/recipes/meals/{recipe_id}#{anchor}",
            body="Open the recipe to review and respond.", kind="note",
            push=delivery == "immediate", owner="curtis",
        )
        return True

    def dismiss_contribution(self, event_kind, contribution_id):
        if not self.notifications:
            return
        key = f"recipe-community:{event_kind}:{contribution_id}"
        rows = self._conn().execute(
            "SELECT owner_user_id FROM recipe_community_events WHERE event_key=?", (key,)
        ).fetchall()
        for row in rows:
            for item in self.notifications.posted(row["owner_user_id"]):
                if item["key"] == key:
                    self.notifications.dismiss(row["owner_user_id"], item["id"])

    def reconcile_notifications(self, owner_user_id):
        """Drop queued digest items when ownership or contribution visibility changed."""
        if not self.notifications:
            return
        rows = self._conn().execute(
            "SELECT event_key,event_kind,contribution_id FROM recipe_community_events WHERE owner_user_id=?",
            (owner_user_id,),
        ).fetchall()
        for event in rows:
            visible = False
            if event["event_kind"] == "proposal":
                item = self._conn().execute(
                    "SELECT recipe_kind,recipe_id,moderation_state FROM recipe_improvement_proposals WHERE id=?",
                    (event["contribution_id"],),
                ).fetchone()
                visible = bool(item and item["moderation_state"] == "visible" and
                               self._owner_id(item["recipe_kind"], item["recipe_id"]) == owner_user_id)
            elif event["event_kind"] == "bake":
                item = self._conn().execute(
                    "SELECT recipe_kind,recipe_id,visibility,removed_at FROM recipe_bake_posts WHERE id=?",
                    (event["contribution_id"],),
                ).fetchone()
                visible = bool(item and item["visibility"] == "public" and item["removed_at"] is None and
                               self._owner_id(item["recipe_kind"], item["recipe_id"]) == owner_user_id)
            if not visible:
                self.dismiss_contribution(event["event_kind"], event["contribution_id"])
