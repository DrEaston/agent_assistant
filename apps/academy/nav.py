"""Academy pages Dieter can open and recognize in Ask Deeter (core/connector/pages.py)."""

from core.connector.pages import Page

PAGES = [
    Page("academy.home", "Academy", "Deeter Academy home: active campaigns and class assignment mockups.", "/academy"),
    Page("academy.campaign", "Academy campaign", "One learning campaign and its chapter map (campaign_id from academy_campaign_read).",
         "/academy/{campaign_id}", {"campaign_id": "number"}),
    Page("academy.chapter", "Academy chapter", "One chapter lesson and challenge (campaign_id and skill_id).",
         "/academy/{campaign_id}/chapter/{skill_id}", {"campaign_id": "number", "skill_id": "number"}),
    Page("academy.review", "Academy evidence review", "One submitted learner answer and review result (campaign_id and evidence_id).",
         "/academy/{campaign_id}/review/{evidence_id}", {"campaign_id": "number", "evidence_id": "number"}),
    Page("academy.class", "Academy class mockup", "One mocked-up class syllabus and its ordered assignments (class_slug).",
         "/academy/classes/{class_slug}", {"class_slug": "slug"}),
    Page("academy.assignment", "Academy assignment", "One mocked-up class assignment with brief, deliverable, rubric, and lesson chat (class_slug and assignment_slug).",
         "/academy/classes/{class_slug}/assignment/{assignment_slug}",
         {"class_slug": "slug", "assignment_slug": "slug"}),
]
