import unittest
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace

from jinja2 import Environment, FileSystemLoader, pass_context

from apps.registry import app_shell_for_path, global_nav_apps, launcher_cards


ROOT = Path(__file__).resolve().parents[1]


class AppMenuParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.stack = []
        self.links = []
        self.current_link = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = attrs.get("class", "").split()
        parent_in_app_menu = self.stack[-1]["in_app_menu"] if self.stack else False
        in_app_menu = parent_in_app_menu or (tag == "details" and "app-menu" in classes)
        node = {"tag": tag, "in_app_menu": in_app_menu}
        self.stack.append(node)
        if tag == "a":
            self.current_link = {
                "href": attrs.get("href", ""),
                "text": "",
                "in_app_menu": in_app_menu,
            }

    def handle_data(self, data):
        if self.current_link is not None:
            self.current_link["text"] += data

    def handle_endtag(self, tag):
        if tag == "a" and self.current_link is not None:
            self.current_link["text"] = " ".join(self.current_link["text"].split())
            self.links.append(self.current_link)
            self.current_link = None
        if self.stack:
            self.stack.pop()


class AppIssueMenuTests(unittest.TestCase):
    def setUp(self):
        self.env = Environment(loader=FileSystemLoader(str(ROOT / "templates")))
        self.env.globals["current_app_shell"] = self.current_app_shell
        self.env.globals["global_nav_apps"] = global_nav_apps
        self.template = self.env.get_template("base.html")

    @pass_context
    def current_app_shell(self, template_context):
        request = template_context.get("request")
        if not request:
            return None
        return app_shell_for_path(request.url.path, template_context)

    def render_path(self, path, user_role="admin", **extra_context):
        request = SimpleNamespace(
            url=SimpleNamespace(path=path),
            query_params={},
            state=SimpleNamespace(
                current_user=(
                    SimpleNamespace(name="Curtis", role=user_role, status="active")
                    if user_role is not None
                    else None
                )
            ),
        )
        context = {"request": request, **extra_context}
        return self.template.render(context)

    def parse_links(self, html):
        parser = AppMenuParser()
        parser.feed(html)
        return parser.links

    def issue_menu_links(self, html):
        links = self.parse_links(html)
        return [
            link
            for link in links
            if link["href"].startswith("/apps/issues/new") and link["text"] == "Issues"
        ]

    def studio_home_menu_links(self, html):
        links = self.parse_links(html)
        return [
            link
            for link in links
            if link["in_app_menu"] and link["href"] == "/apps/issues" and link["text"] == "Studio"
        ]

    def issues_app_menu_links(self, html):
        links = self.parse_links(html)
        return [
            link
            for link in links
            if link["in_app_menu"] and link["href"].startswith("/apps/issues")
        ]

    def assert_issue_menu_link(self, html, expected_href="/apps/issues/new"):
        issue_links = self.issue_menu_links(html)
        self.assertEqual(1, len(issue_links))
        self.assertTrue(issue_links[0]["in_app_menu"])
        self.assertEqual(expected_href, issue_links[0]["href"])

    def test_studio_009_report_issue_lives_in_each_app_hamburger(self):
        cases = [
            ("/apps/recipes", {"recipe_app": SimpleNamespace(import_url=None)}, "/apps/issues/new?area=Kitchen%20/%20Recipes"),
            ("/apps/trainer", {"trainer_mode": "athlete"}, "/apps/issues/new?area=Trainer"),
            ("/apps/music/playlists", {}, "/apps/issues/new?area=Music"),
            ("/apps", {}, "/apps/issues/new"),
        ]

        for path, context, expected_href in cases:
            with self.subTest(path=path):
                self.assert_issue_menu_link(self.render_path(path, **context), expected_href)

    def test_studio_012_kitchen_issue_link_uses_shared_app_menu(self):
        self.assert_issue_menu_link(
            self.render_path("/apps/recipes", recipe_app=SimpleNamespace(import_url=None)),
            "/apps/issues/new?area=Kitchen%20/%20Recipes",
        )

    def test_studio_013_every_app_uses_the_shared_issue_menu(self):
        self.test_studio_009_report_issue_lives_in_each_app_hamburger()

    def test_studio_016_apps_render_one_issue_action(self):
        for path, context in (("/apps/recipes", {"recipe_app": SimpleNamespace(import_url=None)}),
                              ("/apps/music/playlists", {})):
            with self.subTest(path=path):
                self.assertEqual(1, len(self.issue_menu_links(self.render_path(path, **context))))

    def test_studio_019_studio_menu_has_only_its_home_actions(self):
        self.assertEqual(
            [{"href": "/apps/issues", "text": "Studio", "in_app_menu": True},
             {"href": "/apps/issues/now", "text": "Now", "in_app_menu": True}],
            self.issues_app_menu_links(self.render_path("/apps/issues")),
        )

    def test_studio_015_studio_is_a_separate_app(self):
        html = self.render_path("/apps/issues")
        self.assertIn('class="app-shell app-shell-issues"', html)
        self.assertEqual(1, len(self.studio_home_menu_links(html)))

    def test_planner_ask_dieter_button_uses_app_shell_action_style(self):
        html = self.render_path("/apps/assistant/planner")

        self.assertIn('class="app-shell-chat-button" data-recipe-chat-open>Ask Dieter</button>', html)
        self.assertIn('class="app-menu"', html)
        self.assertIn("assistant-shell-actions", html)
        self.assertIn(".app-themed-page .app-shell-actions button", html)
        self.assertIn(".assistant-shell-actions .app-menu summary", html)
        self.assertIn(".planner-shell-page .container button:not(.recipe-chat-close)", html)
        self.assertNotIn(".planner-shell-page button:not(.recipe-chat-close) {", html)
        self.assertIn('class="app-shell app-shell-planner"', html)
        self.assertNotIn('planner-app-heading"', html)

    def test_public_cct_roadmap_uses_app_shell_hamburger_without_logout(self):
        html = self.render_path("/cct-roadmap", user_role=None)
        links = self.parse_links(html)
        menu_links = [link for link in links if link["in_app_menu"]]

        self.assertIn("CCT Roadmap", html)
        self.assertIn('class="app-shell app-shell-planner"', html)
        self.assertIn('aria-label="Open CCT roadmap navigation"', html)
        self.assertIn('class="app-menu"', html)
        self.assertNotIn('data-recipe-chat-open>Ask Dieter</button>', html)
        self.assertNotIn('action="/logout"', html)
        self.assertIn({"href": "/cct-roadmap", "text": "Roadmap", "in_app_menu": True}, menu_links)
        self.assertIn({"href": "#cct-fit-agent", "text": "Fit Agent", "in_app_menu": True}, menu_links)
        self.assertIn({"href": "#cct-product-map", "text": "Product Map", "in_app_menu": True}, menu_links)
        self.assertIn({"href": "#cct-questions", "text": "Questions", "in_app_menu": True}, menu_links)
        self.assertIn({"href": "#cct-page-agent", "text": "How Built", "in_app_menu": True}, menu_links)

    def test_assistant_hamburgers_link_to_issue_form_for_admin(self):
        for role in ("admin",):
            for path, expected_area in (
                ("/apps/assistant/planner", "Assistant%20/%20Planner"),
                ("/apps/assistant/scheduler", "Assistant%20/%20Planner"),
            ):
                with self.subTest(role=role, path=path):
                    self.assert_issue_menu_link(
                        self.render_path(path, user_role=role),
                        f"/apps/issues/new?area={expected_area}",
                    )

    def test_non_admin_app_hamburgers_do_not_link_to_issue_creation(self):
        html = self.render_path(
            "/apps/recipes",
            user_role="user",
            recipe_app=SimpleNamespace(import_url=None),
        )

        self.assertEqual([], self.issue_menu_links(html))

    def test_studio_hamburger_has_single_studio_home_entry_across_subpages(self):
        for path in ("/apps/issues", "/apps/issues/new", "/apps/issues/workers", "/apps/issues/42"):
            with self.subTest(path=path):
                html = self.render_path(path)

                self.assertEqual(1, len(self.studio_home_menu_links(html)))
                self.assertEqual(
                    [{"href": "/apps/issues", "text": "Studio", "in_app_menu": True},
                     {"href": "/apps/issues/now", "text": "Now", "in_app_menu": True}],
                    self.issues_app_menu_links(html),
                )

    def test_dieter_home_launcher_menu_has_single_issue_link(self):
        for path in ("/", "/apps"):
            with self.subTest(path=path):
                html = self.render_path(path)
                app_menu_links = [
                    link
                    for link in self.parse_links(html)
                    if link["in_app_menu"]
                ]
                issue_menu_links = [
                    link
                    for link in app_menu_links
                    if link["href"].startswith("/apps/issues")
                ]
                member_menu_links = [
                    link
                    for link in app_menu_links
                    if link["href"] == "/admin/members" and link["text"] == "Members"
                ]

                self.assertEqual(1, len(issue_menu_links))
                self.assertEqual("/apps/issues/new", issue_menu_links[0]["href"])
                self.assertEqual("Issues", issue_menu_links[0]["text"])
                self.assertEqual(1, len(member_menu_links))

    def test_studio_is_not_a_regular_launcher_card(self):
        cards = launcher_cards({"project": True}, {})

        self.assertNotIn("Dieter Studio", [card["title"] for card in cards])

    def test_studio_bubble_only_appears_on_launcher_shell(self):
        self.assertIn('class="studio-home-bubble" href="/apps/issues">Studio</a>', self.render_path("/apps"))
        self.assertIn('class="studio-home-bubble" href="/apps/issues">Studio</a>', self.render_path("/"))
        self.assertNotIn('class="studio-home-bubble" href="/apps/issues">Studio</a>', self.render_path("/apps/recipes", recipe_app=SimpleNamespace(import_url=None)))
        self.assertNotIn('class="studio-home-bubble" href="/apps/issues">Studio</a>', self.render_path("/apps/trainer", trainer_mode="athlete"))

    def test_members_page_uses_launcher_shell_menu(self):
        html = self.render_path("/admin/members")
        links = self.parse_links(html)
        member_menu_links = [
            link
            for link in links
            if link["in_app_menu"] and link["href"] == "/admin/members" and link["text"] == "Members"
        ]

        self.assertIn("launcher-shell-page", html)
        self.assertEqual(1, len(member_menu_links))

    def test_studio_025_members_and_studio_use_their_own_clean_shells(self):
        self.assertIn("launcher-shell-page", self.render_path("/admin/members"))
        self.assertNotIn('href="/admin/members"', self.render_path("/apps/issues"))

    def test_studio_026_studio_launcher_action_is_a_compact_link(self):
        html = self.render_path("/apps")
        self.assertIn('class="studio-home-bubble" href="/apps/issues">Studio</a>', html)
        self.assertNotIn("Synthesize", html)

    def test_studio_027_ask_dieter_action_uses_the_shared_header_style(self):
        self.test_planner_ask_dieter_button_uses_app_shell_action_style()

    def test_issues_shell_band_does_not_render_members_shortcut(self):
        html = self.render_path("/apps/issues")
        links = self.parse_links(html)

        self.assertEqual(
            [],
            [
                link
                for link in links
                if link["href"] == "/admin/members" and link["text"] == "Members"
            ],
        )

    def test_known_regressions_do_not_render_standalone_report_issue_links(self):
        cases = [
            ("/apps/recipes", {"recipe_app": SimpleNamespace(import_url=None)}),
            ("/apps/music/playlists", {}),
        ]

        for path, context in cases:
            with self.subTest(path=path):
                html = self.render_path(path, **context)
                self.assertNotIn("Report Issue", html)
                self.assertEqual(1, len(self.issue_menu_links(html)))
                issue_list_links = [
                    link
                    for link in self.parse_links(html)
                    if link["in_app_menu"] and link["href"].startswith("/apps/issues?area=")
                ]
                self.assertEqual([], issue_list_links)






if __name__ == "__main__":
    unittest.main()
