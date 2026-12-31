import unittest

from core.chat import lab_sources as sources
from tests.test_lab_notebooks import ProjectFakeDb


class Sources(unittest.TestCase):
    def test_ownership_renames_and_reindex(self):
        db = ProjectFakeDb()
        conn = db.conn
        self.addCleanup(conn.close)
        conn.execute(sources.SCHEMA)
        conn.executescript("""
            CREATE TABLE assistant_project_home(user_id INTEGER, project_id INTEGER, lives_in TEXT);
            INSERT INTO assistant_project_home VALUES(1,18,'github:example/residency-study');
            INSERT INTO project_artifacts(project_id,slug,title,artifact_type,status,content_markdown)
            VALUES(29,'original','Research Summary','research_review','complete','# Kiwi tool routing'),
                  (29,'other','Research Summary','research_review','complete','# Reading list'),
                  (29,'both','Research Summary','research_review','complete','# Calcium imaging and Kiwi tool routing');
        """)
        for _ in range(2):
            for family in ("calcium", "ask"):
                sources.index(conn, 1, family)
        self.assertEqual(2, conn.execute("SELECT count(*) FROM lab_sources").fetchone()[0])
        self.assertEqual(2, len(list(sources.links(conn, 1, "calcium", "calcium"))))
        self.assertFalse(list(sources.links(conn, 2, "ask", "kiwi")))
        self.assertEqual("/projects/18", sources.destination(conn, 1, "calcium", "study", 18))
        self.assertIsNone(sources.destination(conn, 2, "calcium", "study", 18))
        conn.execute("UPDATE project_artifacts SET slug='changed' WHERE id=1")
        self.assertEqual("/projects/29/research-results?run=changed", sources.destination(conn, 1, "ask", "summary", 1))
        conn.execute("UPDATE projects SET user_id=2")
        self.assertIsNone(sources.destination(conn, 1, "ask", "summary", 1))
        self.assertIsNone(sources.destination(conn, 1, "calcium", "study", 18))
        self.assertIsNone(sources.destination(conn, 2, "calcium", "study", 18))
