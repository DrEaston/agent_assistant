"""Read-only Google adapters. Configuration names resources; code never creates or grants them."""

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import date

MAX_BYTES = 10 * 1024 * 1024


class SourceError(RuntimeError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def _token():
    try:
        import google.auth
        from google.auth.transport.requests import Request
        credentials, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform.read-only"])
        credentials.refresh(Request())
        return credentials.token
    except Exception as exc:
        raise SourceError("permission_denied", f"Google read-only credentials are unavailable ({type(exc).__name__}).")


def _project():
    configured = os.getenv("DIETER_BILLING_QUERY_PROJECT") or os.getenv("GOOGLE_CLOUD_PROJECT")
    if configured:
        return configured
    try:
        import google.auth
        return google.auth.default()[1] or ""
    except Exception:
        return ""


def _request(url, method="GET", body=None):
    request = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body else None,
                                     headers={"Authorization": f"Bearer {_token()}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        status = "permission_denied" if exc.code in (401, 403) else "source_error"
        raise SourceError(status, f"Google returned HTTP {exc.code}.") from exc
    except Exception as exc:
        raise SourceError("source_error", f"Google could not be read ({type(exc).__name__}).") from exc


class BigQueryActuals:
    def __init__(self, project=None, view=None):
        self.project = project or _project()
        self.view = view or os.getenv("DIETER_BILLING_COST_VIEW") or (
            f"{self.project}.deeter_billing_views.project_daily_costs" if self.project else "")

    def configured(self):
        return bool(self.project and self.view)

    def query(self, today=None):
        if not self.configured():
            raise SourceError("not_configured", "The billing query project or restricted cost view is not configured.")
        today = today or date.today()
        month = today.strftime("%Y%m")
        sql = ("SELECT invoice_month, usage_date, service, currency, "
               "CAST(gross_cost AS STRING) gross_cost, CAST(credits AS STRING) credits "
               f"FROM `{self.view}` WHERE invoice_month = @invoice_month ORDER BY usage_date, service")
        body = {"query": sql, "useLegacySql": False, "maximumBytesBilled": str(MAX_BYTES),
                "parameterMode": "NAMED", "queryParameters": [{"name": "invoice_month",
                "parameterType": {"type": "STRING"}, "parameterValue": {"value": month}}]}
        data = _request(f"https://bigquery.googleapis.com/bigquery/v2/projects/{urllib.parse.quote(self.project)}/queries",
                        "POST", body)
        if not data.get("jobComplete", True):
            raise SourceError("source_error", "The bounded billing query did not finish in one request.")
        fields = [item["name"] for item in data.get("schema", {}).get("fields", [])]
        rows = [dict(zip(fields, [cell.get("v") for cell in row.get("f", [])])) for row in data.get("rows", [])]
        return rows, int(data.get("totalBytesProcessed") or 0)


class BudgetSource:
    def __init__(self, resource=None):
        self.resource = resource or os.getenv("DIETER_BILLING_BUDGET_RESOURCE", "")

    def read(self):
        resource = self.resource.strip("/") if self.resource else self._discover()
        data = _request(f"https://billingbudgets.googleapis.com/v1/{resource}")
        amount = data.get("amount", {}).get("specifiedAmount", {})
        units, nanos = amount.get("units", "0"), int(amount.get("nanos") or 0)
        return {"name": data.get("displayName", "Google Cloud budget"),
                "amount": str(int(units or 0) + nanos / 1_000_000_000),
                "currency": amount.get("currencyCode", ""), "scope": data.get("budgetFilter", {})}

    @staticmethod
    def _discover():
        """Find the sole readable budget without persisting its account/resource identifier."""
        accounts = _request("https://cloudbilling.googleapis.com/v1/billingAccounts").get("billingAccounts", [])
        budgets = []
        for account in accounts:
            if account.get("open", True) and account.get("name"):
                encoded = urllib.parse.quote(account["name"], safe="/")
                budgets.extend(_request(f"https://billingbudgets.googleapis.com/v1/{encoded}/budgets").get("budgets", []))
        if len(budgets) != 1 or not budgets[0].get("name"):
            raise SourceError("not_configured", "Exactly one readable Google Cloud budget is required.")
        return budgets[0]["name"]
