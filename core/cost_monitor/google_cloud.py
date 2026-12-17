"""Metadata-only Google Cloud probes used by the billing capability gate."""

import re

import google.auth
from google.auth.transport.requests import AuthorizedSession

from .capabilities import capability_report


_TABLE = re.compile(r"^[a-z0-9][a-z0-9-]{4,28}[a-z0-9]\.[A-Za-z0-9_]+\.[A-Za-z0-9_]+$")
_BUDGET = re.compile(r"^billingAccounts/[^/]+/budgets/[^/]+$")


class GoogleMetadataProbe:
    def __init__(self, kind, session=None):
        self.kind = kind
        self.session = session

    def _url(self, resource):
        if self.kind == "export":
            if not _TABLE.fullmatch(resource):
                raise ValueError("The export table must be project.dataset.table.")
            project, dataset, table = resource.split(".")
            return (f"https://bigquery.googleapis.com/bigquery/v2/projects/{project}/datasets/"
                    f"{dataset}/tables/{table}")
        if not _BUDGET.fullmatch(resource):
            raise ValueError("The budget resource must be billingAccounts/.../budgets/....")
        return f"https://billingbudgets.googleapis.com/v1/{resource}"

    def __call__(self, resource):
        session = self.session
        if session is None:
            credentials, _project = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
            session = AuthorizedSession(credentials)
        response = session.get(self._url(resource), timeout=10)
        if response.status_code in (401, 403):
            raise PermissionError("Google denied the metadata read.")
        if response.status_code != 200:
            raise RuntimeError(f"Google metadata returned HTTP {response.status_code}.")


def live_capability_report(environ=None):
    """Probe only configured resource metadata; never query exported cost rows."""
    return capability_report(environ, GoogleMetadataProbe("export"), GoogleMetadataProbe("budget"))
